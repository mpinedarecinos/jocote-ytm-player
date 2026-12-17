"""Player controller coordinating queue, stream resolution, audio engine, and storage."""

from __future__ import annotations

import random
import threading
from pathlib import Path
from typing import Callable

from ytm_cli.audio import AudioEngine
from ytm_cli.config import AppSettings, VALID_THEMES, get_settings_path, load_settings, save_settings
from ytm_cli.models import PlaybackStatus, RepeatMode, Track
from ytm_cli.storage import LibraryStorage
from ytm_cli.stream import StreamInfo, StreamResolver
from ytm_cli.ytmusic import YTMusicClient


class PlayerController:
    """High-level music player state machine and queue coordinator."""

    def __init__(
        self,
        ytmusic: YTMusicClient | None = None,
        stream_resolver: StreamResolver | None = None,
        audio: AudioEngine | None = None,
        storage: LibraryStorage | None = None,
        settings_path: Path | None = None,
    ) -> None:
        self.ytmusic = ytmusic or YTMusicClient()
        self.stream_resolver = stream_resolver or StreamResolver()
        self.storage = storage or LibraryStorage()
        self._settings_path = settings_path or get_settings_path()
        self._settings: AppSettings = load_settings(self._settings_path)

        self.audio = audio or AudioEngine()
        self.audio.on_track_end = self._on_track_end
        self.audio.on_error = self._on_audio_error
        self.audio.set_volume(self._settings.volume)

        self._lock = threading.RLock()
        self._load_gen: int = 0
        self._retried_current: bool = False

        self.queue: list[Track] = []
        self.current_index: int = -1
        self.status: PlaybackStatus = PlaybackStatus.IDLE
        self.error_message: str = ""
        self.shuffle: bool = self._settings.shuffle
        self.repeat: RepeatMode = RepeatMode(self._settings.repeat)
        self.autoplay: bool = self._settings.autoplay
        self.theme: str = self._settings.theme if self._settings.theme in VALID_THEMES else "crimson"
        self.current_stream_info: StreamInfo | None = None
        self.listeners: list[Callable[[], None]] = []

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self.listeners:
                self.listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self.listeners:
                self.listeners.remove(cb)

    def _notify(self) -> None:
        with self._lock:
            callbacks = list(self.listeners)
        for cb in callbacks:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass

    def _persist_settings(self) -> None:
        self._settings = AppSettings(
            volume=self.audio.volume,
            autoplay=self.autoplay,
            shuffle=self.shuffle,
            repeat=self.repeat.value,
            audio_quality=self._settings.audio_quality,
            theme=self.theme,
        )
        try:
            save_settings(self._settings, self._settings_path)
        except Exception:  # noqa: BLE001
            pass

    @property
    def current_track(self) -> Track | None:
        with self._lock:
            if 0 <= self.current_index < len(self.queue):
                return self.queue[self.current_index]
            return None

    @property
    def effective_status(self) -> PlaybackStatus:
        with self._lock:
            if self.status == PlaybackStatus.PLAYING and self.audio.buffering:
                return PlaybackStatus.BUFFERING
            return self.status

    @property
    def position(self) -> float:
        return self.audio.position

    @property
    def duration(self) -> float:
        dur = self.audio.duration
        if dur > 0:
            return dur
        track = self.current_track
        return float(track.duration_seconds) if track else 0.0

    def play_track(
        self,
        track: Track,
        replace_queue: bool = False,
        seed_radio: bool = True,
    ) -> None:
        """Play a single track, optionally replacing the queue and seeding radio."""
        with self._lock:
            if replace_queue or not self.queue:
                self.queue = [track]
                self.current_index = 0
                should_seed = self.autoplay and seed_radio
            else:
                existing_idx = next(
                    (i for i, t in enumerate(self.queue) if t.video_id == track.video_id),
                    None,
                )
                if existing_idx is not None:
                    self.current_index = existing_idx
                else:
                    self.queue.append(track)
                    self.current_index = len(self.queue) - 1
                should_seed = False

        self._start_loading_current()
        if should_seed:
            threading.Thread(
                target=self._seed_radio_async,
                args=(track.video_id,),
                daemon=True,
                name="ytm-seed-radio",
            ).start()

    def _seed_radio_async(self, video_id: str) -> None:
        try:
            radio_tracks = self.ytmusic.get_radio_tracks(video_id, limit=20)
        except Exception:  # noqa: BLE001
            return
        if not radio_tracks:
            return
        added = False
        with self._lock:
            if self.current_track and self.current_track.video_id == video_id:
                existing_ids = {t.video_id for t in self.queue}
                for t in radio_tracks:
                    if t.video_id not in existing_ids:
                        self.queue.append(t)
                        existing_ids.add(t.video_id)
                        added = True
        if added:
            self._prefetch_next()
            self._notify()

    def play_tracks(self, tracks: list[Track], start_index: int = 0) -> None:
        """Replace queue with `tracks` and start playing at `start_index`."""
        if not tracks:
            return
        with self._lock:
            self.queue = list(tracks)
            self.current_index = max(0, min(start_index, len(self.queue) - 1))
        self._start_loading_current()

    def enqueue(self, track: Track) -> None:
        """Append a track to the end of the queue; starts playing if idle."""
        start_now = False
        with self._lock:
            self.queue.append(track)
            if self.current_index < 0 or self.status == PlaybackStatus.IDLE:
                self.current_index = len(self.queue) - 1
                start_now = True
        if start_now:
            self._start_loading_current()
        else:
            self._prefetch_next()
            self._notify()

    def play_next(self, track: Track) -> None:
        """Insert a track immediately after the current track."""
        start_now = False
        with self._lock:
            if not self.queue or self.current_index < 0:
                self.queue = [track]
                self.current_index = 0
                start_now = True
            else:
                self.queue.insert(self.current_index + 1, track)
        if start_now:
            self._start_loading_current()
        else:
            self._prefetch_next()
            self._notify()

    def remove_from_queue(self, index: int) -> None:
        """Remove a track from the queue by index."""
        reload_needed = False
        stop_needed = False
        with self._lock:
            if not (0 <= index < len(self.queue)):
                return
            self.queue.pop(index)
            if not self.queue:
                self.current_index = -1
                stop_needed = True
            elif index < self.current_index:
                self.current_index -= 1
            elif index == self.current_index:
                if self.current_index >= len(self.queue):
                    self.current_index = len(self.queue) - 1
                reload_needed = True

        if stop_needed:
            self.stop()
        elif reload_needed:
            self._start_loading_current()
        else:
            self._notify()

    def clear_queue(self) -> None:
        """Stop playback and clear the queue."""
        with self._lock:
            self.queue.clear()
            self.current_index = -1
        self.stop()

    def jump_to(self, index: int) -> None:
        """Jump to a specific queue index and play it."""
        with self._lock:
            if not (0 <= index < len(self.queue)):
                return
            self.current_index = index
        self._start_loading_current()

    def move_queue_item(self, old_idx: int, new_idx: int) -> None:
        """Move a queued item from old_idx to new_idx, preserving current_index."""
        with self._lock:
            if not (0 <= old_idx < len(self.queue) and 0 <= new_idx < len(self.queue)):
                return
            if old_idx == new_idx:
                return
            current_item = self.current_track
            item = self.queue.pop(old_idx)
            self.queue.insert(new_idx, item)
            if current_item is not None:
                if old_idx == self.current_index:
                    self.current_index = new_idx
                else:
                    # Re-locate exact object identity if possible
                    for i, q in enumerate(self.queue):
                        if q is current_item:
                            self.current_index = i
                            break
        self._notify()

    def _pick_next_index_locked(self) -> int | None:
        if not self.queue:
            return None
        if self.shuffle and len(self.queue) > 1:
            candidates = [i for i in range(len(self.queue)) if i != self.current_index]
            return random.choice(candidates)
        nxt = self.current_index + 1
        if nxt < len(self.queue):
            return nxt
        if self.repeat == RepeatMode.ALL:
            return 0
        return None

    def next_track(self) -> None:
        """Advance to the next track (or fetch autoplay radio at queue end)."""
        fetch_radio_for: str | None = None
        with self._lock:
            if not self.queue:
                return
            nxt = self._pick_next_index_locked()
            if nxt is not None:
                self.current_index = nxt
            elif self.autoplay and self.current_track is not None:
                fetch_radio_for = self.current_track.video_id
            else:
                self.status = PlaybackStatus.IDLE
                self._notify()
                return

        if fetch_radio_for is not None:
            threading.Thread(
                target=self._fetch_and_play_radio,
                args=(fetch_radio_for,),
                daemon=True,
                name="ytm-radio-next",
            ).start()
            return

        self._start_loading_current()

    def _fetch_and_play_radio(self, seed_video_id: str) -> None:
        with self._lock:
            self._load_gen += 1
            gen = self._load_gen
            self.status = PlaybackStatus.LOADING
            self.error_message = ""
        self._notify()

        try:
            radio = self.ytmusic.get_radio_tracks(seed_video_id, limit=20)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if gen == self._load_gen:
                    self.status = PlaybackStatus.ERROR
                    self.error_message = f"Radio lookup failed: {exc}"
            self._notify()
            return

        with self._lock:
            if gen != self._load_gen:
                return
            existing_ids = {t.video_id for t in self.queue}
            added = [t for t in radio if t.video_id not in existing_ids]
            if not added:
                self.status = PlaybackStatus.IDLE
                self._notify()
                return
            start_idx = len(self.queue)
            self.queue.extend(added)
            self.current_index = start_idx

        self._start_loading_current()

    def prev_track(self) -> None:
        """Restart current track if >3s elapsed, otherwise go to previous track."""
        if self.audio.is_active and self.audio.position > 3.0:
            self.seek(0.0)
            return
        with self._lock:
            if not self.queue:
                return
            if self.current_index > 0:
                self.current_index -= 1
            elif self.repeat == RepeatMode.ALL:
                self.current_index = len(self.queue) - 1
            else:
                self.current_index = 0
        self._start_loading_current()

    def toggle_pause(self) -> bool:
        """Toggle pause state if active. Returns True if paused."""
        with self._lock:
            if not self.audio.is_active:
                return False
            paused = self.audio.toggle_pause()
            self.status = PlaybackStatus.PAUSED if paused else PlaybackStatus.PLAYING
        self._notify()
        return paused

    def stop(self) -> None:
        """Stop current audio playback."""
        with self._lock:
            self._load_gen += 1
            self.status = PlaybackStatus.IDLE
            self.error_message = ""
            self.current_stream_info = None
        self.audio.stop()
        self._notify()

    def seek(self, seconds: float) -> None:
        """Seek to an absolute position in seconds."""
        if not self.audio.is_active:
            return
        self.audio.seek(seconds)
        self._notify()

    def seek_relative(self, delta: float) -> None:
        """Seek relative to current playback position."""
        if not self.audio.is_active:
            return
        target = max(0.0, self.audio.position + delta)
        self.audio.seek(target)
        self._notify()

    def set_volume(self, vol: float) -> None:
        self.audio.set_volume(vol)
        self._persist_settings()
        self._notify()

    def adjust_volume(self, delta: float) -> None:
        self.set_volume(self.audio.volume + delta)

    def toggle_mute(self) -> bool:
        muted = self.audio.toggle_mute()
        self._notify()
        return muted

    def toggle_shuffle(self) -> bool:
        with self._lock:
            self.shuffle = not self.shuffle
            val = self.shuffle
        self._persist_settings()
        self._notify()
        return val

    def cycle_repeat(self) -> RepeatMode:
        with self._lock:
            order = [RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE]
            idx = order.index(self.repeat)
            self.repeat = order[(idx + 1) % len(order)]
            val = self.repeat
        self._persist_settings()
        self._notify()
        return val

    def toggle_autoplay(self) -> bool:
        with self._lock:
            self.autoplay = not self.autoplay
            val = self.autoplay
        self._persist_settings()
        self._notify()
        return val

    def set_theme(self, name: str) -> str:
        cleaned = name.strip().lower()
        if cleaned not in VALID_THEMES:
            raise ValueError(f"Unknown theme '{name}'. Choose from: {', '.join(sorted(VALID_THEMES))}")
        with self._lock:
            self.theme = cleaned
        self._persist_settings()
        self._notify()
        return cleaned

    def cycle_theme(self) -> str:
        order = ["crimson", "cyber", "emerald", "amber", "lavender", "nord", "miku"]
        with self._lock:
            idx = order.index(self.theme) if self.theme in order else 0
            self.theme = order[(idx + 1) % len(order)]
            val = self.theme
        self._persist_settings()
        self._notify()
        return val

    def _prefetch_next(self) -> None:
        with self._lock:
            if not self.queue or self.shuffle:
                return
            nxt = self.current_index + 1
            if nxt < len(self.queue):
                vid = self.queue[nxt].video_id
            elif self.repeat == RepeatMode.ALL:
                vid = self.queue[0].video_id
            else:
                return
        self.stream_resolver.prefetch(vid)

    def _start_loading_current(self, retry: bool = False) -> None:
        with self._lock:
            track = self.current_track
            if track is None:
                self.status = PlaybackStatus.IDLE
                self._notify()
                return
            self._load_gen += 1
            gen = self._load_gen
            self._retried_current = retry
            self.status = PlaybackStatus.LOADING
            self.error_message = ""
        self.audio.stop()
        self._notify()

        threading.Thread(
            target=self._load_current_track_worker,
            args=(gen, track, retry),
            daemon=True,
            name=f"ytm-load-{gen}",
        ).start()

    def _load_current_track_worker(self, gen: int, track: Track, retry: bool) -> None:
        try:
            stream_info = self.stream_resolver.resolve(track.video_id, force_refresh=retry)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if gen != self._load_gen:
                    return
                self.status = PlaybackStatus.ERROR
                self.error_message = str(exc)
            self._notify()
            return

        with self._lock:
            if gen != self._load_gen:
                return

        duration = stream_info.duration if stream_info.duration > 0 else float(track.duration_seconds)
        try:
            self.audio.play(
                source=stream_info.url,
                headers=stream_info.http_headers,
                duration=duration,
            )
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if gen != self._load_gen:
                    return
                self.status = PlaybackStatus.ERROR
                self.error_message = str(exc)
            self._notify()
            return

        try:
            self.storage.record_history(track)
        except Exception:  # noqa: BLE001
            pass

        self._prefetch_next()

        with self._lock:
            if gen != self._load_gen:
                self.audio.stop()
                return
            self.current_stream_info = stream_info
            self.status = PlaybackStatus.PLAYING

        self._notify()

    def _on_track_end(self) -> None:
        with self._lock:
            if self.repeat == RepeatMode.ONE and self.current_track is not None:
                replay = True
            else:
                replay = False
        if replay:
            self._start_loading_current()
        else:
            self.next_track()

    def _on_audio_error(self, msg: str) -> None:
        retry_track: Track | None = None
        with self._lock:
            if not self._retried_current and self.audio.frames_played == 0 and self.current_track is not None:
                retry_track = self.current_track
            else:
                self.status = PlaybackStatus.ERROR
                self.error_message = msg

        if retry_track is not None:
            self.stream_resolver.invalidate(retry_track.video_id)
            self._start_loading_current(retry=True)
        else:
            self._notify()

    def shutdown(self) -> None:
        """Cleanly shut down audio worker, ffmpeg, and background resolvers."""
        self.stop()
        if hasattr(self.audio, "close"):
            self.audio.close()
        self.stream_resolver.shutdown()
