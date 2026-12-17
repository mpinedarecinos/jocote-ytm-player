"""Tests for DirectAudioEngine and isolated child-process AudioEngine IPC."""

from __future__ import annotations

import shutil
import time
import numpy as np
import pytest

from ytm_cli.audio import AudioEngine


class FakeOutputStream:
    """Deterministic in-memory PortAudio OutputStream substitute for testing."""

    def __init__(self, samplerate, channels, dtype, blocksize, callback):
        self.samplerate = samplerate
        self.channels = channels
        self.dtype = dtype
        self.blocksize = blocksize
        self.callback = callback
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True

    def pull_block(self) -> np.ndarray:
        buf = np.zeros((self.blocksize, self.channels), dtype=np.float32)
        self.callback(buf, self.blocksize, None, None)
        return buf


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is required")
def test_audio_engine_decode_fft_pause_volume_seek_and_eof() -> None:
    streams: list[FakeOutputStream] = []
    eof_calls: list[int] = []

    def factory(**kwargs):
        st = FakeOutputStream(**kwargs)
        streams.append(st)
        return st

    engine = AudioEngine(
        output_stream_factory=factory,
        on_track_end=lambda: eof_calls.append(1),
    )

    try:
        engine.play(
            source="sine=frequency=440:sample_rate=44100:duration=1",
            duration=1.0,
            input_args=["-f", "lavfi"],
        )
        assert len(streams) == 1
        st = streams[0]
        assert st.started is True

        deadline = time.monotonic() + 3.0
        non_silent_blocks = []
        while time.monotonic() < deadline and len(non_silent_blocks) < 3:
            blk = st.pull_block()
            if np.max(np.abs(blk)) > 0.01:
                non_silent_blocks.append(blk)
            else:
                time.sleep(0.01)

        assert len(non_silent_blocks) >= 3
        assert engine.frames_played > 0
        # 440Hz sine wave lights up FFT spectrum bands outside the callback
        assert max(engine.spectrum) > 0.05

        prev_frames = engine.frames_played
        assert engine.toggle_pause() is True
        paused_blk = st.pull_block()
        assert np.all(paused_blk == 0.0)
        assert engine.frames_played == prev_frames
        assert max(engine.spectrum) == 0.0

        engine.resume()
        assert engine.toggle_mute() is True
        muted_blk = st.pull_block()
        assert np.all(muted_blk == 0.0)
        assert engine.frames_played > prev_frames

        engine.toggle_mute()
        engine.set_volume(0.25)
        assert engine.volume == 0.25

        drain_deadline = time.monotonic() + 4.0
        while time.monotonic() < drain_deadline and not eof_calls:
            st.pull_block()
            time.sleep(0.002)

        assert len(eof_calls) == 1

        engine.play(
            source="sine=frequency=880:sample_rate=44100:duration=1",
            duration=1.0,
            input_args=["-f", "lavfi"],
        )
        engine.seek(0.4)
        assert engine.position >= 0.39
    finally:
        engine.close()
        assert engine.is_active is False


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is required")
def test_isolated_audio_worker_ipc_and_gil_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YTM_AUDIO_NULL_OUTPUT", "1")
    eof_calls: list[int] = []
    errors: list[str] = []

    engine = AudioEngine(
        isolated=True,
        on_track_end=lambda: eof_calls.append(1),
        on_error=lambda m: errors.append(m),
    )

    try:
        engine.play(
            source="sine=frequency=440:sample_rate=44100:duration=1.5",
            duration=1.5,
            input_args=["-f", "lavfi"],
        )

        # Wait for worker to start decoding & emitting telemetry
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and engine.frames_played == 0:
            time.sleep(0.02)

        assert errors == []
        assert engine.frames_played > 0
        assert engine.position > 0.0
        assert max(engine.spectrum) > 0.05

        # Hog parent Python GIL for 350ms (simulating heavy CSS recalc / resize storm)
        frames_before = engine.frames_played
        hog_end = time.monotonic() + 0.35
        x = 0
        while time.monotonic() < hog_end:
            x = (x + 1) * 3 % 1000003
        # Allow one telemetry tick to arrive after parent releases GIL
        time.sleep(0.12)
        assert engine.frames_played > frames_before

        # Pause, rapid toggle_pause IPC race check, volume, mute, resume, seek
        assert engine.toggle_pause() is True
        time.sleep(0.15)
        assert engine.paused is True
        assert max(engine.spectrum) == 0.0
        assert engine.toggle_pause() is False
        assert engine.paused is False
        assert engine.toggle_pause() is True
        time.sleep(0.12)
        assert engine.paused is True
        engine.set_volume(0.3)
        assert engine.volume == 0.3
        assert engine.toggle_mute() is True
        assert engine.muted is True
        assert engine.toggle_mute() is False
        engine.resume()
        assert engine.paused is False

        engine.seek(1.0)
        assert engine.position >= 0.95

        # Wait for natural EOF
        eof_deadline = time.monotonic() + 4.0
        while time.monotonic() < eof_deadline and not eof_calls:
            time.sleep(0.02)
        assert len(eof_calls) == 1
    finally:
        proc = engine._worker
        engine.close()
        if proc is not None:
            assert proc.poll() is not None
