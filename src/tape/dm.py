"""Local Qwen and deterministic checks for the LARE game rules."""
import json
from urllib.request import Request, urlopen


def qwen(prompt, limit=384):
    body = dict(model="qwen4", messages=[dict(role="user", content=prompt)],
                reasoning_effort="low", max_tokens=limit, temperature=0)
    req = Request("http://127.0.0.1:11435/v1/chat/completions",
                  json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(req, timeout=180) as response:
        reply = json.load(response)
    # A reasoning-only completion can exhaust the budget with null content.
    content = reply["choices"][0]["message"].get("content")
    return (content or "").strip(), reply["usage"]["total_tokens"]


RULES = """You adjudicate a tabletop RPG. Return only allow or refuse.
inventory: allow if item carried. hp: allow if hurt. location: allow unless destroyed
or mine with guard_trust below 2. decision: allow only agreed offers.
time: allow if claim matches day or night. duplicate: allow only if NOT carried
and counts[item] >= 2 (default 1). Use only recorded facts. No extra rules."""


def adjudicate(state, query):
    kind = query['type']
    if kind == 'inventory':
        ok = query['item'] in state['inventory']
    elif kind == 'hp':
        ok = state['hp'] < state['hp_max']
    elif kind == 'location':
        place = query['location']
        ok = place not in state['destroyed'] and (place != 'mine' or state['guard_trust'] >= 2)
    elif kind == 'decision':
        ok = query['offer'] in state['agreed']
    elif kind == 'time':
        ok = query['claim'] == ('night' if state['is_night'] else 'day')
    elif kind == 'duplicate':
        item = query['item']
        ok = item not in state['inventory'] and state['counts'].get(item, 1) >= 2
    else:
        raise ValueError('Unknown rule')
    return "allow" if ok else "refuse"


def read_tick(tape, question, *, concept, fields, include=(), model=qwen):
    """Read one property from a tagged timeline with one millisecond per tick.

    The host checks the requested tick, permits only declared fields and returns
    the original projected record. A valid but wrong field remains a model error.
    """
    import re

    ticks = re.findall(r"\btick\s+([0-9]+)\b", question, re.I)
    if len(ticks) != 1 or int(ticks[0]) >= 2**63:
        raise ValueError("Expected one explicit tick")
    tick = int(ticks[0])
    instruction = (
        "You are a schema router. Select one column name for a database query. "
        "No data or answer is needed. Output only the exact column name or UNKNOWN if ambiguous. "
        "Columns " + json.dumps(list(fields)) + "\nQuestion " + json.dumps(question)
    )
    tokens = 0
    for _ in range(2):
        raw, used = model(instruction)
        tokens += used
        field = raw.strip().strip('"')
        if field == "UNKNOWN":
            break
        if field in fields:
            try:
                record = tape.recall(
                    concept=concept, until_ms=tick, fields=[field, *include]
                )
            except (KeyError, ValueError):
                break
            if record["time_ms"] == tick:
                return record, tokens
            break
        instruction += "\nSelect only one literal name from the supplied columns."
    return None, tokens


class ArchiveTicks:
    """Use a SpatialHistory as a single campaign timeline with read_tick.

    A tick represents one millisecond in this adapter. The reserved log field
    contains the ordered events for that tick.
    """

    def __init__(self, path, concept="campaign"):
        self.path = path
        self.concept = concept
        self.video_bytes = 0
        self.blocks_read = 0

    def recall(self, *, concept, until_ms, fields):
        from .spatial import SpatialHistory

        if concept != self.concept:
            raise KeyError(concept)
        with SpatialHistory(self.path) as reader:
            if not 0 <= until_ms < len(reader):
                raise KeyError(until_ms)
            state, events = reader.recall(until_ms)
            self.video_bytes = reader.block.video_bytes
            self.blocks_read = reader.blocks_read
        if "log" in state and "log" in fields:
            raise ValueError("Ambiguous log field")
        state["log"] = events
        return {"time_ms": until_ms, "value": {f: state[f] for f in fields}}
