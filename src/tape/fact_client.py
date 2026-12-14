"""Bind explicit English constraints before invoking the campaign fact tool."""

import json
import re
from urllib.request import Request, urlopen

from .recall import _CARDINALS, _ORDINAL, _TURN_FIELDS, _rank


def bind_fact(question, arguments):
    """Apply only explicit constraints. Return None for conflicting instructions."""
    if not isinstance(arguments, dict):
        return None
    args = arguments.copy()
    text = question.strip().casefold()
    if re.match(
        r"how (?:often|many (?:times|(?:(?:failed|successful|unsuccessful) )?attempts))\b",
        text,
    ):
        args["field"] = "event.count"
    else:
        for field, pattern in _TURN_FIELDS.items():
            if re.match(pattern + r"\b", text, re.IGNORECASE):
                args["field"] = field
                break
    # A question about whether an attempt succeeded must include failures too.
    asks_status = re.fullmatch(
        r"(?:was|were|did)\b.*\b(?:successful|succeed|work)[?.!]*", text
    )
    if asks_status:
        args["field"] = "event.succeeded"
        args.pop("succeeded", None)
    if not isinstance(args.get("field"), str):
        return None
    if args["field"].startswith("state.") and not args.get("action"):
        if (
            re.search(r"\b(?:change|changed|changes)\b", text)
            and args.get("turn") is None
        ):
            args.setdefault("change", "any")
        if args.get("change"):
            # The campaign distinguishes a physical coin from spendable gold.
            items = set(re.findall(r"\b(key|coin|bell|potion) count\b", text))
            if len(items) > 1:
                return None
            if items:
                args["field"] = "state.inventory." + items.pop()
    ranks = [_rank(m[1]) for m in _ORDINAL.finditer(text)]
    if args.get("change"):
        ranks.extend(
            "first" if m[1] == "first" else "last"
            for m in re.finditer(
                r"\b(first|last|latest|most recent) (?:inventory )?(?:increase|decrease|change)\b",
                text,
            )
        )
    ranks.extend(
        "last"
        for _ in re.finditer(
            r"\b(?:last|latest|most recent) (?:(?:failed|successful|unsuccessful) )?(?:attempt|try|time)\b",
            text,
        )
    )
    if len(ranks) > 1 or None in ranks:
        return None
    if ranks:
        if (
            not (args.get("action") or args.get("change"))
            or args["field"] == "event.count"
        ):
            return None
        args["occurrence"] = ranks[0]
    if args.get("action") and not asks_status:
        good = re.search(r"\bsuccessful(?:ly)?\b", text)
        bad = re.search(r"\b(?:failed|unsuccessful(?:ly)?)\b", text)
        if good and bad:
            return None
        if good or bad:
            args["succeeded"] = bool(good)
    if ranks and not args.get("change"):
        distances = re.findall(r"\b(before|after)\b", text)
        if len(distances) > 1:
            return None
        if distances:
            direction = distances[0]
            steps = 1 if direction == "before" else 0
            m = re.search(r"(\S+) (?:turns?|ticks?) " + direction + r"\b", text)
            if m:
                if m[1] in _CARDINALS:
                    steps = _CARDINALS.index(m[1]) + 1
                elif re.fullmatch(
                    r"[1-9][0-9]{0,17}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5}", m[1]
                ):
                    steps = int(m[1].replace(",", ""))
                else:
                    return None
            args["offset"] = -steps if direction == "before" else steps
    return args


_READ_TOOLS = {
    "fact": "One RPG fact by turn (default latest) OR action. event.player is verbatim text. Use occurrence for rank, succeeded to filter attempts, since/through inclusive. Offset in turns (-1 before). event.count counts actions. Filter by an item carried or missing before an action with before_held or before_absent. Use before_location for origin and before_vault_open for lock state before the action. Enter means go. For state changes use field + change (any, increase, decrease) + optional rank and range only. Returns before, value, events. For uninterrupted durations of a state value set span=true. Use span=possession for continuous holding or absence of an inventory item.",
    "find": "Search metadata by tag, newest first. Use limit for number of hits.",
    "recall": "Retrieve an entire record by memory ID or tag.",
    "catch_up": "Sync records in arrival order. Resume with cursor.",
    "picture": "Fetch image by memory ID, optionally crop [left,top,right,bottom]. Require lossless for original pixels.",
}


def _tool_spec(tool, compact):
    schema = tool.inputSchema
    description = tool.description
    if compact and tool.name in _READ_TOOLS:
        # The MCP bridge validates the original schema. For the model,
        # omit redundant labels and express optional inputs by omission.
        props = {}
        for name, spec in schema["properties"].items():
            prop = {k: v for k, v in spec.items() if k != "title" and v is not None}
            if "anyOf" in prop and spec.get("default", False) is None:
                options = [v for v in prop["anyOf"] if v.get("type") != "null"]
                if options:
                    prop.pop("anyOf")
                    prop.update(options[0] if len(options) == 1 else {"anyOf": options})
            props[name] = prop
        schema = {**schema, "properties": props}
        schema.pop("title", None)
        description = _READ_TOOLS[tool.name]
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": description,
            "parameters": schema,
        },
    }


def qwen_call(tools, query, *, compact=False, force_single=False):
    """Return the single requested tool name and arguments without executing it."""
    if force_single and len(tools) != 1:
        raise ValueError("Expected a single offered tool")
    body = {
        "model": "qwen4",
        "messages": [{"role": "user", "content": query}],
        "tools": [_tool_spec(tool, compact) for tool in tools],
        "tool_choice": {"type": "function", "function": {"name": tools[0].name}}
        if force_single
        else "auto",
        "temperature": 0,
        "reasoning_effort": "low",
        "max_tokens": 768,
    }
    if force_single:
        body["parallel_tool_calls"] = False
    req = Request(
        "http://127.0.0.1:11435/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=180) as response:
        data = json.load(response)
    calls = data["choices"][0]["message"].get("tool_calls") or []
    call = calls[0] if len(calls) == 1 else None
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict):
        return None, None, data["usage"]["total_tokens"]
    raw = function.get("arguments")
    try:
        args = raw if isinstance(raw, dict) else json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        args = None
    name = function.get("name")
    return name, args, data["usage"]["total_tokens"]


def qwen_fact(tool, query):
    name, args, tokens = qwen_call([tool], query)
    return (bind_fact(query, args) if name == "fact" else None), tokens


def qwen_read(tools, query, *, compact=False):
    """Return selected name, raw arguments, dispatch arguments and token count."""
    offered = [tool for tool in tools if tool.name in _READ_TOOLS]
    if not offered:
        return None, None, None, 0
    name, raw, tokens = qwen_call(offered, query, compact=compact)
    args = None
    if isinstance(raw, dict) and any(t.name == name for t in offered):
        args = bind_fact(query, raw) if name == "fact" else raw
    return name, raw, args, tokens


def trace_change(reader, question, *, span=False):
    """Ask local Qwen for a state transition selector without supplying the history."""
    from types import SimpleNamespace

    tool = SimpleNamespace(
        name="fact",
        description="Find a recorded state change. Use any unless a numeric increase or decrease is requested. Coin is an item, gold is currency. Only supply occurrence for an explicit rank. Bounds are inclusive.",
        inputSchema={
            "type": "object",
            "properties": {
                "field": {
                    "type": "string",
                    "enum": sorted(k for k in reader.paths if k.startswith("state.")),
                },
                "change": {"type": "string", "enum": ["any", "increase", "decrease"]},
                "occurrence": {
                    "anyOf": [
                        {"type": "integer", "minimum": 1},
                        {"type": "string", "enum": ["first", "last"]},
                    ]
                },
                "since": {"type": "integer", "minimum": 0},
                "through": {"type": "integer", "minimum": 0},
            },
            "required": ["field", "change"],
            "additionalProperties": False,
        },
    )
    turn = None
    if span:
        text = question.casefold()
        turns = re.findall(r"\bturn #?(\d{1,3}(?:,\d{3})+|\d+)\b", text)
        if len(turns) > 1 or (turns and len(turns[0].replace(",", "")) > 19):
            return {"status": "invalid"}, None, 0
        # Bind explicit anchors locally. The model just chooses a state field.
        fixed = bool(turns or re.search(r"\bcurrent(?:ly)?\b", text)) and not re.search(
            r"\b(?:before|after|since|through|between|until|attempt|try)\b", text
        )
        tool.description = (
            "Choose one state field for an uninterrupted interval. The server finds BOTH ends "
            "from one anchor. Use state.vault_open for the lock, state.world.vault for loose items. "
            "Coin is an item, gold is currency. Holding an item means its inventory count."
        )
        props = tool.inputSchema["properties"]
        if span == "possession":
            props["field"]["enum"] = sorted(reader.inventory_paths)
            tool.description = (
                "Choose the inventory item for one continuous period of possession or absence. "
                "The server finds both boundaries including events, using one anchor. "
                "A coin is distinct from spendable gold."
            )
        tool.inputSchema["required"] = ["field"]
        if fixed:
            if span == "possession":
                tool.description = "Select just the inventory item. Return only field. The caller supplies the turn. Coin means the physical item."
            if turns:
                turn = int(turns[0].replace(",", ""))
            tool.inputSchema["properties"] = {"field": props["field"]}
        else:
            props.update(
                {
                    "turn": {"type": "integer", "minimum": 0},
                    "action": {"type": "string", "enum": list(reader.actions)},
                    "succeeded": {"type": "boolean"},
                    "offset": {"type": "integer"},
                }
            )
            if re.search(r"\b(?:attempt|try)\b", text):
                props.pop("change")
                tool.inputSchema["required"].append("action")
            tool.description += " Select one turn, action or state change. Use occurrence only with action or change."
        name, args, tokens = qwen_call([tool], question, force_single=True)
        if name != "fact" or not isinstance(args, dict):
            return {"status": "invalid"}, args, tokens
        args = args.copy() if fixed else bind_fact(question, args)
        if fixed and turn is not None and "turn" in args:
            # Accept a redundant echo only when it agrees with the explicit turn.
            echo = args.pop("turn")
            if type(echo) not in (int, str) or str(echo) != str(turn):
                return {"status": "invalid"}, {**args, "turn": echo}, tokens
    else:
        args, tokens = qwen_fact(tool, question)
    if (
        not args
        or not isinstance(args.get("field"), str)
        or (not span and not args.get("change"))
        or args.keys() - tool.inputSchema["properties"].keys()
        or any(key not in args for key in tool.inputSchema["required"])
    ):
        return {"status": "invalid"}, args, tokens
    if span:
        args["span"] = span
        if turn is not None:
            args["turn"] = turn
    try:
        return reader.fact(**args), args, tokens
    except ValueError:
        return {"status": "invalid"}, args, tokens


def select_attempts(question):
    """Plan a count against the action menu alone, before opening a history."""
    from types import SimpleNamespace

    from .play import ACTIONS, INVENTORY_ITEMS

    tool = SimpleNamespace(
        name="count_attempts",
        description=(
            "Count one action filtered by inventory immediately before each attempt. "
            "Use held for carrying the item, absent for without it. A potion is an inventory item. "
            "Use all for attempts unless explicitly restricted to failures or successes. "
            "Unlock means operate the lock, enter means go. Bounds are inclusive. "
            "Omit bounds unless given. Use unsupported for any other request."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": [*ACTIONS[:-1], "unsupported"]},
                "item": {"type": "string", "enum": list(INVENTORY_ITEMS)},
                "inventory": {"type": "string", "enum": ["held", "absent"]},
                "outcome": {"type": "string", "enum": ["all", "failed", "successful"]},
                "since": {"type": "integer", "minimum": 0},
                "through": {"type": "integer", "minimum": 0},
            },
            "required": ["action", "item", "inventory", "outcome"],
            "additionalProperties": False,
        },
    )
    name, args, tokens = qwen_call([tool], question, force_single=True)
    if (
        name != tool.name
        or not isinstance(args, dict)
        or set(args) - tool.inputSchema["properties"].keys()
        or args.get("action") not in ACTIONS[:-1]
        or args.get("item") not in INVENTORY_ITEMS
        or not re.search(r"\b" + args["item"] + r"s?\b", question, re.IGNORECASE)
        or args.get("inventory") not in ("held", "absent")
        or args.get("outcome") not in ("all", "failed", "successful")
    ):
        return None, tokens
    plan = {
        "field": "event.count",
        "action": args["action"],
        "before_" + args["inventory"]: args["item"],
    }
    if args["outcome"] != "all":
        plan["succeeded"] = args["outcome"] == "successful"
    numbers = re.findall(r"\b(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\b", question)
    if any(len(n.replace(",", "")) > 19 for n in numbers):
        return None, tokens
    bounds = [int(n.replace(",", "")) for n in numbers]
    for key in ("since", "through"):
        if key in args:
            if type(args[key]) is not int or not 0 <= args[key] < 2**63:
                return None, tokens
            plan[key] = args[key]
    if bounds != [plan[k] for k in ("since", "through") if k in plan]:
        return None, tokens
    return plan, tokens
