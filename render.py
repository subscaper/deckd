"""Draw key faces with Pillow. Used for both the device and the web previews.

A key dict may contain:
  label, glyph, icon, fg, bg,
  bg2 + gradient ("vertical" | "horizontal" | "diagonal" | "radial")
  border, borderWidth, textShadow (bool), labelSize (% of key), labelPos ("bottom" | "top" | "center")
  effect ("none" | "blink" | "pulse" | "rainbow" | "breathe")
  pressEffect ("dim" | "invert" | "flash" | "none")
"""

from __future__ import annotations

import colorsys
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageSequence

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
ANIMATED_EFFECTS = {"blink", "pulse", "rainbow", "breathe"}


@lru_cache(maxsize=64)
def font(size: int) -> ImageFont.ImageFont:
    for p in FONT_PATHS:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def _hex(color, fallback: str) -> str:
    color = (color or "").strip() if isinstance(color, str) else ""
    if len(color) in (4, 7) and color.startswith("#"):
        return color
    return fallback


def _rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


# ------------------------------------------------------------ icon frames
@lru_cache(maxsize=128)
def _frames(path: str, mtime: float) -> tuple[tuple[Image.Image, float], ...]:
    """All frames of an image as (RGBA image, duration seconds)."""
    im = Image.open(path)
    out = []
    for fr in ImageSequence.Iterator(im):
        dur = max(0.04, (fr.info.get("duration") or 100) / 1000)
        out.append((fr.convert("RGBA"), dur))
    return tuple(out) or ((im.convert("RGBA"), 0.1),)


def icon_frames(icons_dir: Path, icon: str):
    p = icons_dir / Path(icon).name
    try:
        return _frames(str(p), p.stat().st_mtime)
    except OSError:
        return None


def is_animated(key: dict | None, icons_dir: Path) -> bool:
    if not key:
        return False
    if key.get("effect") in ANIMATED_EFFECTS:
        return True
    if key.get("icon"):
        fr = icon_frames(icons_dir, key["icon"])
        return bool(fr and len(fr) > 1)
    return False


def _frame_at(frames, t: float) -> Image.Image:
    total = sum(d for _, d in frames)
    if len(frames) == 1 or total <= 0:
        return frames[0][0]
    t = t % total
    for img, d in frames:
        if t < d:
            return img
        t -= d
    return frames[-1][0]


# ------------------------------------------------------------- background
def _background(key: dict, size: int) -> Image.Image:
    bg = _hex(key.get("bg"), "#000000")
    grad = key.get("gradient") or "none"
    bg2 = _hex(key.get("bg2"), "")
    if grad == "none" or not bg2:
        return Image.new("RGB", (size, size), bg)
    a, b = Image.new("RGB", (size, size), bg), Image.new("RGB", (size, size), bg2)
    if grad == "radial":
        mask = Image.radial_gradient("L").resize((size, size))
    else:
        mask = Image.linear_gradient("L").resize((size, size))
        if grad == "horizontal":
            mask = mask.rotate(90)
        elif grad == "diagonal":
            big = Image.linear_gradient("L").resize((size * 2, size * 2)).rotate(45, resample=Image.BICUBIC)
            o = size // 2
            mask = big.crop((o, o, o + size, o + size))
    return Image.composite(b, a, mask)


def _wrap(draw: ImageDraw.ImageDraw, text: str, fnt, width: int, max_lines: int) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        words, line = para.split(), ""
        for w in words:
            trial = f"{line} {w}".strip()
            if draw.textlength(trial, font=fnt) <= width or not line:
                line = trial
            else:
                lines.append(line)
                line = w
        lines.append(line)
    out = []
    for ln in lines[:max_lines]:
        while ln and draw.textlength(ln, font=fnt) > width:
            ln = ln[:-1]
        out.append(ln)
    return out


# ------------------------------------------------------------------ main
def render_key(
    key: dict | None,
    size: int,
    icons_dir: Path,
    *,
    t: float = 0.0,
    pressed: bool = False,
    flash: str | None = None,
) -> Image.Image:
    """Render one key face. ``t`` is seconds (drives GIFs and effects);
    ``flash`` is "ok"/"error" to overlay a result flash."""
    key = key or {}
    fg = _hex(key.get("fg"), "#ffffff")
    img = _background(key, size)
    draw = ImageDraw.Draw(img)

    label = str(key.get("label") or "").strip()
    glyph = str(key.get("glyph") or "").strip()
    icon = key.get("icon") or ""
    pad = max(2, size // 16)
    stroke = max(1, size // 40) if key.get("textShadow") else 0
    stroke_fill = "#000000"

    label_font = font(max(8, round(size * float(key.get("labelSize") or 15) / 100)))
    label_lines = _wrap(draw, label, label_font, size - 2 * pad, 3) if label else []
    line_h = label_font.getbbox("Ag")[3] + 1
    label_h = len(label_lines) * line_h
    pos = key.get("labelPos") or "bottom"

    has_art = bool(icon) or bool(glyph)
    top, bottom = pad, size - pad
    if label_lines and has_art:
        if pos == "top":
            top += label_h + pad // 2
        else:
            bottom -= label_h + pad // 2
    art_box = (pad, top, size - pad, bottom)
    bw, bh = art_box[2] - art_box[0], art_box[3] - art_box[1]

    if icon:
        frames = icon_frames(icons_dir, icon)
        if frames:
            art = ImageOps.contain(_frame_at(frames, t), (max(1, bw), max(1, bh)), Image.LANCZOS)
            img.paste(art, (art_box[0] + (bw - art.width) // 2, art_box[1] + (bh - art.height) // 2), art)
        else:
            draw.text((size / 2, size / 2), "?", fill=fg, font=font(size // 2), anchor="mm")
    elif glyph:
        fs = int(bh * 0.85)
        while fs > 6:
            l, tp, r, b = draw.textbbox((0, 0), glyph, font=font(fs), stroke_width=stroke)
            if r - l <= bw and b - tp <= bh:
                break
            fs -= 2
        draw.text(((art_box[0] + art_box[2]) / 2, (art_box[1] + art_box[3]) / 2), glyph,
                  fill=fg, font=font(fs), anchor="mm", stroke_width=stroke, stroke_fill=stroke_fill)

    if label_lines:
        if not has_art or pos == "center":
            y = (size - label_h) / 2
        elif pos == "top":
            y = pad
        else:
            y = size - pad - label_h
        for ln in label_lines:
            draw.text((size / 2, y), ln, fill=fg, font=label_font, anchor="ma",
                      stroke_width=stroke, stroke_fill=stroke_fill)
            y += line_h

    # border (rainbow effect animates its hue)
    effect = key.get("effect") or "none"
    bwid = int(key.get("borderWidth") or 0)
    border = _hex(key.get("border"), "")
    if effect == "rainbow":
        r, g, b = colorsys.hsv_to_rgb((t * 0.25) % 1, 0.85, 1)
        border, bwid = "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255)), max(bwid, 5)
    if border and bwid > 0:
        w = max(1, round(bwid * size / 95))
        draw.rectangle((0, 0, size - 1, size - 1), outline=border, width=w)

    # time-based effects
    if effect == "blink" and int(t * 2) % 2:
        img = Image.blend(img, Image.new("RGB", img.size, "#000000"), 0.85)
    elif effect == "pulse":
        k = (1 - math.cos(t * math.pi * 2)) / 2  # 1 Hz
        img = Image.blend(img, Image.new("RGB", img.size, "#000000"), 0.6 * k)
    elif effect == "breathe":
        k = (1 - math.cos(t * math.pi / 2)) / 2  # slow, 4 s
        img = Image.blend(img, Image.new("RGB", img.size, "#000000"), 0.75 * k)

    # press feedback
    if pressed:
        pe = key.get("pressEffect") or "dim"
        if pe == "dim":
            img = Image.blend(img, Image.new("RGB", img.size, "#000000"), 0.5)
        elif pe == "invert":
            img = ImageChops.invert(img)
        elif pe == "flash":
            img = Image.blend(img, Image.new("RGB", img.size, "#ffffff"), 0.55)
        elif pe == "shrink":
            inner = img.resize((int(size * 0.84),) * 2, Image.LANCZOS)
            img = Image.new("RGB", img.size, "#000000")
            o = (size - inner.width) // 2
            img.paste(inner, (o, o))

    # result flash
    if flash:
        color = "#22c55e" if flash == "ok" else "#ef4444"
        tint = Image.blend(img, Image.new("RGB", img.size, color), 0.35)
        d = ImageDraw.Draw(tint)
        d.rectangle((0, 0, size - 1, size - 1), outline=color, width=max(3, size // 12))
        img = tint
    return img
