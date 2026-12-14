"""Run the local Deck subscription flow with two disposable browser profiles."""

import json
import os
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return "127.0.0.1:" + str(s.getsockname()[1])


@contextmanager
def remote_deck(alias):
    """Forward only the disposable publisher's Deck UI. Stream traffic uses Iroh."""
    from tape.personal import _identity

    ssh = [
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oExitOnForwardFailure=yes",
    ]
    host = _identity(alias)
    script = """
import json, os, sys, tempfile, threading
from pathlib import Path
sys.path.insert(0,str((Path.home()/'.local/share/tape-studio/current').resolve()))
with tempfile.TemporaryDirectory() as temp:
    user=Path(temp).resolve()
    os.environ["HOME"]=str(user)
    from tape import deck
    h=user/'.local/share/tape-local'
    h.mkdir(parents=True)
    (user/'work').mkdir()
    (h/'setup.json').write_text('{"mode":"personal","full_history":false}')
    (h/'personal.json').write_text('{}')
    (h/'projects.json').write_text(json.dumps({"demo":str(user/'work')}))
    with deck.server([],owner_home=h) as srv:
        thread=threading.Thread(target=srv.serve_forever,daemon=True)
        thread.start()
        print(json.dumps([srv.server_port,srv.key]),flush=True)
        if sys.stdin.readline().strip()=="trial":
            from tape.drive_stream import Node
            exec(json.loads(sys.stdin.readline()))
            result=native(Node(h),publisher=True,registry=json.loads(sys.stdin.readline()))
            print(json.dumps(result),flush=True)
            sys.stdin.readline()
        srv.shutdown()
        thread.join()
"""
    cmd = (
        'exec "$HOME/.local/share/tape-studio/runtime/bin/python" -I -B -c '
        + shlex.quote(script)
    )
    with subprocess.Popen(
        [*ssh, host, cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as server:
        try:
            port, key = json.loads(server.stdout.readline())
            addr = f"127.0.0.1:{int(port)}"
            with subprocess.Popen(
                [*ssh, "-L", f"{addr}:{addr}", host, "echo ready; read done"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            ) as tunnel:
                try:
                    if tunnel.stdout.readline().strip() != "ready":
                        raise RuntimeError("Deck tunnel failed")

                    def trial():
                        print("trial", file=server.stdin)
                        print(
                            json.dumps(
                                Path(__file__).with_name("drive_native.py").read_text()
                            ),
                            file=server.stdin,
                        )
                        print(
                            json.dumps(Path("tests/test_catalog.py").read_text()),
                            file=server.stdin,
                            flush=True,
                        )
                        return json.loads(server.stdout.readline())

                    yield f"http://{addr}/#{key}", trial
                finally:
                    tunnel.stdin.close()
        finally:
            server.stdin.close()


def automatic_handoff(user, trial, metrics):
    """Observe the subscriber log without requesting a sync or triggering capture."""
    from tape.drive_stream import Node

    home = user / ".local/share/tape-local"
    node = Node(home)
    with node.db() as db:
        stream = db.execute(
            "SELECT id FROM streams WHERE active=1 AND mode='automatic' AND writable=0"
        ).fetchone()[0]
    assert not node.activity(stream)
    command = shlex.join([sys.executable, "-I", "-B", "-m", "tape.studio", str(home)])
    (home / "run").write_text("#!/bin/sh\nexec " + command + ' "$@"\n')
    (home / "run").chmod(0o700)
    metrics["publisher"] = trial()
    started = time.monotonic()
    while time.monotonic() - started < 65:
        events = node.activity(stream)
        if any(x["event"]["conditions"].get("outcome") == "reverted" for x in events):
            break
        time.sleep(0.2)
    metrics["log_ready_to_arrival_ms"] = round((time.monotonic() - started) * 1000, 2)
    metrics["event_kinds"] = [x["event"]["kind"] for x in events]
    assert "local-canary-331" not in json.dumps(events)
    assert "turn" not in metrics["event_kinds"]
    assert any(x["event"]["conditions"].get("outcome") == "reverted" for x in events), (
        metrics
    )
    # The action is selected by the mock model. Only the installed hook
    # can place a subscriber warning in the next native CLI request.
    script = """
import json,sys
from pathlib import Path
from tape.drive_stream import Node
from benchmarks.drive_native import native
node=Node(Path.home()/".local/share/tape-local")
print(json.dumps(native(node,registry=Path("tests/test_catalog.py").read_text(),stream=sys.argv[1],control=sys.argv[2]=="control",hooks=sys.argv[2]!="disabled",recover=sys.argv[3]=="recover")))
"""
    for name in ("disabled", "control", "repeat"):
        metrics[name] = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-c",
                    script,
                    stream,
                    name,
                    "recover" if "--recover" in sys.argv else "scripted",
                ],
                env={**os.environ, "HOME": str(user)},
                text=True,
                timeout=145,
            )
        )
        assert metrics[name]["warned"] == (name == "repeat"), metrics
        assert metrics[name]["failure_cited"] == (name == "repeat"), metrics
    return metrics


def main():
    paired = "--public-discovery" in sys.argv
    automatic = "--automatic" in sys.argv
    if automatic and not paired:
        raise SystemExit(
            "Use --automatic with --public-discovery ALIAS on a trusted pair"
        )
    trial = None
    quic = "--iroh" in sys.argv or paired
    metrics = {"paired": paired, "iroh": quic}

    def elapsed(start):
        return round(1000 * (time.monotonic() - start), 2)

    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        pw = stack.enter_context(sync_playwright())
        b = pw.chromium.launch()
        errors = []

        def start(name):
            user = root / name
            h = user / ".local/share/tape-local"
            h.mkdir(parents=True)
            (user / "work").mkdir()
            (h / "setup.json").write_text('{"mode":"personal","full_history":false}')
            (h / "personal.json").write_text("{}")
            (h / "projects.json").write_text(json.dumps({"demo": str(user / "work")}))
            p = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    """from tape import deck
from pathlib import Path
import os
import secrets
if os.environ["LOCAL_QUIC"]=="1":
 from tape import drive_iroh as net
 bind,call=net.bind,net.call
 addr=Path.home().parent/"address"
 async def local_bind(node=None):
    ep=await bind(node,local=True)
    if node:
        addr.write_text(ep.bound_sockets()[0])
    return ep
 async def local_call(*a):
    return await call(*a,addresses=[addr.read_text()])
 net.bind=local_bind
 net.call=local_call
with deck.server([],owner_home=Path.home()/'.local/share/tape-local') as s:
 print(f'http://127.0.0.1:{s.server_port}/#{s.key}',flush=True)
 s.serve_forever()""",
                ],
                stdout=subprocess.PIPE,
                text=True,
                env={
                    **os.environ,
                    "HOME": str(user),
                    "LOCAL_QUIC": str(int(quic and not paired)),
                },
            )
            stack.callback(p.terminate)
            return p.stdout.readline().strip()

        def launch(name):
            if paired and name == "publisher":
                nonlocal trial
                url, trial = stack.enter_context(
                    remote_deck(sys.argv[sys.argv.index("--public-discovery") + 1])
                )
            else:
                url = start(name)
            page = b.new_page()
            page.set_default_timeout(30000 if paired else 6500)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            page.click("#driveTab")
            page.wait_for_selector("#liveStatus")
            return page

        def click(p, selector):
            p.click(selector)

        def submit(p, confirm=True):
            if confirm:
                p.locator("#liveForm input[type=checkbox]").last.check()
            click(p, "#liveForm button[type=submit]")

        a = launch("publisher")
        c = launch("subscriber")
        endpoint = free()
        try:
            for state in ("On", "Off"):
                click(c, "#liveAgentSync")
                submit(c)
                c.get_by_text("Agent sync · " + state, exact=True).wait_for()
            click(c, "#liveContact")
            contact = c.input_value("#liveForm textarea")
            click(c, "#liveClose")
            click(a, "#liveCreate")
            a.locator("#liveForm select").first.select_option("demo")
            a.locator("#liveForm input").nth(0).fill("Device")
            if automatic:
                a.locator("#liveForm select").nth(1).select_option("automatic")
            if quic:
                a.locator("#liveForm input[type=checkbox]").first.check()
                submit(a)
                a.get_by_text("Invite by link", exact=True).click()
                assert (
                    a.input_value("#liveForm input:not([type=checkbox])")
                    == "https://join.tape.page/"
                )
                submit(a)
                a.wait_for_selector("#liveForm textarea[readonly]")
                url = a.input_value("#liveForm textarea")
                click(a, "#liveClose")
                page = b.new_page()
                page.route(
                    "https://join.tape.page/",
                    lambda route: route.fulfill(
                        path="docs/join/index.html", content_type="text/html"
                    ),
                )
                page.goto(url)
                page.get_by_text("Copy invitation code").wait_for()
                assert (
                    page.locator("#publisher").inner_text()
                    == url.split("#")[1].split(".")[1]
                )
                click(c, "#liveJoin")
                c.fill("#liveForm textarea", url)
                submit(c, False)
                c.get_by_text("Request or check access").wait_for()
                started = time.monotonic()
                submit(c)
                c.get_by_text("Waiting for approval", exact=False).wait_for()
                metrics["request_ms"] = elapsed(started)
                click(a, "#liveRefresh")
                a.get_by_text("Review request", exact=True).click()
                if not automatic:
                    a.locator("#liveForm input[type=checkbox]").first.check()
                submit(a)
                a.get_by_text("Revoke", exact=True).wait_for()
                submit(c)
            else:
                a.locator("#liveForm input").nth(1).fill(endpoint)
                submit(a)
                a.get_by_role("button", name="Invite", exact=True).click()
                a.fill("#liveForm textarea", contact)
                a.locator("#liveForm input").first.check()
                submit(a)
                a.wait_for_selector("#liveForm textarea[readonly]")
                invite = a.input_value("#liveForm textarea")
                click(a, "#liveClose")
                click(c, "#liveJoin")
                c.fill("#liveForm textarea", invite)
                submit(c, False)
            c.select_option("#liveForm select", "demo")
            if not quic:
                c.locator("#liveForm input").first.fill(endpoint)
            if automatic:
                submit(c)
                c.get_by_text("Read only", exact=True).wait_for()
                automatic_handoff(root / "subscriber", trial, metrics)
                metrics["browser_errors"] = len(errors)
                assert not errors
                print(json.dumps(metrics, indent=2))
                return
            c.locator("#liveForm input[type=checkbox]").first.check()
            submit(c)
            c.get_by_text("Publish finding", exact=True).click()
            c.fill("#liveForm textarea", "Noisy in low light")
            started = time.monotonic()
            submit(c)
            a.get_by_text("Activity (1)", exact=True).click(timeout=30000)
            a.get_by_text("Noisy in low light", exact=True).wait_for()
            metrics["contributor_to_publisher_ms"] = elapsed(started)
            click(a, "#liveClose")

            def publish(text):
                a.get_by_text("Publish finding", exact=True).click()
                a.fill("#liveForm textarea", text)
                submit(a)
                a.wait_for_selector("#liveDialog", state="hidden")

            started = time.monotonic()
            publish("Observed again on second display")
            c.get_by_text("Activity (2)", exact=True).click(timeout=30000)
            c.get_by_text("Observed again on second display", exact=True).wait_for()
            metrics["publisher_to_contributor_ms"] = elapsed(started)
            click(c, "#liveClose")
            password = secrets.token_urlsafe(32)
            a.get_by_text("Save .cart", exact=True).click()
            for box in a.locator("#liveForm input[type=password]").all():
                box.fill(password)
            with a.expect_download(timeout=15000) as download:
                submit(a, False)
            archive = root / "stream.cart"
            download.value.save_as(archive)
            assert b"Noisy in low light" not in archive.read_bytes()
            c.get_by_text("Import .cart", exact=True).click()
            c.locator("#liveForm input[type=file]").set_input_files(archive)
            c.locator("#liveForm input[type=password]").fill(password)
            submit(c)
            c.get_by_text("Checkpoint verified", exact=True).wait_for(timeout=15000)
            c.get_by_text("Added 0 entries.", exact=False).wait_for()
            click(c, "#liveClose")
            a.get_by_role("button", name="Revoke", exact=True).click()
            submit(a)
            a.get_by_role("button", name="Revoke", exact=True).wait_for(
                state="detached"
            )
            publish("Only the publisher should see this")
            a.get_by_text("Activity (3)", exact=True).wait_for()
            c.get_by_text("retrying", exact=False).first.wait_for(timeout=30000)
            c.get_by_text("Activity (2)", exact=True).click()
            assert "Only the publisher" not in c.inner_text("#liveForm")
            metrics["revoked_activity_count"] = 2
            metrics["publisher_activity_count"] = 3
            click(c, "#liveClose")
            # Renew the same identity with less authority. The previous write
            # queue must never enter history, even after the device returns.
            c.get_by_text("Publish finding", exact=True).click()
            c.fill("#liveForm textarea", "Queued after revocation")
            submit(c)
            c.get_by_text("1 pending", exact=False).first.wait_for()
            a.get_by_role("button", name="Invite", exact=True).click()
            a.fill("#liveForm textarea", contact)
            submit(a)
            a.wait_for_selector("#liveForm textarea[readonly]")
            replacement = a.input_value("#liveForm textarea")
            assert "generation" in json.loads(replacement)
            click(a, "#liveClose")

            def inspect_replacement():
                click(c, "#liveJoin")
                c.fill("#liveForm textarea", replacement)
                submit(c, False)

            inspect_replacement()
            c.get_by_text("Already subscribed", exact=True).wait_for()
            click(c, "#liveClose")
            c.get_by_text("Unsubscribe", exact=True).click()
            submit(c)
            c.get_by_text(
                "Private by default. No active subscriptions.", exact=True
            ).wait_for()
            metrics["unsubscribed"] = True
            inspect_replacement()
            c.select_option("#liveForm select", "demo")
            if not quic:
                c.locator("#liveForm input").first.fill(endpoint)
            submit(c)
            c.get_by_text("Read only", exact=True).wait_for()
            c.get_by_text("Activity (3)", exact=True).click(timeout=30000)
            assert "Queued after revocation" not in c.inner_text("#liveForm")
            c.get_by_text("Only the publisher should see this", exact=True).wait_for()
            click(c, "#liveClose")
            assert not c.get_by_text("Publish finding", exact=True).count()
            metrics["renewed_as_reader"] = True
            metrics["after_renewal_count"] = 3
            a.get_by_text("Activity (3)", exact=True).click()
            a.locator(".driveFinding").filter(
                has_text="Observed again on second display"
            ).get_by_text("Correct", exact=True).click()
            a.select_option("#liveForm select", "observation")
            a.fill("#liveForm textarea", "Measured on the first display only")
            a.get_by_label("Conditions (optional)").fill("Low light")
            a.get_by_label("Revision (optional)").fill("v2")
            submit(a)
            c.get_by_text("Activity (4)", exact=True).click(timeout=30000)
            c.get_by_text("Superseded by #4", exact=True).click()
            c.get_by_text("Measured on the first display only", exact=True).wait_for()
            assert c.locator("#liveForm .driveFinding").count() == 1
            for term in ("Observation", "Low light", "v2"):
                assert term in c.inner_text("#liveForm")
            c.get_by_text("Corrects #2", exact=True).click()
            c.get_by_text("Observed again on second display", exact=True).wait_for()
            assert not c.get_by_text("Correct", exact=True).count()
            metrics["linked_correction"] = True
            metrics["browser_errors"] = len(errors)
            print(json.dumps(metrics, indent=2))
            assert not errors
        except Exception:
            print(
                "errors",
                errors,
                a.text_content("#liveError"),
                c.text_content("#liveError"),
                a.text_content("#liveStatus"),
                c.text_content("#liveStatus"),
            )
            raise


if __name__ == "__main__":
    main()
