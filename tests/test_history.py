from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.campaign import dump
from tape.compact import Compact
from tape.history import ingest, schema
from tape.workspace import TimelineReader


class HistoryTests(TestCase):
    def test_import_append_and_failed_update(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "log"
            target = Path(folder) / "work.cart"
            source.write_text(
                dump({"state": {"process": {"owner": "Ada"}}, "events": []})
            )
            self.assertEqual(ingest(source, target)["records"], 1)
            with self.assertRaises(FileExistsError):
                ingest(source, target)
            source.write_text(
                dump(
                    {
                        "state": {"process": {"owner": "Ben"}},
                        "events": [{"kind": "handoff"}],
                    }
                )
            )
            self.assertEqual(ingest(source, target, True)["records"], 2)
            data = target.read_bytes()
            source.write_text('{"state":{},"events":[]}\ninvalid')
            with self.assertRaises(ValueError):
                ingest(source, target, True)
            self.assertEqual(data, target.read_bytes())
            timeline = Compact.timeline(data)
            reader = TimelineReader(timeline, schema(timeline))
            answer = reader.lookup(
                {
                    "terms": ["handoff"],
                    "field": "state.process.owner",
                    "which": "unique",
                    "offset": -1,
                }
            )
            self.assertEqual((answer.turn, answer.value), (0, "Ada"))
