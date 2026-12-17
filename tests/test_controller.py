"""Tests for PlayerController queue, repeat, shuffle, radio autoplay, error retry, and themes."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock

from ytm_cli.art import THEME_ORDER
from ytm_cli.controller import PlayerController
from ytm_cli.models import PlaybackStatus, RepeatMode, Track
from ytm_cli.storage import LibraryStorage
from ytm_cli.stream import StreamInfo


def _make_track(idx: int) -> Track:
    return Track(
        video_id=f"vid0000000{idx}",
        title=f"Track {idx}",
        artists=[f"Artist {idx}"],
        duration_seconds=180,
    )


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


def _build_controller(tmp_path: Path):
    yt = MagicMock()
    yt.is_authenticated = False
    yt.get_radio_tracks.return_value = []

    resolver = MagicMock()
    resolver.resolve.side_effect = lambda vid, force_refresh=False: StreamInfo(
        video_id=vid,
        url=f"https://example.com/{vid}.webm",
        http_headers={"User-Agent": "test"},
        duration=180.0,
        abr=128.0,
        ext="opus",
        resolved_at=time.time(),
    )

    audio = MagicMock()
    audio.volume = 0.8
    audio.muted = False
    audio.is_active = True
    audio.position = 0.0
    audio.duration = 180.0
    audio.frames_played = 0
    audio.buffering = False
    audio.spectrum = (0.0,) * 16
    audio.toggle_pause.return_value = True

    storage = LibraryStorage(tmp_path / "lib.db")
    ctrl = PlayerController(
        ytmusic=yt,
        stream_resolver=resolver,
        audio=audio,
        storage=storage,
        settings_path=tmp_path / "settings.json",
    )
    return ctrl, yt, resolver, audio


def test_play_queue_prefetch_and_repeat_modes(tmp_path: Path) -> None:
    ctrl, yt, resolver, audio = _build_controller(tmp_path)
    t1, t2, t3 = _make_track(1), _make_track(2), _make_track(3)

    ctrl.play_tracks([t1, t2, t3], start_index=0)
    _wait_until(lambda: ctrl.status == PlaybackStatus.PLAYING)

    assert ctrl.current_track == t1
    resolver.prefetch.assert_called_with(t2.video_id)

    # Repeat ONE replays same track on EOF
    ctrl.repeat = RepeatMode.ONE
    ctrl._on_track_end()
    _wait_until(lambda: audio.play.call_count >= 2)
    assert ctrl.current_index == 0

    # Repeat ALL wraps at end
    ctrl.repeat = RepeatMode.ALL
    ctrl.jump_to(2)
    _wait_until(lambda: ctrl.current_index == 2 and ctrl.status == PlaybackStatus.PLAYING)
    ctrl.next_track()
    _wait_until(lambda: ctrl.current_index == 0 and ctrl.status == PlaybackStatus.PLAYING)


def test_enqueue_play_next_remove_and_prev_restart(tmp_path: Path) -> None:
    ctrl, _yt, _resolver, audio = _build_controller(tmp_path)
    t1, t2, t3 = _make_track(1), _make_track(2), _make_track(3)

    ctrl.enqueue(t1)
    _wait_until(lambda: ctrl.status == PlaybackStatus.PLAYING)
    ctrl.enqueue(t3)
    ctrl.play_next(t2)
    assert [t.video_id for t in ctrl.queue] == [t1.video_id, t2.video_id, t3.video_id]

    # prev_track >3s restarts current track via seek(0.0)
    audio.position = 12.5
    ctrl.prev_track()
    audio.seek.assert_called_with(0.0)

    # prev_track <=3s moves to previous
    ctrl.jump_to(1)
    _wait_until(lambda: ctrl.current_index == 1)
    audio.position = 1.0
    ctrl.prev_track()
    _wait_until(lambda: ctrl.current_index == 0)

    ctrl.remove_from_queue(2)
    assert len(ctrl.queue) == 2
    ctrl.clear_queue()
    assert ctrl.queue == []
    assert ctrl.status == PlaybackStatus.IDLE


def test_autoplay_radio_on_queue_end_and_single_error_retry(tmp_path: Path) -> None:
    ctrl, yt, resolver, audio = _build_controller(tmp_path)
    t1 = _make_track(1)
    r1 = _make_track(9)
    yt.get_radio_tracks.return_value = [r1]

    ctrl.play_track(t1, replace_queue=True, seed_radio=False)
    _wait_until(lambda: ctrl.status == PlaybackStatus.PLAYING)

    # Trigger audio error before any frames played -> invalidates cache & retries once
    audio.frames_played = 0
    ctrl._on_audio_error("HTTP 403")
    _wait_until(lambda: resolver.invalidate.called and audio.play.call_count >= 2)

    # Second error does not infinite-loop; transitions to ERROR
    ctrl._on_audio_error("Fatal decode error")
    assert ctrl.status == PlaybackStatus.ERROR
    assert "Fatal decode error" in ctrl.error_message

    # End of queue with autoplay fetches radio and advances
    ctrl.repeat = RepeatMode.OFF
    ctrl.autoplay = True
    ctrl._on_track_end()
    _wait_until(lambda: len(ctrl.queue) == 2 and ctrl.current_index == 1)
    assert ctrl.current_track == r1


def test_theme_set_and_cycle_all_six(tmp_path: Path) -> None:
    ctrl, *_ = _build_controller(tmp_path)
    assert ctrl.theme == "crimson"
    seen = [ctrl.theme]
    for _ in range(len(THEME_ORDER) - 1):
        seen.append(ctrl.cycle_theme())
    assert seen == THEME_ORDER
    # Wraps back to crimson
    assert ctrl.cycle_theme() == "crimson"
    assert ctrl.set_theme("nord") == "nord"
    ctrl.shutdown()
