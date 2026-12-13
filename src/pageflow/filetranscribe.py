"""Transcribe an audio or video file (voice notes, meetings) with a summary.

The file's audio track is decoded locally to 16 kHz mono with PyAV (bundled
with faster-whisper), so any common format works and videos upload only their
sound. Small files go inline; larger ones use the Gemini Files API and are
deleted from Google's servers afterwards. Without a key or internet the
offline Whisper model writes the transcript (no summary).
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import offline
from .config import GEMINI_MODELS, AppConfig, is_transcribe_model
from .transcriber import (
    GEMINI_URL,
    LANGUAGE_RULES,
    TranscriptionError,
    _client,
    _extract_gemini_text,
    _post_json,
)

SAMPLE_RATE = 16000
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wma", ".amr", ".aiff", ".aif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".m4v", ".3gp"}
SUPPORTED_EXTS = AUDIO_EXTS | VIDEO_EXTS
# Inline requests are capped at 20 MB, base64 included.
INLINE_LIMIT = 14 * 1024 * 1024
UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"
FILES_BASE = "https://generativelanguage.googleapis.com/v1beta/"
SUMMARY_MARK = "=== SUMMARY ==="
TRANSCRIPT_MARK = "=== TRANSCRIPT ==="

Progress = Callable[[str], None]


@dataclass
class FileTranscript:
    transcript: str
    summary: str
    model: str
    duration_sec: float


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTS


def load_audio(path: str | Path) -> np.ndarray:
    """Decode the file's audio to 16 kHz mono float32 samples."""
    from faster_whisper import decode_audio

    try:
        return decode_audio(str(path), sampling_rate=SAMPLE_RATE)
    except Exception as exc:
        raise TranscriptionError(f"Could not read the audio in this file: {exc}") from exc


def samples_to_wav(samples: np.ndarray) -> bytes:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def build_file_prompt(config: AppConfig) -> str:
    rules = [
        "You transcribe a recorded audio file (a voice note, meeting, lecture or video) for PageFlow.",
        "Reply in exactly this format:",
        SUMMARY_MARK,
        "3 to 6 short bullet points (lines starting with '- ') covering the key points, decisions and action items.",
        TRANSCRIPT_MARK,
        "The complete transcript of everything said, from start to end, in paragraphs. Do not skip or shorten parts.",
        "Only when two or more different voices speak, start each change of speaker on a new paragraph with "
        "'Speaker 1:', 'Speaker 2:' and so on (or their name if they say it). With one voice, use no labels.",
        LANGUAGE_RULES.get(config.language_mode, LANGUAGE_RULES["auto"]),
        "Write the summary in the same language and script as the transcript.",
        "No other text, no markdown headings, no code fences.",
        "If there is no speech, write the two markers with nothing under them.",
    ]
    if config.remove_fillers:
        rules.append("Leave out filler words such as um, uh, matlab, basically.")
    if config.custom_vocabulary.strip():
        rules.append(f"Preferred spelling for custom terms/names: {config.custom_vocabulary.strip()}")
    return "\n".join(rules)


def parse_file_reply(text: str) -> tuple[str, str]:
    """Split the reply into (transcript, summary)."""
    if TRANSCRIPT_MARK not in text:
        return text.replace(SUMMARY_MARK, "").strip(), ""
    head, _, transcript = text.partition(TRANSCRIPT_MARK)
    summary = head.replace(SUMMARY_MARK, "").strip()
    return transcript.strip(), summary


def _upload(wav: bytes, api_key: str, name: str) -> dict:
    """Upload to the Gemini Files API (resumable protocol). Returns the file resource."""
    client = _client()
    try:
        start = client.post(
            UPLOAD_URL,
            headers={
                "x-goog-api-key": api_key,
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(len(wav)),
                "X-Goog-Upload-Header-Content-Type": "audio/wav",
            },
            json={"file": {"display_name": name[:120]}},
            timeout=60.0,
        )
        upload_url = start.headers.get("x-goog-upload-url")
        if start.status_code >= 400 or not upload_url:
            raise TranscriptionError(
                f"Upload could not start (HTTP {start.status_code}).",
                status=start.status_code,
                retryable=start.status_code == 429 or start.status_code >= 500,
            )
        done = client.post(
            upload_url,
            headers={"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
            content=wav,
            timeout=600.0,
        )
    except TranscriptionError:
        raise
    except Exception as exc:
        raise TranscriptionError(f"Upload failed: {exc}", retryable=True) from exc
    if done.status_code >= 400:
        raise TranscriptionError(f"Upload failed (HTTP {done.status_code}).", status=done.status_code)
    return done.json()["file"]


def _wait_active(file: dict, api_key: str, timeout: float = 300.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while file.get("state") == "PROCESSING" and time.monotonic() < deadline:
        time.sleep(2.0)
        r = _client().get(FILES_BASE + file["name"], headers={"x-goog-api-key": api_key}, timeout=30.0)
        if r.status_code < 400:
            file = r.json()
    if file.get("state") not in (None, "ACTIVE"):
        raise TranscriptionError(f"Google could not process the file (state {file.get('state')}).")
    return file


def _delete(file: dict, api_key: str) -> None:
    try:
        _client().delete(FILES_BASE + file["name"], headers={"x-goog-api-key": api_key}, timeout=30.0)
    except Exception:
        pass  # files expire on their own after 48 hours


def transcribe_online(
    samples: np.ndarray, config: AppConfig, name: str, progress: Progress
) -> tuple[str, str, str]:
    """Return (transcript, summary, model) from Gemini."""
    api_key = config.gemini_api_key.strip()
    wav = samples_to_wav(samples)
    uploaded: dict | None = None
    if len(wav) <= INLINE_LIMIT:
        import base64

        audio_part = {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode("ascii")}}
    else:
        progress(f"Uploading {len(wav) / 1048576:.0f} MB...")
        uploaded = _wait_active(_upload(wav, api_key, name), api_key)
        audio_part = {"fileData": {"mimeType": uploaded.get("mimeType", "audio/wav"), "fileUri": uploaded["uri"]}}

    payload = {
        "systemInstruction": {"parts": [{"text": build_file_prompt(config)}]},
        "contents": [{"role": "user", "parts": [audio_part, {"text": "Transcribe and summarize this recording."}]}],
        "generationConfig": {"temperature": 0.1},
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    main = config.active_model()
    models = list(dict.fromkeys(m for m in [main] + GEMINI_MODELS if not is_transcribe_model(m)))
    minutes = len(samples) / SAMPLE_RATE / 60
    timeout = max(120.0, minutes * 30.0)
    last_error: TranscriptionError | None = None
    try:
        for model in models:
            progress("Transcribing... long recordings take a minute or two.")
            try:
                text = _post_json(GEMINI_URL.format(model=model), payload, headers, "Gemini", timeout, _extract_gemini_text)
                transcript, summary = parse_file_reply(text)
                return transcript, summary, model
            except TranscriptionError as exc:
                if not exc.retryable:
                    raise
                last_error = exc
    finally:
        if uploaded is not None:
            _delete(uploaded, api_key)
    assert last_error is not None
    raise last_error


def transcribe_file(path: str | Path, config: AppConfig, progress: Progress) -> FileTranscript:
    path = Path(path)
    if not is_supported(path):
        raise TranscriptionError(f"{path.suffix or 'This'} files are not supported.")
    progress("Reading audio...")
    samples = load_audio(path)
    duration = len(samples) / SAMPLE_RATE
    if duration < 0.5:
        raise TranscriptionError("The file has no audio.")

    online = config.provider == "gemini" and bool(config.gemini_api_key.strip()) and config.offline_mode != "always"
    if online:
        try:
            transcript, summary, model = transcribe_online(samples, config, path.name, progress)
            return FileTranscript(transcript, summary, model, duration)
        except TranscriptionError as exc:
            # No internet, quota used up or server trouble: the local model still works.
            if not (config.offline_mode == "auto" and offline.is_available(config)):
                raise
            progress("Gemini is unavailable. Using the offline model...")
    elif not offline.is_available(config):
        raise TranscriptionError("Add a Gemini API key in Settings, or install the offline model.")

    progress("Transcribing offline... this takes about a third of the recording's length.")
    text, model = offline.transcribe_samples(samples, config, paragraphs=True)
    return FileTranscript(text, "", model, duration)
