"""Thread-safe SQLite storage for favorites, local playlists, and play history."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from ytm_cli.config import get_db_path
from ytm_cli.models import PlaylistItem, Track


class LibraryStorage:
    """SQLite-backed local music library storage."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS favorites (
                    video_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    artists_json TEXT NOT NULL,
                    album TEXT,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    thumbnail_url TEXT,
                    added_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlist_tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artists_json TEXT NOT NULL,
                    album TEXT,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    thumbnail_url TEXT
                );

                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artists_json TEXT NOT NULL,
                    album TEXT,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    thumbnail_url TEXT,
                    played_at REAL NOT NULL
                );
                """
            )

    @staticmethod
    def _row_to_track(row: sqlite3.Row) -> Track:
        try:
            artists = json.loads(row["artists_json"])
            if not isinstance(artists, list):
                artists = []
        except (ValueError, TypeError):
            artists = []
        return Track(
            video_id=row["video_id"],
            title=row["title"],
            artists=[str(a) for a in artists],
            album=row["album"],
            duration_seconds=int(row["duration_seconds"] or 0),
            thumbnail_url=row["thumbnail_url"],
        )

    def toggle_favorite(self, track: Track) -> bool:
        """Toggle favorite status for a track. Returns True if now favorited."""
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM favorites WHERE video_id = ?", (track.video_id,)
            ).fetchone()
            if existing:
                conn.execute(
                    "DELETE FROM favorites WHERE video_id = ?", (track.video_id,)
                )
                return False
            conn.execute(
                """
                INSERT INTO favorites (
                    video_id, title, artists_json, album, duration_seconds, thumbnail_url, added_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    track.video_id,
                    track.title,
                    json.dumps(track.artists),
                    track.album,
                    int(track.duration_seconds or 0),
                    track.thumbnail_url,
                    time.time(),
                ),
            )
            return True

    def is_favorite(self, video_id: str) -> bool:
        """Return True if video_id is in local favorites."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE video_id = ?", (video_id,)
            ).fetchone()
            return row is not None

    def list_favorites(self) -> list[Track]:
        """Return all favorited tracks ordered most-recent first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM favorites ORDER BY added_at DESC"
            ).fetchall()
            return [self._row_to_track(r) for r in rows]

    def create_playlist(self, name: str) -> int:
        """Create a local playlist (or return existing ID) by name."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Playlist name cannot be empty.")
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM playlists WHERE name = ?", (cleaned,)
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO playlists (name, created_at) VALUES (?, ?)",
                (cleaned, time.time()),
            )
            return int(cur.lastrowid)

    def delete_playlist(self, name: str) -> bool:
        """Delete a local playlist by name. Returns True if a playlist was deleted."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM playlists WHERE name = ?", (name.strip(),))
            return cur.rowcount > 0

    def list_playlists(self) -> list[PlaylistItem]:
        """List all local playlists with track counts."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT p.name, COUNT(pt.id) AS track_count
                FROM playlists p
                LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
                GROUP BY p.id, p.name
                ORDER BY p.created_at DESC, p.id DESC
                """
            ).fetchall()
            return [
                PlaylistItem(
                    playlist_id=row["name"],
                    title=row["name"],
                    author="Local",
                    track_count=int(row["track_count"]),
                    is_local=True,
                )
                for row in rows
            ]

    def add_to_playlist(self, name: str, track: Track) -> None:
        """Append a track to a local playlist (creating the playlist if needed)."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM playlists WHERE name = ?", (name.strip(),)
            ).fetchone()
            if row:
                playlist_id = int(row["id"])
            else:
                cur = conn.execute(
                    "INSERT INTO playlists (name, created_at) VALUES (?, ?)",
                    (name.strip(), time.time()),
                )
                playlist_id = int(cur.lastrowid)

            max_row = conn.execute(
                "SELECT COALESCE(MAX(position), -1) AS max_pos FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()
            next_pos = int(max_row["max_pos"]) + 1
            conn.execute(
                """
                INSERT INTO playlist_tracks (
                    playlist_id, position, video_id, title, artists_json, album, duration_seconds, thumbnail_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    playlist_id,
                    next_pos,
                    track.video_id,
                    track.title,
                    json.dumps(track.artists),
                    track.album,
                    int(track.duration_seconds or 0),
                    track.thumbnail_url,
                ),
            )

    def remove_from_playlist(self, name: str, video_id: str) -> None:
        """Remove matching track(s) from a local playlist."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM playlists WHERE name = ?", (name.strip(),)
            ).fetchone()
            if not row:
                return
            conn.execute(
                "DELETE FROM playlist_tracks WHERE playlist_id = ? AND video_id = ?",
                (int(row["id"]), video_id),
            )

    def get_playlist_tracks(self, name: str) -> list[Track]:
        """Return tracks in a local playlist ordered by position."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT pt.*
                FROM playlist_tracks pt
                JOIN playlists p ON p.id = pt.playlist_id
                WHERE p.name = ?
                ORDER BY pt.position ASC, pt.id ASC
                """,
                (name.strip(),),
            ).fetchall()
            return [self._row_to_track(r) for r in rows]

    def record_history(self, track: Track) -> None:
        """Record a track play event."""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO history (
                    video_id, title, artists_json, album, duration_seconds, thumbnail_url, played_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    track.video_id,
                    track.title,
                    json.dumps(track.artists),
                    track.album,
                    int(track.duration_seconds or 0),
                    track.thumbnail_url,
                    time.time(),
                ),
            )

    def get_history(self, limit: int = 50) -> list[tuple[Track, float]]:
        """Return recent play history as (Track, timestamp) tuples, newest first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM history ORDER BY played_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [(self._row_to_track(r), float(r["played_at"])) for r in rows]
