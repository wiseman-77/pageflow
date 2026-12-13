"""Offline transcription with a local Whisper model (faster-whisper, CPU).

Models live in the PageFlow folder under models/whisper-<size>. Nothing is
sent over the network. faster-whisper is imported lazily so app start-up
stays fast when offline mode is not used.
"""

from __future__ import annotations

import io
import os
import re
import sys
import threading
import wave
from pathlib import Path

import numpy as np

from .config import AppConfig

OFFLINE_SIZES = ("base", "small")

# A Romanized sample nudges Whisper to write Hindi words in Latin letters
# instead of Urdu or Devanagari script, and to keep the Hinglish wording.
HINGLISH_PROMPT = "Haan yaar, main kal office aa raha hoon. Meeting cancel kar do, mujhe thoda kaam hai. Accha theek hai."
# A Devanagari sample keeps Hindi output in Devanagari (Whisper often drifts into Urdu script).
HINDI_PROMPT = "नमस्ते, मैं आज ऑफिस जा रहा हूं। मुझे थोड़ा काम है।"

_FILLERS = re.compile(r"\b(?:um+|uh+|uhm+|erm*|hmm+|aa+h?)\b[,.]?\s*", re.IGNORECASE)

_lock = threading.Lock()
_loaded: dict[str, object] = {}


def models_dir() -> Path:
    """The PageFlow folder's models directory.

    Source runs use <project>/models. The built app looks next to the exe
    first, then in the project folder two levels up (dist/PageFlow/PageFlow.exe).
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for candidate in (exe_dir / "models", exe_dir.parent.parent / "models"):
            if candidate.is_dir():
                return candidate
        return exe_dir.parent.parent / "models"
    return Path(__file__).resolve().parents[2] / "models"


def model_path(size: str) -> Path | None:
    path = models_dir() / f"whisper-{size}"
    return path if (path / "model.bin").is_file() else None


def installed_sizes() -> list[str]:
    return [s for s in OFFLINE_SIZES if model_path(s) is not None]


def resolve_size(config: AppConfig) -> str | None:
    """The chosen size if installed, otherwise any installed size."""
    if model_path(config.offline_model) is not None:
        return config.offline_model
    sizes = installed_sizes()
    return sizes[0] if sizes else None


def is_available(config: AppConfig) -> bool:
    return resolve_size(config) is not None


def _get_model(size: str):
    with _lock:
        model = _loaded.get(size)
        if model is None:
            path = model_path(size)
            if path is None:
                raise FileNotFoundError(f"Offline model '{size}' is not in {models_dir()}")
            from faster_whisper import WhisperModel

            # All logical cores: on a 4-core/8-thread Ryzen 5 3500U this was
            # about 25% faster than 4 threads (8 s vs 10 s for small).
            threads = os.cpu_count() or 4
            model = WhisperModel(str(path), device="cpu", compute_type="int8", cpu_threads=threads)
            _loaded.clear()  # keep only one model in memory
            _loaded[size] = model
        return model


def preload(config: AppConfig) -> None:
    """Load the model on a background thread so the first offline dictation is quick."""
    size = resolve_size(config)
    if size is None:
        return

    def _load() -> None:
        try:
            _get_model(size)
        except Exception:
            pass

    threading.Thread(target=_load, name="pageflow-offline-load", daemon=True).start()


def wav_to_samples(wav_bytes: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav_bytes)) as wf:
        pcm = wf.readframes(wf.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def decode_options(language_mode: str) -> tuple[str | None, str | None]:
    """(language, initial_prompt) for a PageFlow language mode."""
    if language_mode == "english":
        return "en", None
    if language_mode == "hindi":
        return "hi", HINDI_PROMPT
    if language_mode == "hinglish":
        return "en", HINGLISH_PROMPT
    return None, None


def clean_text(text: str, remove_fillers: bool) -> str:
    if remove_fillers:
        text = _FILLERS.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    return text[:1].upper() + text[1:] if text else text


def transcribe_offline(wav_bytes: bytes, config: AppConfig) -> tuple[str, str]:
    """Return (text, model label) using the local Whisper model."""
    return transcribe_samples(wav_to_samples(wav_bytes), config)


def transcribe_samples(samples: np.ndarray, config: AppConfig, paragraphs: bool = False) -> tuple[str, str]:
    """Transcribe 16 kHz mono float samples. paragraphs=True starts a new
    paragraph after each long pause (for recorded files)."""
    size = resolve_size(config)
    if size is None:
        raise FileNotFoundError(f"No offline model in {models_dir()}")
    model = _get_model(size)
    language, prompt = decode_options(config.language_mode)
    segments, _info = model.transcribe(
        samples,
        language=language,
        initial_prompt=prompt,
        beam_size=1,
        # One decoding pass: the default retries at higher temperatures can
        # take 20+ seconds on a laptop CPU when the audio is unclear.
        temperature=0.0,
        condition_on_previous_text=False,
        no_repeat_ngram_size=3,
        vad_filter=True,
        without_timestamps=not paragraphs,
    )
    if not paragraphs:
        text = " ".join(s.text.strip() for s in segments)
        return clean_text(text, config.remove_fillers), f"whisper-{size} (offline)"
    parts: list[str] = []
    last_end = 0.0
    for seg in segments:
        piece = seg.text.strip()
        if not piece:
            continue
        if parts and seg.start - last_end > 1.5:
            parts.append("\n\n")
        elif parts:
            parts.append(" ")
        parts.append(piece)
        last_end = seg.end
    paras = [clean_text(p, config.remove_fillers) for p in "".join(parts).split("\n\n")]
    return "\n\n".join(p for p in paras if p), f"whisper-{size} (offline)"
