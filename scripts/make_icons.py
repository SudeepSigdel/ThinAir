"""Draw Thinair's icon as icon.svg and the PNG sizes the PWA needs: two peaks in one pale line on
moss green. Standard library only: `python scripts/make_icons.py`.

The line is capsules (thick round-ended segments) on a 512 grid, rendered with signed distances and
3x3 supersampling, then written as RGBA PNGs with zlib. Colours follow the design tokens."""

import struct
import sys
import zlib
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "src" / "thinair" / "web" / "static"
MOSS = (0x2E, 0x5E, 0x45)
PAPER = (0xF4, 0xF3, 0xEA)
RADIUS = 112
WIDTH = 34
POINTS = [(92, 356), (212, 168), (276, 268), (322, 208), (420, 356)]  # the ridge, left to right

_HEX = {
    name: "#{:02x}{:02x}{:02x}".format(*c) for name, c in {"moss": MOSS, "paper": PAPER}.items()
}
_PATH = " L".join(f"{x} {y}" for x, y in POINTS)
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">\n'
    f'  <rect width="512" height="512" rx="{RADIUS}" fill="{_HEX["moss"]}"/>\n'
    f'  <path d="M{_PATH}" fill="none" stroke="{_HEX["paper"]}" stroke-width="{WIDTH}"'
    ' stroke-linecap="round" stroke-linejoin="round"/>\n'
    "</svg>\n"
)


def inside_round_rect(x: float, y: float, size: float, r: float) -> bool:
    cx = min(max(x, r), size - r)
    cy = min(max(y, r), size - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def on_capsule(x: float, y: float, a: tuple, b: tuple) -> bool:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = min(max(((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy), 0.0), 1.0)
    return (x - a[0] - t * dx) ** 2 + (y - a[1] - t * dy) ** 2 <= (WIDTH / 2) ** 2


def colour_at(x: float, y: float) -> tuple:
    ridge = zip(POINTS, POINTS[1:], strict=False)
    return PAPER if any(on_capsule(x, y, a, b) for a, b in ridge) else MOSS


def render(px: int, ss: int = 3) -> bytes:
    scale = 512 / px
    rows = []
    for j in range(px):
        row = bytearray([0])  # PNG filter: none
        for i in range(px):
            acc = [0.0, 0.0, 0.0]
            cover = 0
            for sj in range(ss):
                for si in range(ss):
                    x = (i + (si + 0.5) / ss) * scale
                    y = (j + (sj + 0.5) / ss) * scale
                    if not inside_round_rect(x, y, 512, RADIUS):
                        continue
                    cover += 1
                    colour = colour_at(x, y)
                    for k in range(3):
                        acc[k] += colour[k]
            n = ss * ss
            if cover == 0:
                row += bytes([0, 0, 0, 0])
            else:
                row += bytes(
                    [
                        round(acc[0] / cover),
                        round(acc[1] / cover),
                        round(acc[2] / cover),
                        round(255 * cover / n),
                    ]
                )
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", px, px, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    (STATIC / "icon.svg").write_text(SVG, encoding="utf-8", newline="\n")
    for px in (192, 512):
        (STATIC / f"icon-{px}.png").write_bytes(render(px))
        print(f"wrote icon-{px}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
