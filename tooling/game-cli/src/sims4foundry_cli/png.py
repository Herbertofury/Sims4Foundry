"""Bounded validation of the non-interlaced 8-bit PNGs produced by capture.

CRC and decompression validation establish image integrity, not freshness,
nonblank content, correct surface, or any semantic gameplay result.
"""
import hashlib
import os
import stat
import struct
import zlib
from .errors import FoundryError
from .io import plain_path

MAX_BYTES = 128 * 1024 * 1024


def _regular_capture(info):
    return (stat.S_ISREG(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & 0x400))


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _version(info):
    # Compare ctime only across the same stat/fstat API on Windows.
    return _identity(info), info.st_ctime_ns


def _read_capture(path):
    path = plain_path(path)
    before = path.lstat()
    if not _regular_capture(before) or not 57 <= before.st_size <= MAX_BYTES:
        raise FoundryError("capture_invalid", "Capture must be a bounded regular non-reparse file.")

    def capture_open(selected, flags):
        # Prevent a FIFO substituted after lstat from blocking before fstat.
        return os.open(selected, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))

    try:
        with open(path, "rb", opener=capture_open) as stream:
            opened = os.fstat(stream.fileno())
            if not _regular_capture(opened) or _identity(opened) != _identity(before):
                raise FoundryError("capture_changed", "Capture changed before reading the selected image.")
            raw = stream.read(MAX_BYTES + 1)
            if len(raw) != before.st_size or _version(os.fstat(stream.fileno())) != _version(opened):
                raise FoundryError("capture_changed", "Capture changed while reading the selected image.")
        after = path.lstat()
        if not _regular_capture(after) or _version(after) != _version(before):
            raise FoundryError("capture_changed", "Capture changed after reading the selected image.")
    except OSError as exc:
        raise FoundryError("capture_changed", "Capture could not be read as the selected regular file.") from exc
    return raw


def inspect_png_evidence(path):
    # Evidence describes the same selected descriptor and validated bytes.
    # This is not a guarantee against arbitrary hostile filesystem mutation.
    raw = _read_capture(path)
    if len(raw) > MAX_BYTES or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise FoundryError("capture_invalid", "Capture is not a bounded PNG.")
    offset = 8
    image = bytearray()
    shape = None
    ended = False
    palette_seen = False
    data_seen = False
    data_ended = False
    while offset < len(raw):
        if offset + 12 > len(raw):
            raise FoundryError("capture_invalid", "PNG chunk is truncated.")
        size = struct.unpack_from(">I", raw, offset)[0]
        kind = raw[offset+4:offset+8]
        if any(not (65 <= value <= 90 or 97 <= value <= 122) for value in kind):
            raise FoundryError("capture_invalid", "PNG chunk type must contain four ASCII letters.")
        end = offset + size + 12
        if end > len(raw):
            raise FoundryError("capture_invalid", "PNG chunk size exceeds its file.")
        payload = raw[offset+8:offset+8+size]
        crc = struct.unpack_from(">I", raw, offset+8+size)[0]
        if zlib.crc32(kind + payload) & 0xffffffff != crc:
            raise FoundryError("capture_invalid", "PNG chunk CRC does not match.")
        if shape is None and kind != b"IHDR":
            raise FoundryError("capture_invalid", "PNG must begin with IHDR.")
        if data_seen and kind != b"IDAT":
            data_ended = True
        if kind == b"IHDR":
            if shape is not None or size != 13:
                raise FoundryError("capture_invalid", "PNG has an invalid IHDR.")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
            if (not 1 <= width <= 16384 or not 1 <= height <= 16384 or depth != 8 or channels is None
                    or compression != 0 or filtering != 0 or interlace != 0):
                raise FoundryError("capture_invalid", "Unsupported capture PNG pixel format.")
            stride = width * channels + 1
            expected = stride * height
            if expected > MAX_BYTES:
                raise FoundryError("capture_invalid", "Decoded capture exceeds the image bound.")
            shape = width, height, stride, expected
        elif kind == b"PLTE":
            if palette_seen or data_seen or color in (0, 4) or not 3 <= size <= 768 or size % 3:
                raise FoundryError("capture_invalid", "Invalid PNG palette size, format or order.")
            palette_seen = True
        elif kind == b"IDAT":
            if data_ended:
                raise FoundryError("capture_invalid", "PNG image data chunks must be consecutive.")
            data_seen = True
            image.extend(payload)
        elif kind == b"IEND":
            if size or end != len(raw):
                raise FoundryError("capture_invalid", "Invalid PNG end marker/trailing data.")
            ended = True
            break
        elif kind[0] & 32 == 0:
            raise FoundryError("capture_invalid", "Unsupported critical PNG chunk.")
        offset = end
    if not ended or not shape or not image:
        raise FoundryError("capture_invalid", "PNG has no complete image data.")
    width, height, stride, expected = shape
    try:
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(image, expected + 1)
    except zlib.error as exc:
        raise FoundryError("capture_invalid", "PNG data cannot be decompressed.") from exc
    if len(decoded) != expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise FoundryError("capture_invalid", "PNG image data size/end does not match.")
    if any(decoded[row * stride] > 4 for row in range(height)):
        raise FoundryError("capture_invalid", "PNG has an invalid row filter.")
    return {"width": width, "height": height, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest()}


def inspect_png(path):
    evidence = inspect_png_evidence(path)
    return evidence["width"], evidence["height"]
