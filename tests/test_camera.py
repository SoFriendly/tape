import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import bench_evidence, camera, studio


class Camera(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.side = self.root / "run.json"
        self.doc = {
            "ok": True,
            "frames": {"count": 2, "folder": "run", "t_ms": [0, 31]},
            "serial": {
                "text": "private noise Panel-A controller=C1 and C2 total=124ms"
            },
        }
        self.side.write_text(json.dumps(self.doc))
        folder = self.root / "run"
        folder.mkdir()
        self.frame = folder / "01.jpg"
        self.frame.write_bytes(b"\xff\xd8a")
        (folder / "02.jpg").write_bytes(b"\xff\xd8b")
        self.aliases = {"controller": {"C1": [], "C2": []}, "device": {"Panel A": []}}
        self.home = self.root / "config"
        self.home.mkdir()
        (self.home / "projects.json").write_text("{}")
        record = camera.inspect(self.side, self.aliases)
        archive = {
            "sources": {
                "log": {"file": "run.json", "sha256": record["sidecar_sha256"]},
                "film": {
                    "directory": "run",
                    "sha256": record["frames_sha256"],
                    "frames": 2,
                },
            },
            "findings": [],
            "aliases": self.aliases,
        }
        path = self.home / "bench.cart"
        bench_evidence.write(path, archive)
        (self.home / "bench.json").write_text(
            json.dumps(
                {"workspaces": [], "sha256": sha256(path.read_bytes()).hexdigest()}
            )
        )

    def fetch(self, key="film"):
        return studio.handle(self.home, {"action": "bench", "filters": {"source": key}})

    def enable(self):
        (self.home / "bench-media.json").write_text(
            json.dumps({"root": str(self.root)})
        )

    def test_check_both_digests_and_keep_ambiguity(self):
        self.assertNotIn("camera", self.fetch())
        self.enable()
        rec = self.fetch()["camera"]
        self.assertEqual(rec, self.fetch("log")["camera"])
        self.assertEqual(rec["status"], "matched")
        self.assertEqual(
            rec["serial_mentions"], {"device": ["Panel A"], "controller": ["C1", "C2"]}
        )
        self.assertIsNone(rec["tested_revision"])
        self.assertEqual(rec["reported_total_ms"], 124)
        self.assertNotIn("private noise", json.dumps(rec))
        self.assertNotIn("camera", self.fetch("missing"))
        self.side.write_text(json.dumps(self.doc) + " ")
        self.assertEqual(self.fetch()["camera"], {"status": "unverified"})
        self.side.write_text(json.dumps(self.doc))
        self.frame.write_bytes(b"\xff\xd8changed")
        self.assertEqual(self.fetch("log")["camera"], {"status": "unverified"})

    def test_paths_and_timestamps(self):
        for change in (
            {"folder": "../run"},
            {"count": 1},
            {"t_ms": [0, 0]},
            {"t_ms": [0, False]},
        ):
            self.side.write_text(
                json.dumps(self.doc | {"frames": self.doc["frames"] | change})
            )
            self.assertEqual(camera.discover(self.root, self.aliases), ([], 1))
        self.side.write_text(json.dumps(self.doc))
        self.frame.unlink()
        self.frame.symlink_to(self.frame.parent / "02.jpg")
        self.assertEqual(camera.discover(self.root, self.aliases), ([], 1))

    def test_receipt_must_be_pinned_and_does_not_attest(self):
        from tape import build_receipt

        self.enable()
        record = {
            "format": build_receipt.FORMAT,
            "head": "e" * 40,
            "inputs_sha256": "c" * 64,
            "dirty": True,
            "binary_sha256": "a" * 64,
            "started_ns": 1,
            "finished_ns": 2,
        }
        self.doc["serial"]["text"] = "TAPE_RUNNING_SHA256=" + record["binary_sha256"]
        self.side.write_text(json.dumps(self.doc))
        self.assertEqual(self.fetch()["camera"], {"status": "unverified"})
        archive = bench_evidence.load(self.home)
        archive["sources"]["log"]["sha256"] = sha256(self.side.read_bytes()).hexdigest()
        archive["sources"]["build-log"] = build_receipt.source(record)
        p = self.home / "bench.cart"
        p.unlink()
        bench_evidence.write(p, archive)
        (self.home / "bench.json").write_text(
            json.dumps({"workspaces": [], "sha256": sha256(p.read_bytes()).hexdigest()})
        )
        result = self.fetch()["camera"]
        self.assertIsNone(result["tested_revision"])
        self.assertEqual(result["running_build"]["status"], "reported_match")
        self.assertTrue(result["running_build"]["dirty"])
        self.assertEqual(
            result["running_build"]["receipt_sha256"],
            self.fetch("build-log")["evidence"]["sha256"],
        )

    def test_boot_version_is_only_a_candidate_tree(self):
        from unittest.mock import patch

        self.enable()
        (self.home / "projects.json").write_text(
            json.dumps({"reader-app": str(self.root)})
        )
        (self.home / "sdk.json").write_text(
            json.dumps({"consumer_scope": "reader-app", "path": "lib"})
        )
        data = {"sources": {"boot": {"file": "boot.json"}}}

        data["aliases"] = self.aliases

        def boot(text, **extra):
            path = self.root / "boot.json"
            path.write_text(json.dumps(dict(ok=True, serial={"text": text}, **extra)))
            data["sources"]["boot"]["sha256"] = sha256(path.read_bytes()).hexdigest()
            return camera.verified(self.home, data, "boot")

        line = "[763] [DBG] [MAIN] Starting Reader version 1.2.0-dev-123abcd"
        head, pin = "123abcd" + "1" * 33, "b" * 40
        with patch(
            "tape.inclusion.subprocess.check_output",
            side_effect=[
                head.encode(),
                b"commit",
                f"160000 commit {pin}\tlib".encode(),
            ],
        ) as git:
            answer = boot("private Device: panel_a\n" + line)
            self.assertEqual(answer["serial_mentions"]["device"], ["Panel A"])
            self.assertIn("--disambiguate=123abcd", git.call_args_list[0].args[0])
            self.assertIn(head, git.call_args_list[-1].args[0])
            self.assertEqual(answer["candidate_tree"]["pin"], pin)
            self.assertIsNone(answer["tested_revision"])
            self.assertNotIn("private", str(answer))
        with patch(
            "tape.inclusion.subprocess.check_output",
            return_value=(head + "\n" + head).encode(),
        ) as git:
            for text in [
                line + "\n" + line,
                line.replace("Reader", "Other"),
                line + ";echo",
                line[:-1],
            ]:
                self.assertNotIn("candidate_tree", boot(text))
            git.assert_not_called()
            self.assertIsNone(boot(line, frames={}))
            self.assertNotIn("candidate_tree", boot(line))
            git.assert_called_once()
        (self.root / "boot.json").write_text("{}")
        self.assertEqual(
            camera.verified(self.home, data, "boot"), {"status": "unverified"}
        )

    def test_discover_standalone_sources_without_paths(self):
        data = bench_evidence.load(self.home)
        for i in range(22):
            data["sources"][f"unpaired-{i:02}"] = {
                "file": f"private/{i}.json",
                "sha256": "a" * 64,
            }
        first = bench_evidence.recall(data)
        self.assertEqual(first["standalone_total"], 22)
        self.assertEqual(len(first["standalone_json"]), 20)
        self.assertNotIn("private", str(first))
        self.assertEqual(
            bench_evidence.recall(data, offset=20)["standalone_json"],
            ["unpaired-20", "unpaired-21"],
        )
