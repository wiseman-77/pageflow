"""Microphone audio capture and WAV encoding for PageFlow."""

from __future__ import annotations

import io
import threading
import wave
from dataclasses import dataclass
from typing import Callable

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS = 1


@dataclass
class AudioDeviceInfo:
    index: int
    name: str
    max_input_channels: int
    default_samplerate: float


def list_input_devices() -> list[AudioDeviceInfo]:
    """Return available audio input devices."""
    devices: list[AudioDeviceInfo] = []
    try:
        all_devs = sd.query_devices()
        for idx, dev in enumerate(all_devs):
            if int(dev.get("max_input_channels", 0)) > 0:
                devices.append(
                    AudioDeviceInfo(
                        index=idx,
                        name=str(dev.get("name", f"Microphone {idx}")),
                        max_input_channels=int(dev.get("max_input_channels", 1)),
                        default_samplerate=float(dev.get("default_samplerate", SAMPLE_RATE)),
                    )
                )
    except Exception:
        pass
    return devices


def speech_seconds(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> float:
    """Roughly how many seconds of the clip sound like a voice.

    AI models tend to invent words for silent audio, so silent clips are caught
    here and never sent. A 30 ms frame counts as voice when it is clearly louder
    than the quietest part of the clip (the room noise). The threshold is kept
    between 0.005 and 0.03 RMS: quiet speech still passes, and a steady fan or
    hum (which raises the room noise itself) does not.
    """
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size and np.abs(x).max() > 1.5:  # int16 range
        x = x / 32768.0
    frame = int(sample_rate * 0.03)
    n = x.size // frame
    if n == 0:
        return 0.0
    rms = np.sqrt(np.mean(np.square(x[: n * frame].reshape(n, frame)), axis=1))
    floor = float(np.percentile(rms, 10))
    threshold = min(max(3.0 * floor, 0.005), 0.03)
    return float(np.count_nonzero(rms > threshold)) * 0.03


def pcm_to_wav_bytes(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode float32 [-1, 1] or int16 mono numpy array into WAV bytes."""
    if samples.size == 0:
        return b""
    if samples.dtype != np.int16:
        clipped = np.clip(samples, -1.0, 1.0)
        pcm16 = (clipped * 32767.0).astype(np.int16)
    else:
        pcm16 = samples

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class AudioRecorder:
    """Thread-safe microphone recorder with live RMS level callbacks."""

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.on_level = on_level
        self._lock = threading.Lock()
        self._frames: list[np.ndarray] = []
        self.last_speech_seconds = 0.0
        self._stream: sd.InputStream | None = None
        # Closing a mic can take 0.3 to 2 s (Bluetooth headsets on MME), so it
        # happens on this thread instead of holding up the app.
        self._closer: threading.Thread | None = None
        self._recording = False

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(
        self,
        device_index: int | None = None,
        on_chunk: Callable[[np.ndarray], None] | None = None,
    ) -> None:
        """Start capturing microphone audio.

        on_chunk receives every float32 block as it arrives (for live streaming).
        """
        closer = self._closer
        if closer is not None and closer.is_alive():
            closer.join(timeout=3.0)  # pressed again right away: let the last mic close first
        with self._lock:
            if self._recording:
                return
            self._frames = []
            self._recording = True

            def _callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
                if not self._recording:
                    return
                chunk = indata[:, 0].copy()
                with self._lock:
                    self._frames.append(chunk)
                if on_chunk is not None:
                    try:
                        on_chunk(chunk)
                    except Exception:
                        pass
                if self.on_level is not None and chunk.size > 0:
                    rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float32))))
                    # Boost speech-range RMS so the pill waveform is expressive.
                    normalized = min(1.0, rms * 8.5)
                    try:
                        self.on_level(normalized)
                    except Exception:
                        pass

            self._stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=CHANNELS,
                dtype="float32",
                device=device_index,
                blocksize=512,
                callback=_callback,
            )
            self._stream.start()

    def stop(self) -> tuple[bytes, float]:
        """Stop recording and return (wav_bytes, duration_seconds)."""
        stream: sd.InputStream | None = None
        with self._lock:
            self._recording = False
            stream = self._stream
            self._stream = None
            frames = list(self._frames)
            self._frames = []

        if stream is not None:
            def _close(st: sd.InputStream = stream) -> None:
                try:
                    st.abort()  # drops buffered audio; much faster than stop()
                    st.close()
                except Exception:
                    pass

            self._closer = threading.Thread(target=_close, name="pageflow-mic-close", daemon=True)
            self._closer.start()

        self.last_speech_seconds = 0.0
        if not frames:
            return b"", 0.0

        audio = np.concatenate(frames, axis=0)
        duration = float(audio.size) / float(self.sample_rate)
        self.last_speech_seconds = speech_seconds(audio, self.sample_rate)
        wav_bytes = pcm_to_wav_bytes(audio, self.sample_rate)
        return wav_bytes, duration
