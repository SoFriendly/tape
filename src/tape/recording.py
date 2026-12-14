"""Session-local automatic recording and evidence lookup for host integrations."""

import json

from .auto_recall import context


class Recorder:
    """Adapter for an agent loop. Give each conversation a dedicated Memory."""

    def __init__(self, memory):
        self.memory = memory

    def on_user(self, text, *, timestamp=None):
        """Persist the message and return optional evidence for this model call."""
        turn = self.append("user", text, timestamp=timestamp)
        return context(self.memory, text, turn)

    def on_tool(self, name, result, *, timestamp=None, status="unknown"):
        """Record a text or JSON result. A complete {event, state} enables field recall."""
        if not isinstance(result, str):
            result = json.dumps(result, ensure_ascii=False, allow_nan=False)
        return self.append(
            "tool", result, tool=name, timestamp=timestamp, status=status
        )

    def on_assistant(self, text, *, timestamp=None):
        """Persist the assistant's final answer, without private reasoning."""
        return self.append("assistant", text, timestamp=timestamp)

    def append(self, role, text, *, tool="", timestamp=None, status="unknown"):
        if role not in ("user", "assistant", "tool") or not isinstance(text, str):
            raise ValueError("Expected a text event")
        event = ""
        if role == "tool":
            try:
                value = json.loads(text)
            except ValueError:
                value = None
            if (
                isinstance(value, dict)
                and isinstance(value.get("state"), dict)
                and isinstance(value.get("event"), str)
                and 0 < len(value["event"]) <= 128
            ):
                event = value["event"]
        return self.memory.record_tool(
            role,
            {
                "role": role,
                "tool": tool[:128],
                "event": event,
                "timestamp": timestamp,
                "status": status,
            },
            text,
            success=status not in ("error", "failed"),
        )

    def lookup(
        self,
        *,
        role=None,
        tool=None,
        event=None,
        contains=None,
        occurrence=None,
        offset=0,
        turn=None,
        field=None,
        side="after",
        start=None,
        limit=1200,
    ):
        """An offset counts recorded events. State queries use complete tool snapshots."""
        if role not in (None, "user", "assistant", "tool") or side not in (
            "before",
            "after",
        ):
            raise ValueError("Invalid selector")
        if occurrence is not None and (type(occurrence) != int or occurrence < 1):
            raise ValueError("Occurrence starts at 1")
        if not (type(offset) == int and type(limit) == int and 1 <= limit <= 4000):
            raise ValueError("Bad offset or length")
        if start is not None and (type(start) != int or start < 0):
            raise ValueError("Invalid start")
        if turn is not None and (
            type(turn) != int
            or any(x is not None for x in (occurrence, role, tool, event, contains))
        ):
            raise ValueError("Use turn or filters")
        if side == "before" and not field:
            raise ValueError("Use offset=-1 for the preceding message")
        m = self.memory

        def text(i):
            return m.page_read(f"p_{i}")

        if turn is None:
            order = range(len(m)) if occurrence else reversed(range(len(m)))
            count = 0
            for i in order:
                meta = m[i][0]
                if any(
                    v is not None and meta[k] != v
                    for k, v in (("role", role), ("tool", tool), ("event", event))
                ):
                    continue
                if contains and contains.lower() not in text(i).lower():
                    continue
                count += 1
                if count == (occurrence or 1):
                    turn = i
                    break
        if turn is None or not 0 <= turn < len(m) or not 0 <= turn + offset < len(m):
            return {"status": "not_found"}
        idx = turn + offset
        result = {"anchor": turn, "turn": idx, "meta": m[idx][0]}
        if field:
            source = result["meta"]["tool"]
            if not result["meta"]["event"]:
                return dict(result, status="no_snapshot")
            for j in range(idx - int(side == "before"), -1, -1):
                info = m[j][0]
                if info["event"] and info["tool"] == source:
                    state = json.loads(text(j))["state"]
                    if field not in state:
                        return dict(result, status="missing_field", snapshot=j)
                    value = state[field]
                    if len(json.dumps(value)) > limit:
                        return dict(result, status="read_snapshot_by_turn", snapshot=j)
                    return dict(
                        result, status="ok", snapshot=j, field=field, value=value
                    )
            return dict(result, status="no_snapshot")
        body = text(idx)
        if start is None:
            start = (
                max(0, body.lower().find(contains.lower()) - limit // 3)
                if contains and not offset
                else 0
            )
        return dict(
            result,
            status="ok",
            start=start,
            length=len(body),
            text=body[start : start + limit],
        )
