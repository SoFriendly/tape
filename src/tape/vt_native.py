"""Optional native Apple Silicon VideoToolbox backend via ctypes.

Compiles the VideoToolbox and column sources lazily into `native/libslot_vt.dylib` on macOS
if not already built, eliminating ffmpeg subprocess startup, OS pipe copies, and
50% wasted neutral UV chroma bytes while producing/decoding 100% standard Annex-B
HEVC Main10 bitstreams.
"""

from __future__ import annotations

import ctypes
import platform
import shutil
import subprocess
from pathlib import Path
from threading import Lock

import numpy as np

_NATIVE_DIR = Path(__file__).resolve().parent / "native"
_SOURCES = (_NATIVE_DIR / "_vt_native.mm", _NATIVE_DIR / "_columns.mm")
_DYLIB_PATH = _NATIVE_DIR / "libslot_vt.dylib"

_LIB_CACHE: ctypes.CDLL | None = None
_LIB_CHECKED: bool = False
_LIB_LOCK = Lock()


def build_native_videotoolbox(*, force: bool = False) -> Path | None:
    """Compile the native sources on macOS if Xcode/clang++ is available."""
    if platform.system() != "Darwin" or not all(src.exists() for src in _SOURCES):
        return None
    if (
        _DYLIB_PATH.exists()
        and not force
        and _DYLIB_PATH.stat().st_mtime >= max(src.stat().st_mtime for src in _SOURCES)
    ):
        return _DYLIB_PATH

    cxx = shutil.which("clang++")
    if cxx is None:
        return None

    cmd = [
        cxx,
        "-std=c++20",
        "-O3",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fobjc-arc",
        "-shared",
        "-fPIC",
        *map(str, _SOURCES),
        "-framework",
        "Foundation",
        "-framework",
        "VideoToolbox",
        "-framework",
        "CoreMedia",
        "-framework",
        "CoreVideo",
        "-o",
        str(_DYLIB_PATH),
    ]
    res = subprocess.run(cmd, capture_output=True, check=False)
    if res.returncode != 0 or not _DYLIB_PATH.exists():
        return None
    return _DYLIB_PATH


def _load_lib() -> ctypes.CDLL | None:
    # Concurrent frame packers must wait until every binding is initialized.
    with _LIB_LOCK:
        return _load_locked()


def _load_locked() -> ctypes.CDLL | None:
    global _LIB_CACHE, _LIB_CHECKED
    if _LIB_CHECKED:
        return _LIB_CACHE
    _LIB_CHECKED = True
    dylib = build_native_videotoolbox()
    if dylib is None:
        return None
    try:
        lib = ctypes.CDLL(str(dylib))
        lib.slot_vt_encode_y10.argtypes = [
            ctypes.POINTER(ctypes.c_uint16),
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_float,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.slot_vt_encode_y10.restype = ctypes.c_int

        lib.slot_vt_decode_y10.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint16),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.slot_vt_decode_y10.restype = ctypes.c_int
        args = list(lib.slot_vt_decode_y10.argtypes)
        args[5] = ctypes.POINTER(ctypes.c_uint8)
        lib.slot_vt_decode_labels.argtypes = args
        lib.slot_vt_decode_labels.restype = ctypes.c_int
        lib.tape_decode_grid.argtypes = args
        lib.tape_decode_grid.restype = ctypes.c_int

        lib.tape_encode_color.argtypes = lib.slot_vt_encode_y10.argtypes
        lib.tape_encode_color.restype = ctypes.c_int
        lib.tape_decode_color.argtypes = lib.slot_vt_decode_y10.argtypes
        lib.tape_decode_color.restype = ctypes.c_int
        lib.tape_decode_color_at.argtypes = [*lib.tape_decode_color.argtypes, ctypes.c_uint32]
        lib.tape_decode_color_at.restype = ctypes.c_int
        lib.tape_live_open.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_float]
        lib.tape_live_open.restype = ctypes.c_void_p
        lib.tape_live_push.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint16),
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.tape_live_push.restype = ctypes.c_int
        args = list(lib.tape_live_push.argtypes)
        args[1] = ctypes.POINTER(ctypes.c_uint8)
        lib.tape_live_grid.argtypes = args
        lib.tape_live_grid.restype = ctypes.c_int
        lib.tape_live_luma.argtypes = lib.tape_live_push.argtypes
        lib.tape_live_luma.restype = ctypes.c_int
        lib.tape_live_tiles.argtypes = args
        lib.tape_live_tiles.restype = ctypes.c_int
        lib.tape_live_batches.argtypes = [ctypes.c_void_p]
        lib.tape_live_batches.restype = ctypes.c_uint64
        lib.tape_live_close.argtypes = [ctypes.c_void_p]
        lib.tape_live_close.restype = None
        lib.slot_vt_free.argtypes = [ctypes.c_void_p]
        lib.slot_vt_free.restype = None
        lib.tape_pack_ycbcr.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint16),
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        lib.tape_pack_ycbcr.restype = None
        lib.tape_pack_columns.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        lib.tape_pack_columns.restype = ctypes.c_int
        _LIB_CACHE = lib
    except OSError:
        _LIB_CACHE = None
    return _LIB_CACHE


def native_videotoolbox_available() -> bool:
    return _load_lib() is not None


def vt_encode_y10(
    y_frames: np.ndarray,
    *,
    quality: int,
    keyframe_flags: np.ndarray | None = None,
) -> bytes:
    """Encode `(N, H, W)` uint16 [0..1023] luma frames to standard Annex-B HEVC Main10."""
    return _encode(y_frames, quality, keyframe_flags, False)


def vt_encode_color(frames, *, quality):
    """Full-range unshifted Main10, each frame containing Y then interleaved UV."""
    return _encode(frames, quality, np.zeros(len(frames), dtype=np.uint8), True)


def _encode(y_frames, quality, keyframe_flags, color):
    lib = _load_lib()
    if lib is None:
        raise RuntimeError("Native VideoToolbox library is not available")
    arr = np.ascontiguousarray(y_frames, dtype="<u2")
    if arr.ndim != 3:
        raise ValueError(f"Expected 3D (N, H, W) array, got {arr.shape}")
    n_frames, height, width = arr.shape
    if color:
        if height % 3 or width % 2:
            raise ValueError("Expected even 4:2:0 dimensions")
        height = height // 3 * 2
    kf_ptr = None
    kf_arr = None
    if keyframe_flags is not None:
        kf_arr = np.ascontiguousarray(keyframe_flags, dtype=np.uint8)
        if kf_arr.shape != (n_frames,):
            raise ValueError(f"keyframe_flags shape {kf_arr.shape} != ({n_frames},)")
        kf_ptr = kf_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8))

    out_ptr = ctypes.c_void_p()
    out_len = ctypes.c_size_t()
    q_norm = max(0.05, min(1.0, float(quality) / 100.0))
    encode = lib.tape_encode_color if color else lib.slot_vt_encode_y10
    rc = encode(
        arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint16)),
        n_frames,
        width,
        height,
        ctypes.c_float(q_norm),
        kf_ptr,
        ctypes.byref(out_ptr),
        ctypes.byref(out_len),
    )
    if rc != 0:
        raise RuntimeError(f"Native VideoToolbox encode failed (status={rc})")
    try:
        return ctypes.string_at(out_ptr.value, out_len.value)
    finally:
        lib.slot_vt_free(out_ptr)


def pack_columns(rows, limit, base):
    """Return a padded body, None for overflow, or NotImplemented without the shim."""
    lib = _load_lib()
    if lib is None:
        return NotImplemented
    data = b"\0".join((*rows, *base, b""))
    out = ctypes.create_string_buffer(limit)
    status = lib.tape_pack_columns(data, len(data), len(rows), len(base), out, limit)
    if status < 0:
        raise ValueError("Invalid column input or native packing failure")
    return out.raw if status else None


def vt_decode_y10(
    annexb: bytes, *, expected_frames: int, width: int, height: int
) -> np.ndarray:
    """Decode standard Annex-B HEVC Main10 bitstream directly into `(N, H, W)` uint16 [0..1023]."""
    return _decode_frames(annexb, expected_frames, width, height, False)


def vt_decode_labels(
    annexb: bytes, *, expected_frames: int, width: int, height: int
) -> np.ndarray:
    """Decode directly to uint8 labels, rounding each 10-bit sample divided by 128."""
    return _decode_frames(annexb, expected_frames, width, height, True)


def vt_decode_grid(annexb, *, expected_frames, width, height):
    """Round four-level luma steps to bytes with saturation."""
    return _decode_frames(annexb, expected_frames, width, height, True, grid=True)


def vt_decode_color(annexb, *, expected_frames, width, height):
    return _decode_frames(annexb, expected_frames, width, height, False, True)


def vt_decode_color_at(annexb, *, expected_frames, width, height, position):
    """Read one picture from an independently decodable TAPE clip."""
    if (type(position) is not int or type(expected_frames) is not int
            or not 0 <= position < expected_frames <= 0xFFFFFFFF):
        raise ValueError("Invalid picture position")
    return _decode_frames(
        annexb, expected_frames, width, height, False, True, position=position
    )[0]


def _decode_frames(
    annexb, expected_frames, width, height, labels, color=False, grid=False, position=None
):
    lib = _load_lib()
    if lib is None:
        raise RuntimeError("Native VideoToolbox library is not available")
    decode = lib.slot_vt_decode_labels if labels else lib.slot_vt_decode_y10
    if grid:
        decode = lib.tape_decode_grid
    if color:
        decode = lib.tape_decode_color if position is None else lib.tape_decode_color_at
    count = expected_frames if position is None else 1
    sample = ctypes.c_uint8 if labels else ctypes.c_uint16
    src = np.frombuffer(annexb, dtype=np.uint8)
    out = np.empty(
        (count, height * 3 // 2 if color else height, width),
        dtype="u1" if labels else "<u2",
    )
    decoded = ctypes.c_uint32(0)
    rc = decode(
        src.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        len(annexb),
        expected_frames,
        width,
        height,
        out.ctypes.data_as(ctypes.POINTER(sample)),
        ctypes.byref(decoded),
        *(() if position is None else (position,)),
    )
    if rc != 0 or decoded.value != count:
        raise RuntimeError(
            f"Native VideoToolbox decode failed (status={rc}, decoded={decoded.value}/{count})"
        )
    return out


class LiveEncoder:
    """One hardware session. All calls must be serialized by its owner."""

    def __init__(self, width, height, quality=75):
        self.lib = _load_lib()
        if self.lib is None:
            raise RuntimeError("VideoToolbox unavailable")
        if (
            not 1 <= quality <= 100
            or not 64 <= width <= 8192
            or not 64 <= height <= 8192
            or width % 2
            or height % 2
        ):
            raise ValueError("Invalid encoder dimensions or quality")
        self.width, self.height = width, height
        self.handle = self.lib.tape_live_open(width, height, quality / 100)
        if not self.handle:
            raise RuntimeError("Could not create hardware encoder session")

    def encode(self, frames):
        return self._encode(frames, False)

    def encode_grid(self, frames):
        if np.asarray(frames).dtype != np.uint8:
            raise ValueError("Expected uint8 grids")
        return self._encode(frames, True)

    def encode_tiles(self, frames):
        """Submit up to 32 independent grid images with a single hardware drain."""
        return self._tiles(frames, self.lib.tape_live_tiles, ctypes.c_uint8)

    def encode_luma(self, frames):
        """Store each byte directly in the low eight bits of 10-bit luma."""
        return self._tiles(frames, self.lib.tape_live_luma, ctypes.c_uint16)

    def encode_luma10(self, frames):
        """Submit up to 32 independent 10-bit luma pictures without scaling."""
        return self._tiles(frames, self.lib.tape_live_luma, ctypes.c_uint16, np.uint16)

    def _tiles(self, frames, push, sample, dtype=np.uint8):
        if not self.handle:
            raise RuntimeError("Encoder closed")
        arr = np.ascontiguousarray(frames)
        if (
            arr.ndim != 3
            or arr.dtype != dtype
            or not 1 <= len(arr) <= 32
            or arr.shape[1:] != (self.height, self.width)
        ):
            raise ValueError(f"Expected one to 32 {np.dtype(dtype)} tiles matching the encoder")
        if dtype == np.uint16 and arr.max() > 1023:
            raise ValueError("Luma exceeds 10 bits")
        lengths = (ctypes.c_size_t * len(arr))()
        out = ctypes.c_void_p()
        arr = arr.astype(sample, copy=False)
        status = push(
            self.handle,
            arr.ctypes.data_as(ctypes.POINTER(sample)),
            len(arr),
            self.width,
            self.height,
            ctypes.byref(out),
            lengths,
        )
        if status:
            raise RuntimeError(f"Tile encode failed ({status})")
        try:
            offset = 0
            tiles = []
            for size in lengths:
                tiles.append(ctypes.string_at(out.value + offset, size))
                offset += size
            return tiles
        finally:
            self.lib.slot_vt_free(out)

    def _encode(self, frames, grid):
        if not self.handle:
            raise RuntimeError("Encoder closed")
        arr = np.ascontiguousarray(frames, dtype=np.uint8 if grid else "<u2")
        if (
            arr.ndim != 3
            or not 1 <= len(arr) <= 64
            or arr.shape[1:]
            != (self.height if grid else self.height * 3 // 2, self.width)
        ):
            raise ValueError("Wrong shape for live encoder")
        out = ctypes.c_void_p()
        size = ctypes.c_size_t()
        push = self.lib.tape_live_grid if grid else self.lib.tape_live_push
        status = push(
            self.handle,
            arr.ctypes.data_as(
                ctypes.POINTER(ctypes.c_uint8 if grid else ctypes.c_uint16)
            ),
            len(arr),
            self.width,
            self.height,
            ctypes.byref(out),
            ctypes.byref(size),
        )
        if status:
            raise RuntimeError(f"Live encode failed ({status})")
        try:
            return ctypes.string_at(out, size.value)
        finally:
            self.lib.slot_vt_free(out)

    @property
    def batches(self):
        return self.lib.tape_live_batches(self.handle)

    def close(self):
        if self.handle:
            self.lib.tape_live_close(self.handle)
            self.handle = None


def pack_ycbcr(raw: bytes, target: np.ndarray):
    """Pack interleaved Pillow YCbCr bytes into a writable 10-bit frame."""
    if (
        not isinstance(target, np.ndarray)
        or target.dtype != np.uint16
        or target.ndim != 2
        or not target.flags.carray
    ):
        raise ValueError("Expected contiguous, writable uint16 frame")
    rows, w = target.shape
    h = rows // 3 * 2
    if (
        rows % 3
        or w % 2
        or not 2 <= w <= 8192
        or not 2 <= h <= 8192
        or type(raw) is not bytes
        or len(raw) != 3 * w * h
    ):
        raise ValueError("Invalid YCbCr frame dimensions")
    lib = _load_lib()
    if lib is None:
        raise RuntimeError("VideoToolbox unavailable")
    lib.tape_pack_ycbcr(
        raw, target.ctypes.data_as(ctypes.POINTER(ctypes.c_uint16)), w, h
    )
