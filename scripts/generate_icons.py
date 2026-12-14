"""Generate crisp anti-aliased PNG PWA icons for TraceBox (zero dependencies)."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1] / "frontend" / "icons"

BG = (15, 23, 42, 255)        # #0F172A
BORDER = (51, 65, 85, 255)    # #334155
BRACKET = (71, 85, 105, 255)  # #475569
TRACE = (56, 189, 248, 255)   # #38BDF8
DOT = (16, 185, 129, 255)     # #10B981


def _dist_seg(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rounded_rect_sdf(px: float, py: float, x: float, y: float, w: float, h: float, r: float) -> float:
    cx, cy = x + w / 2.0, y + h / 2.0
    qx = abs(px - cx) - (w / 2.0 - r)
    qy = abs(py - cy) - (h / 2.0 - r)
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _blend(dst: list[float], src: tuple[int, int, int, int], alpha: float) -> None:
    a = max(0.0, min(1.0, alpha)) * (src[3] / 255.0)
    if a <= 0.0:
        return
    inv = 1.0 - a
    out_a = a + dst[3] * inv
    if out_a <= 0.0:
        return
    for i in range(3):
        dst[i] = (src[i] * a + dst[i] * dst[3] * inv) / out_a
    dst[3] = out_a


def _sample_pixel(u: float, v: float, aa: float) -> tuple[int, int, int, int]:
    """Evaluate TraceBox logo in 0..64 coordinate space with smooth AA."""
    col = [0.0, 0.0, 0.0, 0.0]

    # Rounded dark background
    d_bg = _rounded_rect_sdf(u, v, 2.0, 2.0, 60.0, 60.0, 14.0)
    if d_bg < aa:
        _blend(col, BG, 0.5 - d_bg / (2.0 * aa))

    # Border ring
    d_ring = abs(_rounded_rect_sdf(u, v, 3.0, 3.0, 58.0, 58.0, 13.0)) - 1.0
    if d_ring < aa:
        _blend(col, BORDER, 0.5 - d_ring / (2.0 * aa))

    # Corner brackets
    brackets = [
        (14, 22, 14, 14), (14, 14, 22, 14),
        (42, 14, 50, 14), (50, 14, 50, 22),
        (50, 42, 50, 50), (50, 50, 42, 50),
        (22, 50, 14, 50), (14, 50, 14, 42),
    ]
    d_br = min(_dist_seg(u, v, *seg) for seg in brackets) - 1.25
    if d_br < aa:
        _blend(col, BRACKET, 0.5 - d_br / (2.0 * aa))

    # Trace polyline
    pts = [(14, 34), (23, 34), (28, 21), (35, 43), (40, 31), (48, 31)]
    d_tr = min(_dist_seg(u, v, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(len(pts) - 1)) - 1.75
    if d_tr < aa:
        _blend(col, TRACE, 0.5 - d_tr / (2.0 * aa))

    # Terminal emerald dot
    d_dot = math.hypot(u - 49.0, v - 31.0) - 3.5
    if d_dot < aa:
        _blend(col, DOT, 0.5 - d_dot / (2.0 * aa))

    return (
        int(round(col[0])),
        int(round(col[1])),
        int(round(col[2])),
        int(round(col[3] * 255.0)),
    )


def _write_png(path: Path, size: int) -> None:
    aa = 64.0 / size * 0.75
    raw_rows = bytearray()
    for y in range(size):
        raw_rows.append(0)  # filter type 0
        v = (y + 0.5) * 64.0 / size
        for x in range(size):
            u = (x + 0.5) * 64.0 / size
            r, g, b, a = _sample_pixel(u, v, aa)
            raw_rows.extend((r, g, b, a))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw_rows), 9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for filename, size in [
        ("icon-192.png", 192),
        ("icon-512.png", 512),
        ("apple-touch-icon.png", 180),
    ]:
        out = OUT_DIR / filename
        _write_png(out, size)
        print(f"Generated {out.name} ({size}x{size})")


if __name__ == "__main__":
    main()
