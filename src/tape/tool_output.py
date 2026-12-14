"""Bounded views over an exact UTF-8 tool result."""


def excerpt(text, mode, query, start_line, max_chars, start_char):
    if not 1 <= max_chars <= 16384 or start_line < 1 or start_char < 0:
        raise ValueError(
            "Expected a positive line, nonnegative offset and 1–16384 characters"
        )
    if mode == "grep":
        if not query:
            raise ValueError("Supply a nonempty literal search string")
    elif query is not None or mode not in ("lines", "head_tail"):
        raise ValueError("Use query only with grep")
    if mode == "head_tail":
        if start_line != 1 or start_char:
            raise ValueError("Use lines for pagination")
        if len(text) <= max_chars:
            return {"head": text, "tail": "", "omitted_chars": 0}
        split = (max_chars + 1) // 2
        return {
            "head": text[:split],
            "tail": text[len(text) - max_chars + split :],
            "omitted_chars": len(text) - max_chars,
        }
    lines = text.splitlines(keepends=True)
    if start_char and (
        start_line > len(lines) or start_char >= len(lines[start_line - 1])
    ):
        raise ValueError("Invalid continuation offset")
    result = []
    remaining = max_chars
    for index in range(start_line - 1, len(lines)):
        line = lines[index]
        if query and query not in line:
            continue
        offset = start_char if index == start_line - 1 else 0
        if not remaining or len(result) >= 100:
            return {"lines": result, "next_line": index + 1, "next_char": offset}
        chunk = line[offset : offset + remaining]
        result.append({"line": index + 1, "text": chunk})
        remaining -= len(chunk)
        if offset + len(chunk) < len(line):
            return {
                "lines": result,
                "next_line": index + 1,
                "next_char": offset + len(chunk),
            }
    return {"lines": result, "next_line": None, "next_char": None}
