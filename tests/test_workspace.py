import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tape.compact import Compact, Packed
from tape.workspace import Workspace


class ProjectTests(TestCase):
    def test_codecs(self):
        for codec in (Compact, Packed):
            game = codec()
            for i in range(350):
                state = {
                    "owner": "Ivo" if i % 20 < 10 else "Mae",
                    "stage": i // 10,
                    "options": [False, None, 2],
                }
                if i == 3:
                    state["removed"] = None
                game.record(
                    state,
                    [] if i % 3 else [{"reason": "change"}, {"milestone": "review"}],
                )
            data = game.encode()
            self.assertEqual(game.rows, codec.decode(data).rows)
            with self.assertRaises(ValueError):
                codec.decode(data[:-1])

    def test_project_query(self):
        with tempfile.TemporaryDirectory() as folder:
            game = Packed()
            game.record({"owner": "private-998"}, [{"milestone": "kickoff"}])
            game.record({"owner": "private-999"}, [{"milestone": "handoff"}])
            game.save(Path(folder) / "project-019.cart")
            workspace = Workspace(folder, ["state.owner", "event.milestone"], Packed)
            question = "Who was the owner before the first handoff for project-019?"
            with patch(
                "tape.workspace.qwen",
                return_value=(
                    '{"project":"project-019","field":"state.owner","terms":["handoff"],"which":"first","offset":-1}',
                    100,
                ),
            ) as model:
                plan, _ = workspace.plan(question)
                self.assertNotIn("private-", model.call_args.args[0])
            self.assertEqual(workspace.lookup(question, plan)["value"], "private-998")
            self.assertEqual(
                workspace.lookup("project-0199", plan)["status"], "invalid"
            )
            self.assertEqual(
                workspace.lookup(question, plan | {"project": "../project-019"})[
                    "status"
                ],
                "unknown",
            )

    def test_timeline_queries(self):
        from tape.recall import Reader
        from tape.workspace import TimelineReader

        for backend in (Compact, Packed):
            game = backend()
            for t in range(800):
                state = {"limits": {"count": t // 7}, "optional": None}
                if t % 3:
                    del state["optional"]
                events = [{"actor": "Ivo", "message": str(t)}] if t % 13 == 0 else []
                if t % 17 == 0:
                    events.append({"actor": "Ivo", "message": "special"})
                game.record(state, events)
            timeline = backend.timeline(game.encode())
            for i, row in enumerate(game.rows):
                self.assertEqual(list(timeline.recall(i)), row)
            baseline = Reader(game)
            baseline.refresh()
            reader = TimelineReader(timeline, baseline.paths)
            for term in ("Ivo", "special", "missing"):
                for which in ("first", "second", "last", "unique"):
                    for field in (
                        "event.message",
                        "state.limits.count",
                        "state.optional",
                    ):
                        q = {
                            "field": field,
                            "terms": [term],
                            "which": which,
                            "offset": 0,
                        }
                        self.assertEqual(reader.lookup(q), baseline.lookup(q))
                        self.assertEqual(reader.lookup(q), baseline.lookup(q))

    def test_external_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            game = Packed()
            path = Path(folder) / "a.cart"
            workspace = None
            for value in ("first", "second"):
                game.record({"status": value}, [])
                game.save(path)
                if workspace is None:
                    workspace = Workspace(folder, ["state.status"], Packed)
                q = {
                    "project": "a",
                    "field": "state.status",
                    "terms": [],
                    "which": "current",
                    "offset": 0,
                }
                self.assertEqual(workspace.lookup("project a", q)["value"], value)
