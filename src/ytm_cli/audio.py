"""FFmpeg + PortAudio (sounddevice) streaming audio engine with process isolation."""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import weakref
from typing import Any, Callable

import numpy as np
import sounddevice as sd


_ALLOWED_HEADERS = {"user-agent", "cookie", "referer", "origin"}
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def _build_ffmpeg_headers(headers: dict[str, str] | None) -> str | None:
    if not headers:
        return None
    lines: list[str] = []
    for key, value in headers.items():
        if key.lower() in _ALLOWED_HEADERS and value:
            clean_val = str(value).replace("\r", "").replace("\n", "")
            lines.append(f"{key}: {clean_val}\r\n")
    return "".join(lines) if lines else None


class DirectAudioEngine:
    """In-process FFmpeg -> PCM queue -> PortAudio output stream engine."""

    SAMPLE_RATE: int = 44100
    CHANNELS: int = 2
    BLOCK_SIZE: int = 4096
    BYTES_PER_FRAME: int = CHANNELS * 4  # float32 = 4 bytes per sample
    NUM_BANDS: int = 16

    def __init__(
        self,
        ffmpeg_path: str | None = None,
        output_stream_factory: Callable[..., Any] | None = None,
        on_track_end: Callable[[], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path or shutil.which("ffmpeg")
        self._uses_default_stream = output_stream_factory is None
        self._output_stream_factory = output_stream_factory or sd.OutputStream
        self.on_track_end = on_track_end
        self.on_error = on_error

        self._lock = threading.RLock()
        self._generation: int = 0
        self._pcm_queue: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=120)
        self._proc: subprocess.Popen[bytes] | None = None
        self._stream: Any | None = None
        self._reader_thread: threading.Thread | None = None

        self._source: str | None = None
        self._headers: dict[str, str] = {}
        self._input_args: list[str] | None = None
        self._duration: float = 0.0
        self._seek_offset: float = 0.0
        self._frames_played: int = 0

        self._paused: bool = False
        self._muted: bool = False
        self._volume: float = 0.8
        self._buffering: bool = False
        self._is_active: bool = False
        self._eof_signaled_gen: int = -1
        self._callback_remainder: np.ndarray | None = None
        self._callback_gen: int = 0

        # Telemetry computed lazily outside PortAudio callback
        self._latest_samples: np.ndarray | None = None
        self._last_telemetry_frames: int = -1
        self._rms: float = 0.0
        self._spectrum: tuple[float, ...] = (0.0,) * self.NUM_BANDS
        self._hann_window: np.ndarray = np.hanning(self.BLOCK_SIZE).astype(np.float32)
        freqs = np.fft.rfftfreq(self.BLOCK_SIZE, d=1.0 / self.SAMPLE_RATE)
        edges = np.geomspace(40.0, 14000.0, self.NUM_BANDS + 1)
        self._band_slices: list[tuple[int, int]] = []
        for idx in range(self.NUM_BANDS):
            lo = int(np.searchsorted(freqs, edges[idx], side="left"))
            hi = int(np.searchsorted(freqs, edges[idx + 1], side="right"))
            if hi <= lo:
                hi = min(len(freqs), lo + 1)
            self._band_slices.append((lo, hi))

    def _stop_playback_locked(self) -> None:
        self._generation += 1
        self._is_active = False
        self._buffering = False
        self._rms = 0.0
        self._spectrum = (0.0,) * self.NUM_BANDS
        self._latest_samples = None
        self._last_telemetry_frames = -1
        self._callback_remainder = None

        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass

        while True:
            try:
                self._pcm_queue.get_nowait()
            except queue.Empty:
                break

    def play(
        self,
        source: str,
        headers: dict[str, str] | None = None,
        duration: float = 0.0,
        start_seconds: float = 0.0,
        input_args: list[str] | None = None,
    ) -> None:
        """Start streaming and playing audio from `source`."""
        if not self.ffmpeg_path:
            raise RuntimeError("ffmpeg executable not found on PATH.")

        with self._lock:
            self._stop_playback_locked()
            gen = self._generation
            self._callback_gen = gen
            self._source = source
            self._headers = dict(headers or {})
            self._input_args = list(input_args) if input_args else None
            self._duration = max(0.0, float(duration))
            self._seek_offset = max(0.0, float(start_seconds))
            self._frames_played = 0
            self._paused = False
            self._buffering = True
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            self._latest_samples = None
            self._last_telemetry_frames = -1
            self._is_active = True
            self._pcm_queue = queue.Queue(maxsize=120)

            cmd: list[str] = [self.ffmpeg_path, "-hide_banner", "-loglevel", "error"]
            if source.startswith(("http://", "https://")):
                cmd.extend(
                    [
                        "-reconnect",
                        "1",
                        "-reconnect_streamed",
                        "1",
                        "-reconnect_delay_max",
                        "5",
                    ]
                )
            header_str = _build_ffmpeg_headers(headers)
            if header_str:
                cmd.extend(["-headers", header_str])
            if start_seconds > 0.05:
                cmd.extend(["-ss", f"{start_seconds:.3f}"])
            if input_args:
                cmd.extend(input_args)
            cmd.extend(
                [
                    "-i",
                    source,
                    "-vn",
                    "-f",
                    "f32le",
                    "-ac",
                    str(self.CHANNELS),
                    "-ar",
                    str(self.SAMPLE_RATE),
                    "pipe:1",
                ]
            )

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            self._proc = proc

            pcm_queue = self._pcm_queue
            reader = threading.Thread(
                target=self._reader_loop,
                args=(gen, proc, pcm_queue),
                daemon=True,
                name=f"ytm-ffmpeg-reader-{gen}",
            )
            self._reader_thread = reader
            reader.start()

            def _cb(outdata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
                self._audio_callback(gen, pcm_queue, outdata, frames, time_info, status)

            if self._uses_default_stream:
                try:
                    stream = sd.OutputStream(
                        samplerate=self.SAMPLE_RATE,
                        channels=self.CHANNELS,
                        dtype="float32",
                        blocksize=self.BLOCK_SIZE,
                        latency="high",
                        callback=_cb,
                    )
                except Exception:  # noqa: BLE001
                    stream = sd.OutputStream(
                        samplerate=self.SAMPLE_RATE,
                        channels=self.CHANNELS,
                        dtype="float32",
                        blocksize=self.BLOCK_SIZE,
                        callback=_cb,
                    )
            else:
                stream = self._output_stream_factory(
                    samplerate=self.SAMPLE_RATE,
                    channels=self.CHANNELS,
                    dtype="float32",
                    blocksize=self.BLOCK_SIZE,
                    callback=_cb,
                )
            self._stream = stream
            stream.start()

    def _put_queue_item(
        self, gen: int, pcm_queue: queue.Queue[np.ndarray | None], item: np.ndarray | None
    ) -> bool:
        while gen == self._generation:
            try:
                pcm_queue.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _reader_loop(
        self,
        gen: int,
        proc: subprocess.Popen[bytes],
        pcm_queue: queue.Queue[np.ndarray | None],
    ) -> None:
        chunk_bytes = self.BLOCK_SIZE * self.BYTES_PER_FRAME
        buf = bytearray()
        total_frames_decoded = 0
        stdout = proc.stdout
        try:
            if stdout is not None:
                while gen == self._generation:
                    data = stdout.read(chunk_bytes - len(buf))
                    if not data:
                        break
                    buf.extend(data)
                    if len(buf) >= chunk_bytes:
                        usable = (len(buf) // self.BYTES_PER_FRAME) * self.BYTES_PER_FRAME
                        arr = np.frombuffer(bytes(buf[:usable]), dtype="<f4").reshape(-1, self.CHANNELS).copy()
                        del buf[:usable]
                        total_frames_decoded += len(arr)
                        if not self._put_queue_item(gen, pcm_queue, arr):
                            return

                if gen == self._generation and len(buf) >= self.BYTES_PER_FRAME:
                    usable = (len(buf) // self.BYTES_PER_FRAME) * self.BYTES_PER_FRAME
                    arr = np.frombuffer(bytes(buf[:usable]), dtype="<f4").reshape(-1, self.CHANNELS).copy()
                    total_frames_decoded += len(arr)
                    self._put_queue_item(gen, pcm_queue, arr)
        finally:
            stderr_msg = ""
            if proc.stderr is not None:
                try:
                    stderr_bytes = proc.stderr.read()
                    if stderr_bytes:
                        stderr_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
                except Exception:  # noqa: BLE001
                    pass
            try:
                returncode = proc.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                returncode = -1

            if gen == self._generation:
                if returncode != 0 and total_frames_decoded == 0:
                    msg = stderr_msg or f"ffmpeg exited with status {returncode}"
                    threading.Thread(
                        target=self._dispatch_error,
                        args=(gen, msg),
                        daemon=True,
                    ).start()
                else:
                    self._put_queue_item(gen, pcm_queue, None)

    def _dispatch_error(self, gen: int, msg: str) -> None:
        if gen != self._generation:
            return
        with self._lock:
            if gen != self._generation:
                return
            self._stop_playback_locked()
        if self.on_error is not None:
            self.on_error(msg)

    def _handle_eof(self, gen: int) -> None:
        with self._lock:
            if gen != self._generation:
                return
            self._stop_playback_locked()
        if self.on_track_end is not None:
            self.on_track_end()

    def _audio_callback(
        self,
        gen: int,
        pcm_queue: queue.Queue[np.ndarray | None],
        outdata: np.ndarray,
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        if gen != self._generation or self._paused:
            outdata.fill(0.0)
            self._latest_samples = None
            return

        written = 0
        hit_eof = False

        while written < frames:
            rem = self._callback_remainder if self._callback_gen == gen else None
            if rem is not None and len(rem) > 0:
                chunk = rem
                self._callback_remainder = None
            else:
                try:
                    item = pcm_queue.get_nowait()
                except queue.Empty:
                    if written == 0:
                        self._buffering = True
                        self._latest_samples = None
                    outdata[written:].fill(0.0)
                    return

                if item is None:
                    hit_eof = True
                    outdata[written:].fill(0.0)
                    break
                chunk = item

            needed = frames - written
            take = min(needed, len(chunk))
            outdata[written : written + take] = chunk[:take]
            if take < len(chunk):
                self._callback_remainder = chunk[take:]
            written += take
            self._frames_played += take

        if written > 0:
            gain = 0.0 if self._muted else (self._volume ** 1.5)
            outdata[:written] *= gain
            self._latest_samples = outdata[:written].copy()
            self._buffering = False
        else:
            self._latest_samples = None

        if hit_eof and self._eof_signaled_gen != gen:
            self._eof_signaled_gen = gen
            threading.Thread(
                target=self._handle_eof,
                args=(gen,),
                daemon=True,
                name=f"ytm-eof-{gen}",
            ).start()

    def sample_telemetry(self) -> tuple[float, tuple[float, ...]]:
        """Compute RMS and 16-band FFT spectrum outside PortAudio's real-time callback."""
        if not self._is_active or self._paused or self._buffering:
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            return self._rms, self._spectrum

        frames = self._frames_played
        samples = self._latest_samples
        if samples is None or len(samples) == 0:
            return self._rms, self._spectrum

        if frames == self._last_telemetry_frames:
            return self._rms, self._spectrum
        self._last_telemetry_frames = frames

        rms = float(np.sqrt(np.mean(np.square(samples))))
        n = len(samples)
        mono = np.mean(samples, axis=1)
        if n == self.BLOCK_SIZE:
            windowed = mono * self._hann_window
            mag = np.abs(np.fft.rfft(windowed)) / (self.BLOCK_SIZE * 0.25)
            band_slices = self._band_slices
        else:
            win = np.hanning(n).astype(np.float32)
            mag = np.abs(np.fft.rfft(mono * win)) / max(1.0, n * 0.25)
            freqs = np.fft.rfftfreq(n, d=1.0 / self.SAMPLE_RATE)
            edges = np.geomspace(40.0, 14000.0, self.NUM_BANDS + 1)
            band_slices = []
            for idx in range(self.NUM_BANDS):
                lo = int(np.searchsorted(freqs, edges[idx], side="left"))
                hi = int(np.searchsorted(freqs, edges[idx + 1], side="right"))
                if hi <= lo:
                    hi = min(len(freqs), lo + 1)
                band_slices.append((lo, hi))

        prev = self._spectrum
        new_bands: list[float] = []
        for idx, (lo, hi) in enumerate(band_slices):
            peak = float(np.max(mag[lo:hi])) if hi > lo and lo < len(mag) else 0.0
            scaled = min(1.0, float(np.log1p(peak * 14.0) / np.log1p(14.0)) ** 0.85)
            smoothed = 0.55 * prev[idx] + 0.45 * scaled
            new_bands.append(min(1.0, max(0.0, smoothed)))
        self._rms = rms
        self._spectrum = tuple(new_bands)
        return self._rms, self._spectrum

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            self._latest_samples = None

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def toggle_pause(self) -> bool:
        with self._lock:
            self._paused = not self._paused
            if self._paused:
                self._rms = 0.0
                self._spectrum = (0.0,) * self.NUM_BANDS
                self._latest_samples = None
            return self._paused

    def seek(self, seconds: float) -> None:
        with self._lock:
            if not self._source:
                return
            target = max(0.0, float(seconds))
            if self._duration > 0:
                target = min(target, max(0.0, self._duration - 0.5))
            source = self._source
            headers = dict(self._headers)
            duration = self._duration
            input_args = list(self._input_args) if self._input_args else None
            was_paused = self._paused

        self.play(
            source=source,
            headers=headers,
            duration=duration,
            start_seconds=target,
            input_args=input_args,
        )
        if was_paused:
            self.pause()

    def stop(self) -> None:
        with self._lock:
            self._stop_playback_locked()
            self._source = None
            self._headers = {}
            self._input_args = None
            self._duration = 0.0
            self._seek_offset = 0.0
            self._frames_played = 0
            self._paused = False

    def close(self) -> None:
        self.stop()

    def set_volume(self, vol: float) -> None:
        with self._lock:
            self._volume = max(0.0, min(1.0, float(vol)))

    def toggle_mute(self) -> bool:
        with self._lock:
            self._muted = not self._muted
            return self._muted

    @property
    def position(self) -> float:
        pos = self._seek_offset + (self._frames_played / self.SAMPLE_RATE)
        if self._duration > 0:
            return min(pos, self._duration)
        return pos

    @property
    def frames_played(self) -> int:
        return self._frames_played

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def volume(self) -> float:
        return self._volume

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def buffering(self) -> bool:
        return self._buffering

    @property
    def is_active(self) -> bool:
        return self._is_active

    @property
    def rms(self) -> float:
        rms, _ = self.sample_telemetry()
        return rms

    @property
    def spectrum(self) -> tuple[float, ...]:
        _, spec = self.sample_telemetry()
        return spec


class AudioEngine:
    """Process-isolated audio engine (falls back to DirectAudioEngine for custom stream factories)."""

    SAMPLE_RATE: int = DirectAudioEngine.SAMPLE_RATE
    CHANNELS: int = DirectAudioEngine.CHANNELS
    BLOCK_SIZE: int = DirectAudioEngine.BLOCK_SIZE
    BYTES_PER_FRAME: int = DirectAudioEngine.BYTES_PER_FRAME
    NUM_BANDS: int = DirectAudioEngine.NUM_BANDS

    def __init__(
        self,
        ffmpeg_path: str | None = None,
        output_stream_factory: Callable[..., Any] | None = None,
        on_track_end: Callable[[], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        isolated: bool | None = None,
    ) -> None:
        self._isolated = (output_stream_factory is None) if isolated is None else bool(isolated)
        self._on_track_end = on_track_end
        self._on_error = on_error
        self._direct: DirectAudioEngine | None = None

        self._lock = threading.RLock()
        self._generation: int = 0
        self._worker: subprocess.Popen[str] | None = None
        self._worker_reader: threading.Thread | None = None
        self._closed: bool = False

        self._source: str | None = None
        self._headers: dict[str, str] = {}
        self._input_args: list[str] | None = None
        self._duration: float = 0.0
        self._seek_offset: float = 0.0
        self._frames_played: int = 0
        self._last_state_ts: float = time.monotonic()

        self._paused: bool = False
        self._muted: bool = False
        self._volume: float = 0.8
        self._buffering: bool = False
        self._is_active: bool = False
        self._rms: float = 0.0
        self._spectrum: tuple[float, ...] = (0.0,) * self.NUM_BANDS

        if not self._isolated:
            self._direct = DirectAudioEngine(
                ffmpeg_path=ffmpeg_path,
                output_stream_factory=output_stream_factory,
                on_track_end=on_track_end,
                on_error=on_error,
            )

        self_ref = weakref.ref(self)

        def _cleanup_at_exit() -> None:
            inst = self_ref()
            if inst is not None:
                inst.close()

        atexit.register(_cleanup_at_exit)

    @property
    def on_track_end(self) -> Callable[[], None] | None:
        if self._direct is not None:
            return self._direct.on_track_end
        return self._on_track_end

    @on_track_end.setter
    def on_track_end(self, cb: Callable[[], None] | None) -> None:
        self._on_track_end = cb
        if self._direct is not None:
            self._direct.on_track_end = cb

    @property
    def on_error(self) -> Callable[[str], None] | None:
        if self._direct is not None:
            return self._direct.on_error
        return self._on_error

    @on_error.setter
    def on_error(self, cb: Callable[[str], None] | None) -> None:
        self._on_error = cb
        if self._direct is not None:
            self._direct.on_error = cb

    def _ensure_worker_locked(self) -> subprocess.Popen[str]:
        if self._worker is not None and self._worker.poll() is None:
            return self._worker

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | _ABOVE_NORMAL_PRIORITY_CLASS

        proc = subprocess.Popen(
            [sys.executable, "-m", "ytm_cli._audio_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=creationflags,
        )
        self._worker = proc
        self._closed = False
        reader = threading.Thread(
            target=self._worker_stdout_loop,
            args=(proc,),
            daemon=True,
            name="ytm-audio-worker-ipc",
        )
        self._worker_reader = reader
        reader.start()

        # Sync volume and mute to freshly spawned worker
        self._write_cmd_locked(proc, {"cmd": "volume", "value": self._volume})
        self._write_cmd_locked(proc, {"cmd": "mute", "value": self._muted})
        return proc

    @staticmethod
    def _write_cmd_locked(proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
        if proc.stdin is None or proc.poll() is not None:
            return
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except OSError:
            pass

    def _send_cmd(self, payload: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
            proc = self._ensure_worker_locked()
            self._write_cmd_locked(proc, payload)

    def _worker_stdout_loop(self, proc: subprocess.Popen[str]) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        while True:
            try:
                line = stdout.readline()
            except OSError:
                break
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue

            msg_type = msg.get("type")
            msg_gen = msg.get("gen")

            if msg_type == "state":
                with self._lock:
                    if msg_gen != self._generation:
                        continue
                    self._is_active = bool(msg.get("active", False))
                    # Parent owns _paused authoritatively so in-flight telemetry cannot flip it back
                    self._buffering = bool(msg.get("buffering", False))
                    self._frames_played = int(msg.get("frames_played", 0))
                    self._seek_offset = float(msg.get("seek_offset", self._seek_offset))
                    dur = float(msg.get("duration", 0.0))
                    if dur > 0:
                        self._duration = dur
                    if self._paused:
                        self._rms = 0.0
                        self._spectrum = (0.0,) * self.NUM_BANDS
                    else:
                        self._rms = float(msg.get("rms", 0.0))
                        raw_spec = msg.get("spectrum")
                        if isinstance(raw_spec, list) and len(raw_spec) == self.NUM_BANDS:
                            self._spectrum = tuple(float(v) for v in raw_spec)
                    self._last_state_ts = time.monotonic()
            elif msg_type == "eof":
                fire = False
                with self._lock:
                    if msg_gen == self._generation:
                        self._is_active = False
                        self._buffering = False
                        self._rms = 0.0
                        self._spectrum = (0.0,) * self.NUM_BANDS
                        self._generation += 1
                        fire = True
                if fire and self._on_track_end is not None:
                    threading.Thread(
                        target=self._on_track_end,
                        daemon=True,
                        name="ytm-ipc-eof",
                    ).start()
            elif msg_type == "error":
                fire = False
                err_msg = str(msg.get("message") or "Audio worker error")
                with self._lock:
                    if msg_gen == self._generation:
                        self._is_active = False
                        self._buffering = False
                        self._rms = 0.0
                        self._spectrum = (0.0,) * self.NUM_BANDS
                        self._generation += 1
                        fire = True
                if fire and self._on_error is not None:
                    threading.Thread(
                        target=self._on_error,
                        args=(err_msg,),
                        daemon=True,
                        name="ytm-ipc-err",
                    ).start()

    def play(
        self,
        source: str,
        headers: dict[str, str] | None = None,
        duration: float = 0.0,
        start_seconds: float = 0.0,
        input_args: list[str] | None = None,
    ) -> None:
        if self._direct is not None:
            self._direct.play(
                source=source,
                headers=headers,
                duration=duration,
                start_seconds=start_seconds,
                input_args=input_args,
            )
            return

        with self._lock:
            self._closed = False
            self._generation += 1
            gen = self._generation
            self._source = source
            self._headers = dict(headers or {})
            self._input_args = list(input_args) if input_args else None
            self._duration = max(0.0, float(duration))
            self._seek_offset = max(0.0, float(start_seconds))
            self._frames_played = 0
            self._paused = False
            self._buffering = True
            self._is_active = True
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            self._last_state_ts = time.monotonic()
            proc = self._ensure_worker_locked()
            self._write_cmd_locked(
                proc,
                {
                    "cmd": "play",
                    "gen": gen,
                    "source": source,
                    "headers": dict(headers or {}),
                    "duration": self._duration,
                    "start_seconds": self._seek_offset,
                    "input_args": list(input_args) if input_args else None,
                },
            )

    def pause(self) -> None:
        if self._direct is not None:
            self._direct.pause()
            return
        with self._lock:
            self._paused = True
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": "pause"})

    def resume(self) -> None:
        if self._direct is not None:
            self._direct.resume()
            return
        with self._lock:
            self._paused = False
            self._last_state_ts = time.monotonic()
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": "resume"})

    def toggle_pause(self) -> bool:
        if self._direct is not None:
            return self._direct.toggle_pause()
        with self._lock:
            self._paused = not self._paused
            paused = self._paused
            if paused:
                self._rms = 0.0
                self._spectrum = (0.0,) * self.NUM_BANDS
                cmd = "pause"
            else:
                self._last_state_ts = time.monotonic()
                cmd = "resume"
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": cmd})
            return paused

    def seek(self, seconds: float) -> None:
        if self._direct is not None:
            self._direct.seek(seconds)
            return
        with self._lock:
            if not self._source:
                return
            target = max(0.0, float(seconds))
            if self._duration > 0:
                target = min(target, max(0.0, self._duration - 0.5))
            self._generation += 1
            gen = self._generation
            self._seek_offset = target
            self._frames_played = 0
            self._buffering = True
            self._is_active = True
            self._last_state_ts = time.monotonic()
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(
                    self._worker,
                    {"cmd": "seek", "gen": gen, "seconds": target},
                )

    def stop(self) -> None:
        if self._direct is not None:
            self._direct.stop()
            return
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._is_active = False
            self._buffering = False
            self._source = None
            self._headers = {}
            self._input_args = None
            self._duration = 0.0
            self._seek_offset = 0.0
            self._frames_played = 0
            self._paused = False
            self._rms = 0.0
            self._spectrum = (0.0,) * self.NUM_BANDS
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": "stop", "gen": gen})

    def close(self) -> None:
        """Stop playback and terminate the isolated audio worker process."""
        if self._direct is not None:
            self._direct.close()
            return
        with self._lock:
            self._closed = True
            self._generation += 1
            self._is_active = False
            proc = self._worker
            self._worker = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass

    def set_volume(self, vol: float) -> None:
        if self._direct is not None:
            self._direct.set_volume(vol)
            return
        clamped = max(0.0, min(1.0, float(vol)))
        with self._lock:
            self._volume = clamped
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": "volume", "value": clamped})

    def toggle_mute(self) -> bool:
        if self._direct is not None:
            return self._direct.toggle_mute()
        with self._lock:
            self._muted = not self._muted
            muted = self._muted
            if self._worker is not None and self._worker.poll() is None:
                self._write_cmd_locked(self._worker, {"cmd": "mute", "value": muted})
            return muted

    @property
    def position(self) -> float:
        if self._direct is not None:
            return self._direct.position
        pos = self._seek_offset + (self._frames_played / self.SAMPLE_RATE)
        if self._is_active and not self._paused and not self._buffering:
            pos += min(0.25, max(0.0, time.monotonic() - self._last_state_ts))
        if self._duration > 0:
            return min(pos, self._duration)
        return pos

    @property
    def frames_played(self) -> int:
        if self._direct is not None:
            return self._direct.frames_played
        return self._frames_played

    @property
    def duration(self) -> float:
        if self._direct is not None:
            return self._direct.duration
        return self._duration

    @property
    def volume(self) -> float:
        if self._direct is not None:
            return self._direct.volume
        return self._volume

    @property
    def muted(self) -> bool:
        if self._direct is not None:
            return self._direct.muted
        return self._muted

    @property
    def paused(self) -> bool:
        if self._direct is not None:
            return self._direct.paused
        return self._paused

    @property
    def buffering(self) -> bool:
        if self._direct is not None:
            return self._direct.buffering
        return self._buffering

    @property
    def is_active(self) -> bool:
        if self._direct is not None:
            return self._direct.is_active
        return self._is_active

    @property
    def rms(self) -> float:
        if self._direct is not None:
            return self._direct.rms
        return self._rms

    @property
    def spectrum(self) -> tuple[float, ...]:
        if self._direct is not None:
            return self._direct.spectrum
        return self._spectrum
