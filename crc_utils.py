"""CRC32 helpers: force a file's CRC32 to a chosen value by appending 4 bytes."""
from __future__ import annotations

import os
import zlib
from pathlib import Path

_POLY = 0xEDB88320
_CHUNK = 1 << 20


def _make_table():
    table = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ _POLY if c & 1 else c >> 1
        table.append(c)
    return table


_TABLE = _make_table()
_REV = {v >> 24: i for i, v in enumerate(_TABLE)}  # top byte of a table entry -> its index


def file_crc32(path: Path) -> int:
    crc = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_CHUNK)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def forge_suffix(current_crc: int, target_crc: int) -> bytes:
    """4 bytes that, appended to data whose CRC32 is `current_crc`, make the CRC32 equal `target_crc`."""
    state = current_crc ^ 0xFFFFFFFF
    want = target_crc ^ 0xFFFFFFFF
    idx = [0] * 4
    x = want
    for k in (3, 2, 1, 0):  # walk the CRC register backwards
        idx[k] = _REV[x >> 24]
        x = ((x ^ _TABLE[idx[k]]) << 8) & 0xFFFFFFFF
    out = bytearray()
    for k in range(4):  # walk forwards to find the bytes
        b = (state & 0xFF) ^ idx[k]
        out.append(b)
        state = _TABLE[(state ^ b) & 0xFF] ^ (state >> 8)
    if state != want:
        raise ValueError("CRC forging failed")
    return bytes(out)


def write_with_crc(src: Path, dst: Path, target_crc: int) -> bool:
    """Write src to dst. If src's CRC32 differs from target_crc, append 4 bytes so it matches.
    Returns True when bytes were appended. The write is atomic (temp file + replace)."""
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        crc = 0
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                chunk = fi.read(_CHUNK)
                if not chunk:
                    break
                crc = zlib.crc32(chunk, crc)
                fo.write(chunk)
            crc &= 0xFFFFFFFF
            patched = crc != target_crc
            if patched:
                fo.write(forge_suffix(crc, target_crc))
        os.replace(tmp, dst)
        return patched
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
