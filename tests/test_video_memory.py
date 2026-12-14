import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import video_columns
from tape.video_memory import (
    WIDE_LIMIT,
    VideoBuffer,
    VideoJournal,
    VideoMemory,
    decode_packet,
    packets,
    receive,
    save_video,
)


class VideoMemoryTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game.hevc"
        self.rows = [
            [{"array": [i, -0.0, True, None, "雪\0😀"]}, [{"command": str(i)}]]
            for i in range(130)
        ]

    def test_cached_verification_checks_rewritten_history(self):
        for factory in (VideoBuffer, lambda: VideoJournal(self.path, indexed=True)):
            with factory() as writer:
                writer.record({"hp": 2}, [])
                writer.record({"hp": 3}, [])
                self.assertGreater(writer._expand.cache_info().hits, 0)
                for changed in (b'[{"hp":3},[]]', b'[{"xp":2},[]]'):
                    packed = video_columns.pack(
                        [changed, b'[{"hp":3},[]]', b'[{"hp":4},[]]'], 4032
                    )
                    with (
                        patch.object(video_columns, "pack", return_value=packed),
                        self.assertRaisesRegex(ValueError, "Column transform changed"),
                    ):
                        writer.record({"hp": 4}, [])
                    self.assertEqual(len(writer), 2)
                    self.assertEqual(writer.recall(0)[0], {"hp": 2})
                for i in range(4, 70):
                    writer.record({"hp": i}, [])
                self.assertLessEqual(writer._expand.cache_info().currsize, 64)
            self.assertEqual(writer._expand.cache_info().currsize, 0)

    def test_rewind_and_packet_decode(self):
        with patch("sqlite3.connect", side_effect=AssertionError):
            groups = list(packets(self.rows))
            self.assertEqual(len(groups), 3)
            for i, packet in enumerate(groups):
                _stream, start, final, raw = decode_packet(packet)
                self.assertEqual(start, i * 64)
                self.assertEqual(final, i == 2)
                self.assertEqual(
                    list(map(json.loads, raw)), self.rows[start : start + 64]
                )
            self.path.write_bytes(b"".join(groups))
            with VideoMemory(self.path) as game:
                self.assertEqual(len(game), 130)
                self.assertEqual(game.decoded_frames, 2)
                for i in (65, 64, 127, 1, 0, 129):
                    game[i][0]["array"].clear()
                    self.assertEqual(json.dumps(game[i]), json.dumps(self.rows[i]))
                for i in (-1, True, 130):
                    with self.assertRaises(IndexError):
                        game[i]
            for bad in (groups[:-1], groups[1:]):
                self.path.write_bytes(b"".join(bad))
                with self.assertRaises(ValueError):
                    VideoMemory(self.path)
            self.path.write_bytes(groups[1] + groups[0] + groups[2])
            with VideoMemory(self.path) as game, self.assertRaises(ValueError):
                game.recall(0)

    def test_fragmented_stream_and_cross_campaign_rejection(self):
        class Pipe(BytesIO):
            def read1(self, _size):
                return self.read(7)

        first = list(packets(self.rows))
        second = list(packets(self.rows))
        self.assertEqual(
            list(map(json.loads, receive(Pipe(b"".join(first))))), self.rows
        )
        for invalid in [first[:-1], first[:1] + second[1:], first + first]:
            with self.assertRaises(ValueError):
                list(receive(Pipe(b"".join(invalid))))

    def test_append_and_read_pinned_save(self):
        save_video(self.path, self.rows[:64])
        with VideoMemory(self.path) as pinned, VideoJournal(self.path) as game:
            game.record(*self.rows[64])
            self.assertEqual(len(pinned), 64)
            self.assertEqual(pinned[63], self.rows[63])
            self.assertEqual(game[64], self.rows[64])
            first = self.path.read_bytes()
            with self.assertRaises(ValueError):
                game.record({"large": "X" * WIDE_LIMIT}, [])
            self.assertEqual(self.path.read_bytes(), first)
        with VideoJournal(self.path) as game:
            game.record(*self.rows[65])
        with VideoMemory(self.path) as game:
            self.assertEqual(list(game), self.rows[:66])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_mixed_picture_counts_and_stream(self):
        # Force one group to exceed the per-picture dictionary budget.
        rows = self.rows.copy()
        for t in range(64, 128):
            rows[t] = [{"blob": "9" * 900, "turn": t}, []]
        save_video(self.path, rows, columns=True)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.decoded_frames, 1)
            self.assertEqual(game[64], rows[64])
            # Raw repeated text uses 15 wide pictures instead of 64 row pictures.
            self.assertEqual(game.decoded_frames, 16)
            self.assertEqual(game[63], rows[63])
            self.assertEqual(game.decoded_frames, 17)
        with self.path.open("rb") as f:
            self.assertEqual(list(map(json.loads, receive(f))), rows)

    def test_column_append_to_legacy_archive(self):
        save_video(self.path, self.rows[:128])
        with VideoJournal(self.path, columns=True) as game:
            self.assertEqual(game[1], self.rows[1])
            game.record(*self.rows[128])
            game.record(*self.rows[129])
        with VideoMemory(self.path) as game:
            self.assertEqual(game.decoded_frames, 1)
            self.assertEqual(game[66], self.rows[66])
            self.assertEqual(game.decoded_frames, 2)
            self.assertEqual(list(game), self.rows)

    def test_column_literals_and_masks(self):
        values = [
            "ffffffffffffffff",
            "0000000000000000",
            "001",
            "0099",
            "1e-300",
            "雪",
            chr(0),
            chr(92),
            255,
            -0.0,
            True,
            None,
            2**130,
        ]
        for n in (1, 2, 63, 64):
            rows = [
                json.dumps(
                    [{'é"': values[i % len(values)], "z": 255, "id": f"{i:016x}"}, []],
                    ensure_ascii=False,
                ).encode()
                for i in range(n)
            ]
            body = video_columns.pack(rows, 4032)
            self.assertIsNotNone(body)
            self.assertEqual(video_columns.unpack(body, n), rows)
        self.assertIsNone(video_columns.pack(rows, 10))
        self.assertIsNone(video_columns.pack([b"9" * 900], 4032))

    def test_column_damage_rejected(self):
        import tape.video_memory as video

        native = video.vt_decode_y10

        def damaged(*args, **kwargs):
            planes = native(*args, **kwargs)
            planes[0, 3, 2] ^= 1
            return planes

        save_video(self.path, self.rows[:64], columns=True)
        with (
            patch.object(video, "vt_decode_y10", side_effect=damaged),
            self.assertRaises(ValueError),
        ):
            VideoMemory(self.path)

    def test_mutable_producer(self):
        def turns():
            state = {}
            for i in range(70):
                state["count"] = i
                yield state, []

        save_video(self.path, turns())
        with VideoMemory(self.path) as reader:
            self.assertEqual([s["count"] for s, _ in reader], list(range(70)))

    def test_pixel_corruption_and_failed_write(self):
        import tape.video_memory as video

        native = video.vt_decode_grid

        def damaged(*args, **kwargs):
            planes = native(*args, **kwargs)
            planes[0, 1, 0] ^= 1
            return planes

        save_video(self.path, self.rows[:2])
        saved = self.path.read_bytes()
        with patch.object(video, "vt_decode_grid", side_effect=damaged):
            with self.assertRaises(ValueError):
                VideoMemory(self.path)
            with self.assertRaises(ValueError):
                save_video(self.path, self.rows[:3])
        self.assertEqual(self.path.read_bytes(), saved)

    def test_shared_dictionary_seek_and_pipe(self):
        groups = list(packets(self.rows, shared=True))
        with self.assertRaisesRegex(ValueError, "initial dictionary"):
            decode_packet(groups[1])
        data = b"".join(groups)
        self.path.write_bytes(data)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.decoded_frames, 2)
            self.assertEqual(game[64], self.rows[64])
            self.assertEqual(game.decoded_frames, 3)
            self.assertEqual(list(game), self.rows)
        self.assertEqual(list(map(json.loads, receive(BytesIO(data)))), self.rows)

    def test_shared_dictionary_bound_to_picture(self):
        other = self.rows.copy()
        other[0] = [{"changed": 3}, []]
        with patch("tape.video_memory.os.urandom", return_value=b"x" * 16):
            groups = list(packets(self.rows, shared=True))
            groups[0] = next(packets(other, shared=True))
        data = b"".join(groups)
        self.path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "changed pixels"):
            VideoMemory(self.path)
        with self.assertRaisesRegex(ValueError, "changed pixels"):
            list(receive(BytesIO(data)))

    def test_shared_append_and_legacy_prefix(self):
        for n, shared in ((64, True), (128, True), (128, False)):
            save_video(self.path, self.rows[:n], shared=shared)
            with VideoJournal(self.path, shared=True) as game:
                game.record(*self.rows[n])
                game.record(*self.rows[n + 1])
            with VideoMemory(self.path) as game:
                self.assertEqual(list(game), self.rows[: n + 2])
            self.path.unlink()

    def test_shared_large_first_group(self):
        rows = [[{"blob": "9" * 900}, []]] * 64 + self.rows
        save_video(self.path, rows, shared=True)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.decoded_frames, 1)
            self.assertEqual(list(game), rows)

    def test_compact_batch_boundaries(self):
        import tape.video_memory as video

        native = video.vt_decode_y10
        with patch.object(video, "vt_decode_y10", wraps=native) as verify:
            groups = list(packets(self.rows, columns=True, batch_size=2))
            self.assertEqual(
                [call.kwargs["expected_frames"] for call in verify.call_args_list],
                [2, 1],
            )
        self.assertEqual(len(groups), 3)
        for i, group in enumerate(groups):
            _, start, final, raw = decode_packet(group)
            self.assertEqual(start, i * 64)
            self.assertEqual(final, i == 2)
            self.assertEqual(list(map(json.loads, raw)), self.rows[start : start + 64])
        for invalid in (0, 33, True, 1.5):
            with self.assertRaises(ValueError):
                next(packets(self.rows, shared=True, batch_size=invalid))

    def test_damaged_middle_picture_blocks_publication(self):
        import tape.video_memory as video

        native = video.vt_decode_y10

        def damage(*args, **kwargs):
            frames = native(*args, **kwargs)
            self.assertEqual(len(frames), 3)
            frames[1, 1, 0] ^= 1
            return frames

        save_video(self.path, self.rows[:1], shared=True)
        previous = self.path.read_bytes()
        with (
            patch.object(video, "vt_decode_y10", side_effect=damage),
            self.assertRaisesRegex(ValueError, "Non-exact compact"),
        ):
            save_video(self.path, self.rows, shared=True)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_pipeline_overlaps_and_bounds_read_ahead(self):
        from threading import Event, get_ident

        import tape.video_memory as video

        started, producing = Event(), Event()
        caller = get_ident()
        consumed = []
        native = video._encode_batch

        def encode(*args):
            self.assertNotEqual(get_ident(), caller)
            started.set()
            self.assertTrue(producing.wait(5))
            return native(*args)

        def turns():
            state = {}
            for i in range(260):
                self.assertEqual(get_ident(), caller)
                if i == 65:
                    self.assertTrue(started.wait(5))
                    producing.set()
                consumed.append(i)
                state["turn"] = i
                yield state, []

        with patch.object(video, "_encode_batch", side_effect=encode):
            stream = packets(turns(), shared=True, pipeline=True)
            first = next(stream)
            self.assertEqual(len(consumed), 129)
            data = first + b"".join(stream)
        self.assertEqual(
            [json.loads(row)[0]["turn"] for row in receive(BytesIO(data))],
            list(range(260)),
        )

    def test_live_default_no_extra_read_ahead(self):
        turns = iter(self.rows)
        stream = packets(turns, shared=True)
        next(stream)
        stream.close()
        self.assertEqual(next(turns), self.rows[65])

    def test_pipeline_worker_failure_keeps_existing_save(self):
        import tape.video_memory as video

        save_video(self.path, self.rows[:2], shared=True)
        saved = self.path.read_bytes()
        native = video.vt_decode_y10
        calls = 0

        def damage(*args, **kwargs):
            nonlocal calls
            frames = native(*args, **kwargs)
            calls += 1
            if calls == 2:
                frames[0, 1, 0] ^= 1
            return frames

        with (
            patch.object(video, "vt_decode_y10", side_effect=damage),
            self.assertRaisesRegex(ValueError, "Non-exact compact"),
        ):
            save_video(self.path, self.rows, shared=True, batch_size=1)
        self.assertEqual(calls, 2)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_pipeline_producer_failure_drains_worker(self):
        from threading import Event

        import tape.video_memory as video

        finished = Event()
        native = video._encode_batch

        def encode(*args):
            result = native(*args)
            finished.set()
            return result

        def broken():
            yield from self.rows[:65]
            raise RuntimeError("producer stopped")

        with (
            patch.object(video, "_encode_batch", side_effect=encode),
            self.assertRaisesRegex(RuntimeError, "producer stopped"),
        ):
            save_video(self.path, broken(), columns=True, batch_size=1)
        self.assertTrue(finished.is_set())
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_buffer_no_file_until_save_and_reuse_sealed_packets(self):
        with (
            patch("tape.video_memory.NamedTemporaryFile", side_effect=AssertionError),
            patch("sqlite3.connect", side_effect=AssertionError),
            VideoBuffer.from_rows(self.rows[:128]) as game,
        ):
            snapshot = game.snapshot()
            self.assertEqual(game[0], self.rows[0])
            game.record(*self.rows[128])
            self.assertIs(snapshot[0], game.snapshot()[0])
            self.assertEqual(list(game), self.rows[:129])
            data = b"".join(game.snapshot())
        self.assertEqual(game.snapshot(), ())
        self.assertEqual(list(self.path.parent.iterdir()), [])
        with VideoBuffer.from_bytes(data) as copy:
            self.assertEqual(list(copy), self.rows[:129])
            with patch("tape.video_memory.LiveEncoder", side_effect=AssertionError):
                copy.save(self.path)
            self.assertEqual(self.path.read_bytes(), data)
            copy.record(*self.rows[129])
            self.assertEqual(list(copy), self.rows)
        with VideoMemory(self.path) as saved:
            self.assertEqual(list(saved), self.rows[:129])

    def test_buffer_manual_save_and_retry(self):
        with VideoBuffer(self.path) as game:
            game.record(*self.rows[0])
            self.assertFalse(self.path.exists())
            game.save()
        with VideoBuffer(self.path) as game:
            game.record(*self.rows[1])
            with (
                patch.object(Path, "replace", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                game.save()
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            with VideoMemory(self.path) as old:
                self.assertEqual(list(old), self.rows[:1])
            self.assertEqual(list(game), self.rows[:2])
            game.save()
        with VideoMemory(self.path) as saved:
            self.assertEqual(list(saved), self.rows[:2])

    def test_buffer_detaches_from_file(self):
        save_video(self.path, self.rows[:128])
        with VideoBuffer(self.path) as game:
            self.path.unlink()
            game.record(*self.rows[128])
            self.assertEqual(list(game), self.rows[:129])
            with self.assertRaises(ValueError):
                game.record({"blob": "a" * WIDE_LIMIT}, [])
            self.assertEqual(list(game), self.rows[:129])
        self.assertFalse(self.path.exists())
        with self.assertRaises(ValueError):
            VideoBuffer.from_bytes(b"bad")

    def test_staged_encoder_boundaries(self):
        import tape.video_memory as video

        with (
            VideoBuffer(staged=True) as game,
            patch.object(video, "_encode", wraps=video._encode) as encode,
        ):
            state = {}
            for i in range(130):
                state["count"] = i
                game.record(state, [])
                self.assertEqual(game[i], [{"count": i}, []])
                self.assertEqual(encode.call_count, i // 64)
                self.assertLessEqual(len(game.reader.tail), 64)
                self.assertEqual(game[0], [{"count": 0}, []])
            snapshot = game.snapshot()
            self.assertEqual(encode.call_count, 3)
            self.assertEqual(game.snapshot(), snapshot)
            game.save(self.path)
            self.assertEqual(encode.call_count, 3)
        with VideoMemory(self.path) as saved:
            self.assertEqual([s["count"] for s, _ in saved], list(range(130)))

    def test_staged_resume_mid_group_and_snapshot_isolation(self):
        with VideoBuffer.from_rows(self.rows[:63], staged=True) as game:
            game.record(*self.rows[63])
            snapshot = game.snapshot()
            game.record(*self.rows[64])
            self.assertEqual(game[0], self.rows[0])
            second = game.snapshot()
            self.assertEqual(list(game), self.rows[:65])
        with VideoBuffer.from_bytes(b"".join(snapshot)) as first:
            self.assertEqual(list(first), self.rows[:64])
        with VideoBuffer.from_bytes(b"".join(second), staged=True) as resumed:
            for row in self.rows[65:]:
                resumed.record(*row)
            self.assertEqual(list(resumed), self.rows)
            resumed.save(self.path)
        with VideoMemory(self.path) as saved:
            self.assertEqual(list(saved), self.rows)

    def test_staged_seal_and_snapshot_failure_preserve_turns(self):
        with VideoBuffer(self.path, staged=True) as game:
            for row in self.rows[:64]:
                game.record(*row)
            with patch("tape.video_memory._encode", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    game.record(*self.rows[64])
                with self.assertRaises(ValueError):
                    game.save()
            self.assertFalse(self.path.exists())
            self.assertEqual(list(game), self.rows[:64])
            game.record(*self.rows[64])
            game.save()
        with VideoMemory(self.path) as saved:
            self.assertEqual(list(saved), self.rows[:65])

    def test_staged_incompressible_group(self):
        rows = [[{"blob": "9" * 900, "i": i}, []] for i in range(64)] + self.rows
        with VideoBuffer(staged=True) as game:
            for row in rows:
                game.record(*row)
            self.assertEqual(list(game), rows)
            data = b"".join(game.snapshot())
        with VideoBuffer.from_bytes(data) as copy:
            self.assertEqual(list(copy), rows)

    def test_long_turn_and_shared_dictionary(self):
        from tape.play import ACTIONS, START, play
        from tape.video_events import VideoReader
        from tape.video_memory import GROUP

        message = "I look around. " + ("🧭\0雪" * 1200)
        for prefix in (0, GROUP):
            self.path.unlink(missing_ok=True)
            with VideoJournal(self.path, indexed=True) as writer:
                for _ in range(prefix + 1):
                    writer.record(START, [])
                play(writer, message, "look")
            with VideoMemory(self.path) as game:
                self.assertIsNotNone(game.event_directory)
                self.assertGreater(game.decoded_frames, 1)
                result = VideoReader(game, ACTIONS).lookup(
                    {
                        "field": "event.player",
                        "which": "first",
                        "terms": ["look"],
                        "succeeded": True,
                        "offset": 0,
                    }
                )
                self.assertEqual(result.value, message)
            with VideoJournal(self.path, indexed=True) as writer:
                for _ in range(GROUP):
                    writer.record(START, [])
                expected = list(writer)
            with VideoMemory(self.path) as reader:
                self.assertEqual(reader[prefix + 1][1][0]["player"], message)
                self.assertEqual(list(reader), expected)
            self.assertEqual(
                list(map(json.loads, receive(BytesIO(self.path.read_bytes())))),
                expected,
            )

    def test_wide_packets_and_continuations(self):
        from tape.video_memory import GROUP

        class Pipe(BytesIO):
            def read1(self, _size):
                return self.read(997)

        rows = self.rows.copy()
        rows[GROUP + 3] = [{"text": "雪🧭" * 42000}, [{"n": 42}]]
        for shared in (False, True):
            groups = list(packets(rows, shared=shared, batch_size=3, pipeline=True))
            self.assertEqual(len(groups), 3)
            self.assertEqual(
                list(map(json.loads, decode_packet(groups[1])[3])),
                rows[GROUP : 2 * GROUP],
            )
            data = b"".join(groups)
            self.assertEqual(list(map(json.loads, receive(Pipe(data)))), rows)
            with VideoBuffer.from_bytes(data) as buffer:
                self.assertEqual(buffer[GROUP + 3], rows[GROUP + 3])
                self.assertGreater(buffer.reader.decoded_frames, GROUP)
            with self.assertRaises((RuntimeError, ValueError)):
                decode_packet(groups[1][: len(groups[1]) // 2])

    def test_wide_group_limits_and_rollback(self):
        row = [{"text": "q" * (WIDE_LIMIT // 2)}, []]
        for writer in (
            VideoBuffer(),
            VideoBuffer(staged=True),
            VideoJournal(self.path, indexed=True),
        ):
            with writer:
                writer.record(*row)
                with self.assertRaisesRegex(ValueError, "group"):
                    writer.record(*row)
                self.assertEqual(len(writer), 1)
                writer.record({}, [])
                if isinstance(writer, VideoBuffer):
                    with VideoBuffer.from_bytes(b"".join(writer.snapshot())) as reader:
                        self.assertEqual(list(reader), [row, [{}, []]])
        with VideoMemory(self.path) as reader:
            self.assertEqual(list(reader), [row, [{}, []]])

    def test_wide_page_invalid_layouts(self):
        from tape.video_memory import _WIDE, CAPACITY, _wide_rows

        for kind, payload, nindex in [
            (b"R", b"[]\0[]", 0),
            (b"?", b"[]", 0),
            (b"R", b"[]", 1),
        ]:
            body = (_WIDE.pack(kind, len(payload), nindex) + payload).ljust(
                CAPACITY, b"\0"
            )
            with self.assertRaises(ValueError):
                _wide_rows(body, 1, 0, False)

    def test_wide_reuses_only_exact_pictures_and_rechecks_assembly(self):
        from random import Random

        from tape import video_memory as video

        row = [{"text": Random(778).randbytes(80000).hex()}, []]
        with VideoJournal(self.path, indexed=True) as writer:
            writer.record(*row)
            self.assertGreater(len(writer._wide_cache), 32)
            old = self.path.read_bytes()
            cached = writer._wide_cache.copy()
            native = video.vt_decode_y10

            def damage(*args, **kwargs):
                frames = native(*args, **kwargs)
                frames[3, 3, 3] ^= 1
                return frames

            with (
                patch.object(video, "vt_decode_y10", side_effect=damage),
                self.assertRaisesRegex(ValueError, "Non-exact"),
            ):
                writer.record({"n": 1}, [])
            self.assertEqual(old, self.path.read_bytes())
            self.assertEqual(cached, writer._wide_cache)
            self.assertEqual(len(writer), 1)
            with (
                patch.object(
                    writer.encoder, "encode_luma", wraps=writer.encoder.encode_luma
                ) as encode,
                patch.object(video, "vt_decode_y10", wraps=native) as decode,
            ):
                writer.record({"n": 2}, [])
                self.assertLessEqual(
                    sum(len(c.args[0]) for c in encode.call_args_list), 3
                )
                self.assertGreater(decode.call_args.kwargs["expected_frames"], 32)
            self.assertLessEqual(
                len(writer._wide_cache), decode.call_args.kwargs["expected_frames"]
            )
        self.assertFalse(writer._wide_cache)
        with VideoMemory(self.path) as game:
            self.assertEqual(list(game), [row, [{"n": 2}, []]])

    def test_legacy_wide_scaled_luma(self):
        from contextlib import closing

        from tape import video_memory as video

        row = [{"blob": "snow" * 3000}, []]
        raw = json.dumps(row).encode()
        pixels, _, _ = video._wide_pixels(bytes(16), 0, [raw], True, False, None)
        self.assertEqual(pixels[0, 0, :4].tobytes(), b"TVM4")
        with closing(video.LiveEncoder(64, 64, 100)) as encoder:
            packet = encoder.encode_grid(pixels)
        self.assertEqual(decode_packet(packet)[3], [raw])
        self.path.write_bytes(packet)
        with VideoJournal(self.path, indexed=True) as game:
            game.record({}, [])
        with VideoMemory(self.path) as reader:
            self.assertEqual(list(reader), [row, [{}, []]])

    def test_wide_row_seek_checks_damaged_row_before_return(self):
        from contextlib import closing
        from random import Random

        from tape import video_memory as video

        rows = [
            b'[{"first":1},[]]',
            json.dumps([{"blob": Random(123).randbytes(50000).hex()}, []]).encode(),
            b'[{"last":3},[]]',
        ]
        pixels, _, _ = video._wide_pixels(bytes(16), 0, rows, True, False, None)
        self.assertEqual(pixels[0, 0, :4].tobytes(), b"TVM6")
        with closing(video.LiveEncoder(64, 64, 100)) as encoder:
            pixels[3, 2, 1] ^= 1
            packet = video._grid(encoder, pixels, 0)
            with self.assertRaisesRegex(ValueError, "row checksum"):
                next(receive(BytesIO(packet)))
            self.path.write_bytes(packet)
            with VideoMemory(self.path) as reader:
                self.assertEqual(reader.decoded_frames, 1)
                self.assertEqual(reader[0], json.loads(rows[0]))
                self.assertEqual(reader[2], json.loads(rows[2]))
                self.assertEqual(reader.decoded_frames, 3)
                with self.assertRaisesRegex(ValueError, "row checksum"):
                    reader.recall(1)
                self.assertEqual(reader.decoded_frames, len(pixels))
                self.assertEqual(reader[0], json.loads(rows[0]))
            with (
                VideoJournal(self.path, indexed=False) as writer,
                self.assertRaisesRegex(ValueError, "row checksum"),
            ):
                writer.record({}, [])
            self.assertEqual(self.path.read_bytes(), packet)
            pixels[0, 1, 0] ^= 1
            self.path.write_bytes(video._grid(encoder, pixels, 0))
            with self.assertRaisesRegex(ValueError, "manifest"):
                VideoMemory(self.path)

    def test_wide_index_lazy_replay_and_cache(self):
        from random import Random

        from tape.video_events import VideoReader

        message = Random(987).randbytes(60000).hex()
        with VideoJournal(self.path, indexed=True) as writer:
            writer.record({"n": 0}, [])
            writer.record(
                {"n": 1}, [{"action": "look", "player": message, "succeeded": True}]
            )
            writer.record({"n": 2}, [])
        with VideoBuffer.from_bytes(self.path.read_bytes()) as game:
            self.assertLessEqual(game.reader.decoded_frames, 3)
            self.assertEqual(
                VideoReader(game, ["look"]).count("look", succeeded=True).value, 1
            )
            self.assertEqual(game[2], [{"n": 2}, []])
            self.assertEqual(game[0], [{"n": 0}, []])
            self.assertLessEqual(game.reader.decoded_frames, 5)
            self.assertEqual(game[1][1][0]["player"], message)
            total = game.reader.decoded_frames
            self.assertGreater(total, 20)
            self.assertEqual(game[1][1][0]["player"], message)
            self.assertEqual(game.reader.decoded_frames, total)

    def test_shared_headers_file_pipe_and_resume(self):
        from tape.video_memory import _AUD, _VPS

        class Pieces(BytesIO):
            def read1(self, size):
                return super().read1(min(5, size))

        with VideoJournal(self.path, indexed=True) as writer:
            for row in self.rows[:129]:
                writer.record(*row)
            self.assertEqual(writer[64], self.rows[64])
        video = self.path.read_bytes()
        self.assertEqual(video.count(_VPS), 1)
        self.assertEqual(video.count(_AUD), 2)
        self.assertEqual(list(map(json.loads, receive(Pieces(video)))), self.rows[:129])
        with VideoMemory(self.path) as game:
            packets = [game._packet(i) for i in range(3)]
        with VideoBuffer.from_bytes(video) as game:
            self.assertEqual(list(game.snapshot()), packets)
            self.assertEqual(game[128], self.rows[128])
        # A legacy group with a complete header can appear between delimiters.
        self.path.write_bytes(packets[0] + packets[1] + _AUD + video.split(_AUD)[-1])
        with VideoJournal(self.path, indexed=True) as game:
            game.record(*self.rows[129])
            self.assertEqual(list(game), self.rows)
        with VideoMemory(self.path) as game:
            self.assertEqual(list(game), self.rows)

    def test_missing_shared_parameters(self):
        from tape.video_memory import _AUD, _VPS

        for video in (_AUD + b"broken", _VPS + _AUD + b"broken"):
            self.path.write_bytes(video)
            with self.assertRaises(ValueError):
                VideoMemory(self.path)
            with self.assertRaises(ValueError):
                list(receive(BytesIO(video)))
