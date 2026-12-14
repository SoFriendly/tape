import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape.github import History, read, write
from tape.memory import Memory
from tape.team import Project, manifest


class TeamTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "project.cart"
        self.row = {
            "kind": "pr",
            "project": "org/repo",
            "ref": "42",
            "title": "Add idle power control",
            "body": "payload" * 2000,
            "snapshot": "2026-01-01T00:00:00Z",
            "state": "open",
            "closed": None,
            "draft": True,
            "base": "main",
            "reason": None,
            "sha": None,
        }
        with Memory(self.path) as m:
            write(m, [self.row])
            self.assertEqual(read(m, 0), self.row)

    def test_search(self):
        h = History.load(self.path)
        self.addCleanup(h.db.close)
        self.assertTrue(h.check("idle power")["matches"][0]["draft"])
        self.assertNotIn("payload", json.dumps(h.check("idle power")))
        self.assertFalse(h.check("unrelated")["matches"])

    @skipUnless(find_spec("cryptography"), "team extra required")
    def test_refresh(self):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        project = Project(self.root, key.public_key(), self.root / "cache")
        project.path.parent.mkdir()
        url = "https://github.com/org/repo/releases/download/rev/team.cart"
        for i in range(2):
            if i:
                with Memory(self.path) as m:
                    write(m, [dict(self.row, title="Set display brightness", ref="43")])
            text = manifest(self.path, url, key)
            project.path.write_text(text)
            with patch("tape.team.urlopen", return_value=self.path.open("rb")):
                hits = project.check("display brightness")["matches"]
                self.assertEqual(len(hits), i)
        project.path.write_text(text.replace("org/repo", "org/other"))
        with self.assertRaises(InvalidSignature):
            project.check("idle power")
        project.path.write_text(text)
        for f in project.cache.glob("*.cart"):
            f.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            Project(self.root, key.public_key(), project.cache).check("idle power")

    def test_quiet(self):
        from tape.team import quiet

        history = History.load(self.path)
        self.addCleanup(history.db.close)
        result = history.check("idle power control")
        result["stale"] = False
        note = quiet(result, "idle power control")
        self.assertIn("pull/42", note)
        self.assertNotIn(self.row["title"], note)
        self.assertEqual(quiet(result, "idle power"), "")
        result["stale"] = True
        self.assertFalse(quiet(result, "idle power control"))
        details = history.source(result["matches"][0]["url"])
        self.assertTrue(details["more"])
        self.assertEqual(len(details["excerpt"]), 3000)

    @skipUnless(find_spec("cryptography"), "team extra required")
    def test_cached_compact_reads_verified_bytes_without_staging(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from tape.github import pack

        key = Ed25519PrivateKey.generate()
        cache = self.root / "cache"
        url = "https://github.com/org/repo/releases/download/rev/team.cart"
        repo = self.root / "repo"
        (repo / ".tape").mkdir(parents=True)
        for layout in ("compact", "indexed", "dense"):
            archive = self.root / f"packed-{layout}.cart"
            info = pack(
                self.path, archive, indexed=layout == "indexed", dense=layout == "dense"
            )
            signed = manifest(archive, url, key)
            (repo / ".tape/manifest.json").write_text(signed)
            with patch("tape.team.urlopen", return_value=archive.open("rb")):
                fetched = Project(repo, key.public_key(), cache).current()
                self.addCleanup(fetched.db.close)
                self.assertEqual(fetched.rows, [self.row])
            with (
                patch("tape.team.TemporaryDirectory", side_effect=AssertionError),
                patch("tape.team.urlopen", side_effect=AssertionError),
            ):
                for ref in (None, ("org/repo", "42"), ("org/repo", "43")):
                    current = Project(
                        repo, key.public_key(), cache, reference=ref, offline=True
                    ).current()
                    self.addCleanup(current.db.close)
                    self.assertEqual(
                        current.rows, [] if ref and ref[1] == "43" else [self.row]
                    )
                (cache / (info["sha256"] + ".cart")).write_bytes(
                    archive.read_bytes() + b"bad"
                )
                with (
                    patch.object(History, "from_cached", side_effect=AssertionError),
                    self.assertRaisesRegex(ValueError, "digest mismatch"),
                ):
                    Project(repo, key.public_key(), cache, offline=True).current()


@skipUnless(find_spec("cryptography"), "team extra required")
class SignedUpdates(TestCase):
    full = "https://github.com/org/repo/releases/download/r2/team.cart"
    update = full[:-5] + ".delta"

    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from tape.github_delta import create
        from tape.github_dense import write_new

        root = Path(self.enterContext(TemporaryDirectory()))
        self.key = Ed25519PrivateKey.generate()
        self.project = Project(root, self.key.public_key(), root / "cache")
        self.project.path.parent.mkdir()
        self.old, self.new, self.delta = [root / k for k in ("old", "new", "patch")]
        rows = [
            {
                "kind": "issue",
                "project": "org/repo",
                "ref": str(i),
                "title": "first",
                "body": "example",
                "state": "open",
                "snapshot": "2026-01-01T00:00:00Z",
            }
            for i in range(1, 51)
        ]
        write_new(self.old, rows)
        rows[0]["title"] = "second"
        write_new(self.new, rows)
        info = create(self.old, self.new, self.delta)
        self.target = self.project.cache / (info["target_sha256"] + ".cart")
        self.base = self.project.cache / (info["base_sha256"] + ".cart")
        self.signed = manifest(
            self.new, self.full, self.key, delta=self.delta, delta_url=self.update
        )
        self.project.path.write_text(self.signed)
        self.project.cache.mkdir()
        self.base.write_bytes(self.old.read_bytes())

    def test_live_refresh(self):
        from io import BytesIO

        self.project.path.write_text(manifest(self.old, self.full, self.key))
        with patch(
            "tape.team.urlopen", return_value=BytesIO(self.delta.read_bytes())
        ) as fetch:
            self.project.current()
            self.project.path.write_text(self.signed)
            self.project.current().db.close()
            Project(
                self.project.path.parents[1], self.key.public_key(), self.project.cache
            ).current().db.close()
            fetch.assert_called_once_with(self.update, timeout=30)
        self.assertEqual(self.target.read_bytes(), self.new.read_bytes())
        self.assertEqual(self.base.read_bytes(), self.old.read_bytes())

    def test_fallback(self):
        from io import BytesIO

        for case in (
            "truncated",
            "modified",
            "missing",
            "rebuild",
            "hook",
            "bad_base",
            "first",
        ):
            with self.subTest(case=case):
                self.project.text = None
                self.project.allow_delta = case != "hook"
                if case == "bad_base":
                    self.base.write_bytes(b"invalid")
                if case == "first":
                    self.base.unlink()
                data = self.delta.read_bytes()
                bad = {
                    "truncated": data[:-1],
                    "modified": b"!" + data[1:],
                    "missing": OSError(),
                }
                responses = [BytesIO(self.new.read_bytes())]
                urls = [self.full]
                if case not in ("first", "bad_base", "hook"):
                    item = bad.get(case, data)
                    responses.insert(
                        0, BytesIO(item) if isinstance(item, bytes) else item
                    )
                    urls.insert(0, self.update)
                with (
                    patch("tape.team.urlopen", side_effect=responses) as fetch,
                    patch("tape.github_delta.apply", side_effect=ValueError()) as apply,
                ):
                    self.project.current().db.close()
                    self.assertEqual(apply.call_count, int(case == "rebuild"))
                    self.assertEqual(
                        [call.args[0] for call in fetch.call_args_list], urls
                    )
                self.assertEqual(self.target.read_bytes(), self.new.read_bytes())
                self.target.unlink()

    def test_no_untrusted_or_offline_fetch(self):
        from cryptography.exceptions import InvalidSignature

        with patch("tape.team.urlopen") as fetch:
            self.project.offline = True
            with self.assertRaisesRegex(ValueError, "not cached"):
                self.project.current()
            self.project.offline = False
            self.project.path.write_text(
                self.signed.replace("team.delta", "other.delta")
            )
            with self.assertRaises(InvalidSignature):
                self.project.current()
            fetch.assert_not_called()
        for url in (
            None,
            self.full,
            "https://example.org/update.delta",
            self.update.replace("r2/", "../"),
        ):
            with self.assertRaises(ValueError):
                manifest(self.new, self.full, self.key, delta=self.delta, delta_url=url)
        with self.assertRaisesRegex(ValueError, "target"):
            manifest(
                self.old, self.full, self.key, delta=self.delta, delta_url=self.update
            )

    def test_compact_chain_and_checkpoint(self):
        from hashlib import sha256
        from io import BytesIO

        from tape.github_delta import create
        from tape.github_dense import decode, write_new

        root = self.old.parent
        rows = decode(self.old.read_bytes())
        for i, row in enumerate(rows):
            row["body"] = sha256(str(i).encode()).hexdigest()
        old = root / "start"
        write_new(old, rows)
        cache = root / "compact"
        repo = self.project.path.parents[1]
        key = self.key.public_key()
        project = Project(repo, key, cache, compact_cache=True)
        project.path.write_text(manifest(old, self.full, self.key))
        with patch("tape.team.urlopen", return_value=BytesIO(old.read_bytes())):
            project.current()
        releases = []
        with patch("tape.team.MAX_LINKS", 2):
            for i in range(3):
                new = root / f"release-{i}"
                change = root / f"update-{i}"
                rows[0]["title"] = str(i)
                write_new(new, rows)
                info = create(old, new, change)
                text = manifest(
                    new, self.full, self.key, delta=change, delta_url=self.update
                )
                project.path.write_text(text)
                with patch(
                    "tape.team.urlopen", return_value=BytesIO(change.read_bytes())
                ) as fetch:
                    self.assertEqual(project.current().rows, rows)
                    fetch.assert_called_once_with(self.update, timeout=30)
                suffix = ".link" if i < 2 else ".cart"
                self.assertTrue((cache / (info["target_sha256"] + suffix)).is_file())
                releases.append((text, decode(new.read_bytes())))
                old = new
        project.history.db.close()
        with patch("tape.team.urlopen") as fetch:
            for text, expected in reversed(releases):
                project.path.write_text(text)
                fresh = Project(repo, key, cache, compact_cache=True, offline=True)
                self.assertEqual(fresh.current().rows, expected)
                fresh.history.db.close()
            fetch.assert_not_called()
        self.assertEqual(len(list(cache.glob("*.cart"))), 2)
        self.assertEqual(len(list(cache.glob("*.link"))), 2)
        for link in cache.glob("*.link"):
            link.write_bytes(link.read_bytes().replace(b"team.delta", b"evil.delta"))
        project.path.write_text(releases[1][0])
        with patch("tape.team.urlopen") as fetch:
            with self.assertRaisesRegex(ValueError, "not cached"):
                Project(repo, key, cache, compact_cache=True, offline=True).current()
            fetch.assert_not_called()
        restored = root / "recovered"
        write_new(restored, releases[1][1])
        with patch(
            "tape.team.urlopen", return_value=BytesIO(restored.read_bytes())
        ) as fetch:
            history = Project(repo, key, cache, compact_cache=True).current()
            self.assertEqual(history.rows, releases[1][1])
            history.db.close()
            fetch.assert_called_once_with(self.full, timeout=30)
