"""Draw the Speech Auto Mute logo (pure stdlib, no Pillow needed).

Blue rounded square + white microphone + amber "5s" badge --
deliberately unlike Silence!'s orange logo. Writes
speech-auto-mute.png and a .ico wrapping that PNG (256px entry,
which Windows accepts as a Vista+ icon resource).

Run: python make_icon.py
"""

import struct
import zlib

S = 256
BLUE = (29, 78, 216, 255)
WHITE = (255, 255, 255, 255)
AMBER = (245, 158, 11, 255)
DARK = (30, 41, 59, 255)

px = bytearray(S * S * 4)  # transparent


def set_px(x, y, color):
    if 0 <= x < S and 0 <= y < S:
        i = (y * S + x) * 4
        px[i : i + 4] = bytes(color)


def rounded_rect(x0, y0, x1, y1, r, color):
    for y in range(y0, y1):
        for x in range(x0, x1):
            cx = min(max(x, x0 + r), x1 - 1 - r)
            cy = min(max(y, y0 + r), y1 - 1 - r)
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                set_px(x, y, color)


def circle(cx, cy, r, color):
    for y in range(cy - r, cy + r + 1):
        for x in range(cx - r, cx + r + 1):
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                set_px(x, y, color)


def ring(cx, cy, r_out, thickness, color, y_from=None):
    r_in = r_out - thickness
    for y in range(cy - r_out, cy + r_out + 1):
        if y_from is not None and y < y_from:
            continue
        for x in range(cx - r_out, cx + r_out + 1):
            d2 = (x - cx) ** 2 + (y - cy) ** 2
            if r_in * r_in <= d2 <= r_out * r_out:
                set_px(x, y, color)


# Background tile
rounded_rect(8, 8, 248, 248, 52, BLUE)

# Microphone capsule
rounded_rect(96, 36, 160, 158, 32, WHITE)
# Grille slots on the capsule
for gy in (68, 92, 116):
    rounded_rect(110, gy, 146, gy + 9, 4, BLUE)
# Cradle arc under the capsule
ring(128, 112, 80, 13, WHITE, y_from=104)
# Stand + base
rounded_rect(121, 176, 135, 208, 6, WHITE)
rounded_rect(88, 206, 168, 220, 7, WHITE)

# Amber "5s" badge (bottom-right), white rim
circle(190, 190, 50, WHITE)
circle(190, 190, 42, AMBER)

FONT5 = [
    "11111",
    "10000",
    "10000",
    "11110",
    "00001",
    "00001",
    "11110",
]
FONTS = [
    "01110",
    "10001",
    "10000",
    "01110",
    "00001",
    "10001",
    "01110",
]
BLOCK = 5
text_w = len(FONT5[0]) * BLOCK * 2 + BLOCK
tx0 = 190 - text_w // 2
ty0 = 190 - (7 * BLOCK) // 2
for ci, glyph in enumerate((FONT5, FONTS)):
    gx = tx0 + ci * (5 * BLOCK + BLOCK)
    for ry, row in enumerate(glyph):
        for rx, bit in enumerate(row):
            if bit == "1":
                for yy in range(ty0 + ry * BLOCK, ty0 + ry * BLOCK + BLOCK):
                    for xx in range(gx + rx * BLOCK, gx + rx * BLOCK + BLOCK):
                        set_px(xx, yy, DARK)


def write_png(path):
    raw = b"".join(
        b"\x00" + bytes(px[y * S * 4 : (y + 1) * S * 4]) for y in range(S)
    )
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", S, S, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as fh:
        fh.write(png)
    return png


png = write_png("speech-auto-mute.png")
ico = (
    struct.pack("<HHH", 0, 1, 1)
    + struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    + png
)
with open("speech-auto-mute.ico", "wb") as fh:
    fh.write(ico)
print(f"wrote speech-auto-mute.png ({len(png)} bytes) and .ico ({len(ico)} bytes)")
