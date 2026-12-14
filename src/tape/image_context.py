"""Discover recent tool-returned images in private dialogue without a project inventory."""

from collections import deque
from hashlib import sha256

WINDOW = 300
_FORMATS = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _payload(block, agent):
    if not isinstance(block, dict):
        return None
    if agent == "codex" and block.get("type") == "input_image":
        value = block.get("image_url")
        if not isinstance(value, str) or not value.startswith("data:"):
            return None
        mime, sep, data = value[5:].partition(";base64,")
        if not sep:
            return None
    elif agent == "claude" and block.get("type") == "image":
        source = block.get("source")
        if not isinstance(source, dict) or source.get("type") != "base64":
            return None
        mime, data = source.get("media_type"), source.get("data")
    else:
        return None
    if (
        not isinstance(mime, str)
        or mime not in _FORMATS
        or not isinstance(data, str)
        or not data
        or not data.isascii()
    ):
        return None
    return data


class ImageTrail:
    """Only paired results. Retain at most one requested inline image for local review."""

    def __init__(self, *, request=None, binding=""):
        self.binding = binding
        self.request = request
        self.reset()

    def reset(self):
        self.pending = set()
        self.recent = deque()
        self.last = None
        self.selected = None

    def observe(self, row, agent, line, stamp):
        if self.last is not None and stamp < self.last:
            self.reset()
        self.last = stamp
        while self.recent and stamp - self.recent[0][0] > WINDOW:
            self.recent.popleft()
        if agent == "codex" and row.get("type") == "response_item":
            payload = row.get("payload") or {}
            ident = payload.get("call_id")
            if not isinstance(ident, str) or not ident:
                return
            kind = payload.get("type")
            if kind in ("custom_tool_call", "function_call") and payload.get(
                "name"
            ) in ("exec", "exec_command", "view_image"):
                self.pending.add(ident)
            elif kind in ("custom_tool_call_output", "function_call_output"):
                self._result(ident, payload.get("output"), agent, line, stamp)
        elif agent == "claude" and not row.get("isSidechain") and not row.get("isMeta"):
            blocks = (row.get("message") or {}).get("content")
            if not isinstance(blocks, list):
                return
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if (
                    row.get("type") == "assistant"
                    and block.get("type") == "tool_use"
                    and block.get("name") == "Read"
                ):
                    ident = block.get("id")
                    if isinstance(ident, str) and ident:
                        self.pending.add(ident)
                elif row.get("type") == "user" and block.get("type") == "tool_result":
                    self._result(
                        block.get("tool_use_id"),
                        None if block.get("is_error") else block.get("content"),
                        agent,
                        line,
                        stamp,
                    )

    def _result(self, ident, blocks, agent, line, stamp):
        if not isinstance(ident, str) or ident not in self.pending:
            return
        self.pending.remove(ident)
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if data := _payload(block, agent):
                digest = sha256(data.encode("ascii")).digest()
                self.recent.append((stamp, line, digest))
                if (
                    self.request
                    and len(data) <= 16 * 1024 * 1024
                    and self.request == self.token(line, digest)
                ):
                    self.selected = data

    def token(self, line, digest):
        return sha256(self.binding.encode() + str(line).encode() + digest).hexdigest()

    def previews(self):
        # Keep the most recent occurrence per encoding, ordered by display time.
        seen = set()
        refs = []
        for _, line, digest in reversed(self.recent):
            if digest in seen:
                continue
            seen.add(digest)
            refs.append({"line": line, "id": self.token(line, digest)})
            if len(refs) == 12:
                break
        return refs[::-1]

    def attachments(self, row, agent, line):
        """One visible caption only. Never add a user photo to the tool window."""
        message = row["payload" if agent == "codex" else "message"]
        refs = []
        seen = set()
        for block in message["content"]:
            data = _payload(block, agent)
            if not data or len(data) > 16 * 1024 * 1024:
                continue
            digest = sha256(data.encode("ascii")).digest()
            if digest in seen:
                continue
            seen.add(digest)
            token = self.token(line, b"attachment:" + digest)
            refs.append({"line": line, "id": token, "attached": True})
            if self.request == token:
                self.selected = data
            if len(refs) == 12:
                break
        return refs

    def render(self, attachments=()):
        """Decode a bounded still, dropping metadata and any additional frames."""
        import base64
        from io import BytesIO

        from PIL import Image, ImageOps

        if not self.selected or not any(
            r["id"] == self.request for r in (*self.previews(), *attachments)
        ):
            raise ValueError
        try:
            raw = base64.b64decode(self.selected, validate=True)
            with Image.open(
                BytesIO(raw), formats=["JPEG", "PNG", "GIF", "WEBP"]
            ) as image:
                if image.width * image.height > 16_000_000:
                    raise ValueError
                image.thumbnail((1280, 1280))
                frame = ImageOps.exif_transpose(image).convert("RGB")
                frame.info.clear()
                buf = BytesIO()
                frame.save(buf, format="PNG")
                return buf.getvalue()
        except (
            Image.DecompressionBombError,
            OSError,
            OverflowError,
            SyntaxError,
        ) as exc:
            raise ValueError from exc

    def context(self):
        if not self.recent:
            return None
        lines = sorted({line for _, line, _ in self.recent})
        return {
            "count": len(self.recent),
            "distinct": len({d for _, _, d in self.recent}),
            "lines": lines[-12:],
            "outputs": len(lines),
            "seconds": int(self.last - self.recent[-1][0]),
        }
