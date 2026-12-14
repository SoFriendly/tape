"""Independent timelines with read-only natural language search across projects."""

import re
from dataclasses import asdict
from pathlib import Path

from .campaign import Campaign, dump
from .columns import ColumnReader, Columns
from .dm import qwen
from .recall import Reader, plan_question, words


class Workspace:
    def __init__(self, root, fields, store=Campaign):
        self.store = store
        self.root = Path(root)
        self.fields = sorted(fields)
        self.projects = {f.stem: f for f in self.root.glob("*.cart") if f.is_file()}
        self.current = None
        self.reader = None

    def close(self):
        if self.reader is not None and isinstance(self.reader.game, Columns):
            self.reader.game.close()
        self.reader = None
        self.current = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def plan(self, question):
        # No project contents, hit positions or answers are sent to the planner.
        prompt = (
            """Return one JSON object to retrieve a historical project fact.
Use exactly these keys:
{"project":"project-123","field":"state.owner","terms":["kickoff"],"which":"first","offset":0}
Copy the project slug from the question. Choose the field from the schema.
terms: event name words only, no project slug or requested field. All must match.
which: first, second, last, unique (unspecified occurrence), current (present state only, terms=[]).
offset: -1 for immediately before the event, 0 for at the event or resulting state,
1 for the next record. Event fields require offset 0. No extra prose.
Schema: """
            + dump(self.fields)
            + "\nQuestion: "
            + dump(question)
        )
        return plan_question(question, prompt, qwen)

    def lookup(self, question, plan):
        if not isinstance(plan, dict):
            return {"status": "invalid"}
        query = plan.copy()
        project = query.pop("project", None)
        if not isinstance(project, str) or project not in self.projects:
            return {"status": "unknown"}
        # Never let a misrouted plan silently read another project's values.
        if not re.search(
            r"(?<![\w-])" + re.escape(project) + r"(?![\w-])", question, re.I
        ):
            return {"status": "invalid"}
        path = self.projects[project]
        stat = path.stat()
        version = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if project != self.current or version != self.version:
            self.close()
            if self.store is Columns:
                archive = Columns(path)
                if "event.milestone" in archive.paths:
                    self.reader = ColumnReader(archive)
                else:
                    self.reader = TimelineReader(archive, archive.paths)
            elif hasattr(self.store, "timeline"):
                timeline = self.store.timeline(path.read_bytes())
                self.reader = TimelineReader(timeline, self.fields)
            else:
                self.reader = Reader(self.store.load(path))
            self.version = version
            self.current = project
        return dict(project=project, **asdict(self.reader.lookup(query)))


class TimelineReader(Reader):
    """Stop at the first decisive match instead of building a whole-project index."""

    def __init__(self, timeline, fields):
        super().__init__(timeline)
        self.paths = set(fields)
        self.indexed = timeline.size
        self.memo = {}

    def refresh(self):
        # Timeline is immutable. Workspace reloads the reader on file replacement.
        pass

    def matches(self, terms, which):
        query = frozenset(w for term in terms for w in words(term))
        key = (query, which)
        if key in self.memo:
            return self.memo[key]
        reverse = which == "last"
        limit = 2 if which in ("unique", "second") else 1
        turns = range(self.indexed)
        matches = []
        for t in reversed(turns) if reverse else turns:
            log = self.game.log(t)
            indices = range(len(log))
            for i in reversed(indices) if reverse else indices:
                if query <= words(dump(log[i])):
                    matches.append((t, i))
                    if len(matches) >= limit:
                        break
            if len(matches) >= limit:
                break
        if len(self.memo) >= 256:
            self.memo.clear()
        self.memo[key] = matches
        return matches
