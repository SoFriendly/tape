import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.bench_evidence import (
    load,
    recall,
    validate,
    write,
)


class BenchEvidence(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.data = {
            "aliases": {
                "device": {"Reader Pro": ["RP"]},
                "controller": {"LCD": ["panel"]},
                "topic": {"ghosting": ["residue"]},
            },
            "sources": {
                "a": {"sdk": "a" * 40},
                "b": {"speaker": "user", "sha256": "c" * 64},
            },
            "findings": [
                {
                    "id": "result",
                    "device": "Reader Pro",
                    "controller": "LCD",
                    "topic": "ghosting",
                    "sdk_link": "base",
                    "sdk_commit": "a" * 40,
                    "observation": "A patched build",
                    "feedback": "Owner saw residue",
                    "limits": "No release test",
                    "sources": ["a", "b"],
                }
            ],
        }
        path = self.home / "bench.cart"
        write(path, self.data)
        (self.home / "bench.json").write_text(
            json.dumps(
                {
                    "workspaces": ["/demo"],
                    "sha256": sha256(path.read_bytes()).hexdigest(),
                }
            )
        )

    def test_attribution_uses_sources_not_summary_or_source_name(self):
        from tape.studio import handle

        (self.home / "projects.json").write_text("{}")
        self.data["sources"].update(
            {
                "user-lookalike": {"speaker": "assistant", "sha256": "d" * 64},
                "tool-result": {"speaker": "tool", "sha256": "e" * 64},
                "other": {"speaker": "unrecognized", "sha256": "f" * 64},
            }
        )
        row = self.data["findings"][0]
        row["feedback"] = ""
        row["sources"] += ["user-lookalike", "tool-result", "other"]
        path = self.home / "bench.cart"
        path.unlink()
        write(path, self.data)
        cfg = self.home / "bench.json"
        cfg.write_text(
            json.dumps(
                json.loads(cfg.read_text())
                | {"sha256": sha256(path.read_bytes()).hexdigest()}
            )
        )
        expected = {
            "user": ["b"],
            "assistant": ["user-lookalike"],
            "tool": ["tool-result"],
            "other": ["a", "other"],
        }
        for req in [
            {"filters": {"finding": "result"}},
            {"filters": {}, "records": True},
        ]:
            response = handle(self.home, req | {"action": "bench"})
            self.assertEqual(response["speaker_sources"], {"result": expected})
            self.assertEqual(response["findings"][0]["sources"], row["sources"])
        missing = handle(
            self.home, {"action": "bench", "filters": {"finding": "unknown"}}
        )
        self.assertNotIn("speaker_sources", missing)

    def test_catalog_includes_only_direct_aliases_on_this_page(self):
        labels = self.data["aliases"]
        labels["device"]["Unlisted"] = ["private"]
        labels["controller"]["LCD"] = [{"unexpected": "private"}]
        result = recall(self.data)
        self.assertEqual(
            result["aliases"],
            {"device": {"Reader Pro": ["RP"]}, "topic": {"ghosting": ["residue"]}},
        )
        self.assertEqual(recall(self.data, offset=20)["aliases"], {})
        self.assertNotIn("private", str(result))
        self.assertNotIn("aliases", recall(self.data, finding="result"))

    def test_recall(self):
        data = load(self.home)
        self.assertEqual(data, self.data)
        self.assertEqual(recall(data, device="RP", sdk_commit="aaaaaaa")["total"], 1)
        self.assertEqual(recall(data, device="Reader")["total"], 0)
        self.assertEqual(
            recall(data, controller="OLED", sdk_commit="aaaaaaa")["total"], 0
        )
        self.assertEqual(recall(data, source="b")["evidence"]["speaker"], "user")
        with self.assertRaises(ValueError):
            recall(data, sdk_commit="aaaa")
        with self.assertRaises(ValueError):
            recall(data, source="b", device="RP")
        with (self.home / "bench.cart").open("ab") as f:
            f.write(b"bad")
        with self.assertRaises(ValueError):
            load(self.home)

    def test_provenance(self):
        card = self.data["findings"][0]
        for change in (
            {"sdk_link": "tested"},
            {"sources": ["a"]},
            {"sources": ["b"]},
            {"sdk_link": "unknown"},
        ):
            with self.assertRaises(ValueError):
                validate(self.data | {"findings": [card | change]})

    def test_unranked_pages_pin_citations_and_never_parse_questions(self):

        from tape.studio import handle

        (self.home / "projects.json").write_text("{}")
        self.data["sources"]["clip"] = {"file": "private.mov", "sha256": "d" * 64}
        self.data["findings"] = [
            self.data["findings"][0] | {"id": f"row-{n}", "sources": ["a", "b", "clip"]}
            for n in range(6)
        ]

        def install():
            path = self.home / "bench.cart"
            path.unlink()
            write(path, self.data)
            (self.home / "bench.json").write_text(
                json.dumps({"sha256": sha256(path.read_bytes()).hexdigest()})
            )

        def call(offset=0, **kwargs):
            return handle(
                self.home, {"action": "bench", "filters": {"offset": offset}, **kwargs}
            )

        install()
        index = call()
        self.assertEqual(index["media_sources"]["row-0"], {"video": ["clip"]})
        self.assertEqual(index["speaker_sources"]["row-0"]["user"], ["b"])
        self.assertNotIn("private.mov", json.dumps(index))
        page = call(**index["read_all"])
        last = call(**page["next"])
        self.assertIsNone(last["next"])
        self.assertEqual(
            [r["id"] for r in page["findings"] + last["findings"]],
            [r["id"] for r in index["catalog"]],
        )
        self.assertNotIn("private.mov", json.dumps(page))
        for options in (
            {"offset": 4},
            {"query": "RP"},
            {"filters": {"device": "RP"}},
            {"offset": -1},
        ):
            with self.assertRaises(ValueError):
                call(records=True, **options)
        self.data["sources"]["clip"]["sha256"] = "f" * 64
        install()
        self.assertTrue(call(**page["next"])["restart"])
        self.assertNotIn(
            "evidence", call(snapshot=index["snapshot"], filters={"source": "clip"})
        )

    def test_verification_is_per_finding(self):
        ref = self.data["sources"]["a"]
        ref.update(
            device="Reader Pro",
            controller="LCD",
            verified_on_device=True,
            firmware_sha256="f" * 64,
        )
        row = self.data["findings"][0]
        row.update(tested_sdk_commit="b" * 40, sdk_verdict="verified")
        self.data["findings"].append(row | {"id": "confirmed", "sdk_link": "tested"})
        validate(self.data)
        for page in (
            recall(self.data)["catalog"],
            recall(self.data, sdk_commit="aaaaaaaa")["findings"],
        ):
            base, verified = page
            self.assertIsNone(base["tested_sdk_commit"])
            self.assertIn("unproven", base["sdk_verdict"])
            self.assertEqual(verified["tested_sdk_commit"], "a" * 40)
            self.assertIn("verified", verified["sdk_verdict"])
        self.assertEqual(row["tested_sdk_commit"], "b" * 40)
        unknown = row | {"sdk_link": "unknown", "sdk_commit": None}
        result = recall(self.data | {"findings": [unknown]}, finding="result")
        self.assertIsNone(result["findings"][0]["tested_sdk_commit"])

    def test_firmware_requires_sha256(self):
        ref = self.data["sources"]["a"]
        ref.update(
            device="Reader Pro",
            controller="LCD",
            verified_on_device=True,
            firmware_sha256="a" * 40,
        )
        self.data["findings"][0]["sdk_link"] = "tested"
        with self.assertRaises(ValueError):
            validate(self.data)
        ref["firmware_sha256"] = "a" * 64
        validate(self.data)
        self.data["sources"]["b"]["sha256"] = "b" * 40
        with self.assertRaises(ValueError):
            validate(self.data)

    def test_discovery_without_knowledge_of_project(self):
        from tape.discovery_map import find

        (self.home / "projects.json").write_text(
            json.dumps({"demo": "/demo", "other": "/other"})
        )
        (listed,) = find(self.home)["leads"]
        self.assertEqual(listed["workspaces"], ["demo"])

        self.assertEqual(listed["arguments"], {})
        self.assertFalse(find(self.home, scope="other")["leads"])
        self.assertFalse(find(self.home, "RP residue")["leads"])

    def test_no_implicit_question_handling(self):
        from tape.studio import handle, prompt_notes

        (self.home / "projects.json").write_text(json.dumps({"demo": "/demo"}))
        for key in ("query", "refine"):
            with self.assertRaises(ValueError):
                handle(self.home, {"action": "bench", "filters": {}, key: "RP"})
        event = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": "/demo",
            "prompt": "What did we test on RP?",
        }
        self.assertNotIn("bench", prompt_notes(self.home, event))
