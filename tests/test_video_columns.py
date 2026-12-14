import json
from random import Random
from unittest import TestCase
from unittest.mock import patch

from tape import video_columns, vt_native


class ColumnPackingTests(TestCase):
    def compare(self, rows, base=(), limit=4032):
        expected = video_columns._pack_python(rows, limit, base)
        result = vt_native.pack_columns(rows, limit, base)
        if result is NotImplemented:
            self.skipTest("Native packing unavailable")
        self.assertEqual(result, expected)
        if result is not None:
            self.assertEqual(video_columns.unpack(result, len(rows), base), rows)
        return result

    def test_shared_and_independent_bytes(self):
        rng = Random(482)
        pool = [
            "雪",
            "😀",
            '"\\:',
            "\0",
            "1e-5",
            "000",
            "0000000000000000",
            "abcdef0123456789",
            "fff1234",
            "256",
            "255",
            "001",
            "0",
            "a" * 270,
        ]
        base = ()
        for count in (64, 1, 2, 7, 8, 9, 10, 31, 32, 63, 64):
            group = []
            for i in range(count):
                state = {
                    rng.choice(pool): rng.choice(pool),
                    "value": rng.choice([None, True, -0.0, 10**80, 255]),
                    "seq": i,
                }
                events = [{"message": f"{rng.getrandbits(64):016x}"}] if i % 3 else []
                group.append(json.dumps([state, events], ensure_ascii=False).encode())
            self.compare(group)
            body = self.compare(group, base)
            if body and not base:
                base = tuple(video_columns.Page(body, count).table)
        self.assertTrue(base)

    def test_column_boundaries(self):
        for width in (255, 256):
            self.compare([b'"' + b"a" * width + b'"'])
            self.compare([b"[" + b"0," * (width - 1) + b"0]"])
        self.compare([b'{"a":1}'], tuple(str(i).encode() for i in range(255)))
        self.compare([b'{"a":1}'], limit=1)
        self.compare([b'{"a":0}'] * 63 + [b'{"a":255}'])
        self.compare([b'{"a":0}', b'{"a":255}'] * 32)

    def test_python_fallback(self):
        rows = [b"[{},[]]"]
        with patch.object(video_columns, "pack_columns", return_value=NotImplemented):
            self.assertEqual(
                video_columns.pack(rows, 4032), video_columns._pack_python(rows, 4032)
            )
        for count in (0, 65):
            with self.assertRaises(ValueError):
                video_columns.pack(rows * count, 4032)

    def test_optional_fields_keep_suffix_aligned(self):
        rows = [
            json.dumps(
                [
                    {
                        "hp": 1,
                        **({"coin": 255} if i % 2 else {}),
                        "numbers": [252, 253, 255, 0, 128, 255],
                        "token": "ab12abcdeeffffff",
                    },
                    [],
                ]
            ).encode()
            for i in range(64)
        ]
        for base in (
            (),
            tuple(video_columns.Page(video_columns.pack(rows, 4032), 64).table),
        ):
            body = video_columns._pack_python(rows, 4032, base)
            page = video_columns.Page(body, 64, base)
            self.assertEqual((page.pattern_suffix, page.value_suffix), (2, 14))
            self.assertEqual(list(page), rows)
            self.assertEqual([page[i] for i in reversed(range(64))], rows[::-1])
            with patch.object(video_columns, "_plane", video_columns._plain_plane):
                legacy = video_columns._pack_python(rows, 4032, base)
            self.assertLess(len(body.rstrip(b"\0")), len(legacy.rstrip(b"\0")))
            self.assertEqual(video_columns.unpack(legacy, 64, base), rows)
            native = vt_native.pack_columns(rows, 4032, base)
            if native is not NotImplemented:
                self.assertEqual(native, body)

    def test_invalid_rotation(self):
        for k in (0, 2):
            with self.assertRaisesRegex(ValueError, "Invalid column rotation"):
                video_columns.Page(bytes([0, 1, 3, k, 0, 0, 0]), 1)
        for data in (
            [0, 1, 3, 1, 0, 255, 0],
            [0, 0, 1, 3, 1, 0, 255],
        ):
            page = video_columns.Page(bytes(data), 1)
            with self.assertRaisesRegex(ValueError, "Short rotated"):
                page[0]

    def test_linked_binary_and_walk_columns(self):
        for count in (18, 31, 32, 63, 64):
            path = [min(i, 63 - i) for i in range(count)]
            rows = [
                bytes([n, (n + 245) % 256, (n + 245) % 256, 255 if i % 2 else 0])
                for i, n in enumerate(path)
            ]
            plane = video_columns._plain_plane(rows)
            self.assertEqual(plane[:3], bytes([4, 6, 0]))
            self.assertEqual(plane[19:26], bytes([4, 245, 4, 0, 5, 0, 255]))
            columns, suffix, end = video_columns._plane_at(plane, 0, count)
            self.assertEqual((suffix, end), (0, len(plane)))
            self.assertEqual(
                [video_columns._row(columns, i) for i in range(count)], rows
            )
            raw = [json.dumps(list(row)).encode() for row in rows]
            page = video_columns.Page(video_columns.pack(raw, 4032), count)
            self.assertEqual(list(page), raw)
            self.assertEqual([page[i] for i in range(count)], raw)

    def test_offset_requires_every_row_to_agree(self):
        rows = [bytes([i, (i + 250) % 256]) for i in range(64)]
        rows[-1] = bytes([63, 57 + 1])
        plane = video_columns._plain_plane(rows)
        self.assertNotEqual(plane[19], 4)
        columns, _, _ = video_columns._plane_at(plane, 0, len(rows))
        self.assertEqual(video_columns._row(columns, 63), rows[-1])

    def test_four_bit_offsets(self):
        for n in (31, 64):
            rows = [bytes([240 + ((i * 7) % 16)]) for i in range(n)]
            plane = video_columns._plain_plane(rows)
            self.assertEqual(plane[:3], bytes([1, 7, 240]))
            cols, _, end = video_columns._plane_at(plane, 0, n)
            self.assertEqual(end, len(plane))
            self.assertEqual([video_columns._row(cols, i) for i in range(n)], rows)
            self.compare([str(row[0]).encode() for row in rows])
        for broken in (bytes([1, 7]), bytes([1, 7, 0, 0x10]), bytes([1, 7, 255, 1])):
            with self.assertRaises(ValueError):
                video_columns._plane_at(broken, 0, 1)

    def test_shared_first_prefix(self):
        base = (b'"other"', b'"old castle"', b'"old cavalry"')
        raw = [b'"old cavern"']
        data = self.compare(raw, base)
        self.assertEqual(data[:3], bytes([1, 8, 2]))
        self.assertEqual(video_columns.Page(data, 1, base)[0], raw[0])
        for bad in (bytes([1, 5]), bytes([1, 5, 3, 0]), bytes([1, 255, 1, 0])):
            with self.assertRaises(ValueError):
                video_columns.Page(bad, 1, base)

    def test_malformed_temporal_columns(self):
        def walk(first, changes, up):
            return (
                bytes([1, 6, first])
                + changes.to_bytes(8, "little")
                + up.to_bytes(8, "little")
            )

        for plane in (
            bytes([1, 4, 1]),
            bytes([2, 0, 1, 4]),
            bytes([1, 5, 1, 2]),
            bytes([1, 6, 0]),
            walk(1, 1, 0),
            walk(1, 2, 0),
            walk(1, 257, 0),
            walk(1, 3, 4),
            walk(1, 3, 1),
            walk(255, 3, 2),
            walk(0, 3, 0),
        ):
            with self.assertRaises(ValueError):
                video_columns._plane_at(plane, 0, 8)
