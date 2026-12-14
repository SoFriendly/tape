"""Run the elected Drive worker during opted-in local MCP sessions."""

import os
import threading
from contextlib import contextmanager

from .deck_history import owner


def enabled(home):
    flag = home / "subscriptions/agent-sync"
    try:
        return (
            owner(home)
            and flag.is_file()
            and flag.resolve() == flag
            and flag.stat().st_uid == os.getuid()
            and not flag.stat().st_mode & 0o077
        )
    except (OSError, RuntimeError):
        return False


def configure(home, active):
    if not owner(home) or type(active) is not bool:
        raise ValueError
    folder = home / "subscriptions"
    if folder.resolve() != folder:
        raise ValueError
    flag = folder / "agent-sync"
    if active:
        if not enabled(home):
            os.close(os.open(flag, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    else:
        flag.unlink(missing_ok=True)


def watch(home, stop):
    service = None
    try:
        while not stop.is_set():
            if enabled(home) and (home / "subscriptions/streams.sqlite").is_file():
                if service is None:
                    try:
                        from .drive_service import Service

                        service = Service(home)
                    except Exception:  # noqa: BLE001 - unrelated MCP tools must remain available
                        service = None
            elif service is not None:
                service.close()
                service = None
            stop.wait(3)
    finally:
        if service is not None:
            service.close()


@contextmanager
def during_session(home, agent, read_only):
    if read_only or agent == "hermes" or not owner(home):
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=watch, args=(home, stop), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=7)
