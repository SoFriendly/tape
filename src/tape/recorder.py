"""Locked session worker for hosts that run the SDK in a separate process."""

import json
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from .memory import Memory
from .recording import Recorder


@contextmanager
def session(root, session_id):
    import fcntl

    if not session_id:
        raise ValueError("No session identity")
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / (sha256(session_id.encode()).hexdigest() + ".cart")
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with Memory(path) as memory:
            yield Recorder(memory)


def main():
    import os

    os.umask(0o077)
    request = json.load(sys.stdin)
    with session(sys.argv[1], request["session"]) as recorder:
        if "append" in request:
            item = request["append"]
            if "profile" in request and item["role"] == "user":
                from .host import before_answer

                result = {
                    "context": before_answer(
                        recorder, request["session"], item, request["profile"]
                    )
                }
            elif request.get("auto") and item["role"] == "user":
                result = {
                    "context": recorder.on_user(
                        item["text"], timestamp=item.get("timestamp")
                    )
                }
            else:
                result = recorder.append(**item)
        else:
            result = recorder.lookup(**request["lookup"])
        print(json.dumps(result))


if __name__ == "__main__":
    main()
