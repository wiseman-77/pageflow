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
from .audio import speech_seconds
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
# Files that can be summarized without transcribing: read as text, or (PDF) sent to Gemini as is.
TEXT_EXTS = {".txt", ".md", ".markdown", ".srt", ".vtt", ".csv", ".log", ".json", ".html", ".htm", ".docx"}
PDF_EXTS = {".pdf"}
SUMMARY_EXTS = SUPPORTED_EXTS | TEXT_EXTS | PDF_EXTS
MAX_TEXT_CHARS = 1_500_000  # far below Gemini's context window
MAX_PDF_BYTES = 50 * 1024 * 1024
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
    online_error: str = ""  # why Gemini was skipped when the offline model was used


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


MEETING_SUMMARY_SPEC = """Title: <a short title for the meeting, 3 to 7 words>
**Overview**
1 to 3 sentences on what the call was about and how it ended.
**Key points**
- the important things discussed, one per line (as many as needed, most important first)
**Decisions**
- what was agreed or decided
**Action items**
- <who>: <what they will do> (<by when>, only if said). Write "Unassigned" when it is not clear who will do it.
**Open questions**
- anything left unanswered or to follow up
Leave out any section (heading included) that has nothing in it. Use names when people say them,
otherwise "You" for the person recording (the clearest, closest voice) and "They" or a role for others.
Keep every point specific: numbers, dates, names, prices and deadlines exactly as said."""


def meeting_context(participants: str = "", notes: str = "") -> str:
    """Extra prompt lines that help tell the speakers apart. (Which voice is
    the user's is settled afterwards from the recorder's timeline: given to the
    model, the timeline made it mislabel people.)"""
    names = ", ".join(n.strip() for n in participants.replace(";", ",").split(",") if n.strip())
    lines = []
    if names:
        lines.append(
            f"People on the call: {names}. Use their names as speaker labels when you can tell who is speaking "
            "(they introduce themselves, address each other by name, or the voice matches one already named). "
            "When unsure, use 'Speaker 1', 'Speaker 2' and so on; never guess a name."
        )
    if notes.strip():
        lines.append(
            "The user typed these notes during the call. Treat them as important: make sure the summary "
            "covers what they point at:\n" + notes.strip()[:4000]
        )
    return "\n".join(lines)


def build_file_prompt(config: AppConfig, kind: str = "file", context: str = "") -> str:
    meeting = kind == "meeting"
    rules = [
        "You transcribe a recorded call or meeting for PageFlow, then summarize it."
        if meeting
        else "You transcribe a recorded audio file (a voice note, meeting, lecture or video) for PageFlow.",
        "Reply in exactly this format:",
        SUMMARY_MARK,
        MEETING_SUMMARY_SPEC
        if meeting
        else "3 to 6 short bullet points (lines starting with '- ') covering the key points, decisions and action items.",
        TRANSCRIPT_MARK,
        "The complete transcript of everything said, from start to end, in paragraphs. Do not skip or shorten parts.",
        "Only when two or more different voices speak, start each change of speaker on a new paragraph with "
        "'Speaker 1:', 'Speaker 2:' and so on (or their name if they say it). With one voice, use no labels."
        + (
            " Keep each person's label the same for the whole call. Where people talk over each other, write what "
            "each said and add [crosstalk]; write [inaudible] for words you cannot make out."
            if meeting
            else ""
        ),
        LANGUAGE_RULES.get(config.language_mode, LANGUAGE_RULES["auto"]),
        "Write the summary in the same language and script as the transcript.",
        "No other text, no markdown headings (#), no code fences.",
        "If there is no speech, write the two markers with nothing under them.",
    ]
    if config.remove_fillers:
        rules.append("Leave out filler words such as um, uh, matlab, basically.")
    if config.custom_vocabulary.strip():
        rules.append(f"Preferred spelling for custom terms/names: {config.custom_vocabulary.strip()}")
    if context:
        rules.append(context)
    return "\n".join(rules)


def parse_file_reply(text: str) -> tuple[str, str]:
    """Split the reply into (transcript, summary), whichever order the two parts come in."""
    if TRANSCRIPT_MARK not in text:
        return text.replace(SUMMARY_MARK, "").strip(), ""
    if SUMMARY_MARK in text and text.index(SUMMARY_MARK) > text.index(TRANSCRIPT_MARK):
        head, _, summary = text.partition(SUMMARY_MARK)
        return head.replace(TRANSCRIPT_MARK, "").strip(), summary.strip()
    head, _, transcript = text.partition(TRANSCRIPT_MARK)
    return transcript.strip(), head.replace(SUMMARY_MARK, "").strip()


def _upload(wav: bytes, api_key: str, name: str, mime: str = "audio/wav") -> dict:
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
                "X-Goog-Upload-Header-Content-Type": mime,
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
    samples: np.ndarray, config: AppConfig, name: str, progress: Progress, kind: str = "file", context: str = ""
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
        "systemInstruction": {"parts": [{"text": build_file_prompt(config, kind, context)}]},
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


def transcribe_file(
    path: str | Path, config: AppConfig, progress: Progress, kind: str = "file", context: str = ""
) -> FileTranscript:
    path = Path(path)
    if not is_supported(path):
        raise TranscriptionError(f"{path.suffix or 'This'} files are not supported.")
    progress("Reading audio...")
    samples = load_audio(path)
    duration = len(samples) / SAMPLE_RATE
    if duration < 0.5:
        raise TranscriptionError("The file has no audio.")
    if speech_seconds(samples, SAMPLE_RATE) < 1.0:
        # Models invent a whole conversation for silent audio, so it is never sent.
        raise TranscriptionError("No speech was heard in this recording.")

    online = config.provider == "gemini" and bool(config.gemini_api_key.strip()) and config.offline_mode != "always"
    online_error = "" if online else "Add a Gemini API key in Settings for summaries."
    if online:
        try:
            transcript, summary, model = transcribe_online(samples, config, path.name, progress, kind, context)
            return FileTranscript(transcript, summary, model, duration)
        except TranscriptionError as exc:
            # No internet, quota used up or server trouble: the local model still works.
            if not (config.offline_mode == "auto" and offline.is_available(config)):
                raise
            online_error = str(exc)
            progress("Gemini is unavailable. Using the offline model...")
    elif not offline.is_available(config):
        raise TranscriptionError("Add a Gemini API key in Settings, or install the offline model.")

    progress("Transcribing offline... this takes about a third of the recording's length.")
    text, model = offline.transcribe_samples(samples, config, paragraphs=True)
    return FileTranscript(text, "", model, duration, online_error)


# ----- summarizing documents and transcripts --------------------------------


def can_summarize(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUMMARY_EXTS


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _docx_text(path: Path) -> str:
    """Paragraph text of a Word file (the document body only)."""
    import re
    import zipfile
    from xml.etree import ElementTree

    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise TranscriptionError("This Word file could not be read.") from exc
    paragraphs = []
    for p in root.iter(f"{ns}p"):
        parts = []
        for node in p.iter():
            if node.tag == f"{ns}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{ns}tab":
                parts.append("\t")
            elif node.tag in (f"{ns}br", f"{ns}cr"):
                parts.append("\n")
        paragraphs.append("".join(parts))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(paragraphs)).strip()


def _subtitle_text(text: str) -> str:
    """Spoken lines of an SRT or VTT file, without numbers, timings and tags."""
    import re

    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.isdigit() or "-->" in line or line.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        line = re.sub(r"<v(?:\.[^ >]*)?\s+([^>]+)>", r"\1: ", line)  # VTT speaker tags
        line = re.sub(r"<[^>]+>", "", line).strip()
        if line and (not lines or lines[-1] != line):  # captions often repeat a line
            lines.append(line)
    return "\n".join(lines)


def _html_text(text: str) -> str:
    import html
    import re

    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text))
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def read_text_file(path: str | Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".docx":
        return _docx_text(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TranscriptionError(f"Could not open the file: {exc}") from exc
    text = _decode(raw)
    if ext in (".srt", ".vtt"):
        return _subtitle_text(text)
    if ext in (".html", ".htm"):
        return _html_text(text)
    return text.strip()


def build_summary_prompt(config: AppConfig) -> str:
    rules = [
        "You summarize a meeting or call transcript, notes, or a document for PageFlow.",
        "Reply with only the summary, in exactly this format:",
        MEETING_SUMMARY_SPEC,
        "Write the summary in the same language and script as the source.",
        "No other text, no markdown headings (#), no code fences.",
        "If the source has no real content, reply with: Title: Empty file",
    ]
    if config.custom_vocabulary.strip():
        rules.append(f"Preferred spelling for custom terms/names: {config.custom_vocabulary.strip()}")
    return "\n".join(rules)


def _generate(payload: dict, config: AppConfig, timeout: float, progress: Progress, message: str) -> tuple[str, str]:
    """Run the payload on the Gemini models in turn. Returns (text, model)."""
    headers = {"Content-Type": "application/json", "x-goog-api-key": config.gemini_api_key.strip()}
    main = config.active_model()
    models = list(dict.fromkeys(m for m in [main] + GEMINI_MODELS if not is_transcribe_model(m)))
    last_error: TranscriptionError | None = None
    for model in models:
        progress(message)
        try:
            return _post_json(GEMINI_URL.format(model=model), payload, headers, "Gemini", timeout, _extract_gemini_text), model
        except TranscriptionError as exc:
            if not exc.retryable:
                raise
            last_error = exc
    assert last_error is not None
    raise last_error


def summarize_document(path: str | Path, config: AppConfig, progress: Progress) -> FileTranscript:
    """Summarize a text, Word, subtitle, HTML or PDF file. The transcript is the
    file's text (empty for PDF, which Gemini reads directly)."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in TEXT_EXTS | PDF_EXTS:
        raise TranscriptionError(f"{ext or 'This'} files are not supported.")
    if config.provider != "gemini" or not config.gemini_api_key.strip() or config.offline_mode == "always":
        raise TranscriptionError("Summaries need Gemini: add a Gemini API key in Settings.")
    api_key = config.gemini_api_key.strip()
    uploaded: dict | None = None
    text = ""
    progress("Reading the file...")
    if ext in PDF_EXTS:
        import base64

        try:
            data = path.read_bytes()
        except OSError as exc:
            raise TranscriptionError(f"Could not open the file: {exc}") from exc
        if len(data) > MAX_PDF_BYTES:
            raise TranscriptionError("This PDF is too large (over 50 MB).")
        if len(data) <= INLINE_LIMIT:
            part = {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(data).decode("ascii")}}
        else:
            progress(f"Uploading {len(data) / 1048576:.0f} MB...")
            uploaded = _wait_active(_upload(data, api_key, path.name, "application/pdf"), api_key)
            part = {"fileData": {"mimeType": "application/pdf", "fileUri": uploaded["uri"]}}
        parts = [part, {"text": "Summarize this document."}]
    else:
        text = read_text_file(path)
        if not text.strip():
            raise TranscriptionError("The file has no text.")
        parts = [{"text": f"Summarize this ({path.name}):\n\n{text[:MAX_TEXT_CHARS]}"}]
    payload = {
        "systemInstruction": {"parts": [{"text": build_summary_prompt(config)}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        summary, model = _generate(payload, config, 180.0, progress, "Summarizing...")
    finally:
        if uploaded is not None:
            _delete(uploaded, api_key)
    return FileTranscript(text, summary.strip(), model, 0.0)


def relabel_meeting(transcript: str, config: AppConfig, progress: Progress, context: str = "") -> FileTranscript:
    """Rewrite the speaker labels of a saved call transcript (for example with
    names added after the call) and summarize it again. Text only: no audio."""
    if config.provider != "gemini" or not config.gemini_api_key.strip() or config.offline_mode == "always":
        raise TranscriptionError("Summaries need Gemini: add a Gemini API key in Settings.")
    if not transcript.strip():
        raise TranscriptionError("There is no transcript to update.")
    rules = [
        "You get the transcript of a recorded call, with speaker labels. Improve the labels, then summarize the call.",
        "Reply in exactly this format:",
        SUMMARY_MARK,
        MEETING_SUMMARY_SPEC,
        TRANSCRIPT_MARK,
        "The same transcript, word for word, with better speaker labels. Work out which 'Speaker N' is which "
        "person from the conversation and rename that label everywhere it appears. Good evidence: someone says "
        "'This is Neha' or 'I am Neha'; someone is asked by name ('Asha, can you...') and the next speaker answers; "
        "others thank or address them by name right after they speak. One piece of clear evidence is enough "
        "for a label. Keep 'You' as it is. Leave a label as 'Speaker N' only when there is no evidence. "
        "Change nothing but the labels.",
        "Write the summary in the same language and script as the transcript.",
        "No other text, no markdown headings (#), no code fences.",
    ]
    if context:
        rules.append(context)
    payload = {
        "systemInstruction": {"parts": [{"text": "\n".join(rules)}]},
        "contents": [{"role": "user", "parts": [{"text": transcript[:MAX_TEXT_CHARS]}]}],
        "generationConfig": {"temperature": 0.1},
    }
    text, model = _generate(payload, config, 240.0, progress, "Updating the summary...")
    new_transcript, summary = parse_file_reply(text)
    return FileTranscript(new_transcript or transcript, summary, model, 0.0)
