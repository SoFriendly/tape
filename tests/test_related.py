from unittest import TestCase
from unittest.mock import patch

from tape.github import History
from tape.related import Related, Titles, clean


class FakeModel:
    def embed(self, texts):
        for text in texts:
            yield [int("battery" in text or "power" in text), int("chapter" in text)]


def sample(number, title, project="org/example", kind="issue"):
    return {
        "kind": kind,
        "project": project,
        "title": title,
        "body": "unrelated hidden text",
        "ref": str(number),
        "snapshot": "2026-01-01T00:00:00Z",
        "state": "open",
        "reason": None,
        "draft": False,
        "base": None,
        "closed": None,
        "sha": None,
    }


class RelatedTest(TestCase):
    def test_prefix(self):
        index = Titles(
            [
                sample(1, "chapter parsing"),
                sample(2, "power usage"),
                sample(3, "battery usage"),
            ],
            FakeModel(),
        )
        self.addCleanup(index.db.close)
        index.advance(2)
        self.assertEqual(index.rank("battery")["vector"], [1])
        self.assertFalse(index.rank("battery")["fts"])
        self.assertEqual(index.rank("battery")["combined"], [1])
        self.assertFalse(index.rank("hidden")["fts"])
        index.advance(3)
        self.assertEqual(index.rank("battery")["combined"][0], 2)
        with self.assertRaises(ValueError):
            index.advance(2)
        self.assertEqual(
            clean("battery PR 23 fixes org/repo#33 https://example.org/foo"),
            "battery fixes",
        )

    def test_project_and_reference_boundary(self):
        h = History(
            [
                sample(1, "power usage"),
                sample(2, "battery", "org/other"),
                sample(3, "battery", kind="commit"),
            ]
        )
        self.addCleanup(h.db.close)
        with patch("tape.related.embedder", return_value=FakeModel()) as load:
            search = Related(h, "org/example", "combined")
            for _ in range(2):
                results = search.check("battery")
                self.assertEqual(
                    [m["url"] for m in results["matches"]],
                    ["https://github.com/org/example/issues/1"],
                )
            self.addCleanup(search.index.db.close)
            load.assert_called_once()
            with self.assertRaises(ValueError):
                search.check("battery #33")
            with self.assertRaises(ValueError):
                Related(h, "org/missing", "fts").check("power")
