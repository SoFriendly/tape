"""Standalone transcript groups. Preserve the original JSON suffixes verbatim."""

import re
from struct import Struct

import zstandard as zstd

_PREFIX = b'[{"campaign":"'
_TURN = b'","turn":'
_LINE = re.compile(rb'\[\{"campaign":"([0-9a-f]{32})","turn":(0|[1-9][0-9]{0,18}),')
_HEAD = Struct("<16sQ")
_PROMPT = b'"role":"prompt","part":0,"parts":1,"text":"'
_SHORT = (
    (b"\1", _PROMPT.replace(b"prompt", b"player")),
    (b"\2", _PROMPT.replace(b"prompt", b"host")),
)
_END = b' > "},[]]'
_LIMIT = 65536


def pack(rows, *, limit=_LIMIT):
    if not rows[0].startswith(_PREFIX) or sum(map(len, rows)) > limit:
        return None
    parts = []
    for row in rows:
        match = _LINE.match(row)
        if not match or b"\0" in row:
            return None
        turn = int(match[2])
        if not parts:
            identity = match[1]
            first = previous = turn
        if identity != match[1] or not 0 <= turn - previous <= 255:
            return None
        suffix = row[match.end() :]
        if not suffix:
            return None
        if suffix == _PROMPT + match[2] + _END:
            suffix = b""
        elif suffix.startswith((b"\1", b"\2")):
            return None
        else:
            for code, header in _SHORT:
                if suffix.startswith(header):
                    suffix = code + suffix[len(header) :]
                    break
        parts.append(bytes([turn - previous]))
        previous = turn
        parts.append(suffix + b"\0")
    raw = _HEAD.pack(bytes.fromhex(identity.decode()), first) + b"".join(parts)
    frame = zstd.ZstdCompressor(level=3, write_checksum=True).compress(raw)
    if unpack(frame, len(rows), limit=limit) != rows:
        raise ValueError("Transcript compression changed rows")
    return frame


def unpack(frame, count, *, limit=_LIMIT):
    try:
        if not _HEAD.size < zstd.frame_content_size(frame) <= limit:
            raise ValueError("Invalid transcript frame size")
        data = zstd.ZstdDecompressor().decompress(frame, allow_extra_data=False)
    except zstd.ZstdError as exc:
        raise ValueError("Invalid transcript frame") from exc
    identity, current = _HEAD.unpack_from(data)
    prefix = _PREFIX + identity.hex().encode() + _TURN
    pos = _HEAD.size
    rows = []
    for _ in range(count):
        end = data.find(b"\0", pos + 1)
        if end < 0:
            raise ValueError("Missing transcript terminator")
        current += data[pos]
        turn = str(current).encode()
        suffix = data[pos + 1 : end] or _PROMPT + turn + _END
        for code, header in _SHORT:
            if suffix.startswith(code):
                suffix = header + suffix[1:]
                break
        rows.append(prefix + turn + b"," + suffix)
        pos = end + 1
    if pos != len(data):
        raise ValueError("Unexpected transcript bytes")
    return rows
