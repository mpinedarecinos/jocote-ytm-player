"""Isolated child-process audio worker for glitch-free PortAudio playback."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any

import numpy as np

from ytm_cli.audio import DirectAudioEngine


def _boost_windows_priority() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetPriorityClass(handle, 0x00008000)  # ABOVE_NORMAL_PRIORITY_CLASS
    except Exception:  # noqa: BLE001
        pass


class _NullOutputStream:
    """Real-time paced dummy output stream for headless CI tests."""

    def __init__(self, samplerate: int, channels: int, dtype: str, blocksize: int, callback: Any) -> None:
        self.samplerate = samplerate
        self.channels = channels
        self.blocksize = blocksize
        self.callback = callback
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        interval = max(0.01, self.blocksize / float(self.samplerate))

        def _loop() -> None:
            buf = np.zeros((self.blocksize, self.channels), dtype=np.float32)
            while not self._stop_event.is_set():
                self.callback(buf, self.blocksize, None, None)
                self._stop_event.wait(interval)

        self._thread = threading.Thread(target=_loop, daemon=True, name="ytm-null-audio")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)

    def close(self) -> None:
        self.stop()


def main() -> None:
    _boost_windows_priority()

    write_lock = threading.Lock()
    state_lock = threading.RLock()
    current_gen = 0
    stop_event = threading.Event()

    def emit(payload: dict[str, Any]) -> None:
        with write_lock:
            try:
                sys.stdout.write(json.dumps(payload) + "\n")
                sys.stdout.flush()
            except OSError:
                pass

    factory = _NullOutputStream if os.environ.get("YTM_AUDIO_NULL_OUTPUT") == "1" else None
    engine = DirectAudioEngine(output_stream_factory=factory)

    def _on_eof() -> None:
        with state_lock:
            gen = current_gen
        emit({"type": "eof", "gen": gen})

    def _on_error(msg: str) -> None:
        with state_lock:
            gen = current_gen
        emit({"type": "error", "gen": gen, "message": msg})

    engine.on_track_end = _on_eof
    engine.on_error = _on_error

    def _telemetry_loop() -> None:
        while not stop_event.is_set():
            with state_lock:
                gen = current_gen
            active = engine.is_active
            if active:
                rms, spec = engine.sample_telemetry()
                emit(
                    {
                        "type": "state",
                        "gen": gen,
                        "active": True,
                        "paused": engine.paused,
                        "buffering": engine.buffering,
                        "frames_played": engine.frames_played,
                        "seek_offset": engine._seek_offset,
                        "duration": engine.duration,
                        "rms": round(rms, 5),
                        "spectrum": [round(v, 4) for v in spec],
                    }
                )
                stop_event.wait(0.08)
            else:
                stop_event.wait(0.25)

    telem_thread = threading.Thread(target=_telemetry_loop, daemon=True, name="ytm-worker-telemetry")
    telem_thread.start()

    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                cmd_obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(cmd_obj, dict):
                continue

            cmd = cmd_obj.get("cmd")
            if cmd == "quit":
                break
            if cmd == "play":
                with state_lock:
                    current_gen = int(cmd_obj.get("gen", 0))
                try:
                    engine.play(
                        source=str(cmd_obj["source"]),
                        headers=dict(cmd_obj.get("headers") or {}),
                        duration=float(cmd_obj.get("duration") or 0.0),
                        start_seconds=float(cmd_obj.get("start_seconds") or 0.0),
                        input_args=cmd_obj.get("input_args"),
                    )
                except Exception as exc:  # noqa: BLE001
                    _on_error(str(exc))
            elif cmd == "pause":
                engine.pause()
            elif cmd == "resume":
                engine.resume()
            elif cmd == "seek":
                with state_lock:
                    current_gen = int(cmd_obj.get("gen", current_gen))
                engine.seek(float(cmd_obj.get("seconds") or 0.0))
            elif cmd == "stop":
                with state_lock:
                    current_gen = int(cmd_obj.get("gen", current_gen))
                engine.stop()
            elif cmd == "volume":
                engine.set_volume(float(cmd_obj.get("value", 0.8)))
            elif cmd == "mute":
                want_muted = bool(cmd_obj.get("value", False))
                if engine.muted != want_muted:
                    engine.toggle_mute()
    finally:
        stop_event.set()
        engine.close()


if __name__ == "__main__":
    main()
