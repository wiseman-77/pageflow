"""Configuration and transcription history persistence for PageFlow."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

# Provider ids are listed in providers.py: gemini, openai, groq, mistral, elevenlabs, openrouter.
ProviderType = str
LanguageMode = Literal["auto", "english", "hindi", "hinglish"]
TriggerMode = Literal["hold", "toggle"]

# Text models used to clean up the raw transcript (language, fillers, punctuation).
# gemini-2.5-* returns 404 for new API keys, so the defaults use current models.
GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash",
]

# Speech-to-text model for the fast first step. These models take audio only
# (no system instructions) and return a verbatim transcript in about 2 seconds,
# while general models can take about 50 seconds on audio.
GEMINI_TRANSCRIBE_MODEL = "gemini-3.5-transcribe"
# Live (streaming) model. gemini-transcribe-live-1 often closes with
# "high demand" errors, so the 3.5 live model is the default.
LIVE_MODEL = "gemini-3.5-transcribe-live"
OLD_LIVE_MODELS = {"gemini-transcribe-live-1"}


def is_transcribe_model(model: str) -> bool:
    return "transcribe" in model.lower()

OPENROUTER_MODELS = [
    "google/gemini-2.5-flash",
    "google/gemini-2.0-flash-001",
    "openai/gpt-4o-audio-preview",
]

HOTKEY_PRESETS = [
    "ctrl+win",
    "ctrl+space",
    "alt+space",
    "ctrl+shift+space",
    "right_alt",
    "f9",
]

# Command shortcut: one shortcut for everything except plain dictation. Say
# what to do with the selected text, ask a question, or tell the PC what to do.
# "" turns command mode off. ctrl+win+alt adds Alt to the ctrl+win dictation
# shortcut, so pressing Alt during a dictation switches it to a command.
COMMAND_HOTKEY_PRESETS = [
    "ctrl+win+alt",
    "ctrl+win+shift",
    "ctrl+alt+space",
    "alt+shift+space",
    "ctrl+shift+alt",
    "ctrl+alt+c",
    "alt+shift+c",
    "ctrl+shift+e",
    "right_alt+space",
    "f8",
    "f10",
    "f12",
    "",
]

# Ask shortcut: "" uses the command shortcut for questions too. A separate
# shortcut only answers questions and runs PC actions (it never edits text).
ASK_HOTKEY_PRESETS = [
    "",
    "ctrl+win+shift",
    "alt+shift+q",
    "ctrl+alt+a",
    "alt+shift+a",
    "ctrl+shift+q",
    "ctrl+alt+shift+space",
    "right_alt+shift",
    "f8",
    "f11",
    "f12",
]


def get_app_data_dir() -> Path:
    """Return the per-user configuration directory."""
    override = os.environ.get("PAGEFLOW_DATA_DIR")
    if override:
        path = Path(override)
    else:
        base = Path(os.environ.get("APPDATA", Path.home() / ".config"))
        path = base / "PageFlow"
        _migrate_legacy_data(base / "VaniFlow", path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _migrate_legacy_data(old_dir: Path, new_dir: Path) -> None:
    """Copy settings and history from the app's old name (VaniFlow) on first run.

    The old folder is left in place so nothing is lost if the copy is interrupted.
    """
    if new_dir.exists() or not old_dir.is_dir():
        return
    new_dir.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "history.json"):
        src = old_dir / name
        if src.is_file():
            try:
                shutil.copy2(src, new_dir / name)
            except OSError:
                pass


@dataclass
class AppConfig:
    provider: ProviderType = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    # Empty string sends audio straight to gemini_model in one (slower) call.
    gemini_transcribe_model: str = GEMINI_TRANSCRIBE_MODEL
    # Stream audio to the Gemini Live API while speaking; falls back to HTTP on failure.
    live_streaming: bool = True
    live_model: str = LIVE_MODEL
    # Local Whisper: "off" (online only), "auto" (used when online fails or there
    # is no internet) or "always" (never send audio to the internet).
    offline_mode: str = "auto"
    offline_model: str = "small"
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemini-2.5-flash"
    # Keys and chosen models of the other providers, by provider id.
    provider_keys: dict = field(default_factory=dict)
    provider_models: dict = field(default_factory=dict)
    language_mode: LanguageMode = "auto"
    hotkey: str = "ctrl+space"
    command_hotkey: str = "ctrl+win+alt"  # "" turns command mode off
    meeting_mic: bool = True  # Summarize page: record your microphone
    meeting_speakers: bool = True  # ...and what plays through the speakers (the other people)
    meeting_speaker_device: str = ""  # output device for call audio; "" = Windows default
    detect_calls: bool = True  # offer to take notes when a call app starts using the microphone
    # Snippets page: [{"triggers": ["my address"], "text": "..."}]
    snippets: list = field(default_factory=list)
    # Language & style page: [{"app": "WhatsApp", "style": "casual"}]
    app_styles: list = field(
        default_factory=lambda: [{"app": "WhatsApp", "style": "casual"}, {"app": "VS Code", "style": "code"}]
    )
    learn_from_fixes: bool = True  # learn words the user corrects right after a dictation
    memory_enabled: bool = True  # remember facts about the user (memory.py) and use them in commands
    last_version: str = ""  # the version the user last saw; a newer one shows "What's new" on Home
    # Set only on the copy of the config a dictation uses (the style of the app in front).
    style_rule: str = ""
    ask_hotkey: str = ""  # "" = same as the command shortcut
    # WhatsApp numbers for "message <name> on WhatsApp", one "Name: number" per line.
    whatsapp_contacts: str = ""
    # Saved routines for commands, one per line: "Start work: open Gmail, open Slack, open Downloads".
    routines: str = ""
    composio_api_key: str = ""
    composio_user_id: str = ""  # made once; Composio keeps the user's connections under it
    composio_apps: str = ""  # connected app slugs, comma separated (refreshed from Composio)
    trigger_mode: TriggerMode = "hold"
    auto_paste: bool = True
    remove_fillers: bool = True
    smart_punctuation: bool = True
    restore_clipboard: bool = False
    mic_device_index: int | None = None
    custom_vocabulary: str = ""
    pill_position: list[int] | None = None
    theme: str = "system"  # "system", "light" or "dark"
    animated_background: bool = True
    sound_effects: bool = True  # pop when the shortcut is pressed and released
    auto_update: bool = True  # installed app checks GitHub releases and updates itself

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        cfg_path = path or (get_app_data_dir() / "config.json")
        if not cfg_path.exists():
            return cls()
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            valid_fields = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
            if valid_fields.get("live_model") in OLD_LIVE_MODELS:
                valid_fields["live_model"] = LIVE_MODEL  # saved before the default changed
            return cls(**valid_fields)
        except Exception:
            return cls()

    def save(self, path: Path | None = None) -> None:
        cfg_path = path or (get_app_data_dir() / "config.json")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def api_key_for(self, provider: str) -> str:
        if provider == "gemini":
            return self.gemini_api_key.strip()
        if provider == "openrouter":
            return self.openrouter_api_key.strip()
        return str(self.provider_keys.get(provider, "")).strip()

    def model_for(self, provider: str) -> str:
        if provider == "gemini":
            return self.gemini_model.strip() or GEMINI_MODELS[0]
        if provider == "openrouter":
            return self.openrouter_model.strip() or OPENROUTER_MODELS[0]
        from .providers import get

        return str(self.provider_models.get(provider, "")).strip() or (get(provider).models or [""])[0]

    def active_api_key(self) -> str:
        return self.api_key_for(self.provider)

    def active_model(self) -> str:
        return self.model_for(self.provider)


@dataclass
class HistoryEntry:
    text: str
    language_mode: str
    provider: str
    model: str
    duration_sec: float
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class HistoryStore:
    """Stores recent transcriptions locally as JSON."""

    def __init__(self, path: Path | None = None, max_items: int = 200) -> None:
        self.path = path or (get_app_data_dir() / "history.json")
        self.max_items = max_items
        self.entries: list[HistoryEntry] = self._load()

    def _load(self) -> list[HistoryEntry]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return [HistoryEntry(**item) for item in raw if isinstance(item, dict)]
        except Exception:
            return []

    def add(self, entry: HistoryEntry) -> None:
        self.entries.insert(0, entry)
        if len(self.entries) > self.max_items:
            self.entries = self.entries[: self.max_items]
        self._save()

    def update(self, entry: HistoryEntry, text: str) -> None:
        """Replace one entry's text (after the user corrects it)."""
        entry.text = text
        self._save()

    def remove(self, entry: HistoryEntry) -> None:
        """Delete one entry (matched by identity, so duplicates stay intact)."""
        self.entries = [e for e in self.entries if e is not entry]
        self._save()

    def clear(self) -> None:
        self.entries = []
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps([asdict(e) for e in self.entries], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
