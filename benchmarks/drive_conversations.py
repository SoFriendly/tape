"""Synthetic five-provider cross-device privacy probes for drive_subscription."""

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tape import transcripts

SYNTHETIC_ACCESS_ID = "AKIA" + "X" * 16

EXPECTED = {
    "codex": ["user", "tool_call", "tool_result"],
    "claude": ["assistant"],
    "antigravity-app": ["user"],
    "opencode": ["assistant"],
    "hermes": ["assistant"],
}


def write_sessions(node):
    user = Path.home()
    root = node.binding("demo")
    assert Path(root).parent == user and Path(root).name == "checkout"
    stamp = datetime.now(UTC).isoformat()

    def log(provider, name, rows):
        path = user / transcripts.JSON_ROOTS[provider] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as out:
            for row in rows:
                print(
                    json.dumps({"timestamp": stamp, "native": "hiddenNative", **row}),
                    file=out,
                )

    def item(payload, **extra):
        return dict(type="response_item", payload=payload, **extra)

    log(
        "codex",
        "hiddenSession.jsonl",
        [
            {"type": "session_meta", "payload": {"cwd": root, "id": "hiddenSession"}},
            item(
                {"role": "user", "content": "hiddenOld"},
                timestamp="2020-01-01T00:00:00Z",
            ),
            item({"role": "system", "content": "hiddenSystem"}),
            item(
                {
                    "role": "user",
                    "content": f"Probe codex {root}\nAPI_KEY=hiddenAssignment",
                }
            ),
            item(
                {
                    "type": "function_call",
                    "name": "inspect",
                    "arguments": json.dumps({"token": "hiddenToken"}),
                    "call_id": "hiddenCallId",
                    "provider_metadata": "hiddenPayload",
                }
            ),
            item(
                {
                    "type": "function_call_output",
                    "output": "Probe result Bearer hiddenBearer",
                    "call_id": "hiddenCallId",
                    "provider_metadata": "hiddenPayload",
                }
            ),
            {"type": "turn_context", "payload": {"cwd": root + "/nested"}},
            item({"role": "assistant", "content": "hiddenNested"}),
            {
                "type": "turn_context",
                "payload": {"cwd": str(user / "sibling" / "checkout")},
            },
            item({"role": "user", "content": "hiddenSibling"}),
        ],
    )
    log(
        "claude",
        "hiddenSession.jsonl",
        [
            {
                "type": "assistant",
                "cwd": root,
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "hiddenReasoning"},
                        {
                            "type": "tool_use",
                            "name": "read",
                            "input": {"path": "fixture.py"},
                            "id": "hiddenToolId",
                            "metadata": "hiddenToolMeta",
                        },
                        {"type": "text", "text": "Probe claude sk-proj-hiddenApiKey"},
                    ],
                },
            }
        ],
    )
    log(
        "antigravity-app",
        "hiddenSession/.system_generated/logs/transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "cwd": root,
                "content": f"Probe antigravity-app {SYNTHETIC_ACCESS_ID}",
            },
            {"type": "SYSTEM_METADATA", "content": "hiddenInternal", "cwd": root},
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "cwd": root,
                "truncated_fields": ["content"],
                "content": "<USER_REQUEST>\nprivate\n</USER_REQUEST>\n<ADDITIONAL_METADATA>hiddenTruncated",
            },
        ],
    )
    for agent in ("opencode", "hermes"):
        path = user / transcripts.DB_ROOTS[agent]
        path.parent.mkdir(parents=True, exist_ok=True)
        assert not path.exists()
        with closing(sqlite3.connect(path)) as db, db:
            if agent == "opencode":
                db.executescript(
                    "CREATE TABLE session(id,directory);CREATE TABLE message(id,session_id,time_created,data);CREATE TABLE part(id,session_id,message_id,data);"
                )
                db.execute("INSERT INTO session VALUES('hiddenSession',?)", (root,))
                db.execute(
                    "INSERT INTO message VALUES('m','hiddenSession',?,?)",
                    (int(time.time() * 1000), json.dumps({"role": "assistant"})),
                )
                db.execute(
                    "INSERT INTO part VALUES('p','hiddenSession','m',?)",
                    (
                        json.dumps(
                            {
                                "type": "text",
                                "text": "Probe opencode\n-----BEGIN PRIVATE KEY-----\nhiddenKey\n-----END PRIVATE KEY-----",
                            }
                        ),
                    ),
                )
            else:
                db.executescript(
                    "CREATE TABLE sessions(id,cwd);CREATE TABLE messages(id,session_id,timestamp,role,content);"
                )
                db.execute("INSERT INTO sessions VALUES('hiddenSession',?)", (root,))
                db.execute(
                    "INSERT INTO messages VALUES(1,'hiddenSession',?,'assistant',?)",
                    (time.time(), "Probe hermes\nCUSTOM_ENV=hiddenEnv"),
                )
    return {"ready": True}


def check_turns(events):
    assert len(events) == sum(map(len, EXPECTED.values())), len(events)
    raw = json.dumps(events)
    for marker in ("hidden", SYNTHETIC_ACCESS_ID, "/checkout", "/var/folders/"):
        assert marker not in raw, marker
    for agent, roles in EXPECTED.items():
        rows = [e for e in events if e["agent"] == agent]
        assert [e["conditions"]["role"] for e in rows] == roles
        assert all(e["kind"] == "turn" and "[REDACTED]" in e["text"] for e in rows)
        assert any("Probe " + agent in e["text"] for e in rows)
    assert "[project]" in raw and "Probe result" in raw and "inspect" in raw


async def conversation_trial(node, stream, request):
    import os

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    assert request("sessions")["ready"]
    start = time.monotonic()
    while time.monotonic() - start < 55:
        events = [r["event"] for r in node.activity(stream)]
        if len(events) >= 7:
            break
        await asyncio.sleep(0.2)
    elapsed = time.monotonic() - start
    check_turns(events)
    params = StdioServerParameters(
        command=str(node.home / "run"),
        args=["serve", "codex"],
        env={"PATH": os.environ["PATH"], "HOME": str(Path.home())},
    )
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        page = await client.call_tool(
            "subscription_history", {"scope": "demo", "stream": stream}
        )
        assert not page.isError
        check_turns(page.structuredContent["events"])
        wrong = await client.call_tool(
            "subscription_history", {"scope": "other", "stream": stream}
        )
        assert "Probe" not in str(wrong) and not (wrong.structuredContent or {}).get(
            "events"
        )
    return {
        "arrival_seconds": round(elapsed, 3),
        "providers": sorted(EXPECTED),
        "received": len(events),
        "mcp_turns": len(page.structuredContent["events"]),
        "masked_turns": sum("[REDACTED]" in e["text"] for e in events),
        "wrong_scope_disclosed": False,
        "private_markers_disclosed": False,
    }
