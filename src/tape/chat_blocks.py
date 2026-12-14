"""Experimental read-only HEVC export of indexed transcript blocks."""

import json
import os
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from . import video_chat
from . import video_memory as v
from .campaign import dump
from .video_events import EventDirectory
from .vt_native import LiveEncoder, vt_decode_y10

# Identity, block number, stride, row count, payload length, final directory length.
_HEADER = Struct("<4s16sIHHII")
_LIMIT = 8 << 20
_STRIDES = (64, 256, 1024)


def blocks(rows, stride):
    if stride not in _STRIDES or not len(rows):
        raise ValueError("Invalid transcript stride or empty history")
    directory = EventDirectory()
    stream = os.urandom(16)
    for start in range(0, len(rows), stride):
        raw = []
        for t in range(start, min(start + stride, len(rows))):
            row = rows[t]
            directory.add(t, *row)
            raw.append(dump(row).encode())
        frame = video_chat.pack(raw, limit=_LIMIT)
        if frame is None:
            raise ValueError(
                "Expected ordered transcript rows with one campaign per block"
            )
        index = b""
        if start + stride >= len(rows):
            index = zstd.compress(directory.encode(65535))
        body = (
            _HEADER.pack(
                b"TCB1",
                stream,
                start // stride,
                stride,
                len(raw),
                len(frame),
                len(index),
            )
            + frame
            + index
        )
        yield body + sha256(body).digest()


def parse(data, number, final, expected=None, *, capacity=4096):
    if len(data) < _HEADER.size + 32:
        raise ValueError("Short transcript block")
    magic, stream, k, stride, count, size, nindex = _HEADER.unpack_from(data)
    end = _HEADER.size + size
    stop = end + nindex
    if (
        magic != b"TCB1"
        or k != number
        or stride not in _STRIDES
        or not 1 <= count <= stride
        or (not final and count != stride)
        or final != bool(nindex)
        or (expected is not None and expected != (stream, stride))
        or not 0 <= len(data) - stop - 32 < capacity
        or any(data[stop + 32 :])
        or sha256(data[:stop]).digest() != data[stop : stop + 32]
    ):
        raise ValueError("Invalid transcript block")
    directory = None
    if final:
        encoded = data[end:stop]
        if not 0 < zstd.frame_content_size(encoded) <= _LIMIT:
            raise ValueError("Invalid transcript directory")
        directory = EventDirectory.decode(
            zstd.ZstdDecompressor().decompress(encoded, allow_extra_data=False),
            k * stride + count,
        )
    return (
        (stream, stride),
        video_chat.unpack(data[_HEADER.size : end], count, limit=_LIMIT),
        directory,
    )


# The first sample carries the low bits of "TC" with the top bit flipped.
# Each supported width has a distinct first sample, including legacy 8-bit tiles.
WIDTHS = (5, 6, 7, 8, 10)
_MARKERS = {
    ((int.from_bytes(b"TC", "little") & ((1 << n) - 1)) ^ (1 << (n - 1))) + offset: (
        n,
        offset,
    )
    for n in WIDTHS
    for offset in (0, 512 - (1 << (n - 1)))
}


def _pack(raw, bits):
    if bits == 8:
        return v._tile_luma(raw.reshape(-1, 64, 64))
    dtype = np.uint16 if bits > 8 else np.uint8
    words = np.unpackbits(raw, bitorder="little").reshape(-1, bits)
    values = words @ (1 << np.arange(bits, dtype=dtype))
    return v._tile_luma(values.reshape(-1, 64, 64)) ^ (128 ^ (1 << (bits - 1)))


def _unpack(values):
    bits, offset = _MARKERS.get(int(values[0, 0, 0]), (0, 0))
    if (
        not bits
        or values.max() >= offset + (1 << bits)
        or (offset and values.min() < offset)
    ):
        raise ValueError("Invalid transcript luma")
    if offset:
        values = values - offset
    if bits == 8:
        return v._untile_luma(values.astype(np.uint8)).tobytes(), bits
    raw = v._untile_luma(values) ^ (128 ^ (1 << (bits - 1)))
    binary = (raw.reshape(-1, 1) >> np.arange(bits, dtype=np.uint16)) & 1
    return np.packbits(binary, bitorder="little").tobytes(), bits


def encode(blocks, *, bits=8, centered=False):
    if bits not in WIDTHS:
        raise ValueError("Invalid luma width")
    capacity = 512 * bits
    pending = []
    counts = []
    previous = None
    with closing(LiveEncoder(64, 64, quality=100)) as encoder:

        def drain():
            nonlocal previous
            if not counts:
                return
            pixels = _pack(np.concatenate(pending), bits)
            if centered and bits < 10:
                pixels = pixels.astype(np.uint16) + (512 - (1 << (bits - 1)))
            slices = (
                encoder.encode_luma10(pixels)
                if bits > 8 or centered
                else encoder.encode_luma(pixels)
            )
            actual = vt_decode_y10(
                b"".join(slices), expected_frames=len(pixels), width=64, height=64
            )
            if not np.array_equal(actual, pixels):
                raise ValueError("Non-exact transcript video")
            start = 0
            for count in counts:
                packet = v._join_pictures(slices[start : start + count])
                header = v._parameters(packet)
                yield v._AUD + packet[len(header) :] if header == previous else packet
                previous = header
                start += count
            counts.clear()
            pending.clear()

        for block in blocks:
            count = (len(block) + capacity - 1) // capacity
            if count > 32:
                raise ValueError(
                    "Transcript block needs more than 32 pictures. Use a smaller stride."
                )
            if sum(counts) + count > 32:
                yield from drain()
            pending.append(
                np.frombuffer(block.ljust(capacity * count, b"\0"), np.uint8)
            )
            counts.append(count)
        yield from drain()


class ChatArchive:
    def __init__(self, path):
        self.data = Path(path).read_bytes()
        self.offsets, self.headers = v._index(self.data)
        self.decoded_frames = 0
        self.identity = None
        self.load(len(self.headers) - 1)
        self.size = self.group * self.identity[1] + len(self.cache)

    def load(self, k):
        packet = v._standalone(
            self.data[self.offsets[k] : self.offsets[k + 1]], self.headers[k]
        )
        n = sum(1 for _ in v._SLICE.finditer(packet))
        if not 1 <= n <= 32:
            raise ValueError("Invalid transcript picture count")
        values = vt_decode_y10(packet, expected_frames=n, width=64, height=64)
        self.decoded_frames += n
        data, bits = _unpack(values)
        self.identity, self.cache, index = parse(
            data, k, k == len(self.headers) - 1, self.identity, capacity=bits * 512
        )
        if index is not None:
            self.event_directory = index
        self.group = k

    def __len__(self):
        return self.size

    def __getitem__(self, i):
        if type(i) is not int or not 0 <= i < self.size:
            raise IndexError(i)
        k, pos = divmod(i, self.identity[1])
        if k != self.group:
            self.load(k)
        return json.loads(self.cache[pos])


def export(rows, path, stride=256, *, luma_bits=None):
    from .transcript import messages

    path = Path(path)
    with NamedTemporaryFile(dir=path.parent) as out:
        out.writelines(
            encode(
                blocks(rows, stride),
                bits=8 if luma_bits is None else luma_bits,
                centered=luma_bits is not None,
            )
        )
        out.flush()
        check = ChatArchive(out.name)
        if len(check) != len(rows) or any(
            check[i] != rows[i] for i in range(len(rows))
        ):
            raise ValueError("Transcript export changed history")
        # A crash can leave a valid prefix of a multi-row console message.
        # Do not publish that prefix as a complete conversation.
        for _ in messages(check):
            pass
        os.link(out.name, path)
