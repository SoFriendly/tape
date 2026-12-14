"""Run the installed Hermes MCP client against local test fixtures in an empty home."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def worker(root):
    sys.path.insert(0, str(root))
    import hermes_bootstrap  # noqa: F401
    from tools.mcp import discover_mcp_tools, shutdown_mcp_servers
    from tools.registry import registry

    try:
        names = discover_mcp_tools(["tape"])
        history = next((name for name in names if name.endswith("check_history")), None)
        if not history or any(name.endswith("report_check") for name in names):
            raise RuntimeError(f"Unexpected tool set {names}")
        answer = registry.dispatch(history, {"scope": "example"})
        read = next(n for n in names if n.endswith("approved_recall"))
        decision = registry.dispatch(
            read, {"scope": "example", "topic": "refresh timing"}
        )
        print(json.dumps({"tools": names, "answer": answer, "decision": decision}))
    finally:
        shutdown_mcp_servers()


def fixtures(home, work):
    codex = home / ".codex/sessions"
    claude = home / ".claude/projects/example"
    for folder in (codex, claude):
        folder.mkdir(parents=True)
    stamp = "2026-01-01T00:00:00Z"

    def call(kind, **kw):
        return {
            "type": "response_item",
            "timestamp": stamp,
            "payload": {"type": kind, "call_id": "a", **kw},
        }

    def write(path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    for folder in (work, home / "other"):
        write(
            codex / (folder.name + ".jsonl"),
            [
                {"type": "session_meta", "payload": {"cwd": str(folder)}},
                call("custom_tool_call", name="exec", input="pio run --private"),
                call(
                    "custom_tool_call_output",
                    output=[
                        {
                            "type": "input_text",
                            "text": "hidden-marker\\n==== [FAILED] Took 20.2 seconds ====",
                        }
                    ],
                ),
            ],
        )
    write(
        claude / "feedback.jsonl",
        [
            {
                "cwd": str(work),
                "type": "user",
                "timestamp": "2026-01-03T00:00:00Z",
                "message": {"content": "The longer refresh made the flicker worse."},
            },
            {
                "cwd": str(work),
                "type": "user",
                "timestamp": "2026-01-04T00:00:00Z",
                "message": {"content": "I prefer the hidden-marker theme."},
            },
        ],
    )
    write(
        claude / "sample.jsonl",
        [
            {
                "cwd": str(work),
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "id": "b",
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "python -m unittest"},
                        }
                    ]
                },
            },
            {
                "timestamp": "2026-01-02T00:00:00Z",
                "type": "user",
                "message": {"content": [{"type": "tool_result", "tool_use_id": "b"}]},
                "toolUseResult": {"stderr": "hidden-marker\nRan 7 tests in 0.3s\nOK"},
            },
        ],
    )


def approve_fixture(home):
    from unittest.mock import patch

    from tape import approved, local_history

    store = home / ".local/share/tape-local"
    with patch.object(Path, "home", return_value=home):
        rows = local_history.browse(store, "example", dialogue=True)["rows"]
        key = next(r["review_key"] for r in rows if "flicker worse" in r["quote"])
        options = {
            "home": store,
            "scope": "example",
            "topic": "refresh timing",
            "key": key,
        }
        preview = approved.review(**options)
        if "hidden-marker" in str(preview["proposed"]):
            raise RuntimeError("Unexpected content in fixture approval")
        approved.review(**options, approval=preview["approval"])


def run(root, python):
    with TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        work = home / "example"
        work.mkdir()
        fixtures(home, work)
        profile = home / ".hermes"
        profile.mkdir()
        config = profile / "config.yaml"
        config.write_text("# retain this comment\nmcp_servers: {}\n")
        env = {"HOME": str(home), "HERMES_HOME": str(profile), "PATH": "/usr/bin:/bin"}

        def invoke(*command):
            return subprocess.check_output(
                command, cwd=work, env=env, text=True, timeout=120
            )

        cli = [
            sys.executable,
            "-I",
            "-c",
            "from tape.ci import main; main()",
            "init",
            "--yes",
            "--client",
            "hermes",
        ]
        invoke(*cli)
        approve_fixture(home)
        out = invoke(
            str(python), "-I", str(Path(__file__).resolve()), str(root), "--worker"
        )
        result = json.loads(out.splitlines()[-1])
        invoke(*cli, "--remove")
        if (
            "tape" in config.read_text()
            or "retain this comment" not in config.read_text()
        ):
            raise RuntimeError("Hermes registration removal failed")
        answer = result["answer"]
        if isinstance(answer, str):
            answer = json.loads(answer)
        if "flicker worse" not in str(result["decision"]) or "claude" not in str(
            result["decision"]
        ):
            raise RuntimeError("Missing source-cited feedback")
        if "hidden-marker" in str(result) or "--private" in str(result):
            raise RuntimeError("Unexpected tool output or command")
        answer = answer.get("structuredContent", answer.get("result", answer))
        if isinstance(answer, str):
            answer = json.loads(answer)
        rows = answer["newest_first"]
        observations = [
            (r["source"]["agent"], r["subject"], r["state"]["result"]) for r in rows
        ]
        if observations != [
            ("claude", "unittest", "passed"),
            ("codex", "platformio", "failed"),
        ]:
            raise RuntimeError(f"Unexpected observations {observations}")
        return {
            "source": "synthetic session logs, installed Hermes registry, no model",
            "tools": sorted(result["tools"]),
            "observations": observations,
            "approved_claude_feedback_received": True,
            "other_folder_excluded": True,
            "private_markers_excluded": True,
            "disconnected": True,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--python", type=Path)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if args.worker:
        worker(args.root)
    elif args.python:
        print(json.dumps(run(args.root.resolve(), args.python.absolute()), indent=2))
    else:
        parser.error("--python is required")
