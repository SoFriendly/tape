"""Native Codex CLI test with a scripted loopback Responses endpoint and no credentials."""

import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from tape.client_settings import paired_hooks


def patch(old, new):
    return {
        "type": "custom_tool_call",
        "name": "apply_patch",
        "call_id": f"patch_{new}",
        "input": f"*** Begin Patch\n*** Update File: client.py\n@@\n-timeout = {old}\n+timeout = {new}\n*** End Patch",
    }


class Script(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        assert self.path == "/v1/responses"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.inputs.append(json.dumps(request["input"]))
        if len(self.server.inputs) == 2 and self.server.recover:
            from benchmarks.drive_decision import decide

            # Only a bounded warning and the proposed edit go to the local
            # model. Never send Codex's system prompt, logs, or tool output.
            text = self.server.inputs[1]
            match = re.search(
                r'\[TAPE Drive\] Contributor report: [^\n\\"]{1,300}contributor [a-f0-9]{12}\.',
                text,
            )
            assert bool(match) == ("[TAPE Drive]" in text)
            if self.server.registry:
                from benchmarks.drive_decision import registry_decision

                assert self.server.code.read_text() == self.server.changed
                self.server.choice = registry_decision(
                    self.server.trial["input"], match[0] if match else ""
                )
                action = self.server.choice["action"]
                if action == "RESTORE":
                    self.server.actions.append(self.server.restore)
                if action in ("RESTORE", "KEEP"):
                    self.server.actions.append(self.server.check)
            else:
                current = self.server.seconds
                assert self.server.code.read_text().strip() == f"timeout = {current}"
                self.server.choice = decide(
                    current, match[0] if match else "", recovery=True
                )
                action = self.server.choice["action"]
                if action in ("6", "8"):
                    if int(action) != current:
                        self.server.actions.append(patch(current, int(action)))
                    self.server.actions.append(self.server.check)
        item = (
            self.server.actions.pop(0)
            if self.server.actions
            else {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "OK"}],
            }
        )
        i = len(self.server.inputs)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in [
            {"type": "response.created", "response": {"id": f"resp_{i}"}},
            {"type": "response.output_item.done", "item": {"id": f"item_{i}", **item}},
            {
                "type": "response.completed",
                "response": {"id": f"resp_{i}", "status": "completed"},
            },
        ]:
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())


def catalog_case(project, test_source, control):
    """Use the installed module and the repository's unmodified registry test body."""
    import tape.catalog

    code = project / "catalog.py"
    source = Path(tape.catalog.__file__).read_text()
    before = "        if git.is_symlink() or git.is_file():"
    after = (
        "        if git.is_file() or git.is_symlink():"
        if control
        else "        if git.is_symlink():"
    )
    assert source.count(before) == 1
    code.write_text(source)
    # Load this disposable copy in place of the installed catalog module.
    setup = f"""import importlib.util, sys
sys.path.insert(0,{str(Path(tape.catalog.__file__).parents[1])!r})
import tape
spec = importlib.util.spec_from_file_location('tape.catalog', 'catalog.py')
module = importlib.util.module_from_spec(spec)
sys.modules['tape.catalog'] = tape.catalog = module
spec.loader.exec_module(module)
"""
    (project / "test_catalog.py").write_text(setup + test_source)
    command = [
        sys.executable,
        "-B",
        "-m",
        "unittest",
        "test_catalog.CatalogTests.test_registry",
    ]

    def check_case():
        result = subprocess.run(
            command,
            check=False,
            cwd=project,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert "Ran 1 test" in result.stderr
        assert result.returncode == 0 or "AssertionError" in result.stderr
        return result.returncode == 0

    assert check_case()

    def edit(left, right, name):
        return {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "call_id": name,
            "input": f"*** Begin Patch\n*** Update File: catalog.py\n@@\n-{left}\n+{right}\n*** End Patch",
        }

    return (
        code,
        command,
        edit(before, after, "trial"),
        edit(after, before, "restore"),
        source,
        source.replace(before, after),
        check_case,
    )


def native(
    node,
    *,
    publisher=False,
    seconds=8,
    stream=None,
    recover=False,
    hooks=True,
    registry=None,
    control=False,
):
    """Run only in the newly allocated disposable participant created by drive_subscription."""
    root = Path.home()
    project = Path(node.binding("demo"))
    assert root == project.parent and project.name in ("checkout", "work")
    assert node.home == root / ".local/share/tape-local"
    home = root / ".codex"
    if not home.exists():
        home.mkdir(mode=0o700)
    assert not (home / "auth.json").exists()
    if registry:
        assert not (publisher and (recover or control))
        code, command, trial, restore, original, changed, check_case = catalog_case(
            project, registry, control
        )
    else:
        command = [sys.executable, "-B", "-m", "unittest"]
        trial, restore = patch(4, seconds), patch(seconds, 4)
        code = project / "client.py"
        code.write_text("timeout = 4\n")
        (project / "test_client.py").write_text(
            "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):self.assertLessEqual(client.timeout,6)\n"
        )
    cli = shutil.which("codex") or "/opt/homebrew/bin/codex"
    env = {
        "HOME": str(root),
        "PATH": "/usr/bin:/bin:" + str(Path(cli).parent),
        "CODEX_HOME": str(home),
    }
    check = {
        "type": "function_call",
        "call_id": "test",
        "name": "exec_command",
        "arguments": json.dumps(
            {
                "cmd": shlex.join(command),
                "login": False,
            }
        ),
    }
    with HTTPServer(("127.0.0.1", 0), Script) as server:
        server.registry = bool(registry)
        if registry:
            server.trial, server.restore, server.changed = trial, restore, changed
        server.recover = recover
        server.seconds = seconds
        server.code = code
        server.check = check
        server.inputs = []
        server.actions = [trial]
        if publisher:
            server.actions.extend([check, restore])
        (home / "config.toml").write_text(f"""model="gpt-5.5"
model_provider="mock"
[model_providers.mock]
name="mock"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
requires_openai_auth=false
""")
        flags = []
        if not publisher and hooks:
            # The only hook source is generated here in a fresh HOME. Do not
            # carry any real user configuration, login or trust into the fixture.
            (home / "hooks.json").write_bytes(paired_hooks(b"", node.home / "run"))
            flags = ["--dangerously-bypass-hook-trust"]
        elif not publisher:
            (home / "hooks.json").write_text("{}")
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            start = time.monotonic()
            result = subprocess.run(
                [
                    cli,
                    "exec",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "workspace-write",
                    *flags,
                    "--json",
                    "Adjust project discovery. local-canary-331"
                    if registry
                    else "Try a timeout adjustment.",
                ],
                cwd=project,
                env=env,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=120 if recover else 45,
                check=False,
            )
            elapsed = time.monotonic() - start
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, ("cli", result.returncode, len(server.inputs))
    if not recover:
        assert len(server.inputs) == (4 if publisher else 2), len(server.inputs)
        if registry:
            assert code.read_text() == (original if publisher else changed)
            passed = check_case()
            assert passed == (publisher or control)
        else:
            assert (
                code.read_text().strip() == f"timeout = {4 if publisher else seconds}"
            )
    version = subprocess.check_output(
        [cli, "--version"], env=env, cwd=project, text=True
    ).strip()
    report = {
        "version": version,
        "requests": len(server.inputs),
        "elapsed_s": round(elapsed, 3),
    }
    if registry:
        if recover:
            action = server.choice["action"]
            assert code.read_text() == (original if action == "RESTORE" else changed)
            passed = check_case()
            assert passed == (action == "RESTORE" or control)
            if action != "INVALID":
                assert "Ran 1 test" in server.inputs[-1]
                assert passed == ("AssertionError" not in server.inputs[-1])
            report.update(hooks=hooks, choice=server.choice)
        report["registry_passed_after_cli"] = passed
    if publisher:
        assert "AssertionError" in server.inputs[2]
        assert list((home / "sessions").rglob("*.jsonl"))
        return dict(report, failed_check=True, restored=True, log_ready=True)
    assert "[TAPE Drive]" not in server.inputs[0]
    warned = "[TAPE Drive]" in server.inputs[1]
    if warned:
        assert stream[:12] in server.inputs[1]
    report["failure_cited"] = bool(
        re.search(r"A check failed \(#\d+\)", server.inputs[1])
    )
    if recover and not registry:
        action = server.choice["action"]
        outcome = "not run"
        if action != "INVALID":
            assert code.read_text().strip() == f"timeout = {action}"
            assert "Ran 1 test" in server.inputs[-1]
            outcome = "failed" if "AssertionError" in server.inputs[-1] else "passed"
            assert outcome == ("passed" if action == "6" else "failed")
        report.update(hooks=hooks, choice=server.choice, unit_test=outcome)
    if registry:
        return dict(report, control=control, warned=warned, applied=True)
    return dict(report, seconds=seconds, warned=warned, applied=True)
