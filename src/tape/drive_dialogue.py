"""Visible conversation fields for opted-in live streams. Never serialize a provider envelope."""

import json

from . import antigravity, transcripts


def _call(call):
    if not isinstance(call, dict):
        return ""
    if isinstance(call.get("function"), dict):
        call = call["function"]
    name = call.get("name")
    if not isinstance(name, str):
        return ""
    return transcripts.stringify(
        {k: call[k] for k in ("name", "input", "arguments", "args") if k in call}
    )


def _parts(parts):
    if isinstance(parts, str):
        return parts
    if isinstance(parts, list):
        return "\n".join(filter(None, (_parts(part) for part in parts)))
    if not isinstance(parts, dict):
        return ""
    kind = parts.get("type")
    if kind in ("text", "input_text", "output_text"):
        text = parts.get("text")
        return text if isinstance(text, str) else ""
    if kind == "tool_result":
        return _parts(parts.get("content"))
    if kind == "tool_use":
        return _call(parts)
    if kind == "tool" and isinstance(parts.get("state"), dict):
        state = parts["state"]
        call = _call({"name": parts.get("tool"), "input": state.get("input")})
        return "\n".join(filter(None, (call, _parts(state.get("output")))))
    return ""


def _with_calls(text, calls):
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return text
    if not isinstance(calls, list):
        return text
    return "\n".join(filter(None, (text, *map(_call, calls))))


def dialogue(item):
    provider = item["agent"]
    raw = item["original"]
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        return ""
    if provider == "codex":
        body = raw.get("payload")
        if not isinstance(body, dict):
            return ""
        if body.get("type") in ("function_call", "custom_tool_call"):
            return _call(body)
        return _parts(body.get("content", body.get("output")))
    if provider == "claude":
        message = raw.get("message")
        return _parts(message.get("content")) if isinstance(message, dict) else ""
    if provider in antigravity.ROOTS:
        if raw.get("truncated_fields"):
            return ""
        kind = raw.get("type")
        if kind == "USER_INPUT":
            if raw.get("source") not in (None, "USER_EXPLICIT"):
                return ""
            text = _parts(raw.get("content"))
            if "<USER_REQUEST>" in text or "<ADDITIONAL_METADATA>" in text:
                return antigravity._request(raw) or ""
            return text
        if kind == "PLANNER_RESPONSE":
            return _with_calls(_parts(raw.get("content")), raw.get("tool_calls"))
        if kind in (
            "RUN_COMMAND",
            "TOOL_RESULT",
            "VIEW_FILE",
            "GREP_SEARCH",
            "LIST_DIR",
        ):
            return _parts(raw.get("content"))
        return ""
    if provider == "hermes":
        return _with_calls(_parts(raw.get("content")), raw.get("tool_calls"))
    if provider == "opencode":
        if "message" not in raw:
            return _parts(json.loads(raw["data"]))
        meta = json.loads(raw["message"]["data"])
        return _parts(
            [meta.get("text"), *(json.loads(p["data"]) for p in raw["parts"])]
        )
    return ""
