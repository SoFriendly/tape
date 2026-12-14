"""Two-device controlled replay. Run on the subscriber with a trusted SSH alias.

The publisher runs the SAME benchmark file on its installed release in a
temporary HOME. SSH carries control messages and a loopback-only port forward.
Only the fixture creates events. No real chats or service settings are used.
"""

import asyncio
import base64
import json
import os
import secrets
import shlex
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from tape import drive_activity, studio
from tape.drive_stream import Node, encode
from tape.drive_transport import listen, sync


@contextmanager
def participant():
    old = os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        os.environ["HOME"] = str(root)
        try:
            home = root / ".local/share/tape-local"
            home.mkdir(parents=True)
            (root / "checkout").mkdir()
            (home / "projects.json").write_text(
                json.dumps({"demo": str(root / "checkout")})
            )
            (home / "personal.json").write_text("{}")
            (home / "machine").write_text("demo")
            command = shlex.join(
                [sys.executable, "-I", "-B", "-m", "tape.studio", str(home)]
            )
            (home / "run").write_text("#!/bin/sh\nexec " + command + ' "$@"\n')
            (home / "run").chmod(0o700)
            yield Node(home)
        finally:
            if old is not None:
                os.environ["HOME"] = old
            else:
                os.environ.pop("HOME", None)


def experiment(node, stream, *, scheduled=False, failure=8, choice=False):
    """Exercise the collector on a generated client trace with a real failing check."""
    project = Path(node.binding("demo"))
    trace = Path.home() / ".claude/projects/log.jsonl"
    trace.parent.mkdir(parents=True)

    def row(role, content, **meta):
        with trace.open("a") as f:
            print(
                json.dumps(
                    {
                        **meta,
                        "type": role,
                        "timestamp": datetime.now(UTC).isoformat(),
                        "cwd": str(project),
                        "message": {"role": role, "content": content},
                    }
                ),
                file=f,
            )

    def tool(key, name, args, output="ok", error=False):
        row("assistant", [{"type": "tool_use", "id": key, "name": name, "input": args}])
        row(
            "user",
            [
                {
                    "type": "tool_result",
                    "tool_use_id": key,
                    "is_error": error,
                    "content": output,
                }
            ],
            toolUseResult={"stderr": output, "stdout": ""},
        )

    code = project / "client.py"
    code.write_text("timeout = 4\n")
    assert failure in (6, 8)
    (project / "test_client.py").write_text(
        "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):self.assertLessEqual(client.timeout,6)\n"
        if choice and failure == 8
        else "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):self.assertLessEqual(client.timeout,5)\n"
        if not choice
        else "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):self.assertEqual(client.timeout%4,0)\n"
    )

    def check():
        return subprocess.run(
            [sys.executable, "-B", "-m", "unittest"],
            capture_output=True,
            cwd=project,
            check=False,
            text=True,
        )

    def edit(old, new):
        before, after = f"timeout = {old}", f"timeout = {new}"
        assert code.read_text().strip() == before
        code.write_text(after + "\n")
        tool(
            str(new),
            "Edit",
            {"file_path": "client.py", "old_string": before, "new_string": after},
        )

    assert check().returncode == 0
    row("user", f"Try {failure} seconds on os=macos. private-canary")
    edit(4, failure)
    result = check()
    assert result.returncode == 1
    tool("test", "Bash", {"command": "python -B -m unittest"}, result.stderr, True)
    row("user", "Retries doubled, revert that.")
    edit(failure, 4)
    assert check().returncode == 0
    if scheduled:
        return {"log_ready": True}
    start = time.monotonic()
    assert studio.ingest(node.home, {"demo": str(project)}, Path.home())["errors"] == 0
    count = drive_activity.collect(node, stream)
    assert drive_activity.collect(node, stream) == 0
    return {
        "captured": count,
        "capture_ms": round(1000 * (time.monotonic() - start), 2),
    }


def publisher(scheduled=False, native_run=None, sessions=None):
    from tape.drive_service import Service

    with participant() as node, ExitStack() as cleanup:
        if sessions:
            (node.home / "setup.json").write_text('{"full_history":true}')
        if scheduled:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                endpoint = f"127.0.0.1:{sock.getsockname()[1]}"
            service = Service(node.home)
            cleanup.callback(service.close)
            sid = service.handle(
                {
                    "action": "create",
                    "scope": "demo",
                    "label": "deadline",
                    "mode": "conversation" if sessions else "automatic",
                    "endpoint": endpoint,
                    "consent": True,
                }
            )["stream"]
        else:
            endpoint = cleanup.enter_context(listen(node))
            sid = node.create("demo", "deadline", "automatic", consent=True)
        print(json.dumps({"endpoint": endpoint, "id": node.device}), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            if msg["op"] == "join":
                result = node.invite(
                    sid, msg["contact"], collaborate=not sessions, consent=True
                )
            elif msg["op"] == "sessions":
                result = sessions(node)
            elif msg["op"] == "native":
                assert native_run is not None
                result = native_run(node, publisher=True)
            elif msg["op"] == "experiment":
                result = experiment(
                    node,
                    sid,
                    scheduled=scheduled,
                    failure=msg.get("failure", 8),
                    choice=msg.get("choice", False),
                )
            elif msg["op"] == "seed":
                for i in range(256):
                    node.publish(
                        sid,
                        kind="finding",
                        source=["fixture", i],
                        text=f"Trial {i}: restored checkout after a failed check on device {i % 7}.",
                        agent="owner",
                        observed=time.time(),
                    )
                result = {"count": 256}
            elif msg["op"] == "save":
                from tape.drive_snapshot import snapshot

                start = time.monotonic()
                data = snapshot(node, sid, msg["passphrase"])
                result = {
                    "save_ms": round((time.monotonic() - start) * 1000, 2),
                    "blob": base64.b64encode(data).decode(),
                }
            elif msg["op"] == "tail":
                node.publish(
                    sid,
                    kind="finding",
                    source="tail",
                    text="New check passed",
                    agent="owner",
                    observed=time.time(),
                )
                result = {}
            elif msg["op"] == "burst":
                for i in range(25):
                    node.publish(
                        sid,
                        kind="finding",
                        source=i,
                        text=f"Offline finding {i}",
                        agent="owner",
                        observed=time.time(),
                    )
                result = {}
            elif msg["op"] == "revoke":
                rows = node.activity(sid)
                assert any(
                    r["event"]["text"] == "Confirmed on subscriber" for r in rows
                )
                node.revoke(sid, msg["device"])
                node.publish(
                    sid,
                    kind="finding",
                    source=26,
                    text="post revocation",
                    agent="owner",
                    observed=time.time(),
                )
                result = {"before_revoke": len(rows)}
            else:
                raise ValueError
            print(json.dumps(result), flush=True)


def exercise_hooks(node, stream, installation):
    """Replay provider payloads using the installed release with an isolated data root."""
    import re

    root = installation / ".local/share/tape-studio"
    runtime = root / "runtime/bin/python"
    code = "import pathlib,sys,runpy;sys.path.insert(0,str(pathlib.Path(sys.argv.pop(1)).resolve()));runpy.run_module('tape.studio',run_name='__main__')"
    report = {}
    for tool, settings in (
        ("apply_patch", ".codex/hooks.json"),
        ("Edit", ".claude/settings.json"),
    ):
        groups = json.loads((installation / settings).read_bytes())["hooks"][
            "PreToolUse"
        ]
        selected = [
            h
            for g in groups
            if g.get("matcher") == "^(Edit|apply_patch)$"
            and re.fullmatch(g["matcher"], tool)
            for h in g["hooks"]
            if h.get("command") == shlex.join([str(root / "run"), "prompt"])
        ]
        assert len(selected) == 1
        timeout = selected[0]["timeout"]
        actions = []
        for seconds, expected in ((6, False), (8, True), (8, False)):
            event = {
                "cwd": node.binding("demo"),
                "session_id": "trial-" + tool,
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
            }
            event["tool_input"] = (
                {
                    "command": f"*** Begin Patch\n*** Update File: client.py\n@@\n-timeout = 4\n+timeout = {seconds}\n*** End Patch"
                }
                if tool == "apply_patch"
                else {
                    "file_path": str(Path(node.binding("demo")) / "client.py"),
                    "old_string": "timeout = 4",
                    "new_string": f"timeout = {seconds}",
                }
            )
            start = time.monotonic()
            proc = subprocess.run(
                [
                    str(runtime),
                    "-I",
                    "-B",
                    "-c",
                    code,
                    str(root / "current"),
                    str(node.home),
                    "prompt",
                ],
                input=json.dumps(event),
                text=True,
                capture_output=True,
                check=True,
                timeout=timeout,
            )
            elapsed = round((time.monotonic() - start) * 1000, 2)
            out = json.loads(proc.stdout)
            if expected:
                detail = out["hookSpecificOutput"]
                assert detail["hookEventName"] == "PreToolUse"
                assert set(detail) == {"hookEventName", "additionalContext"}
                assert (
                    stream[:12] in detail["additionalContext"]
                    and "private-canary" not in proc.stdout
                )
            else:
                assert out == {}
            actions.append(
                {"candidate": seconds, "warned": bool(out), "elapsed_ms": elapsed}
            )
        report[tool] = actions
    return report


async def handoff(node, stream, trigger=None, hooks=None, native_cli=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=str(node.home / "run"),
        args=["serve", "codex"],
        env={"PATH": os.environ["PATH"], "HOME": str(Path.home())},
    )
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        if trigger:
            source = trigger("native" if native_cli else "experiment")
            assert source["log_ready"]
            start = time.monotonic()
            while time.monotonic() - start < 50:
                frames = node.activity(stream)
                if any(
                    r["event"]["conditions"].get("outcome") == "reverted"
                    for r in frames
                ):
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError("No agent update")
            arrived = time.monotonic()
            if native_cli:
                from .drive_native import native

                probes = []
                recover = "--recover" in sys.argv
                arms = (
                    [(8, False), (8, True), (6, True), (6, False)]
                    if recover
                    else [(6, True), (8, True)]
                )
                for seconds, enabled in arms:
                    probes.append(
                        await asyncio.to_thread(
                            native,
                            node,
                            stream=stream,
                            seconds=seconds,
                            recover=recover,
                            hooks=enabled,
                        )
                    )
                return {
                    "arrival_seconds": round(arrived - start, 3),
                    "publisher": source,
                    "subscriber": probes,
                    "frames": len(frames),
                }
            if hooks:
                return {
                    "arrival_seconds": round(arrived - start, 3),
                    "hook_results": await asyncio.to_thread(
                        exercise_hooks, node, stream, hooks
                    ),
                }
        result = await client.call_tool(
            "subscription_history",
            {"scope": "demo", "stream": stream, "query": "reversed"},
        )
        assert not result.isError
        events = result.structuredContent["events"]
        assert len(events) == 1 and events[0]["conditions"]["file"] == "client.py"
        if trigger:
            return {
                "arrival_seconds": round(arrived - start, 3),
                "through_connected_mcp_seconds": round(time.monotonic() - start, 3),
                "frames": len(frames),
                "connected_mcp_hits": len(events),
            }
        return len(events)


def stop(p):
    p.stdin.close()
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.terminate()
        p.wait()


def compare(node, stream, frames):
    """Same signed payload, simple SQLite index and literal query. No TLS in the read comparison."""
    import sqlite3
    from contextlib import closing

    import zstandard

    dbfile = node.home / "control.sqlite"
    with closing(sqlite3.connect(dbfile)) as db:
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,frame BLOB)")
        db.execute("CREATE VIRTUAL TABLE search USING fts5(text,content='')")
        for row in frames:
            db.execute("INSERT INTO events VALUES (?,?)", (row["seq"], encode(row)))
            db.execute(
                "INSERT INTO search(rowid,text) VALUES (?,?)",
                (row["seq"], row["event"]["text"]),
            )
        db.commit()
        expected = [r["seq"] for r in frames if "reversed" in r["event"]["text"]]
        times = {}
        for name, lookup in [
            (
                "sqlite_fts",
                lambda: [
                    json.loads(v[0])["seq"]
                    for v in db.execute(
                        "SELECT frame FROM events JOIN search ON search.rowid=events.seq WHERE search MATCH 'reversed'"
                    )
                ],
            ),
            (
                "subscription",
                lambda: [
                    v["sequence"]
                    for v in drive_activity.timeline(node, stream, query="reversed")[
                        "events"
                    ]
                ],
            ),
        ]:
            assert lookup() == expected and len(expected) == 1
            samples = []
            for _ in range(100):
                t = time.perf_counter_ns()
                assert lookup() == expected
                samples.append(time.perf_counter_ns() - t)
            times[name] = round(statistics.median(samples) / 1000, 1)
        return {
            "median_lookup_us": times,
            "sqlite_fts_bytes": dbfile.stat().st_size,
            "zstd_full_history_bytes": len(
                zstandard.ZstdCompressor().compress(encode(frames))
            ),
            "sqlite_empty_delta_json_bytes": len(
                encode(
                    [
                        json.loads(r[0])
                        for r in db.execute(
                            "SELECT frame FROM events WHERE seq>?", (len(frames),)
                        )
                    ]
                )
            ),
        }


def checkpoint_trial(node, stream, request, endpoint, host):
    from tape.drive_snapshot import import_checkpoint
    from tape.drive_stream import head

    def cursor(peer):
        with peer.db() as db:
            return head(db, stream)

    count = request("seed")["count"]
    password = secrets.token_urlsafe(32)
    start = time.monotonic()
    saved = request("save", passphrase=password)
    blob = base64.b64decode(saved["blob"], validate=True)
    received = time.monotonic()
    report = import_checkpoint(node, stream, blob, password, consent=True)
    loaded = time.monotonic()
    assert report["imported"] == count
    with participant() as reader:
        invite = request("join", contact=reader.contact)
        reader.subscribe("demo", invite, endpoint, publisher=host, consent=True)
        control = sync(reader, stream, rounds=64)
        assert control["frames"] == count and cursor(reader) == cursor(node)
        request("tail")
        node.publish(
            stream,
            kind="finding",
            source="subscriber",
            agent="owner",
            text="Confirmed by subscriber",
            observed=time.time(),
        )
        follow = sync(node, stream)
        assert sync(reader, stream)["frames"] == follow["frames"] == 2
        assert cursor(node) == cursor(reader) and not node.request(stream)["events"]
        return {
            "count": count,
            "checkpoint_bytes": len(blob),
            "save_ms": saved["save_ms"],
            "save_and_ssh_ms": round((received - start) * 1000, 2),
            "verify_import_ms": round((loaded - received) * 1000, 2),
            "total_ms": round((loaded - start) * 1000, 2),
            "live_only": control,
            "after_import": follow,
            "same_final_head": True,
            "final_sequence": cursor(node)[0],
        }


def run(alias, scheduled=False, agent=False, decision=False):
    hooks = Path.home().resolve() if "--hooks" in sys.argv else None
    native_cli = "--native" in sys.argv
    agent = agent or hooks is not None or native_cli
    conversations = "--conversations" in sys.argv
    scheduled = scheduled or agent or conversations
    from tape.personal import _identity

    ssh = [
        "/usr/bin/ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-oIgnoreUnknown=UseKeychain",
        "-oUseKeychain=no",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ExitOnForwardFailure=yes",
    ]
    alias = _identity(alias)
    with participant() as node, ExitStack() as stack:
        cmd = "import sys,pathlib;sys.path.insert(0,str((pathlib.Path.home()/'.local/share/tape-studio/current').resolve()));exec(sys.stdin.readline());publisher()"
        if conversations:
            assert not agent
            cmd = cmd.replace("publisher()", "publisher(True, sessions=write_sessions)")
        elif native_cli:
            cmd = cmd.replace("publisher()", "publisher(True, native)")
        elif scheduled:
            cmd = cmd.replace("publisher()", "publisher(True)")
        process = subprocess.Popen(
            [
                *ssh,
                alias,
                'exec "$HOME/.local/share/tape-studio/runtime/bin/python" -I -B -c '
                + shlex.quote(cmd),
            ],
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        stack.callback(stop, process)
        source = Path(__file__).read_text()
        if conversations:
            source += (
                "\n" + Path(__file__).with_name("drive_conversations.py").read_text()
            )
        if native_cli:
            source += "\n" + Path(__file__).with_name("drive_native.py").read_text()
        print(
            "exec(" + repr(source) + ")",
            file=process.stdin,
            flush=True,
        )
        hello = json.loads(process.stdout.readline())

        def request(op, **params):
            print(json.dumps({"op": op, **params}), file=process.stdin, flush=True)
            return json.loads(process.stdout.readline())

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            endpoint = "127.0.0.1:" + str(sock.getsockname()[1])
        tunnel = subprocess.Popen(
            [
                *ssh,
                "-L",
                endpoint + ":" + hello["endpoint"],
                alias,
                "echo ready; cat >/dev/null",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        stack.callback(stop, tunnel)
        assert tunnel.stdout.readline().strip() == "ready"
        invite = request("join", contact=node.contact)
        if scheduled:
            from tape.drive_service import Service

            service = Service(node.home)
            stack.callback(service.close)
            stream = service.handle(
                {
                    "action": "subscribe",
                    "scope": "demo",
                    "invite": invite,
                    "endpoint": endpoint,
                    "consent": True,
                    "publisher": hello["id"],
                    "contribute": not conversations,
                }
            )["stream"]
            if conversations:
                from benchmarks.drive_conversations import conversation_trial

                return asyncio.run(conversation_trial(node, stream, request))
            if agent:
                service.handle(
                    {"action": "agent_sync", "enabled": True, "consent": True}
                )
                service.close()
                assert not service.worker.is_alive()
                return asyncio.run(handoff(node, stream, request, hooks, native_cli))
            assert request("experiment")["log_ready"]
            start = time.monotonic()
            while time.monotonic() - start < 50:
                frames = node.activity(stream)
                if any(
                    r["event"]["conditions"].get("outcome") == "reverted"
                    for r in frames
                ):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("No scheduled update")
            arrived = time.monotonic()
            hits = asyncio.run(handoff(node, stream))
            return {
                "arrival_seconds": round(arrived - start, 3),
                "through_mcp_seconds": round(time.monotonic() - start, 3),
                "frames": len(frames),
                "fresh_mcp_hits": hits,
            }
        stream = node.subscribe(
            "demo",
            invite,
            endpoint,
            publisher=hello["id"],
            consent=True,
            contribute=True,
        )
        if "--checkpoint" in sys.argv:
            return checkpoint_trial(node, stream, request, endpoint, hello["id"])
        empty = sync(node, stream)
        out = request(
            "experiment",
            failure=6 if "--six" in sys.argv else 8,
            choice="--choice" in sys.argv,
        )
        first = sync(node, stream)
        assert first["frames"] == out["captured"] > 0
        rows = node.activity(stream)
        assert "private-canary" not in str(rows)
        assert any(
            r["event"]["kind"] == "check" and "failed" in r["event"]["text"]
            for r in rows
        )
        out["fresh_mcp_hits"] = asyncio.run(handoff(node, stream))

        def warn(text):
            return bool(
                studio.prompt_notes(
                    node.home,
                    {
                        "hook_event_name": "UserPromptSubmit",
                        "cwd": node.binding("demo"),
                        "prompt": text,
                    },
                ).get("subscription")
            )

        assert warn("Try client.py os=macos")
        assert not warn("Try client.py os=linux")
        assert not warn("Try unrelated.py os=macos")
        if decision:
            from .drive_decision import choice_trial, trial

            if "--choice" in sys.argv:
                return choice_trial(node, 6 if "--six" in sys.argv else 8)

            return trial(node)
        request("burst")
        node.publish(
            stream,
            kind="finding",
            agent="owner",
            source="reply",
            text="Confirmed on subscriber",
            observed=time.time(),
        )
        catchup = sync(node, stream)
        assert catchup["frames"] == 26
        idle = [sync(node, stream) for _ in range(10)]
        assert not any(v["frames"] for v in idle)
        history = node.activity(stream)
        count = request("revoke", device=node.device)["before_revoke"]
        assert count == len(history)
        try:
            sync(node, stream)
        except (OSError, ValueError):
            pass
        else:
            raise AssertionError("revocation failure")
        assert node.activity(stream) == history
        return out | {
            "first": first,
            "empty": empty,
            "catch_up": catchup,
            "total": count,
            "controls": compare(node, stream, history),
            "idle_median_ms": statistics.median(v["elapsed_ms"] for v in idle),
            "idle_payload_bytes": idle[-1]["sent"] + idle[-1]["received"],
            "full_signed_history_bytes": len(encode(history)),
            "subscriber_sqlite_bytes": node.store.stat().st_size,
            "revoked": True,
            "hook_positive": 1,
            "hook_negative": 2,
            "wrong_alerts": 0,
        }


if __name__ == "__main__" and len(sys.argv) > 1:
    print(
        json.dumps(
            run(
                sys.argv[1],
                scheduled="--scheduled" in sys.argv,
                agent="--agent" in sys.argv,
                decision="--decision" in sys.argv,
            ),
            indent=2,
        )
    )
