"""TrueColor pixelated album cover art, dynamic accent extraction, themes, and pure-ASCII FFT spectrum."""

from __future__ import annotations

import colorsys
import io
import math
import re
import threading
from typing import Iterable

import requests
from PIL import Image, ImageEnhance
from rich.text import Text


THEME_ORDER: list[str] = ["crimson", "cyber", "emerald", "amber", "lavender", "nord", "miku"]

THEMES: dict[str, dict[str, str]] = {
    "crimson": {
        "name": "Crimson Studio",
        "tagline": "Flagship YouTube Music red & molten amber",
        "accent": "#ff1744",
        "accent2": "#ff6d00",
        "accent_soft": "#ff5277",
        "playing_bg": "#34111c",
        "playing_fg": "#f2a0b0",
        "surface": "#131318",
        "elevated": "#1a1a22",
        "border": "#2a2a36",
        "bg": "#0a0a0e",
    },
    "cyber": {
        "name": "Cyber Neon",
        "tagline": "Electric cyan & synthwave magenta glow",
        "accent": "#00f0ff",
        "accent2": "#ff2a85",
        "accent_soft": "#7df9ff",
        "playing_bg": "#0e3239",
        "playing_fg": "#8ee6f0",
        "surface": "#101424",
        "elevated": "#171d33",
        "border": "#263152",
        "bg": "#080a14",
    },
    "emerald": {
        "name": "Emerald Vinyl",
        "tagline": "Warm hi-fi emerald & gold studio accents",
        "accent": "#1db954",
        "accent2": "#f5c518",
        "accent_soft": "#5ce68a",
        "playing_bg": "#122b1f",
        "playing_fg": "#8de0aa",
        "surface": "#101813",
        "elevated": "#17231b",
        "border": "#25382c",
        "bg": "#090e0b",
    },
    "amber": {
        "name": "Amber Tape",
        "tagline": "Analog cassette amber & warm copper",
        "accent": "#ff9f1c",
        "accent2": "#ff4d4d",
        "accent_soft": "#ffc46b",
        "playing_bg": "#362717",
        "playing_fg": "#f2ca8f",
        "surface": "#19140f",
        "elevated": "#241c14",
        "border": "#3b2e22",
        "bg": "#0f0c09",
    },
    "lavender": {
        "name": "Midnight Lavender",
        "tagline": "Velvet violet & soft rose harmonics",
        "accent": "#b388ff",
        "accent2": "#ff79c6",
        "accent_soft": "#d4bfff",
        "playing_bg": "#2b243e",
        "playing_fg": "#d0baf7",
        "surface": "#151224",
        "elevated": "#1e1a33",
        "border": "#312a4f",
        "bg": "#0c0a14",
    },
    "nord": {
        "name": "Nord Frost",
        "tagline": "Arctic slate blue & crisp sage tones",
        "accent": "#88c0d0",
        "accent2": "#a3be8c",
        "accent_soft": "#b4e1ed",
        "playing_bg": "#27343e",
        "playing_fg": "#b0d4e0",
        "surface": "#1a202c",
        "elevated": "#222a3a",
        "border": "#344054",
        "bg": "#11151d",
    },
    "miku": {
        "name": "Hatsune Miku",
        "tagline": "Vocaloid 01 teal & magenta stage glow",
        "accent": "#39c5bb",
        "accent2": "#e12885",
        "accent_soft": "#86ece4",
        "playing_bg": "#163134",
        "playing_fg": "#8ee3dc",
        "surface": "#13181e",
        "elevated": "#172028",
        "border": "#264549",
        "bg": "#0c0f13",
    },
}

_GUSERCONTENT_SIZE_RE = re.compile(r"=w\d+-h\d+[^/?#]*")


def get_theme(name: str | None) -> dict[str, str]:
    """Return a theme palette dict, defaulting to 'crimson'."""
    if name and name in THEMES:
        return THEMES[name]
    return THEMES["crimson"]


def upgrade_thumbnail_url(url: str) -> str:
    """Upgrade Googleusercontent low-res thumbnails (e.g. w60-h60) to crisp 544x544."""
    if "lh3.googleusercontent.com" in url and _GUSERCONTENT_SIZE_RE.search(url):
        return _GUSERCONTENT_SIZE_RE.sub("=w544-h544-l90-rj", url)
    return url


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        return (255, 23, 68)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _lerp_color(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    return _rgb_to_hex(
        int(round(r1 + (r2 - r1) * t)),
        int(round(g1 + (g2 - g1) * t)),
        int(round(b1 + (b2 - b1) * t)),
    )


def _extract_dominant_accent(img: Image.Image) -> str | None:
    """Pick a vibrant mid-luminance accent hex color from an image, or None if monochrome."""
    thumb = img.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR)
    best_score = 0.0
    best_rgb: tuple[int, int, int] | None = None

    pixels = thumb.get_flattened_data() if hasattr(thumb, "get_flattened_data") else thumb.getdata()
    for r, g, b in pixels:
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s < 0.35 or v < 0.25 or v > 0.96:
            continue
        score = s * (1.0 - abs(v - 0.65))
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)

    if best_rgb is None:
        return None
    h, s, v = colorsys.rgb_to_hsv(best_rgb[0] / 255.0, best_rgb[1] / 255.0, best_rgb[2] / 255.0)
    r_f, g_f, b_f = colorsys.hsv_to_rgb(h, max(s, 0.65), max(v, 0.68))
    return _rgb_to_hex(int(r_f * 255), int(g_f * 255), int(b_f * 255))


def _image_to_halfblock_text(img: Image.Image, width: int, height: int) -> Text:
    """Convert a PIL image to crisp, defined pixelated 24-bit half-block Rich Text."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    cropped = rgb.crop((left, top, left + side, top + side))

    # Enhance definition before downsampling so pixelated cover art has crisp edges
    sharpened = ImageEnhance.Sharpness(cropped).enhance(1.55)
    contrasted = ImageEnhance.Contrast(sharpened).enhance(1.18)
    vivid = ImageEnhance.Color(contrasted).enhance(1.12)

    resized = vivid.resize((width, height * 2), Image.Resampling.LANCZOS)
    pixels = resized.load()

    out = Text()
    for row in range(height):
        y_top = row * 2
        y_bot = y_top + 1
        for col in range(width):
            r1, g1, b1 = pixels[col, y_top]
            r2, g2, b2 = pixels[col, y_bot]
            out.append(
                "▀",
                style=f"rgb({r1},{g1},{b1}) on rgb({r2},{g2},{b2})",
            )
        if row < height - 1:
            out.append("\n")
    return out


_MIKU_SPRITE = [
    ".......TTTTTTTT.......",
    ".....TTTLLTTTTTTT.....",
    "...PKTTTTTTTTTTTTKP...",
    "..TTDTTTSSSSSSTTTDTT..",
    "..TD.TTSESSSSESTT.DT..",
    ".TTD.TTSBSSSSBSTT.DTT.",
    ".TD...TTSSSSSSTT...DT.",
    ".TD...KWWWTTWWWK...DT.",
    ".TD...GKWWTTWWKG...DT.",
    ".T....KKKTTTTKKK....T.",
    ".T...KKKPTTTTPKKK...T.",
    "..T...SSS....SSS...T..",
    "......KKT....TKK......",
    "......KKK....KKK......",
]


def render_miku_pixel_art(bg_hex: str = "#13181e") -> Text:
    """Render a sitting chibi Hatsune Miku 22x14 pixel sprite as 22x7 TrueColor half-blocks."""
    palette: dict[str, tuple[int, int, int]] = {
        ".": _hex_to_rgb(bg_hex),
        "T": (57, 197, 187),   # Miku teal
        "D": (33, 142, 135),   # Teal shadow
        "L": (134, 236, 228),  # Teal highlight
        "P": (225, 40, 133),   # Magenta ribbons / trim
        "K": (29, 35, 42),     # Dark skirt / boots / sleeves
        "S": (255, 224, 204),  # Skin
        "B": (255, 158, 181),  # Blush
        "E": (31, 184, 176),   # Eyes
        "W": (220, 228, 236),  # Silver top
        "G": (74, 85, 98),     # Trim gray
    }
    out = Text()
    rows = len(_MIKU_SPRITE)
    cols = len(_MIKU_SPRITE[0])
    for row in range(0, rows, 2):
        top_row = _MIKU_SPRITE[row]
        bot_row = _MIKU_SPRITE[row + 1]
        for col in range(cols):
            r1, g1, b1 = palette.get(top_row[col], palette["."])
            r2, g2, b2 = palette.get(bot_row[col], palette["."])
            out.append("▀", style=f"rgb({r1},{g1},{b1}) on rgb({r2},{g2},{b2})")
        if row + 2 < rows:
            out.append("\n")
    return out


def render_vinyl_fallback(
    width: int = 26,
    height: int = 13,
    accent_hex: str = "#ff1744",
) -> Text:
    """Render a crisp TrueColor pixelated geometric vinyl record cover fallback."""
    ar, ag, ab = _hex_to_rgb(accent_hex)
    px_h = height * 2
    cx = (width - 1) / 2.0
    cy = (px_h - 1) / 2.0
    max_r = min(width, px_h) * 0.46

    def _pixel_at(x: int, y: int) -> tuple[int, int, int]:
        dx = x - cx
        dy = y - cy
        dist = math.hypot(dx, dy)
        if dist > max_r:
            shade = int(14 + (x / max(1, width)) * 10)
            return (shade, shade, shade + 6)
        if dist < max_r * 0.14:
            return (12, 12, 16)
        if dist < max_r * 0.38:
            return (ar, ag, ab)
        groove = 26 + (int(dist * 1.8) % 2) * 10
        if abs(dx - dy) < 1.8:
            groove += 14
        return (groove, groove, groove + 5)

    out = Text()
    for row in range(height):
        y_top = row * 2
        y_bot = y_top + 1
        for col in range(width):
            r1, g1, b1 = _pixel_at(col, y_top)
            r2, g2, b2 = _pixel_at(col, y_bot)
            out.append("▀", style=f"rgb({r1},{g1},{b1}) on rgb({r2},{g2},{b2})")
        if row < height - 1:
            out.append("\n")
    return out


_ART_CACHE: dict[tuple[str, int, int], tuple[Text, str | None]] = {}
_ART_CACHE_LOCK = threading.RLock()
_MAX_CACHE_ENTRIES = 128


def render_album_art(
    url: str | None,
    width: int = 26,
    height: int = 13,
    fallback_accent: str = "#ff1744",
) -> tuple[Text, str | None]:
    """Fetch and render defined pixelated TrueColor album cover art + dominant accent hex."""
    if not url:
        return render_vinyl_fallback(width=width, height=height, accent_hex=fallback_accent), None

    fetch_url = upgrade_thumbnail_url(url)
    cache_key = (fetch_url, width, height)
    with _ART_CACHE_LOCK:
        cached = _ART_CACHE.get(cache_key)
        if cached is not None:
            return cached[0].copy(), cached[1]

    try:
        resp = requests.get(fetch_url, timeout=4)
        resp.raise_for_status()
        with Image.open(io.BytesIO(resp.content)) as img:
            art_text = _image_to_halfblock_text(img, width=width, height=height)
            accent = _extract_dominant_accent(img)
    except Exception:  # noqa: BLE001
        return render_vinyl_fallback(width=width, height=height, accent_hex=fallback_accent), None

    with _ART_CACHE_LOCK:
        if len(_ART_CACHE) >= _MAX_CACHE_ENTRIES:
            oldest = next(iter(_ART_CACHE))
            _ART_CACHE.pop(oldest, None)
        _ART_CACHE[cache_key] = (art_text, accent)
    return art_text.copy(), accent


def render_spectrum_bars(
    bands: Iterable[float],
    primary_hex: str = "#ff1744",
    secondary_hex: str = "#ff6d00",
    height: int = 1,
    active: bool = True,
) -> Text:
    """Render a strictly pure-ASCII 1-row or multi-row TrueColor gradient FFT spectrum."""
    values = [max(0.0, min(1.0, float(v))) for v in bands]
    if not values:
        values = [0.0] * 16

    chars = "_.-:=+*#"
    n = len(values)

    if height <= 1:
        out = Text()
        for i, val in enumerate(values):
            t = i / max(1, n - 1)
            color = _lerp_color(primary_hex, secondary_hex, t) if active else "#3a3a46"
            if not active or val <= 0.02:
                ch = "_"
            else:
                idx = min(len(chars) - 1, max(1, int(round(val * (len(chars) - 1)))))
                ch = chars[idx]
            out.append(ch, style=f"bold {color}" if active else color)
        return out

    # Multi-row vertical pure-ASCII equalizer
    out = Text()
    for row_idx in range(height):
        row_bottom = (height - 1 - row_idx) / height
        row_top = (height - row_idx) / height
        vert_t = 1.0 - (row_idx / max(1, height - 1))
        for col_idx, val in enumerate(values):
            horiz_t = col_idx / max(1, n - 1)
            color = _lerp_color(primary_hex, secondary_hex, (vert_t * 0.65 + horiz_t * 0.35))
            if not active:
                out.append("__", style="#3a3a46") if row_idx == height - 1 else out.append("  ")
            elif val >= row_top:
                out.append("##", style=f"bold {color}")
            elif val > row_bottom:
                frac = (val - row_bottom) / (row_top - row_bottom)
                glyph = "==" if frac >= 0.5 else "--"
                out.append(glyph, style=f"bold {color}")
            else:
                out.append("__", style="#2c2c38") if row_idx == height - 1 else out.append("  ")

            if col_idx < n - 1:
                out.append(" ")
        if row_idx < height - 1:
            out.append("\n")
    return out
