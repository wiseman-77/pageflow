"""Live streaming transcription over the Gemini Live API (WebSocket).

The socket opens when recording starts and audio is streamed while the user
speaks, so the final text is ready a fraction of a second after the key is
released. Any failure returns None and the caller falls back to the normal
HTTP path with the recorded WAV, so streaming can never lose a dictation.
"""

from __future__ import annotations

import base64
import json
import queue
import threading
import time

import numpy as np
from websockets.sync.client import connect

from .config import LIVE_MODEL, AppConfig

LIVE_URL = (
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
    "GenerativeService.BidiGenerateContent?key={key}"
)
CHUNK_BYTES = 3200  # 100 ms of 16 kHz 16-bit mono audio
SETUP_TIMEOUT = 6.0

_END = object()
_CANCEL = object()


def build_setup_message(config: AppConfig) -> dict:
    """Setup frame: transcription only, with manual start/end of speech."""
    return {
        "setup": {
            "model": "models/" + (config.live_model.strip() or LIVE_MODEL),
            "generationConfig": {"responseModalities": ["TEXT"]},
            # SMART drops fillers and tidies numbers; VERBATIM keeps every word.
            "inputAudioTranscription": {"mode": "SMART" if config.remove_fillers else "VERBATIM"},
            "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
        }
    }


class LiveTranscriber:
    """One dictation streamed to the Live API on a background thread."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._queue: queue.Queue = queue.Queue()
        self._done = threading.Event()
        self._final: str | None = None
        self._interim = ""
        self._deadline: float | None = None
        self.error: Exception | None = None
        self._thread = threading.Thread(target=self._run, name="pageflow-live", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def feed(self, samples: np.ndarray) -> None:
        """Queue float32 [-1, 1] mono samples. Safe to call from the audio callback."""
        if self._done.is_set():
            return
        pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
        self._queue.put(pcm16.tobytes())

    def cancel(self) -> None:
        self._queue.put(_CANCEL)

    def finish(self, timeout: float = 4.0) -> str | None:
        """Mark the end of speech and wait for the final text (None on failure)."""
        self._deadline = time.monotonic() + timeout
        self._queue.put(_END)
        self._done.wait(timeout + 0.5)
        text = self._final
        return text if text and text.strip() else None

    # --- background thread -------------------------------------------------

    def _handle(self, raw: str | bytes) -> bool:
        """Process one server message. Returns True when the turn is finished."""
        msg = json.loads(raw)
        content = msg.get("serverContent") or {}
        if "interimInputTranscription" in content:
            self._interim = content["interimInputTranscription"].get("text", "") or self._interim
        if "inputTranscription" in content:
            self._final = content["inputTranscription"].get("text", "")
        return bool(content.get("generationComplete") or content.get("turnComplete"))

    def _drain(self, ws) -> None:
        while True:
            try:
                raw = ws.recv(timeout=0)
            except TimeoutError:
                return
            self._handle(raw)

    def _run(self) -> None:
        ws = None
        try:
            url = LIVE_URL.format(key=self.config.gemini_api_key.strip())
            ws = connect(url, open_timeout=SETUP_TIMEOUT, max_size=None)
            ws.send(json.dumps(build_setup_message(self.config)))
            reply = json.loads(ws.recv(timeout=SETUP_TIMEOUT))
            if "setupComplete" not in reply:
                raise RuntimeError(f"Live setup failed: {str(reply)[:120]}")
            ws.send(json.dumps({"realtimeInput": {"activityStart": {}}}))

            buf = bytearray()

            def send_audio() -> None:
                data = base64.b64encode(bytes(buf)).decode("ascii")
                ws.send(json.dumps({"realtimeInput": {"audio": {"data": data, "mimeType": "audio/pcm;rate=16000"}}}))
                buf.clear()

            while True:
                try:
                    item = self._queue.get(timeout=0.05)
                except queue.Empty:
                    item = None
                if item is _CANCEL:
                    return
                if item is _END:
                    if buf:
                        send_audio()
                    ws.send(json.dumps({"realtimeInput": {"activityEnd": {}}}))
                    break
                if item:
                    buf.extend(item)
                    if len(buf) >= CHUNK_BYTES:
                        send_audio()
                self._drain(ws)

            while True:
                remaining = (self._deadline or time.monotonic()) - time.monotonic()
                if remaining <= 0:
                    self._final = None  # too slow: let the HTTP path take over
                    return
                try:
                    raw = ws.recv(timeout=remaining)
                except TimeoutError:
                    self._final = None
                    return
                if self._handle(raw):
                    if self._final is None:
                        self._final = self._interim
                    return
        except Exception as exc:  # network, quota, server busy: fall back
            self.error = exc
            self._final = None
        finally:
            # Hand the text back first: the close handshake adds about 0.1 s.
            self._done.set()
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
