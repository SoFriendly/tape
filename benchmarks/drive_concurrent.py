"""Offline outboxes, concurrent writers and a late reader over loopback mutual TLS."""

import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from tape.drive_stream import Node
from tape.drive_transport import listen, sync


def trial():
    with tempfile.TemporaryDirectory() as temp:

        def profile(number):
            home = Path(temp).resolve() / str(number)
            (home / "work").mkdir(parents=True)
            (home / "projects.json").write_text(
                json.dumps({"demo": str(home / "work")})
            )
            return Node(home)

        host, reader, *writers = [profile(i) for i in range(6)]
        stream = host.create("demo", "trial", "curated", consent=True)
        with listen(host) as endpoint:
            for n in [reader, *writers]:
                invite = host.invite(
                    stream, n.contact, collaborate=n != reader, consent=True
                )
                n.subscribe(
                    "demo",
                    invite,
                    endpoint,
                    publisher=host.device,
                    contribute=n != reader,
                    consent=True,
                )
        count = 17
        for writer in writers:
            for i in range(count):
                writer.publish(
                    stream,
                    kind="finding",
                    agent="owner",
                    source=i,
                    observed=time.time(),
                    text=f"Finding {i}",
                )
            assert len(writer.request(stream)["events"]) == 8
        assert not host.activity(stream, limit=128)
        writers = [Node(w.home) for w in writers]
        barrier = Barrier(len(writers))

        def send(writer):
            barrier.wait(timeout=10)
            return sync(writer, stream, rounds=32)

        start = time.monotonic()
        with (
            listen(host, endpoint),
            ThreadPoolExecutor(max_workers=len(writers)) as pool,
        ):
            passes = list(pool.map(send, writers))
            elapsed = time.monotonic() - start
            history = host.activity(stream, limit=128)
            assert len(history) == count * len(writers)
            for writer in writers:
                assert [
                    e["event"]["text"]
                    for e in history
                    if e["event"]["author"] == writer.device
                ] == [f"Finding {i}" for i in range(count)]
            assert not reader.activity(stream, limit=128)
            final = list(
                pool.map(lambda n: sync(n, stream, rounds=32), [reader, *writers])
            )
            for n in [reader, *writers]:
                assert n.activity(stream, limit=128) == history
                assert not n.request(stream)["events"]
                assert sync(n, stream)["frames"] == 0
            return {
                "writers": len(writers),
                "findings_per_writer": count,
                "publisher_count": len(history),
                "converged_profiles": len(writers) + 2,
                "first_pass_ms": round(elapsed * 1000, 2),
                "first_pass_rounds": [s["rounds"] for s in passes],
                "late_reader_frames": final[0]["frames"],
                "late_reader_rounds": final[0]["rounds"],
                "late_reader_ms": final[0]["elapsed_ms"],
                "duplicate_frames_on_idle_poll": 0,
            }


if __name__ == "__main__":
    print(json.dumps(trial(), indent=2))
