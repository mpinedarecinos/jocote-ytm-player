"""Configuration paths and persistent settings for ytm-cli."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


def get_config_dir() -> Path:
    """Return the root config/data directory, creating it if needed."""
    base = Path(os.environ.get("YTM_CLI_HOME") or (Path.home() / ".ytm-cli"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_db_path() -> Path:
    """Return the SQLite library database path."""
    return get_config_dir() / "library.db"


def get_auth_path() -> Path:
    """Return the ytmusicapi authentication JSON path."""
    return get_config_dir() / "auth.json"


def get_settings_path() -> Path:
    """Return the JSON settings file path."""
    return get_config_dir() / "settings.json"


VALID_THEMES = {"crimson", "cyber", "emerald", "amber", "lavender", "nord", "miku"}


@dataclass
class AppSettings:
    """User-configurable playback settings persisted across sessions."""

    volume: float = 0.8
    autoplay: bool = True
    shuffle: bool = False
    repeat: str = "off"
    audio_quality: str = "best"
    theme: str = "crimson"


def load_settings(path: Path | None = None) -> AppSettings:
    """Load settings from disk, falling back to defaults on missing or invalid JSON."""
    target = path or get_settings_path()
    if not target.exists():
        return AppSettings()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppSettings()
        defaults = AppSettings()
        vol = raw.get("volume", defaults.volume)
        volume = float(vol) if isinstance(vol, (int, float)) else defaults.volume
        volume = max(0.0, min(1.0, volume))
        repeat = str(raw.get("repeat", defaults.repeat))
        if repeat not in {"off", "all", "one"}:
            repeat = defaults.repeat
        theme = str(raw.get("theme", defaults.theme)).lower()
        if theme not in VALID_THEMES:
            theme = defaults.theme
        return AppSettings(
            volume=volume,
            autoplay=bool(raw.get("autoplay", defaults.autoplay)),
            shuffle=bool(raw.get("shuffle", defaults.shuffle)),
            repeat=repeat,
            audio_quality=str(raw.get("audio_quality", defaults.audio_quality)),
            theme=theme,
        )
    except (OSError, ValueError, TypeError):
        return AppSettings()


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    """Persist settings atomically to disk."""
    target = path or get_settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    tmp.replace(target)
