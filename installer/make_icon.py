"""Stdlib-only ICO generator for Conductor desktop shortcut icon."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _render_png(size: int) -> bytes:
    raw = bytearray()
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    r_outer = size * 0.44
    r_inner = size * 0.20

    for y in range(size):
        raw.append(0)
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= r_inner:
                raw.extend((255, 255, 255, 255))
            elif dist <= r_outer:
                t = dist / max(r_outer, 1.0)
                r = int(37 + 22 * (1.0 - t))
                g = int(99 + 31 * (1.0 - t))
                b = int(235 + 15 * (1.0 - t))
                raw.extend((r, g, b, 255))
            else:
                raw.extend((0, 0, 0, 0))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def build_ico(output_path: Path) -> Path:
    sizes = [16, 32, 48, 256]
    pngs = [_render_png(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for sz, png_bytes in zip(sizes, pngs):
        w_byte = 0 if sz >= 256 else sz
        entries.extend(
            struct.pack("<BBBBHHII", w_byte, w_byte, 0, 0, 1, 32, len(png_bytes), offset)
        )
        offset += len(png_bytes)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(entries) + b"".join(pngs))
    return output_path


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "conductor.ico"
    build_ico(out)
    print(f"Wrote {out}")
