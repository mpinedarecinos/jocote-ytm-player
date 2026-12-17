"""Tests for models, config/theme settings, and SQLite LibraryStorage."""

from __future__ import annotations

from pathlib import Path

from ytm_cli.config import AppSettings, VALID_THEMES, load_settings, save_settings
from ytm_cli.models import Track, format_duration
from ytm_cli.storage import LibraryStorage


def test_format_duration_and_track_properties() -> None:
    assert format_duration(0) == "0:00"
    assert format_duration(None) == "0:00"
    assert format_duration(65) == "1:05"
    assert format_duration(3661) == "1:01:01"

    t = Track(video_id="dQw4w9WgXcQ", title="Song", artists=["Artist A", "Artist B"], duration_seconds=212)
    assert t.artist_display == "Artist A, Artist B"
    assert t.duration_display == "3:32"

    t_empty = Track(video_id="abcdefghijk", title="Solo")
    assert t_empty.artist_display == "Unknown Artist"


def test_settings_theme_persistence_and_validation(tmp_path: Path) -> None:
    cfg = tmp_path / "settings.json"
    s = AppSettings(volume=0.55, autoplay=False, shuffle=True, repeat="all", theme="cyber")
    save_settings(s, cfg)
    loaded = load_settings(cfg)
    assert loaded.volume == 0.55
    assert loaded.autoplay is False
    assert loaded.shuffle is True
    assert loaded.repeat == "all"
    assert loaded.theme == "cyber"

    # Invalid theme falls back to crimson
    cfg.write_text('{"theme": "nonexistent", "volume": 2.5, "repeat": "invalid"}', encoding="utf-8")
    sanitized = load_settings(cfg)
    assert sanitized.theme == "crimson"
    assert sanitized.volume == 1.0
    assert sanitized.repeat == "off"
    assert VALID_THEMES == {"crimson", "cyber", "emerald", "amber", "lavender", "nord", "miku"}


def test_storage_favorites_playlists_and_history(tmp_path: Path) -> None:
    db = LibraryStorage(tmp_path / "library.db")
    t1 = Track(video_id="vid11111111", title="Track One", artists=["Alpha"], album="Album 1", duration_seconds=180)
    t2 = Track(video_id="vid22222222", title="Track Two", artists=["Beta"], duration_seconds=200)

    # Favorites toggle
    assert db.is_favorite(t1.video_id) is False
    assert db.toggle_favorite(t1) is True
    assert db.is_favorite(t1.video_id) is True
    assert [t.video_id for t in db.list_favorites()] == [t1.video_id]
    assert db.toggle_favorite(t1) is False
    assert db.list_favorites() == []

    # Playlists CRUD
    db.create_playlist("Chill")
    db.add_to_playlist("Chill", t1)
    db.add_to_playlist("Chill", t2)
    pls = db.list_playlists()
    assert len(pls) == 1
    assert pls[0].title == "Chill"
    assert pls[0].track_count == 2
    assert [t.video_id for t in db.get_playlist_tracks("Chill")] == [t1.video_id, t2.video_id]

    db.remove_from_playlist("Chill", t1.video_id)
    assert [t.video_id for t in db.get_playlist_tracks("Chill")] == [t2.video_id]
    assert db.delete_playlist("Chill") is True
    assert db.list_playlists() == []

    # History ordering (newest first)
    db.record_history(t1)
    db.record_history(t2)
    hist = db.get_history(limit=10)
    assert [t.video_id for t, _ in hist] == [t2.video_id, t1.video_id]
