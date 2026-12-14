import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, local_history, paired_topics
from tape.machines import packet
from tape.opencode_history import DB
from tape.studio import ingest


class OpenCode(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.projects = {"story": "/book", "other": "/other"}
        (self.home / "projects.json").write_text(json.dumps(self.projects))
        path = self.home / DB
        path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE session(id,directory,parent_id,revert);
        CREATE TABLE message(id,session_id,time_created,data);
        CREATE TABLE part(id,message_id,session_id,time_updated,data);
        INSERT INTO session VALUES ('a','/book',null,null),('b','/book',null,null),
          ('c','/book','a',null),('d','/other',null,null),('e','/book',null,'{}');
        """)
        self.i = 0
        pin = patch.object(Path, "home", return_value=self.home)
        pin.start()
        self.addCleanup(pin.stop)

    def add(self, s, text, *, role="user", kind="text", flags=None, **extra):
        self.i += 1
        mid = str(self.i)
        msg = {"role": role, **extra}
        self.db.execute(
            "insert into message values (?,?,?,?)",
            (mid, s, self.i * 1000, json.dumps(msg)),
        )
        data = {"type": kind, "text": text, **(flags or {})}
        self.db.execute(
            "insert into part values (?,?,?,?,?)",
            (mid, mid, s, self.i * 1000, json.dumps(data)),
        )
        return mid

    def scan(self):
        self.assertFalse(ingest(self.home, self.projects, self.home)["errors"])

    def test_boundaries(self):
        first = self.add("a", "It looks better")
        reply = {
            "role": "assistant",
            "parentID": first,
            "finish": "stop",
            "time": {"completed": 2000},
            "path": {"cwd": "/book"},
        }
        self.add("a", "Visible reply", **reply)
        self.add("a", "hidden reasoning", kind="reasoning", **reply)
        self.add("a", "hidden interim", **(reply | {"finish": "tool-calls"}))
        self.add("a", "hidden tool", kind="tool", **reply)
        self.add("a", "hidden path", **(reply | {"path": {"cwd": "/other"}}))
        self.add("a", "hidden synthetic", flags={"synthetic": True})
        self.add("a", "hidden ignored", flags={"ignored": True})
        self.add("a", "password hidden")
        self.add("b", "It looks worse")
        for sk in "cde":
            self.add(sk, "hidden project")
        self.scan()
        self.scan()
        self.assertEqual(
            local_history.coverage(self.home, review=True)["story"],
            {"sessions": 2, "messages": 3, "review": 2},
        )
        hits = local_history.browse(self.home, "story", dialogue=True)
        self.assertEqual(hits["total"], 3)
        self.assertEqual(hits["hidden"], 1)
        self.assertEqual(hits["rows"][0]["neighbors"], [])
        self.assertEqual(hits["rows"][1]["speaker"], "assistant")
        self.assertNotIn("hidden", json.dumps(hits["rows"]))
        for view in [
            packet(self.home, "Laptop"),
            json.loads((self.home / "cursor.json").read_bytes()),
        ]:
            for data in ("looks", "hidden", "Visible reply"):
                self.assertNotIn(data, json.dumps(view))
        self.db.execute("update session set directory='/else' where id='a'")
        self.assertEqual(local_history.browse(self.home, "story")["unavailable"], 1)
        self.scan()
        self.assertEqual(local_history.coverage(self.home)["story"]["sessions"], 1)

    def test_correction_and_approval(self):
        self.add("a", "The gate is still closed")
        self.scan()
        row = local_history.browse(self.home, "story", dialogue=True)["rows"][0]
        args = (self.home, "story", "gate status", row["review_key"])
        card = approved.review(*args)
        approved.review(*args, approval=card["approval"])
        record = approved.recall(self.home, "story", "gate status")["record"]
        paired_topics._validate("gate status", record)
        self.assertEqual(record["statements"][0]["agent"], "opencode")
        self.add("a", "The gate is not still closed")
        self.scan()
        self.assertFalse(approved.recall(self.home, "story")["topics"])
        self.assertEqual(
            len(
                local_history.browse(self.home, "story", dialogue=True)["rows"][0][
                    "opposite_statements"
                ]
            ),
            1,
        )

    def test_hidden_message_breaks_pair(self):
        self.add("a", "The gate is still closed")
        self.add("a", "ignore", flags={"synthetic": True})
        self.add("a", "The gate is not still closed")
        self.scan()
        rows = local_history.browse(self.home, "story", dialogue=True)["rows"]
        self.assertEqual(len(rows), 2)
        self.assertFalse(
            any("opposite_statements" in r or r["neighbors"] for r in rows)
        )

    def test_private_final_excerpts(self):
        first = self.add("a", "Did the display improve?")
        reply = {
            "role": "assistant",
            "parentID": first,
            "finish": "stop",
            "time": {"completed": 2000},
            "path": {"cwd": "/book"},
        }
        line = "The dark border improved after the fourth turn."
        long = (
            "The first comparison was inconclusive.\n" + "detail " * 200 + "\n" + line
        )
        self.add("a", long, **reply)
        for extra in [
            "password",
            "Bearer",
            "@",
            "~~~",
            "-----BEGIN",
            "passphrase",
            "\x00",
            "z" * 66000,
        ]:
            self.add("a", long + "\n" + extra, **reply)
        self.add("a", long, kind="reasoning", **reply)
        self.add("a", long)
        self.scan()

        def search(**options):
            return local_history.browse(
                self.home, "story", query="dark border", **options
            )

        self.assertFalse(search(dialogue=True)["rows"])
        for options in [
            {"excerpts": True},
            {"dialogue": True, "excerpts": 1},
            {"dialogue": True, "excerpts": True, "selected": "x"},
        ]:
            with self.assertRaises(ValueError):
                search(**options)
        (hit,) = search(dialogue=True, excerpts=True)["rows"]
        self.assertEqual(
            (hit["quote"], hit["excerpt_line"], hit["speaker"]), (line, 3, "assistant")
        )
        self.assertNotIn("review_key", hit)
        self.assertFalse(search(dialogue=True, excerpts=True, review=True)["rows"])

    def v2(self):
        self.db.executescript("""
        CREATE TABLE session_v2(id,directory,parent_id,fork_session_id,workspace_id,revert);
        CREATE TABLE session_message(id,session_id,type,seq,time_created,data);
        CREATE TABLE session_part(ordinal,session_id,message_id,type,data);
        INSERT INTO session_v2 VALUES
        ('a','/book',null,null,null,null),
        ('b','/book','a',null,null,null),
        ('c','/book',null,'a',null,null),
        ('d','/book',null,null,'remote',null),
        ('e','/book',null,null,null,'{}'),
        ('f','/else',null,null,null,null);
        """)

    def v2_message(self, seq, role, data, s="a"):
        self.db.execute(
            "insert into session_message values(?,?,?,?,?,?)",
            (str(seq), s, role, seq, 1000, json.dumps(data)),
        )

    def v2_part(self, seq, text, s="a", kind="text", ordinal=0, **flags):
        self.db.execute(
            "insert into session_part values(?,?,?,?,?)",
            (
                ordinal,
                s,
                str(seq),
                kind,
                json.dumps({"type": kind, "text": text, **flags}),
            ),
        )

    def test_v2_mixed(self):
        self.v2()
        self.add("a", "Legacy statement")
        for s in "bcdef":
            self.v2_message(1, "user", {"text": "private"}, s)
        self.v2_message(1, "user", {"text": "It looks better"})
        self.v2_message(2, "assistant", {"finish": "stop", "time": {"completed": 1500}})
        self.v2_part(2, "Visible reply")
        self.v2_part(2, "private", s="b")
        self.v2_part(2, "private", kind="reasoning", ordinal=1)
        self.v2_message(3, "idle", {"text": "private"})
        self.v2_message(4, "user", {"text": "Is that a regression?"})
        self.scan()
        self.scan()
        rows = local_history.browse(self.home, "story", dialogue=True)["rows"]
        self.assertEqual(len({r["source"]["session"] for r in rows}), 2)
        self.assertEqual(
            {r["quote"] for r in rows},
            {
                "It looks better",
                "Visible reply",
                "Is that a regression?",
                "Legacy statement",
            },
        )
        self.assertNotIn("private", json.dumps(rows))
        self.assertNotIn("better", (self.home / "cursor.json").read_text())
        self.assertNotIn("better", json.dumps(packet(self.home, "Laptop")))
        self.db.execute("update session_v2 set revert='{}'")
        self.scan()
        self.assertEqual(local_history.coverage(self.home)["story"]["messages"], 1)

    def test_v2_only(self):
        self.v2()
        self.db.executescript(
            "DROP TABLE session; DROP TABLE part; DROP TABLE message;"
        )
        reply = {"finish": "stop", "time": {"completed": 1500}}
        self.v2_message(1, "user", {"text": "Display question"})
        self.v2_message(2, "user", {"text": "not real", "synthetic": True})
        self.v2_message(3, "assistant", reply)
        self.v2_part(3, "wrong parent")
        self.v2_message(4, "user", {"text": "Another question"})
        self.v2_message(5, "assistant", reply)
        self.v2_part(5, "unwanted", ignored=True)
        self.v2_message(6, "user", {"text": "x" * 1201})
        self.v2_message(7, "user", {"text": "Last question"})
        self.v2_message(8, "assistant", reply)
        self.v2_part(8, "multiple")
        self.v2_part(8, "parts", ordinal=1)
        self.scan()
        rows = local_history.browse(self.home, "story", dialogue=True)["rows"]
        self.assertEqual(
            {r["quote"] for r in rows},
            {"Display question", "Another question", "Last question"},
        )
