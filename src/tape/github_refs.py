"""Resolve explicit GitHub references without guessing the project from a title."""

import re

from .ci import NAME

_PROJECT = rf"{NAME.pattern}/{NAME.pattern}"
_KIND = r"(?:pr|issue|pull\s+request)"
_REF = re.compile(
    rf"(?<![\w./:@#-])(?:(?P<kind>{_KIND})\s+)?"
    rf"(?:https://github\.com/(?P<url_project>{_PROJECT})/(?P<path>pull|issues)/"
    rf"|(?:(?P<project>{_PROJECT}))?#"
    r"|(?(kind)(?=[0-9])|(?!)))"
    r"(?P<number>[1-9][0-9]{0,11})(?=$|[\s,;:!?)\]]|\.(?!\w))",
    re.IGNORECASE | re.ASCII,
)
_SIGNAL = re.compile(
    rf"#\d|\b{_KIND}\s+\d|github\.com/[^\s]+/(?:issues|pull)/", re.IGNORECASE
)


def canonical(project):
    if not re.fullmatch(_PROJECT, project) or ".." in project:
        raise ValueError("Expected a GitHub owner/repository")
    return project.lower()


def single_reference(task):
    matches = list(_REF.finditer(task))
    if len(matches) != 1 or _SIGNAL.search(_REF.sub("", task)):
        return None
    return matches[0]


class References:
    def __init__(self, rows):
        self.by_number = {}
        self.projects = set()
        for row in rows:
            project = canonical(row["project"])
            self.projects.add(project)
            if row["kind"] in ("pr", "issue"):
                key = project, row["ref"]
                self.by_number[key] = None if key in self.by_number else row

    def resolve(self, task, default=None):
        """None means ordinary text. Never silently fall back after an explicit miss."""
        if not _SIGNAL.search(task):
            return None
        if default is not None:
            default = canonical(default)
        elif len(self.projects) == 1:
            default = next(iter(self.projects))
        match = single_reference(task)
        if not match:
            return "ambiguous", []
        project = match["url_project"] or match["project"] or default
        if not project:
            return "project_required", []
        if ".." in project:
            return "unknown", []
        row = self.by_number.get((canonical(project), match["number"]))
        if not row:
            return "unknown", []
        kinds = {"pull": "pr", "issues": "issue", "issue": "issue", "pr": "pr"}
        for label in [match["kind"], match["path"]]:
            if label and kinds.get(label.lower(), "pr") != row["kind"]:
                return "kind_mismatch", []
        return "exact", [row]


def direct_request(task):
    """Only interrupt for a direct request about the resolved item."""
    match = single_reference(task)
    return bool(
        match
        and re.fullmatch(
            r"\s*(?:(?:can|could|would) you )?(?:please )?"
            r"(?:review|check|check the status of|status of|fix|implement|work on|reopen|investigate|merge)\s+",
            task[: match.start()],
            re.IGNORECASE,
        )
    )
