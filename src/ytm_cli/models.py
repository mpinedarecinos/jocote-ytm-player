"""Core domain models and formatting helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class RepeatMode(str, Enum):
    """Queue repeat behavior."""

    OFF = "off"
    ALL = "all"
    ONE = "one"


class PlaybackStatus(str, Enum):
    """High-level player status."""

    IDLE = "idle"
    LOADING = "loading"
    BUFFERING = "buffering"
    PLAYING = "playing"
    PAUSED = "paused"
    ERROR = "error"


def format_duration(seconds: float | int | None) -> str:
    """Format seconds into MM:SS or H:MM:SS."""
    if seconds is None or seconds <= 0:
        return "0:00"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


@dataclass
class Track:
    """A playable YouTube Music track."""

    video_id: str
    title: str
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    duration_seconds: int = 0
    thumbnail_url: str | None = None
    is_explicit: bool = False

    @property
    def artist_display(self) -> str:
        """Human-readable comma-separated artist list."""
        cleaned = [a.strip() for a in self.artists if a and a.strip()]
        return ", ".join(cleaned) if cleaned else "Unknown Artist"

    @property
    def duration_display(self) -> str:
        """Human-readable duration string."""
        return format_duration(self.duration_seconds)


@dataclass
class AlbumItem:
    """An album search result."""

    browse_id: str
    title: str
    artists: list[str] = field(default_factory=list)
    year: str | None = None
    thumbnail_url: str | None = None

    @property
    def artist_display(self) -> str:
        cleaned = [a.strip() for a in self.artists if a and a.strip()]
        return ", ".join(cleaned) if cleaned else "Unknown Artist"


@dataclass
class PlaylistItem:
    """A local or YouTube Music playlist."""

    playlist_id: str
    title: str
    author: str | None = None
    track_count: int | None = None
    is_local: bool = False


@dataclass
class ArtistItem:
    """An artist search result."""

    browse_id: str
    name: str
    subscribers: str | None = None


@dataclass
class LyricsData:
    """Track lyrics and optional attribution source."""

    lyrics: str
    source: str | None = None
