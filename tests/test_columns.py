import tempfile
from pathlib import Path
from unittest import TestCase

from tape.columns import ColumnReader, Columns


class ColumnTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "facts.cart"
        self.rows = [
            [{"owner": "Li", "area": None}, [{"milestone": "review", "ticket": "one"}]],
            [{"owner": "Sam"}, [{"milestone": "handoff", "ticket": "two"}]],
            [{"owner": "Kim"}, [{"milestone": "handoff", "ticket": "three"}]],
        ]
        self.plan = dict(
            field="state.owner", terms=["handoff"], which="second", offset=-1
        )
        Columns.write(self.path, self.rows)

    def test_selective_integrity(self):
        with Columns(self.path) as c:
            offset = c.directory["event.ticket"][0]
        with self.path.open("r+b") as f:
            f.seek(offset)
            f.write(bytes(2))
        with Columns(self.path) as c:
            reader = ColumnReader(c)
            answer = reader.lookup(self.plan)
            self.assertEqual((answer.turn, answer.value), (1, "Sam"))
            self.assertEqual(set(c.cache), {"event.milestone", "state.owner"})
            with self.assertRaisesRegex(ValueError, "Corrupt field"):
                reader.lookup(self.plan | dict(field="event.ticket", offset=0))

    def test_exact_queries(self):
        with Columns(self.path) as c:
            reader = ColumnReader(c)
            self.assertEqual(
                reader.lookup(self.plan | dict(which="unique")).status, "ambiguous"
            )
            self.assertEqual(
                reader.lookup(self.plan | dict(terms=["hand"])).status, "unknown"
            )
            self.assertEqual(
                reader.lookup(self.plan | dict(field="state.area")).status, "unknown"
            )
            self.assertEqual(
                reader.lookup(
                    self.plan | dict(field="state.area", which="first")
                ).status,
                "ok",
            )
            self.assertEqual(
                reader.lookup(
                    self.plan | dict(field="event.ticket", which="last", offset=0)
                ).value,
                "three",
            )

    def test_mixed_values(self):
        rows = []
        for i in range(1001):
            state = {
                "id": f"{i:06d}",
                "var": str(i),
                "flag": [1, True, None, "é", {}, []][i % 6],
            }
            if i % 2:
                state["optional"] = i
            rows.append(
                [state, [] if i % 4 else [{"milestone": "stop"}, {"milestone": "stop"}]]
            )
        Columns.write(self.path, rows)
        with Columns(self.path) as c:
            for t, row in enumerate(rows):
                self.assertEqual(c.recall(t), row)
            self.assertEqual(
                ColumnReader(c)
                .lookup(
                    dict(
                        field="event.milestone",
                        which="second",
                        terms=["stop"],
                        offset=0,
                    )
                )
                .event,
                1,
            )

    def test_header_corruption(self):
        payload = bytearray(self.path.read_bytes())
        payload[50] ^= 1
        self.path.write_bytes(payload)
        with self.assertRaises(ValueError):
            Columns(self.path)

    def test_append_preserves_format(self):
        from tape.history import ingest, is_columnar
        import json
        src=self.path.with_suffix(".jsonl")
        src.write_text(json.dumps({"state":{"owner":"Alex"},"events":[{"milestone":"rollback"}]}))
        ingest(src,self.path,append=True)
        self.assertTrue(is_columnar(self.path))
        with Columns(self.path) as c:
            self.assertEqual(c.size,4)
            self.assertEqual(c.recall(2),self.rows[2])
            self.assertEqual(c.recall(3)[0]["owner"],"Alex")

    def test_inconsistent_dates_are_rejected(self):
        with Columns(self.path) as c:
            r=ColumnReader(c)
            self.assertEqual(r.lookup(self.plan|{"terms":["review"],"which":"first"}).status,"unknown")
            self.assertEqual(r.lookup(self.plan|{"terms":["handoff"],"which":"last","offset":1}).status,"unknown")
