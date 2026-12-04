#!/usr/bin/env python3
"""Generate custom Android Adaptive + Legacy launcher icons for XIAO HID Controller.

Design:
- Dark tech gradient background with soft cyan center glow.
- Triangle vertices: Top = Router, Bottom-Left = PC/Laptop, Bottom-Right = Smartphone.
- Luminous dashed lines connecting the three nodes pairwise + subtle radial links to center.
- Center hub: ESP32-S3 Plus chip with metallic pins and bold 'S3+' emblem.
"""

from __future__ import annotations

import math
import pathlib

from PIL import Image, ImageDraw, ImageFilter, ImageFont

APP_DIR = pathlib.Path(__file__).resolve().parent.parent
RES_DIR = APP_DIR / "app" / "src" / "main" / "res"

SCALE = 2
BASE = 1024
CANVAS = BASE * SCALE  # 2048x2048 supersampled canvas -> LANCZOS downsample to 1024


def load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/calibrib.ttf",
        "C:/Windows/Fonts/consolab.ttf",
    ]
    for path in candidates:
        if pathlib.Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    p1: tuple[float, float],
    p2: tuple[float, float],
    color: tuple[int, int, int, int],
    width: int,
    dash: float = 28.0,
    gap: float = 22.0,
) -> None:
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = x2 - x1, y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 1:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        end = min(dist, pos + dash)
        draw.line(
            (x1 + ux * pos, y1 + uy * pos, x1 + ux * end, y1 + uy * end),
            fill=color,
            width=width,
        )
        pos += dash + gap


def draw_background(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (10, 18, 36, 255))
    draw = ImageDraw.Draw(img)
    # Subtle diagonal gradient
    for y in range(size):
        t = y / (size - 1)
        r = int(9 + (20 - 9) * t)
        g = int(17 + (42 - 17) * t)
        b = int(35 + (78 - 35) * t)
        draw.line((0, y, size, y), fill=(r, g, b, 255))

    # Soft cyan radial glow in center
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx, cy = size // 2, size // 2
    for radius, alpha in [(int(size * 0.42), 38), (int(size * 0.28), 55), (int(size * 0.16), 70)]:
        gdraw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            fill=(14, 165, 233, alpha),
        )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(size * 0.08)))
    return Image.alpha_composite(img, glow)


def draw_router_node(draw: ImageDraw.ImageDraw, cx: int, cy: int, s: int) -> None:
    color = (56, 189, 248, 255)  # Cyan #38BDF8
    # Router body
    bw, bh = int(42 * s), int(18 * s)
    by = cy + int(14 * s)
    draw.rounded_rectangle((cx - bw, by - bh, cx + bw, by + bh), radius=6 * s, outline=color, width=5 * s, fill=(15, 23, 42, 220))
    # Antennas
    draw.line((cx - 24 * s, by - bh, cx - 28 * s, by - bh - 24 * s), fill=color, width=5 * s)
    draw.line((cx + 24 * s, by - bh, cx + 28 * s, by - bh - 24 * s), fill=color, width=5 * s)
    # Status LEDs on router
    for ox in (-20, 0, 20):
        draw.ellipse((cx + (ox - 3) * s, by - 3 * s, cx + (ox + 3) * s, by + 3 * s), fill=color)
    # Wi-Fi arcs above center
    arc_cy = cy - int(6 * s)
    for r in (16 * s, 28 * s):
        draw.arc((cx - r, arc_cy - r, cx + r, arc_cy + r), start=220, end=320, fill=color, width=4 * s)


def draw_pc_node(draw: ImageDraw.ImageDraw, cx: int, cy: int, s: int) -> None:
    color = (96, 165, 250, 255)  # Blue #60A5FA
    # Laptop screen
    sw, sh = int(34 * s), int(23 * s)
    sy = cy - int(6 * s)
    draw.rounded_rectangle((cx - sw, sy - sh, cx + sw, sy + sh), radius=5 * s, outline=color, width=5 * s, fill=(15, 23, 42, 220))
    # Keyboard base
    bw = int(44 * s)
    by = sy + sh + int(4 * s)
    draw.rounded_rectangle((cx - bw, by, cx + bw, by + int(10 * s)), radius=4 * s, fill=color)


def draw_phone_node(draw: ImageDraw.ImageDraw, cx: int, cy: int, s: int) -> None:
    color = (52, 211, 153, 255)  # Emerald #34D399
    pw, ph = int(22 * s), int(36 * s)
    draw.rounded_rectangle((cx - pw, cy - ph, cx + pw, cy + ph), radius=7 * s, outline=color, width=5 * s, fill=(15, 23, 42, 220))
    # Speaker notch & home indicator
    draw.line((cx - 7 * s, cy - ph + 8 * s, cx + 7 * s, cy - ph + 8 * s), fill=color, width=3 * s)
    draw.line((cx - 8 * s, cy + ph - 8 * s, cx + 8 * s, cy + ph - 8 * s), fill=color, width=4 * s)


def draw_badge(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    ring_color: tuple[int, int, int, int],
    s: int,
) -> None:
    # Subtle outer halo
    draw.ellipse((cx - radius - 4 * s, cy - radius - 4 * s, cx + radius + 4 * s, cy + radius + 4 * s),
                 fill=(ring_color[0], ring_color[1], ring_color[2], 45))
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                 fill=(15, 23, 42, 245), outline=ring_color, width=5 * s)


def draw_center_chip(draw: ImageDraw.ImageDraw, cx: int, cy: int, s: int) -> None:
    chip_half = int(68 * s)
    pin_len = int(18 * s)
    pin_w = int(6 * s)
    pin_color = (250, 204, 21, 255)  # Warm gold pins
    # 5 pins per side
    for idx in (-2, -1, 0, 1, 2):
        off = idx * int(22 * s)
        # Top & Bottom
        draw.rounded_rectangle((cx + off - pin_w // 2, cy - chip_half - pin_len, cx + off + pin_w // 2, cy - chip_half + 2 * s), radius=2 * s, fill=pin_color)
        draw.rounded_rectangle((cx + off - pin_w // 2, cy + chip_half - 2 * s, cx + off + pin_w // 2, cy + chip_half + pin_len), radius=2 * s, fill=pin_color)
        # Left & Right
        draw.rounded_rectangle((cx - chip_half - pin_len, cy + off - pin_w // 2, cx - chip_half + 2 * s, cy + off + pin_w // 2), radius=2 * s, fill=pin_color)
        draw.rounded_rectangle((cx + chip_half - 2 * s, cy + off - pin_w // 2, cx + chip_half + pin_len, cy + off + pin_w // 2), radius=2 * s, fill=pin_color)

    # Glow around chip
    draw.rounded_rectangle((cx - chip_half - 5 * s, cy - chip_half - 5 * s, cx + chip_half + 5 * s, cy + chip_half + 5 * s),
                           radius=18 * s, fill=(56, 189, 248, 55))
    # Main IC body
    draw.rounded_rectangle((cx - chip_half, cy - chip_half, cx + chip_half, cy + chip_half),
                           radius=14 * s, fill=(19, 32, 58, 255), outline=(56, 189, 248, 255), width=6 * s)
    # Inner metallic bezel
    inner = chip_half - int(12 * s)
    draw.rounded_rectangle((cx - inner, cy - inner, cx + inner, cy + inner),
                           radius=8 * s, outline=(148, 163, 184, 140), width=2 * s)

    font = load_bold_font(54 * s)
    bbox = draw.textbbox((0, 0), "S3+", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), "S3+", font=font, fill=(248, 250, 252, 255))


def draw_foreground(size: int) -> Image.Image:
    s = size // BASE
    fg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(fg)

    # Triangle coordinates strictly inside Adaptive Icon safe zone (center 512,512)
    top = (512 * s, 272 * s)
    left = (296 * s, 646 * s)
    right = (728 * s, 646 * s)
    hub = (512 * s, 514 * s)

    # Pairwise luminous dashed links forming the triangle
    dash_col = (125, 211, 252, 235)
    draw_dashed_line(draw, top, left, dash_col, width=7 * s, dash=22 * s, gap=16 * s)
    draw_dashed_line(draw, top, right, dash_col, width=7 * s, dash=22 * s, gap=16 * s)
    draw_dashed_line(draw, left, right, dash_col, width=7 * s, dash=22 * s, gap=16 * s)

    # Subtle radial dashed links from each vertex to center ESP32-S3+ chip
    rad_col = (56, 189, 248, 155)
    draw_dashed_line(draw, top, hub, rad_col, width=5 * s, dash=14 * s, gap=14 * s)
    draw_dashed_line(draw, left, hub, rad_col, width=5 * s, dash=14 * s, gap=14 * s)
    draw_dashed_line(draw, right, hub, rad_col, width=5 * s, dash=14 * s, gap=14 * s)

    # Vertex badges
    badge_r = 70 * s
    draw_badge(draw, top[0], top[1], badge_r, (56, 189, 248, 255), s)
    draw_router_node(draw, top[0], top[1], s)

    draw_badge(draw, left[0], left[1], badge_r, (96, 165, 250, 255), s)
    draw_pc_node(draw, left[0], left[1], s)

    draw_badge(draw, right[0], right[1], badge_r, (52, 211, 153, 255), s)
    draw_phone_node(draw, right[0], right[1], s)

    # Center ESP32-S3 Plus chip
    draw_center_chip(draw, hub[0], hub[1], s)
    return fg


def make_round_mask(size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse((0, 0, size - 1, size - 1), fill=255)
    return mask


def make_rounded_rect_mask(size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    r = int(size * 0.22)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=r, fill=255)
    return mask


def main() -> None:
    bg_hi = draw_background(CANVAS)
    fg_hi = draw_foreground(CANVAS)

    bg_1024 = bg_hi.resize((1024, 1024), Image.Resampling.LANCZOS)
    fg_1024 = fg_hi.resize((1024, 1024), Image.Resampling.LANCZOS)

    nodpi_dir = RES_DIR / "drawable-nodpi"
    nodpi_dir.mkdir(parents=True, exist_ok=True)
    bg_1024.save(nodpi_dir / "ic_launcher_bg.png")
    fg_1024.save(nodpi_dir / "ic_launcher_fg.png")

    # Adaptive icon XMLs live in mipmap-anydpi-v26
    anydpi_dir = RES_DIR / "mipmap-anydpi-v26"
    anydpi_dir.mkdir(parents=True, exist_ok=True)
    adaptive_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@drawable/ic_launcher_bg" />\n'
        '    <foreground android:drawable="@drawable/ic_launcher_fg" />\n'
        '</adaptive-icon>\n'
    )
    (anydpi_dir / "ic_launcher.xml").write_text(adaptive_xml, encoding="utf-8")
    (anydpi_dir / "ic_launcher_round.xml").write_text(adaptive_xml, encoding="utf-8")

    # Compose legacy full icon (1024x1024 cropped slightly inward to mimic adaptive zoom)
    composed = Image.alpha_composite(bg_1024, fg_1024)
    # Crop safe area [140..884] -> scale back to 1024 so legacy icons look nicely zoomed
    zoomed = composed.crop((140, 140, 884, 884)).resize((1024, 1024), Image.Resampling.LANCZOS)

    # Preview 512x512 with rounded-square icon mask
    preview = zoomed.resize((512, 512), Image.Resampling.LANCZOS)
    preview_out = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    preview_out.paste(preview, (0, 0), make_rounded_rect_mask(512))
    preview_out.save(APP_DIR / "icon_preview_512.png")

    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for folder, px in densities.items():
        mdir = RES_DIR / folder
        mdir.mkdir(parents=True, exist_ok=True)
        sq = zoomed.resize((px, px), Image.Resampling.LANCZOS)
        sq_out = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        sq_out.paste(sq, (0, 0), make_rounded_rect_mask(px))
        sq_out.save(mdir / "ic_launcher.png")

        rd_out = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        rd_out.paste(sq, (0, 0), make_round_mask(px))
        rd_out.save(mdir / "ic_launcher_round.png")

    print("Generated adaptive + legacy icons and preview:", APP_DIR / "icon_preview_512.png")


if __name__ == "__main__":
    main()
