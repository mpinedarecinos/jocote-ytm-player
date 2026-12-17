"""Direct audio stream resolution and TTL caching via yt-dlp."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

from yt_dlp import YoutubeDL


_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_video_id(text: str) -> str | None:
    """Extract an 11-character YouTube video ID from a URL or bare ID string."""
    cleaned = text.strip()
    if _VIDEO_ID_RE.match(cleaned):
        return cleaned
    if not cleaned.startswith(("http://", "https://")):
        return None
    parsed = urlparse(cleaned)
    host = (parsed.netloc or "").lower()
    if host.endswith("youtu.be"):
        candidate = parsed.path.lstrip("/").split("/")[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None
    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        v = qs.get("v", [None])[0]
        if v and _VIDEO_ID_RE.match(v):
            return v
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
            if _VIDEO_ID_RE.match(parts[1]):
                return parts[1]
    return None


@dataclass
class StreamInfo:
    """Resolved direct audio stream details."""

    video_id: str
    url: str
    http_headers: dict[str, str]
    duration: float = 0.0
    abr: float | None = None
    ext: str | None = None
    resolved_at: float = 0.0


class StreamResolver:
    """Thread-safe yt-dlp audio stream resolver with TTL caching and prefetching."""

    def __init__(self, ttl_seconds: float = 7200.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._cache: dict[str, StreamInfo] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ytm-prefetch")

    @staticmethod
    def _extract_from_url(watch_url: str) -> dict[str, Any]:
        ydl_opts = {
            "format": "bestaudio/best",
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "cachedir": False,
        }
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(watch_url, download=False)
        if not isinstance(info, dict):
            raise RuntimeError(f"Unexpected yt-dlp result for {watch_url}")
        return info

    @staticmethod
    def _pick_stream_url(info: dict[str, Any]) -> tuple[str, dict[str, str], float | None, str | None]:
        url = info.get("url")
        headers = dict(info.get("http_headers") or {})
        abr = info.get("abr")
        ext = info.get("ext")
        if url:
            return str(url), {str(k): str(v) for k, v in headers.items()}, abr, ext

        formats = info.get("formats") or []
        audio_only = [
            f
            for f in formats
            if f.get("url") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
        ]
        candidates = audio_only or [f for f in formats if f.get("url")]
        if not candidates:
            raise RuntimeError("No playable audio stream URL returned by yt-dlp.")
        best = max(candidates, key=lambda f: float(f.get("abr") or f.get("tbr") or 0.0))
        best_headers = dict(best.get("http_headers") or headers)
        return (
            str(best["url"]),
            {str(k): str(v) for k, v in best_headers.items()},
            best.get("abr"),
            best.get("ext"),
        )

    def resolve(self, video_id: str, force_refresh: bool = False) -> StreamInfo:
        """Resolve a video_id to a direct audio stream URL, using TTL cache if valid."""
        now = time.time()
        if not force_refresh:
            with self._lock:
                cached = self._cache.get(video_id)
                if cached and (now - cached.resolved_at) < self.ttl_seconds:
                    return cached

        urls_to_try = [
            f"https://music.youtube.com/watch?v={video_id}",
            f"https://www.youtube.com/watch?v={video_id}",
        ]
        last_exc: Exception | None = None
        info: dict[str, Any] | None = None
        for watch_url in urls_to_try:
            try:
                info = self._extract_from_url(watch_url)
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc

        if info is None:
            raise RuntimeError(f"Failed to resolve stream for {video_id}: {last_exc}")

        stream_url, headers, abr, ext = self._pick_stream_url(info)
        duration = float(info.get("duration") or 0.0)
        resolved = StreamInfo(
            video_id=video_id,
            url=stream_url,
            http_headers=headers,
            duration=duration,
            abr=float(abr) if abr is not None else None,
            ext=str(ext) if ext else None,
            resolved_at=time.time(),
        )
        with self._lock:
            self._cache[video_id] = resolved
        return resolved

    def invalidate(self, video_id: str) -> None:
        """Remove a video_id from the stream cache."""
        with self._lock:
            self._cache.pop(video_id, None)

    def prefetch(self, video_id: str) -> None:
        """Warm the stream cache asynchronously in the background."""
        with self._lock:
            cached = self._cache.get(video_id)
            if cached and (time.time() - cached.resolved_at) < self.ttl_seconds:
                return

        def _worker() -> None:
            try:
                self.resolve(video_id)
            except Exception:  # noqa: BLE001
                pass

        self._executor.submit(_worker)

    def shutdown(self) -> None:
        """Shut down background prefetch executor."""
        self._executor.shutdown(wait=False)
