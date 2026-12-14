"""Opt-in working memory for append-only OpenAI-style text tool histories."""

import json
from copy import deepcopy
from hashlib import sha256


def _results(messages):
    """Require complete tool groups. Never reuse a call ID across groups."""
    seen = set()
    pending = {}
    group = 0
    for index, message in enumerate(messages):
        if message["role"] == "tool":
            key = message.get("tool_call_id")
            if key not in pending or not isinstance(message.get("content"), str):
                raise ValueError("Expected a paired text tool result")
            call = pending.pop(key)
            request = json.dumps(call, sort_keys=True, allow_nan=False).encode()
            yield (
                index,
                group,
                {
                    "tool": call["function"]["name"],
                    "call_id": key,
                    "request_digest": sha256(request).hexdigest(),
                },
            )
            continue
        if pending:
            raise ValueError("Incomplete tool group")
        calls = message.get("tool_calls")
        if calls:
            if message["role"] != "assistant":
                raise ValueError("Only assistant messages can request tools")
            group += 1
            for call in calls:
                key = call["id"]
                name = call["function"]["name"]
                if (
                    not isinstance(key, str)
                    or not key
                    or key in seen
                    or not isinstance(name, str)
                    or not name
                ):
                    raise ValueError("Expected unique call IDs and named functions")
                seen.add(key)
                pending[key] = call
    if pending:
        raise ValueError("Incomplete tool group")


class ToolPager:
    """Prepare a detached prompt from the host's full history using a dedicated Memory.

    A capture records delivery of a tool result. It does not infer command success.
    Only the tool name, ID, call digest and exact output are persisted.
    """

    def __init__(self, memory, *, hot_groups=4, min_chars=4096, epoch_chars=16384):
        if (
            any(type(x) is not int for x in (hot_groups, min_chars, epoch_chars))
            or hot_groups < 0
            or min_chars < 1
            or epoch_chars < 1
        ):
            raise ValueError("Invalid paging thresholds")
        self.memory = memory
        self.hot_groups = hot_groups
        self.min_chars = min_chars
        self.epoch_chars = epoch_chars

    def prepare(self, messages):
        """Capture new results, verify prior identities, then replace cold text in batches."""
        output = deepcopy(messages)
        rows = list(_results(output))
        if len(rows) < len(self.memory):
            raise ValueError(
                "Tool history shortened. Use a separate archive for each branch"
            )
        for turn, (index, _, state) in enumerate(rows):
            text = output[index]["content"]
            if turn == len(self.memory):
                self.memory.record_tool("tool_result", state, text)
            saved, events = self.memory.recall(turn)
            event = events[0]
            if (
                saved != state
                or event["action"] != "tool_result"
                or event["outcome"]["sha256"] != sha256(text.encode()).hexdigest()
            ):
                raise ValueError(f"Tool history diverged at turn {turn}")

        # Re-derive epoch boundaries solely from the immutable tool sequence.
        # New groups cannot alter a prior projection until another batch qualifies.
        cold_through = (rows[-1][1] if rows else 0) - self.hot_groups
        pending = []
        saved_chars = 0
        for turn, (index, group, state) in enumerate(rows):
            if group > cold_through:
                break
            text = output[index]["content"]
            if len(text) < self.min_chars or state["tool"] == "page_read":
                continue
            page = f"p_{turn}"
            stub = f"[TAPE {page} | retrieve with page_read]"
            if len(stub) >= len(text):
                continue
            pending.append((index, page, stub))
            saved_chars += len(text) - len(stub)
            if saved_chars >= self.epoch_chars:
                for pos, page_id, handle in pending:
                    if self.memory.page_read(page_id) != output[pos]["content"]:
                        raise ValueError("Cannot verify saved tool output")
                    output[pos]["content"] = handle
                pending.clear()
                saved_chars = 0
        return output

    @staticmethod
    def fold_repeats(messages, *, tools, min_chars=256):
        """Shorten repeated text from named read tools in a detached model prompt.

        Run after any truncation or paging, with the entire visible history.
        Every call still executes. The first copy stays present in the same turn.
        """
        if (
            not isinstance(tools, (set, frozenset))
            or any(not isinstance(name, str) or not name for name in tools)
            or type(min_chars) is not int
            or min_chars < 1
        ):
            raise ValueError("Expected a set of read tool names and a positive length")
        output = deepcopy(messages)
        seen = {}
        start = number = 0
        for index, _, state in _results(output):
            if any(output[i]["role"] != "assistant" for i in range(start, index)):
                seen.clear()
                number = 0
            start = index + 1
            number += 1
            name = state["tool"]
            text = output[index]["content"]
            if name not in tools or name == "page_read" or len(text) < min_chars:
                continue
            first = seen.setdefault((name, text), number)
            if first != number:
                stub = f"[TAPE: exact same output as tool result {first} in this turn.]"
                if len(stub) < len(text):
                    output[index]["content"] = stub
        return output
