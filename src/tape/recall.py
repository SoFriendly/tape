"""Resolve natural-language questions against recorded facts."""

import json
import re
from dataclasses import asdict, dataclass

from .campaign import dump
from .dm import qwen

_COUNT_QUESTION = re.compile(
    r"\s*how (?:often|many (?:times|(?:\w+ ){0,3}attempts))\b",
    re.IGNORECASE,
)


def is_count_question(question):
    return bool(_COUNT_QUESTION.match(question))


# Bind possession locally, so an action selector cannot silently drop a negation.
_VAULT = re.compile(
    r"\s+(?:when|while) the vault (?:was|is) (open|unlocked|locked|closed)$"
)
_PLACE = re.compile(r"\s+(?:(?:while|when)(?: i was)? )?(?:at|in|from) (?:the )?(\w+)$")
_POSSESSION = re.compile(
    r"\s+(?:(?P<absent>without(?: carrying| holding)?|with no|"
    r"(?:while|when) i (?:wasn't|was not) (?:carrying|holding)|"
    r"(?:when|while) i (?:didn't|did not) have)|"
    r"with|(?:while|when)(?: i was)? (?:carrying|holding)|(?:when|while) i had)"
    r" (?:a |an |the |my |any )?(?P<item>\w+)"
    r"(?: in my (?:pack|bag|inventory)| on me)?(?: left)?$"
)


_EVENT_FIELDS = (
    "state.world contains items at each site. state.player.location is the player position. "
    "event.player is the original text typed by the player. "
    "event.action is the normalized command. event.outcome is the result. "
)


# Exact phrases avoid confusing the normalized action with verbatim player text.
_TURN_FIELDS = {
    "state.player.hp": r"what was my (?:hp|health|health total)",
    "state.player.location": r"where was I",
    "state.player.gold": r"how much gold did I have",
    "state.inventory": r"what was in my (?:bag|pack|inventory)",
    "event.player": r"what did I (?:type|say|write)",
    "event.action": r"(?:what|which) (?:command|action) did I (?:enter|use|take)",
}

_CARDINALS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
]
_RANKS = [
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
    "eleventh",
    "twelfth",
]
_ORDINAL = re.compile(
    r"\b(" + "|".join(_RANKS) + r"|[0-9][0-9,]*(?:st|nd|rd|th))\b"
    r"(?=\s+(?:(?:failed|successful|unsuccessful)\s+)?(?:attempt|try|time)\b)",
    re.IGNORECASE,
)


def _rank(text):
    text = text.casefold()
    if text in _RANKS:
        return _RANKS.index(text) + 1
    digits = text[:-2]
    if not re.fullmatch(r"[1-9][0-9]{0,17}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5}", digits):
        return None
    n = int(digits.replace(",", ""))
    suffix = (
        "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    )
    return n if text.endswith(suffix) else None


def action_tool(actions):
    from types import SimpleNamespace

    return SimpleNamespace(
        name="event_context",
        description=(
            "Choose the single action the player attempted, regardless of success or failure. "
            "The caller resolves the rank and outcome. Entering a location means going there. "
            "Use unknown for multiple actions or no match."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": sorted(set(actions) | {"unknown"}),
                }
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    )


def _plan_action(selector, description, concepts, model, *, choose=None, retry=False):
    if re.search(
        r"\b(before|after|earlier|later|since|until|time I)\b",
        description,
        re.IGNORECASE,
    ):
        return {"status": "invalid", "plan_tokens": 0}
    # A generic tag index counts attempts. It cannot filter by outcome.
    if re.search(
        r"\b(?:fail\w*|(?:un)?success\w*|succeed\w*|didn['’]t|not|never|couldn['’]t)\b",
        description,
        re.IGNORECASE,
    ):
        return {"status": "invalid", "plan_tokens": 0}
    occurrence = _rank(selector)
    if occurrence is None and selector.casefold() not in ("last", "latest"):
        return {"status": "invalid", "plan_tokens": 0}
    options = tuple(concepts)
    if choose is not None:
        tool = action_tool(options)
        tokens = 0
        task = (
            "Identify the attempted game command only. Player description: "
            + description
        )
        for _ in range(2 if retry else 1):
            name, args, used = choose([tool], task, force_single=True)
            tokens += used
            if (
                name == tool.name
                and isinstance(args, dict)
                and set(args) == {"action"}
                and isinstance(args["action"], str)
            ):
                tag = args["action"]
                if tag == "unknown":
                    return {"status": "invalid", "plan_tokens": tokens}
                if tag in options:
                    break
            task = (
                "Select the complete command including any destination or object. Copy one exact value from "
                + json.dumps(options)
                + ". Use unknown for ambiguous or unsupported requests. Player description: "
                + json.dumps(description)
            )
        else:
            return {"status": "invalid", "plan_tokens": tokens}
    else:
        tag, tokens = model(
            "Which single command did the player attempt? Answer only with the exact command. "
            "Return UNKNOWN for multiple actions, conditions or no match. Commands "
            + json.dumps(options)
            + "\nPlayer description "
            + json.dumps(description)
        )
        bold = re.fullmatch(r"\*\*([^*]+)\*\*", tag.strip())
        if bold:
            tag = bold[1]
    plan = {"concept": tag, "occurrence": occurrence, "plan_tokens": tokens}
    if tag not in options:
        return plan | {"status": "invalid"}
    return plan


def _occurrence_plan(selector, actions, model):
    """Bind the outcome before asking the model to identify the command."""
    match = re.fullmatch(
        r"(?:the|my) ([\w,]+) (?:time I (?:(failed to|successfully|unsuccessfully) )?"
        r"|(?:(failed|unsuccessful|successful) )?(?:attempt|try) to )([^?]+)\??",
        selector.strip(),
        re.IGNORECASE,
    )
    if not match:
        return {"status": "invalid"}
    rank, verb, adjective, description = match.groups()
    condition = verb or adjective
    transfer = re.fullmatch(r"(drop|take) (?:the |a |my )?(\w+)", description.casefold())
    if transfer and " ".join(transfer.groups()) in actions and _rank(rank):
        plan = {"concept": " ".join(transfer.groups()), "occurrence": _rank(rank), "plan_tokens": 0}
    else:
        plan = _plan_action(rank, description, actions, model)
    if condition:
        plan["succeeded"] = condition.casefold().startswith("success")
    return plan


def words(text):
    return set(re.findall(r"\w+", text.casefold().replace("_", " ")))


def fields(obj, prefix):
    if isinstance(obj, dict) and obj:
        for k, v in obj.items():
            yield from fields(v, prefix + "." + k)
    else:
        yield prefix, obj


@dataclass(frozen=True)
class Answer:
    status: str
    turn: int | None = None
    field: str | None = None
    value: object = None
    anchor: int | None = None
    event: int | None = None


def conflicts_with_time(question, plan):
    """Catch explicit English time contradictions before reading any values."""
    if not isinstance(plan, dict):
        return False
    # Later commentary can mention a different point in time.
    clause = question.partition("?")[0].casefold()
    present = re.search(r"\b(today|now|currently|current|presently)\b", clause)
    past = re.search(
        r"\b(was|were|did|before|after|during|previously|back then)\b", clause
    )
    if present and not past:
        return plan.get("which") != "current"
    return bool(past and not present and plan.get("which") == "current")


def _query_json(raw):
    """Accept one leading fenced JSON query, optionally followed by prose."""
    match = re.fullmatch(
        r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```[ \t]*(?:\r?\n([^{}]*))?\s*",
        raw,
        re.IGNORECASE | re.DOTALL,
    )
    if match and raw.count("```") == 2:
        raw = match[1]
    return json.loads(raw)


def plan_question(question, prompt, model, validate=None):
    total = 0
    for _ in range(2):
        raw, tokens = model(prompt, limit=768)
        total += tokens
        try:
            plan = _query_json(raw)
        except json.JSONDecodeError:
            prompt += "\nReturn only the complete JSON object without code fences."
            continue
        if validate is not None and not validate(plan):
            prompt += (
                "\nInvalid query. Include all four keys field, terms, which, offset. "
                "Use the exact command in terms for events and unique for an unspecified occurrence."
            )
        elif conflicts_with_time(question, plan):
            prompt += (
                "\nThe previous query conflicted with the time in the question. "
                "For a historical request use the named event as terms, even when "
                "the field is a state value. For a present request ignore background anecdotes."
            )
        else:
            return plan, total
    return None, total


class Reader:
    def __init__(
        self, game, actions=(), *, inventory_items=(), command_guide="", locations=()
    ):
        self.command_guide = command_guide
        self.locations = frozenset(locations)
        self.inventory_items = frozenset(inventory_items)
        self.inventory_paths = {
            "state.inventory." + item: item for item in self.inventory_items
        }
        self.actions = tuple(actions)
        self.by_action = {}
        self.game = game
        self.paths = set()
        self.index = {}
        self.indexed = 0

    def _inventory_schema(self):
        if self.inventory_items:
            self.paths.add("state.inventory")
            self.paths.update(self.inventory_paths)

    def refresh(self):
        self._inventory_schema()
        for turn in range(self.indexed, len(self.game.rows)):
            state, events = self.game.rows[turn]
            self.paths.update(k for k, _ in fields(state, "state"))
            for i, event in enumerate(events):
                self.paths.update(k for k, _ in fields(event, "event"))
                if isinstance(event, dict) and event.get("action") in self.actions:
                    self.by_action.setdefault(event["action"], set()).add((turn, i))
                self._index_words(turn, i, event)
        self.indexed = len(self.game.rows)

    def _index_words(self, turn, pos, event):
        for token in words(dump(event)):
            self.index.setdefault(token, set()).add((turn, pos))

    def matches(self, terms, which):
        action = " ".join(terms).casefold()
        if action in self.actions:
            return sorted(self.by_action.get(action, set()))
        postings = [self.index.get(w, set()) for term in terms for w in words(term)]
        return sorted(set.intersection(*postings))

    def outcome_matches(self, action, which, succeeded):
        """An unlabelled attempt prevents a trustworthy filtered history."""
        found = []
        for turn, (_, events) in enumerate(self.game.rows):
            for pos, event in enumerate(events):
                if not isinstance(event, dict) or event.get("action") != action:
                    continue
                if type(event.get("succeeded")) is not bool:
                    return []
                if event["succeeded"] is succeeded:
                    found.append((turn, pos))
        return found

    def count(
        self,
        action,
        *,
        since=0,
        through=None,
        succeeded=None,
        before_held=None,
        before_absent=None,
        before_location=None,
        before_vault_open=None,
    ):
        """Count recorded events in an inclusive turn interval."""
        self.refresh()
        if through is None:
            through = self.indexed - 1
        if (
            not isinstance(action, str)
            or action not in self.actions
            or type(since) is not int
            or type(through) is not int
            or (succeeded is not None and type(succeeded) is not bool)
        ):
            return Answer("invalid")
        if not 0 <= since <= through < self.indexed:
            return Answer("unknown")
        held = before_held is not None
        item = before_held if held else before_absent
        if before_location is not None and (
            not isinstance(before_location, str)
            or before_location not in self.locations
        ):
            return Answer("invalid")
        if before_vault_open is not None and type(before_vault_open) is not bool:
            return Answer("invalid")
        if item is not None and (
            (held and before_absent is not None)
            or not isinstance(item, str)
            or item not in self.inventory_items
        ):
            return Answer("invalid")
        if item is None and before_location is None and before_vault_open is None:
            value = self._count_range(action, since, through, succeeded)
        else:
            value = self._count_filtered(
                action,
                since,
                through,
                succeeded,
                item,
                held,
                before_location,
                before_vault_open,
            )
        if value is None:
            return Answer("unknown")
        return Answer("ok", through, "event.count", value)

    def _count_filtered(
        self, action, since, through, succeeded, item, held, place, vault
    ):
        """Fallback for campaigns without visual action and change indexes."""
        total = 0
        for turn in range(since, through + 1):
            events = self.game.recall(turn)[1]
            for event in events:
                if not isinstance(event, dict) or event.get("action") != action:
                    continue
                if succeeded is not None:
                    if type(event.get("succeeded")) is not bool:
                        return None
                    if event["succeeded"] is not succeeded:
                        continue
                # Multiple actions in a turn can change inventory between events.
                if not turn or len(events) != 1:
                    return None
                state = self.game.recall(turn - 1)[0]
                if vault is not None:
                    if type(state.get("vault_open")) is not bool:
                        return None
                    if state["vault_open"] is not vault:
                        continue
                if place is not None:
                    player = state.get("player")
                    if not isinstance(player, dict) or "location" not in player:
                        return None
                    if player["location"] != place:
                        continue
                if item is None:
                    total += 1
                    continue
                bag = state.get("inventory")
                if not isinstance(bag, dict):
                    return None
                quantity = bag.get(item, 0)
                if type(quantity) is not int or quantity < 0:
                    return None
                total += (quantity > 0) == held
        return total

    def _count_range(self, action, since, through, succeeded):
        total = 0
        for turn, (_, events) in enumerate(self.game.rows):
            for event in events:
                if not isinstance(event, dict) or event.get("action") != action:
                    continue
                if succeeded is not None and type(event.get("succeeded")) is not bool:
                    return None
                if since <= turn <= through and (
                    succeeded is None or event.get("succeeded") is succeeded
                ):
                    total += 1
        return total

    def ordinal_match(self, action, number, succeeded):
        # Also serves journals predating the block counts.
        found = None
        for turn, (_, events) in enumerate(self.game.rows):
            for pos, event in enumerate(events):
                if not isinstance(event, dict) or event.get("action") != action:
                    continue
                if succeeded is not None:
                    if type(event.get("succeeded")) is not bool:
                        return None
                    if event["succeeded"] is not succeeded:
                        continue
                number -= 1
                if number == 0:
                    found = (turn, pos)
                    if succeeded is None:
                        return found
        return found

    def valid_plan(self, plan):
        if not isinstance(plan, dict) or set(plan) - {"succeeded"} != {
            "field",
            "terms",
            "which",
            "offset",
        }:
            return False
        path, terms, which, offset = (
            plan[k] for k in ("field", "terms", "which", "offset")
        )
        if (
            not isinstance(path, str)
            or path not in self.paths
            or type(offset) is not int
            or abs(offset) > 1
            or not isinstance(terms, list)
            or not all(isinstance(w, str) and words(w) for w in terms)
            or (
                which not in ("first", "last", "unique", "current", "second")
                and not (
                    type(which) is int
                    and 0 < which < 2**63
                    and " ".join(terms).casefold() in self.actions
                )
            )
        ):
            return False
        if "succeeded" in plan and (
            type(plan["succeeded"]) is not bool
            or " ".join(terms).casefold() not in self.actions
        ):
            return False
        if which == "current":
            return not terms and not offset and path.startswith("state.")
        return bool(terms) and not (path.startswith("event.") and offset)

    def lookup(self, plan):
        self.refresh()
        if not self.valid_plan(plan):
            return Answer("invalid")
        path, terms, which, offset = (
            plan[k] for k in ("field", "terms", "which", "offset")
        )
        anchor = event_id = None
        if which == "current":
            turn = self.indexed - 1
        elif type(which) is int:
            position = self.ordinal_match(
                " ".join(terms).casefold(), which, plan.get("succeeded")
            )
            if position is None:
                return Answer("unknown")
            anchor, event_id = position
            turn = anchor + offset
        else:
            if "succeeded" in plan:
                matches = self.outcome_matches(
                    " ".join(terms).casefold(), which, plan["succeeded"]
                )
            else:
                matches = self.matches(terms, which)
            if not matches or (which == "second" and len(matches) < 2):
                return Answer("unknown")
            if which == "unique" and len(matches) > 1:
                return Answer("ambiguous")
            anchor, event_id = matches[
                {"first": 0, "last": -1, "unique": 0, "second": 1}[which]
            ]
            turn = anchor + offset
        if not 0 <= turn < self.indexed:
            return Answer("unknown")
        return self.resolve(turn, path, anchor, event_id)

    def resolve(self, turn, path, anchor, event_id):
        return self._resolve_row(self.game.recall(turn), turn, path, anchor, event_id)

    def _resolve_row(self, row, turn, path, anchor, event_id):
        state, events = row
        if self.inventory_items and (
            path == "state.inventory" or path in self.inventory_paths
        ):
            bag = state.get("inventory")
            if not isinstance(bag, dict) or any(
                type(n) is not int or n < 0 for n in bag.values()
            ):
                return Answer("unknown")
            if path == "state.inventory":
                value = {item: n for item, n in bag.items() if n}
            else:
                value = bag.get(self.inventory_paths[path], 0)
            return Answer("ok", turn, path, value, anchor, event_id)
        source = (
            {"state": state}
            if anchor != turn
            else {"state": state, "event": events[event_id]}
        )
        values = dict(fields(source, "root"))
        if "root." + path not in values:
            return Answer("unknown")
        return Answer("ok", turn, path, values["root." + path], anchor, event_id)

    def _relative_plan(self, selector):
        if not re.match(r"I\s+", selector, re.IGNORECASE):
            return _occurrence_plan(selector, self.actions, qwen)
        if re.search(
            r"\b(?:" + "|".join(_RANKS)
            + r"|[0-9,]+(?:st|nd|rd|th)|last|latest|again|previous|most recent)\b",
            selector, re.IGNORECASE,
        ):
            return {"status": "invalid"}
        # Use the numbered grammar to parse the verb and outcome, then
        # require exactly one matching event before applying any offset.
        plan = _occurrence_plan("the first time " + selector, self.actions, qwen)
        return plan | {"unique": True}

    def _ask_relative(self, question, target):
        """Resolve one explicit turn distance before selecting a destination field."""
        match = re.fullmatch(
            r"(.+?)\s+(\S+)\s+(turns?|ticks?)\s+(before|after)\s+([^?]+)\??",
            question.strip(),
            re.IGNORECASE,
        )

        def stop(status="invalid", tokens=0):
            return {"answer": asdict(Answer(status)), "plan": None, "tokens": tokens}

        if not match:
            return stop()
        field, amount, unit, direction, selector = match.groups()
        if re.search(
            r"\b(?:turns?|ticks?|before|after|since|now|current|between|until|today|and|or)\b|[0-9+-]$",
            field,
            re.IGNORECASE,
        ):
            return stop()
        amount = amount.casefold()
        if re.search(
            r"\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million)$",
            field,
            re.IGNORECASE,
        ):
            return stop()
        if amount in _CARDINALS:
            steps = _CARDINALS.index(amount) + 1
        elif re.fullmatch(
            r"[1-9][0-9]{0,17}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5}", amount
        ):
            steps = int(amount.replace(",", ""))
        else:
            return stop()
        if unit.lower().endswith("s") != (steps != 1):
            return stop()
        delta = -steps if direction.casefold() == "before" else steps
        fixed = re.fullmatch(
            r"(?:turn|tick)\s*#?\s*([0-9]{1,18}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5})",
            selector,
            re.IGNORECASE,
        )
        tokens = 0
        details = {}
        if fixed:
            anchor = int(fixed[1].replace(",", ""))
        else:
            if re.search(
                r"\b(?:turns?|ticks?|and|or|between|now|during)\b",
                selector,
                re.IGNORECASE,
            ):
                return stop()
            # Also accept an exact command as a noun, as in "my first drink".
            noun = re.fullmatch(r"(?:my|the) ([\w,]+) (.+)", selector, re.IGNORECASE)
            if noun and noun[2].casefold() in self.actions:
                selector = f"the {noun[1]} time I {noun[2]}"
            plan = self._relative_plan(selector)
            unnumbered = plan.get("unique", False)
            tokens = plan.get("plan_tokens", 0)
            if "status" in plan:
                return stop(tokens=tokens)
            action = plan["concept"]
            rank = plan["occurrence"]
            status = plan.get("succeeded")
            if unnumbered:
                matches = (
                    self.matches([action], "unique")
                    if status is None
                    else self.outcome_matches(action, "unique", status)
                )
                if len(matches) > 1:
                    return stop("ambiguous", tokens)
                hit = matches[0] if matches else None
            elif rank is not None:
                hit = self.ordinal_match(action, rank, status)
            else:
                matches = (
                    self.matches([action], "last")
                    if status is None
                    else self.outcome_matches(action, "last", status)
                )
                hit = matches[-1] if matches else None
            if hit is None:
                return stop("unknown", tokens)
            anchor, pos = hit
            details = {
                "action": action,
                "occurrence": "unique" if unnumbered else rank or "last",
                "anchor_event": pos,
                "succeeded": status,
            }
        turn = anchor + delta
        if not (0 <= anchor < self.indexed and 0 <= turn < self.indexed):
            return stop("unknown", tokens)
        response = self._ask_turn(f"{field} on turn {turn}?", turn, target)
        response["tokens"] += tokens
        response["plan"].update(anchor=anchor, offset=delta, **details)
        if response["answer"]["status"] == "ok":
            response["answer"]["anchor"] = anchor
        return response

    def _ask_turn(self, question, turn, target=None):
        """Bind the turn in the host. The model can select only a field."""
        plan = {"turn": turn, "field": None}

        def result(answer, tokens=0):
            return {"answer": asdict(answer), "plan": plan, "tokens": tokens}

        if not 0 <= turn < self.indexed:
            return result(Answer("unknown"))
        location = re.fullmatch(
            r"(?:what|which) (?:items|objects|things) were (?:lying )?(?:in|at) (?:the )?"
            r"(\w+) (?:on|at) (?:turn|tick)\s*#?\s*[0-9,]+[?.!]?",
            question.strip(),
            re.IGNORECASE,
        )
        if location:
            target = "state.world." + location[1].casefold()
            if target not in self.paths:
                return result(Answer("unknown"))
        path = target
        tokens = 0
        if not path:
            for candidate, phrase in _TURN_FIELDS.items():
                if candidate in self.paths and re.fullmatch(
                    phrase + r" (?:on|at) (?:turn|tick)\s*#?\s*[0-9,]+[?.!]?",
                    question.strip(),
                    re.IGNORECASE,
                ):
                    path = candidate
                    break
        if not path:
            prompt = (
                "Choose the one requested column. Output just its exact name or UNKNOWN if unclear. "
                + _EVENT_FIELDS
                + "\nColumns "
                + dump(sorted(self.paths))
                + "\nQuestion "
                + dump(question)
            )
            raw, tokens = qwen(prompt)
            path = raw.strip().strip('"')
        if path not in self.paths:
            return result(Answer("invalid"), tokens)
        plan["field"] = path
        if path.startswith("state."):
            return result(self.resolve(turn, path, None, None), tokens)
        row = self.game.recall(turn)
        if len(row[1]) != 1:
            return result(Answer("ambiguous" if row[1] else "unknown"), tokens)
        return result(self._resolve_row(row, turn, path, turn, 0), tokens)

    def _inventory_target(self, question, *, exact=False):
        """Return a declared count path, None for other queries, or empty for unknown items."""
        if not self.inventory_items:
            return None
        match = re.fullmatch if exact else re.search
        count = match(
            r"\bhow many (\w+) (?:(?:do|did) I (?:have|carry|hold|own)"
            r"|(?:am|was) I (?:carrying|holding)"
            r"|(?:are|were) in my (?:bag|inventory|pack))\b",
            question,
            re.IGNORECASE,
        )
        if not count:
            return None
        noun = count[1].casefold()
        for path, item in self.inventory_paths.items():
            if noun in (item.casefold(), item.casefold() + "s"):
                return path
        if noun in {"gold", "hp", "health", "points", "items", "things"}:
            return None
        return ""

    def _count_command(self, text, prompt):
        return qwen(prompt)

    def _ask_count(self, question):
        """Bind explicit outcome and time constraints before routing the action."""

        def reject():
            return {"answer": asdict(Answer("invalid")), "plan": None, "tokens": 0}

        text = question.casefold().strip(" \t\n?!.")
        since, through = 0, self.indexed - 1
        number = r"([0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})"
        span = re.search(
            r"\bfrom (?:turn|tick)s? "
            + number
            + r" (?:through|to) (?:(?:turn|tick) )?"
            + number
            + r"$",
            text,
        )
        if not span:
            span = re.search(
                r"\bbetween (?:turn|tick)s? "
                + number
                + r" and (?:(?:turn|tick) )?"
                + number
                + r"$",
                text,
            )
        if span:
            since, through = (int(n.replace(",", "")) for n in span.groups())
            text = text[: span.start()].strip()
        else:
            bound = re.search(
                r"\b(on|before|after|through|since) (?:turn|tick) " + number + r"$",
                text,
            )
            if bound:
                n = int(bound[2].replace(",", ""))
                if bound[1] == "on":
                    since = through = n
                elif bound[1] in ("after", "since"):
                    since = n + int(bound[1] == "after")
                else:
                    through = n - int(bound[1] == "before")
                text = text[: bound.start()].strip()
        filters = {}
        text = text.replace("’", "'")
        # Bind one suffix of each kind, in any order.
        for _ in range(3):
            possession = _POSSESSION.search(text)
            place = _PLACE.search(text)
            vault = _VAULT.search(text)
            if possession:
                noun = possession["item"]
                item = next(
                    (k for k in self.inventory_items if noun in (k, k + "s")), None
                )
                if (
                    item is None
                    or "before_absent" in filters
                    or "before_held" in filters
                ):
                    return reject()
                filters["before_absent" if possession["absent"] else "before_held"] = (
                    item
                )
                text = text[: possession.start()]
            elif place:
                if place[1] not in self.locations or "before_location" in filters:
                    return reject()
                filters["before_location"] = place[1]
                text = text[: place.start()]
            elif vault:
                if "before_vault_open" in filters or "vault" not in self.locations:
                    return reject()
                filters["before_vault_open"] = vault[1] in ("open", "unlocked")
                text = text[: vault.start()]
            else:
                break
        if re.search(r"\b(?:at|in|from|with|holding|carrying|lacking)\b", text):
            return reject()
        if re.search(
            r"\b(?:turns?|ticks?|after|before|since|until|between|through|during|when|while|then|and|or|except|without|never|not|last|first|yesterday|today)\b|[0-9]|n't",
            text,
        ):
            return reject()
        good = re.search(r"\b(?:succeed(?:ed)?|successful(?:ly)?|successes)\b", text)
        bad = re.search(r"\b(?:fail(?:ed|ures)?|unsuccessful(?:ly)?)\b", text)
        if good and bad:
            return reject()
        prompt = (
            "Select exactly one recorded command for this count request. "
            "Ignore frequency and success or failure. Output only the exact command string, "
            "or UNKNOWN for an unsupported command, extra conditions or multiple commands.\nCommands "
            + dump(self.actions)
            + ("\n" + self.command_guide if self.command_guide else "")
            + "\nRequest "
            + dump(text)
        )
        raw, tokens = self._count_command(text, prompt)
        action = raw.strip().strip('"')
        if action not in self.actions:
            return {"answer": asdict(Answer("unknown")), "plan": None, "tokens": tokens}
        plan = {"action": action, "since": since, "through": through, **filters}
        if good or bad:
            plan["succeeded"] = bool(good)
        return {
            "answer": asdict(self.count(**plan)),
            "plan": {"count": plan},
            "tokens": tokens,
        }

    def ask(self, question):
        self.refresh()
        if self.actions and is_count_question(question):
            return self._ask_count(question)
        ordinal = None
        target = self._inventory_target(question)
        if target == "":
            return {"answer": asdict(Answer("unknown")), "plan": None, "tokens": 0}
        if self.actions and re.search(
            r"\b(?:turns?|ticks?)\s+(?:before|after)\b", question, re.IGNORECASE
        ):
            return self._ask_relative(question, target)
        if self.actions:
            turns = re.findall(
                r"\b(?:turn|tick)\s*#?\s*(-?\d+(?:[.,-]\d+)*)\b",
                question,
                re.IGNORECASE,
            )
            ranks = list(_ORDINAL.finditer(question))
            if ranks:
                match = ranks[0]
                ordinal = _rank(match[1])
                if (
                    len(ranks) != 1
                    or turns
                    or ordinal is None
                    or re.search(
                        r"(?:-|\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)\s+)$",
                        question[: match.start()],
                        re.IGNORECASE,
                    )
                ):
                    return {
                        "answer": asdict(Answer("invalid")),
                        "plan": None,
                        "tokens": 0,
                    }
                # Bind the occurrence in the host. Qwen only needs a familiar
                # past-time expression to select the action, field and offset.
                question = question[: match.start()] + "first" + question[match.end() :]
            if turns:
                if (
                    len(turns) != 1
                    or re.search(
                        r"\d\s*(?:to|and|or|vs\.?|[-–—])\s*#?\d",
                        question,
                        re.IGNORECASE,
                    )
                    or not re.fullmatch(
                        r"-?(?:[0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})", turns[0]
                    )
                    or re.search(
                        r"\b(before|after|since|until|through|between|onward|onwards|compare|versus|now|today|current|currently)\b",
                        question,
                        re.IGNORECASE,
                    )
                ):
                    return {
                        "answer": asdict(Answer("invalid")),
                        "plan": None,
                        "tokens": 0,
                    }
                return self._ask_turn(question, int(turns[0].replace(",", "")), target)
            question = re.sub(
                r"\b(?:most recent|latest)\b", "last", question, flags=re.IGNORECASE
            )
            prompt = (
                "Select a database column and an optional action. Return JSON only.\n"
                'Example for a past result {"field":"event.outcome","terms":["drink"],"which":"unique","offset":0}\n'
                'Example for now {"field":"state.player.hp","terms":[],"which":"current","offset":0}\n'
                "For past questions use exactly one action in terms. Choose unique unless first, second or last is specified. "
                "Every event stores its resulting state on that same turn. Use offset 0 for at or after, -1 for immediately before. Only use 1 when explicitly asked for the next turn. "
                + _EVENT_FIELDS
                + "\nColumns "
                + dump(sorted(self.paths))
                + "\nActions "
                + dump(self.actions)
                + "\nQuestion "
                + dump(question)
            )
        else:
            prompt = (
                """Translate a player's memory question to ONE read-only JSON query.
Output just {"field":"state.player.hp","terms":["Ada","inn"],"which":"first","offset":0}.
field: choose the requested value from the schema, never invent facts.
terms: exact identifying names, locations or action words in the referenced event.
All must match. Omit grammar, temporal words and the field being requested.
which: first, last, second, unique (unspecified occurrence), current (present state only, terms=[]).
offset: 0 for state at or after the event or event details, -1 for state immediately before,
1 for state one turn later. No event offset. There are no turn numbers to guess.
Available fields: """
                + dump(sorted(self.paths))
                + "\nQuestion: "
                + dump(question)
            )
        asks_status = self.actions and re.search(
            r"^\s*(?:was|were|did)\b.*\b(?:successful|succeed|work)\s*[?.!]*\s*$",
            question,
            re.IGNORECASE,
        )
        if self.actions and re.search(
            r"\b(?:enter|entered|entering|entry)\b",
            question,
            re.IGNORECASE,
        ):
            prompt += (
                "\nSelect the action attempted. Entering a place means go there. "
                "Unlock means operating the lock. What happened requests event.outcome."
            )

        def valid_query(plan):
            return (
                self.valid_plan(plan)
                and "succeeded" not in plan
                and type(plan["which"]) is str
                and (
                    ordinal is None
                    or " ".join(plan["terms"]).casefold() in self.actions
                )
            )

        plan, tokens = plan_question(question, prompt, qwen, valid_query)
        if plan and ordinal is not None:
            plan["which"] = ordinal
        elif (
            plan
            and self.actions
            and plan["which"] != "current"
            and re.search(
                r"\blast (?:(?:successful|failed|unsuccessful) )?(?:attempt|time|try)\b",
                question.partition("?")[0],
                re.IGNORECASE,
            )
        ):
            plan["which"] = "last"
        if plan and target:
            plan["field"] = target
        if plan and self.actions and plan["which"] != "current":
            if (
                plan["field"] == "event.action"
                and "event.outcome" in self.paths
                and re.match(r"\s*what happened\b", question, re.IGNORECASE)
            ):
                plan["field"] = "event.outcome"
            # An explicit entry into a named destination is a movement.
            # Opening its lock can be a separate event many turns earlier.
            entries = re.findall(
                r"\b(?:enter(?:ed|ing)?|entry into)\s+(?:the\s+)?(\w+)\b",
                question.casefold(),
            )
            if len(entries) == 1 and not re.search(
                r"\bunlock\w*\b", question, re.IGNORECASE
            ):
                move = "go " + entries[0]
                if (
                    move in self.actions
                    and " ".join(plan["terms"]).casefold() == "unlock"
                ):
                    plan["terms"] = [move]
            good = re.search(r"\b(successful|successfully)\b", question, re.IGNORECASE)
            bad = re.search(
                r"\b(failed|unsuccessful|unsuccessfully)\b", question, re.IGNORECASE
            )
            if asks_status and not bad:
                plan["field"] = "event.succeeded"
            elif good and bad:
                plan = None
            elif good or bad:
                plan["succeeded"] = bool(good)

        return {"answer": asdict(self.lookup(plan)), "plan": plan, "tokens": tokens}
