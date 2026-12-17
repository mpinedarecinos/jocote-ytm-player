"""YouTube Music API wrapper with anonymous fallback and optional browser auth."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import ytmusicapi
from ytmusicapi import YTMusic

from ytm_cli.config import get_auth_path
from ytm_cli.models import AlbumItem, ArtistItem, LyricsData, PlaylistItem, Track


def _parse_duration_str(value: str | None) -> int:
    if not value:
        return 0
    parts = value.strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return 0


def _extract_thumbnail(item: dict[str, Any]) -> str | None:
    thumbs = item.get("thumbnails") or item.get("thumbnail")
    if isinstance(thumbs, list) and thumbs:
        last = thumbs[-1]
        if isinstance(last, dict):
            return last.get("url")
    return None


def _extract_artists(item: dict[str, Any]) -> list[str]:
    raw = item.get("artists")
    if isinstance(raw, list):
        names: list[str] = []
        for entry in raw:
            if isinstance(entry, dict):
                name = entry.get("name")
                if name:
                    names.append(str(name))
            elif isinstance(entry, str) and entry:
                names.append(entry)
        if names:
            return names
    author = item.get("author")
    if isinstance(author, str) and author:
        return [author]
    return []


def _parse_track(item: dict[str, Any], default_album: str | None = None) -> Track | None:
    video_id = item.get("videoId")
    if not video_id or not isinstance(video_id, str):
        return None
    title = str(item.get("title") or "Untitled Track")
    artists = _extract_artists(item)
    album_raw = item.get("album")
    album_name: str | None = default_album
    if isinstance(album_raw, dict):
        album_name = album_raw.get("name") or default_album
    elif isinstance(album_raw, str) and album_raw:
        album_name = album_raw

    dur_sec = item.get("duration_seconds")
    if isinstance(dur_sec, (int, float)) and dur_sec > 0:
        duration_seconds = int(dur_sec)
    else:
        duration_seconds = _parse_duration_str(item.get("duration") or item.get("length"))

    return Track(
        video_id=video_id,
        title=title,
        artists=artists,
        album=album_name,
        duration_seconds=duration_seconds,
        thumbnail_url=_extract_thumbnail(item),
        is_explicit=bool(item.get("isExplicit", False)),
    )


def setup_browser_auth(headers_raw: str, auth_path: Path | None = None) -> None:
    """Create a ytmusicapi browser auth file from raw request headers."""
    target = auth_path or get_auth_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    ytmusicapi.setup(filepath=str(target), headers_raw=headers_raw)


def import_auth_file(src_path: Path, auth_path: Path | None = None) -> None:
    """Validate and copy an existing ytmusicapi JSON auth file."""
    target = auth_path or get_auth_path()
    raw = json.loads(src_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Auth file must contain a JSON object.")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_path, target)


def verify_auth(auth_path: Path | None = None) -> tuple[bool, str]:
    """Verify whether stored auth credentials can access the user's YT Music library."""
    target = auth_path or get_auth_path()
    if not target.exists():
        return False, "No auth file found."
    try:
        client = YTMusic(str(target))
        playlists = client.get_library_playlists(limit=1)
        count = len(playlists) if isinstance(playlists, list) else 0
        return True, f"Authenticated ({count} library playlist sample fetched)."
    except Exception as exc:  # noqa: BLE001
        return False, f"Auth verification failed: {exc}"


class YTMusicClient:
    """Wrapper around ytmusicapi providing defensive parsing and anonymous support."""

    def __init__(self, auth_path: Path | None = None) -> None:
        self.auth_path = auth_path or get_auth_path()
        self.is_authenticated = False
        self.auth_error: str | None = None
        if self.auth_path.exists():
            try:
                self._api = YTMusic(str(self.auth_path))
                self.is_authenticated = True
            except Exception as exc:  # noqa: BLE001
                self.auth_error = str(exc)
                self._api = YTMusic()
        else:
            self._api = YTMusic()

    def reload_auth(self) -> None:
        """Re-initialize YTMusic client from disk."""
        self.__init__(self.auth_path)

    def search_songs(self, query: str, limit: int = 25) -> list[Track]:
        results = self._api.search(query, filter="songs", limit=limit) or []
        tracks = [t for item in results if (t := _parse_track(item)) is not None]
        if not tracks:
            return self.search_videos(query, limit=limit)
        return tracks

    def search_videos(self, query: str, limit: int = 20) -> list[Track]:
        results = self._api.search(query, filter="videos", limit=limit) or []
        return [t for item in results if (t := _parse_track(item)) is not None]

    def search_albums(self, query: str, limit: int = 20) -> list[AlbumItem]:
        results = self._api.search(query, filter="albums", limit=limit) or []
        albums: list[AlbumItem] = []
        for item in results:
            browse_id = item.get("browseId")
            if not browse_id:
                continue
            albums.append(
                AlbumItem(
                    browse_id=str(browse_id),
                    title=str(item.get("title") or "Untitled Album"),
                    artists=_extract_artists(item),
                    year=str(item["year"]) if item.get("year") else None,
                    thumbnail_url=_extract_thumbnail(item),
                )
            )
        return albums

    def search_playlists(self, query: str, limit: int = 20) -> list[PlaylistItem]:
        results = self._api.search(query, filter="playlists", limit=limit) or []
        playlists: list[PlaylistItem] = []
        for item in results:
            pid = item.get("browseId") or item.get("playlistId")
            if not pid:
                continue
            item_count = item.get("itemCount")
            try:
                count_int = int(item_count) if item_count is not None else None
            except (ValueError, TypeError):
                count_int = None
            playlists.append(
                PlaylistItem(
                    playlist_id=str(pid),
                    title=str(item.get("title") or "Untitled Playlist"),
                    author=str(item["author"]) if item.get("author") else None,
                    track_count=count_int,
                    is_local=False,
                )
            )
        return playlists

    def search_artists(self, query: str, limit: int = 20) -> list[ArtistItem]:
        results = self._api.search(query, filter="artists", limit=limit) or []
        artists: list[ArtistItem] = []
        for item in results:
            browse_id = item.get("browseId")
            if not browse_id:
                continue
            artists.append(
                ArtistItem(
                    browse_id=str(browse_id),
                    name=str(item.get("artist") or item.get("title") or "Unknown Artist"),
                    subscribers=str(item["subscribers"]) if item.get("subscribers") else None,
                )
            )
        return artists

    def get_track_by_id(self, video_id: str) -> Track:
        """Fetch track metadata for a single video ID."""
        try:
            watch = self._api.get_watch_playlist(videoId=video_id, limit=1)
            for item in watch.get("tracks") or []:
                parsed = _parse_track(item)
                if parsed:
                    return parsed
        except Exception:  # noqa: BLE001
            pass

        try:
            song = self._api.get_song(video_id)
            vd = song.get("videoDetails") or {}
            title = str(vd.get("title") or video_id)
            author = vd.get("author")
            dur = int(vd.get("lengthSeconds") or 0)
            return Track(
                video_id=video_id,
                title=title,
                artists=[str(author)] if author else [],
                duration_seconds=dur,
            )
        except Exception:  # noqa: BLE001
            return Track(video_id=video_id, title=video_id)

    def get_album_tracks(self, browse_id: str) -> tuple[str, list[Track]]:
        album = self._api.get_album(browse_id)
        album_title = str(album.get("title") or "Album")
        album_artists = _extract_artists(album)
        tracks: list[Track] = []
        for item in album.get("tracks") or []:
            parsed = _parse_track(item, default_album=album_title)
            if parsed:
                if not parsed.artists and album_artists:
                    parsed.artists = list(album_artists)
                tracks.append(parsed)
        return album_title, tracks

    def get_playlist_tracks(self, playlist_id: str, limit: int = 100) -> tuple[str, list[Track]]:
        cleaned_id = playlist_id.removeprefix("VL") if playlist_id.startswith("VL") else playlist_id
        pl = self._api.get_playlist(cleaned_id, limit=limit)
        pl_title = str(pl.get("title") or "Playlist")
        tracks = [t for item in (pl.get("tracks") or []) if (t := _parse_track(item)) is not None]
        return pl_title, tracks

    def get_artist_top_songs(self, browse_id: str) -> tuple[str, list[Track]]:
        artist = self._api.get_artist(browse_id)
        artist_name = str(artist.get("name") or "Artist")
        songs_section = artist.get("songs") or {}
        tracks: list[Track] = []
        browse_songs_id = songs_section.get("browseId")
        if browse_songs_id:
            try:
                _, tracks = self.get_playlist_tracks(browse_songs_id, limit=50)
            except Exception:  # noqa: BLE001
                tracks = []
        if not tracks:
            for item in songs_section.get("results") or []:
                parsed = _parse_track(item)
                if parsed:
                    if not parsed.artists:
                        parsed.artists = [artist_name]
                    tracks.append(parsed)
        return artist_name, tracks

    def get_radio_tracks(self, video_id: str, limit: int = 20) -> list[Track]:
        watch = self._api.get_watch_playlist(videoId=video_id, limit=limit)
        tracks: list[Track] = []
        for item in watch.get("tracks") or []:
            parsed = _parse_track(item)
            if parsed and parsed.video_id != video_id:
                tracks.append(parsed)
        return tracks

    def get_lyrics(self, video_id: str) -> LyricsData | None:
        try:
            watch = self._api.get_watch_playlist(videoId=video_id, limit=1)
        except Exception:  # noqa: BLE001
            return None
        lyrics_browse_id = watch.get("lyrics")
        if not lyrics_browse_id:
            return None
        try:
            data = self._api.get_lyrics(lyrics_browse_id)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict) or not data.get("lyrics"):
            return None
        return LyricsData(
            lyrics=str(data["lyrics"]),
            source=str(data["source"]) if data.get("source") else None,
        )

    def get_liked_songs(self, limit: int = 100) -> list[Track]:
        if not self.is_authenticated:
            return []
        try:
            liked = self._api.get_liked_songs(limit=limit)
        except Exception:  # noqa: BLE001
            return []
        return [t for item in (liked.get("tracks") or []) if (t := _parse_track(item)) is not None]

    def get_library_playlists(self, limit: int = 50) -> list[PlaylistItem]:
        if not self.is_authenticated:
            return []
        try:
            raw = self._api.get_library_playlists(limit=limit) or []
        except Exception:  # noqa: BLE001
            return []
        items: list[PlaylistItem] = []
        for entry in raw:
            pid = entry.get("playlistId") or entry.get("browseId")
            if not pid:
                continue
            count = entry.get("count")
            try:
                count_int = int(count) if count is not None else None
            except (ValueError, TypeError):
                count_int = None
            items.append(
                PlaylistItem(
                    playlist_id=str(pid),
                    title=str(entry.get("title") or "Untitled Playlist"),
                    author="YouTube Music",
                    track_count=count_int,
                    is_local=False,
                )
            )
        return items

    def rate_song(self, video_id: str, rating: str = "LIKE") -> bool:
        if not self.is_authenticated:
            return False
        try:
            self._api.rate_song(video_id, rating=rating)
            return True
        except Exception:  # noqa: BLE001
            return False
