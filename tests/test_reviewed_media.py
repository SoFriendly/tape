import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image

from tape import bench_evidence, reviewed_media, studio


class ReviewedMedia(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "media"
        self.root.mkdir()
        (self.home / "projects.json").write_text("{}")
        refs = {}
        for key, shade in [("one", 0), ("two", 196)]:
            im = Image.new("L", (80, 80), 255)
            im.paste(shade, (34, 20, 41, 50))
            im.save(self.root / (key + ".png"))
        (self.root / "list.txt").write_text("private file")
        (self.root / "clip.mp4").write_bytes(b"arbitrary video bytes")
        for path in self.root.iterdir():
            refs[path.stem] = {
                "file": path.name,
                "sha256": sha256(path.read_bytes()).hexdigest(),
            }
        refs["list"]["pairs"] = [["one", "two"]]
        refs["two"]["residual"] = 12345
        self.data = {
            "sources": refs,
            "aliases": {},
            "findings": [
                {
                    "id": "exp",
                    "device": "Panel",
                    "controller": "screen",
                    "topic": "shadows",
                    "observation": "marks",
                    "feedback": "",
                    "limits": "test",
                    "sources": ["list", "clip"],
                    "sdk_link": "unknown",
                    "sdk_commit": None,
                }
            ],
        }
        archive = self.home / "bench.cart"
        bench_evidence.write(archive, self.data)
        digest = sha256(archive.read_bytes()).hexdigest()
        (self.home / "bench.json").write_text(json.dumps({"sha256": digest}))
        self.config = {
            "archive_sha256": digest,
            "profiles": {
                "list": {
                    "method": reviewed_media.METHOD,
                    "size": [80, 80],
                    "crop": [0, 0, 80, 80],
                }
            },
        }
        self.profile = self.home / "photo-pairs.json"

    def enable(self):
        (self.home / "bench-media.json").write_text(
            json.dumps({"root": str(self.root)})
        )

    def request(self, **filters):
        return studio.handle(self.home, {"action": "bench", "filters": filters})

    def test_follow_ids(self):
        self.assertEqual(
            self.request(finding="exp")["media_sources"],
            {"exp": {"pairs": ["list"], "video": ["clip"]}},
        )
        self.assertNotIn("media_sources", self.request(device="other"))
        self.assertNotIn("media", self.request(source="one"))
        self.enable()
        self.assertEqual(
            self.request(source="clip")["media"]["bytes"], len(b"arbitrary video bytes")
        )
        self.assertEqual(self.request(source="one")["media"]["kind"], "photo")
        self.assertNotIn("residual", self.request(source="list")["media"]["pairs"][0])
        self.profile.write_text(json.dumps(self.config))
        result = self.request(source="list")["media"]
        self.assertNotIn("private file", str(result))
        self.assertLess(result["pairs"][0]["residual"], 0)
        (self.root / "two.png").write_bytes(b"changed")
        self.assertEqual(
            self.request(source="list")["media"],
            {"kind": "pairs", "status": "unverified"},
        )
        self.assertEqual(self.request(source="two")["media"]["status"], "unverified")

    def test_fail_closed(self):
        self.enable()
        for override in [
            {"archive_sha256": "a" * 64},
            {"profiles": []},
            {"profiles": {"list": {"method": "junk"}}},
        ]:
            self.profile.write_text(json.dumps(self.config | override))
            self.assertEqual(
                self.request(source="list")["media"]["status"], "unverified"
            )
        self.profile.unlink()
        ref = self.data["sources"]["one"]
        (self.root / "nested").symlink_to(self.root)
        for path in ["nested/one.png", "../media/one.png", str(self.root / "one.png")]:
            ref["file"] = path
            self.assertEqual(
                reviewed_media.verified(self.home, self.data, "list")["status"],
                "unverified",
            )
        ref["file"] = "one.png"
        for pairs in [
            [],
            [["one", "one"]],
            [["one", "unknown"]],
            [["one", "two"]] * 2,
            [["one", "clip"]],
        ]:
            self.data["sources"]["list"]["pairs"] = pairs
            self.assertEqual(
                reviewed_media.verified(self.home, self.data, "list")["status"],
                "unverified",
            )
