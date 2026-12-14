"""Exercise the installed Hermes dispatcher in a disposable home across processes."""

import json
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def worker():
    sys.path.insert(0, sys.argv[2])
    import hermes_bootstrap  # noqa: F401
    from hermes_cli.plugins import discover_plugins, invoke_hook
    from tools.registry import registry

    discover_plugins()
    assert registry.get_entry("tape_recall")
    if sys.argv[1].startswith("profile-"):

        def turn(session, text, model="qwen4"):
            return [
                r["context"]
                for r in invoke_hook(
                    "pre_llm_call",
                    session_id=session,
                    user_message=text,
                    model=model,
                    platform="cli",
                    sender_id="",
                    parent_session_id="",
                )
                if isinstance(r, dict) and r.get("context")
            ]

        if sys.argv[1] == "profile-write":
            turn("writer", "I prefer chat for shipping updates.")
            turn("writer", "Actually, I prefer email for shipping updates.")
        else:
            q = "What do I prefer for shipping updates?"
            hits = turn("reader", q)
            assert len(hits) == 1 and "email" in hits[0] and "chat" not in hits[0], hits
            assert not turn("different-model", q, "other")
            assert not turn("unrelated", "What do I prefer for flights?")
        return
    sid = "game"
    if sys.argv[1] == "record":
        invoke_hook("pre_llm_call", session_id=sid, user_message="Give the key to Bea.")
        invoke_hook(
            "pre_llm_call",
            session_id="personal",
            user_message="I prefer an aisle seat on flights.",
        )
        for event, owner in [
            ("start", "Ada"),
            ("transfer", "Bea"),
            ("gate", "Bea"),
            ("transfer", "Cal"),
        ]:
            invoke_hook(
                "post_tool_call",
                session_id=sid,
                tool_name="world",
                result=json.dumps(
                    {"event": event, "state": {"owner": owner, "receipt": sys.argv[3]}}
                ),
                status="ok",
            )
        invoke_hook(
            "post_llm_call", session_id=sid, assistant_response="Cal has it now."
        )
    else:

        def auto(session, question):
            hits = invoke_hook(
                "pre_llm_call", session_id=session, user_message=question
            )
            return [
                r["context"]
                for r in hits
                if isinstance(r, dict)
                and r.get("context", "").startswith("TAPE historical")
            ]

        game = auto(sid, "Who held the key before the gate opened?")
        personal = auto("personal", "What seat do I prefer?")
        assert (
            len(game) == 1
            and "Bea" in game[0]
            and "Cal" not in game[0]
            and "receipt" not in game[0]
        ), game
        assert len(personal) == 1 and "aisle" in personal[0], personal
        assert not auto(sid, "What seat do I prefer?")
        assert not auto("personal", "How tall is a giraffe?")

        def ask(session=sid, **kw):
            return json.loads(registry.dispatch("tape_recall", kw, session_id=session))

        assert ask(session="different", turn=0)["status"] == "not_found"
        assert ask(turn=0)["text"] == "Give the key to Bea."
        assert ask(role="assistant")["text"] == "Cal has it now."
        assert (
            ask(event="transfer", occurrence=1, field="owner", side="before")["value"]
            == "Ada"
        )
        assert ask(event="transfer", occurrence=2, field="owner")["value"] == "Cal"
        result = ask(event="gate", field="owner", side="before")
        assert result["value"] == "Bea", result
        print(
            json.dumps(
                [
                    result,
                    ask(event="gate", field="receipt")["value"],
                    game[0],
                    personal[0],
                ]
            )
        )


def run():
    root = Path.home() / ".hermes/hermes-agent"
    python = next((Path.home() / ".hermes/tools").glob("python-3.14*/bin/python3"))
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        p = home / "plugins/tape-memory"
        shutil.copytree(HERE / "hermes", p)
        (p / "python-path").write_text(sys.executable)
        (home / "config.yaml").write_text("plugins:\n  enabled: [tape-memory]\n")
        env = {"HERMES_HOME": str(home), "HOME": str(home), "PATH": "/usr/bin:/bin"}
        receipt = secrets.token_hex(6)

        def call(mode, *args):
            return subprocess.check_output(
                [
                    str(python),
                    "-I",
                    str(Path(__file__).resolve()),
                    mode,
                    str(root),
                    *args,
                ],
                cwd=home,
                env=env,
                text=True,
            )

        call("record", receipt)
        result, got, game, personal = json.loads(call("recall").splitlines()[-1])
        assert got == receipt
        profile = home / "tape-profile.json"
        profile.write_text(
            json.dumps(
                {
                    "caller": {"platform": "cli", "model": "qwen4", "sender_id": ""},
                    "profile": {
                        "personal": {
                            "root": str(home / "private"),
                            "scope": "demo",
                            "statements": True,
                        }
                    },
                }
            )
        )
        profile.chmod(0o600)
        call("profile-write")
        call("profile-read")
        print(
            json.dumps(
                {
                    "before_gate": result,
                    "random_receipt_matched": True,
                    "session_isolated": True,
                    "profile_correction_matched": True,
                    "automatic_game": game,
                    "automatic_personal": personal,
                    "irrelevant_suppressed": True,
                }
            )
        )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        worker()
    else:
        run()
