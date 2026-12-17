"""Tests for TrueColor pixelated album cover art, URL upscaling, and pure-ASCII FFT spectrum."""

from __future__ import annotations

import io
import re
from unittest.mock import MagicMock, patch

from PIL import Image

from ytm_cli.art import (
    THEME_ORDER,
    THEMES,
    render_album_art,
    render_miku_pixel_art,
    render_spectrum_bars,
    render_vinyl_fallback,
    upgrade_thumbnail_url,
)


def test_themes_and_vinyl_fallback() -> None:
    assert len(THEME_ORDER) == 7
    for key in THEME_ORDER:
        pal = THEMES[key]
        assert pal["accent"].startswith("#")
        assert pal["accent2"].startswith("#")
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", pal["playing_bg"])
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", pal["playing_fg"])
        assert pal["name"]
        assert all(ord(c) < 128 for c in pal["name"])

    vinyl = render_vinyl_fallback(width=22, height=11, accent_hex="#00f0ff")
    plain = vinyl.plain
    assert "▀" in plain
    assert len(plain.splitlines()) == 11

    miku = render_miku_pixel_art()
    miku_lines = miku.plain.splitlines()
    assert len(miku_lines) == 7
    assert all(len(line) == 22 and all(ch == "▀" for ch in line) for line in miku_lines)


def test_render_album_art_upscales_url_and_extracts_accent() -> None:
    src = "https://lh3.googleusercontent.com/abc=w60-h60-l90-rj"
    upgraded = upgrade_thumbnail_url(src)
    assert "=w544-h544" in upgraded

    img = Image.new("RGB", (64, 48), (15, 220, 140))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    mock_resp = MagicMock()
    mock_resp.content = png_bytes
    mock_resp.raise_for_status.return_value = None

    with patch("ytm_cli.art.requests.get", return_value=mock_resp) as mock_get:
        art, accent = render_album_art(src, width=34, height=17)

    called_url = mock_get.call_args[0][0]
    assert "=w544-h544" in called_url
    assert "▀" in art.plain
    assert len(art.plain.splitlines()) == 17
    assert accent is not None and accent.startswith("#")


def test_render_spectrum_bars_pure_ascii_single_and_multi_row() -> None:
    bands = [i / 15.0 for i in range(16)]
    single = render_spectrum_bars(bands, height=1, active=True)
    assert len(single.plain) == 16
    assert all(ord(c) < 128 for c in single.plain)

    multi = render_spectrum_bars(bands[:10], height=3, active=True)
    assert len(multi.plain.splitlines()) == 3
    assert all(ord(c) < 128 for c in multi.plain)

    inactive = render_spectrum_bars(bands, height=1, active=False)
    assert inactive.plain == "_" * 16
    assert all(ord(c) < 128 for c in inactive.plain)
