"""Unit tests for PageFlow core logic (config, WAV encoding, prompts, payloads, hotkeys)."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np

from pageflow.audio import pcm_to_wav_bytes
from pageflow.config import AppConfig, HistoryEntry, HistoryStore
from pageflow.hotkey import GlobalHotkeyManager, parse_hotkey, vk_to_token
from pageflow.transcriber import (
    _extract_gemini_text,
    _extract_openrouter_text,
    build_gemini_payload,
    build_openrouter_payload,
    build_system_prompt,
)


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = AppConfig(
        provider="openrouter",
        openrouter_api_key="or-key-123",
        language_mode="hinglish",
        hotkey="alt+space",
        trigger_mode="toggle",
    )
    cfg.save(cfg_file)
    loaded = AppConfig.load(cfg_file)
    assert loaded.provider == "openrouter"
    assert loaded.active_api_key() == "or-key-123"
    assert loaded.language_mode == "hinglish"
    assert loaded.hotkey == "alt+space"
    assert loaded.trigger_mode == "toggle"


def test_history_store(tmp_path: Path) -> None:
    hist_file = tmp_path / "history.json"
    store = HistoryStore(path=hist_file, max_items=2)
    store.add(HistoryEntry(text="first", language_mode="english", provider="gemini", model="gemini-2.5-flash", duration_sec=1.2))
    store.add(HistoryEntry(text="second", language_mode="hindi", provider="gemini", model="gemini-2.5-flash", duration_sec=2.0))
    store.add(HistoryEntry(text="third", language_mode="hinglish", provider="openrouter", model="google/gemini-2.5-flash", duration_sec=1.5))

    reloaded = HistoryStore(path=hist_file, max_items=2)
    assert [e.text for e in reloaded.entries] == ["third", "second"]


def test_pcm_to_wav_bytes() -> None:
    samples = np.zeros(1600, dtype=np.float32)
    wav_bytes = pcm_to_wav_bytes(samples, sample_rate=16000)
    assert len(wav_bytes) > 44
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 1600


def test_three_language_prompts() -> None:
    auto_prompt = build_system_prompt("auto", custom_vocabulary="PageFlow")
    assert "English" in auto_prompt
    assert "Devanagari" in auto_prompt
    assert "Hinglish" in auto_prompt
    assert "PageFlow" in auto_prompt

    hinglish_prompt = build_system_prompt("hinglish")
    assert "Romanized Hinglish" in hinglish_prompt


def test_payloads_and_extractors() -> None:
    wav_bytes = b"RIFF0000WAVE"
    gem = build_gemini_payload(wav_bytes, "auto")
    assert gem["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "audio/wav"

    or_payload = build_openrouter_payload(wav_bytes, "google/gemini-2.5-flash", "hindi")
    assert or_payload["model"] == "google/gemini-2.5-flash"
    assert or_payload["messages"][1]["content"][1]["type"] == "input_audio"

    assert _extract_gemini_text({"candidates": [{"content": {"parts": [{"text": "Namaste"}]}}]}) == "Namaste"
    assert _extract_openrouter_text({"choices": [{"message": {"content": "Hello bhai"}}]}) == "Hello bhai"


def test_parse_hotkey() -> None:
    assert parse_hotkey("ctrl+shift+space") == {"ctrl", "shift", "space"}
    assert parse_hotkey("right_alt") == {"right_alt"}


def _manager(hotkey: str, mode: str = "hold") -> tuple[GlobalHotkeyManager, list[str]]:
    events: list[str] = []
    mgr = GlobalHotkeyManager(
        hotkey=hotkey,
        trigger_mode=mode,  # type: ignore[arg-type]
        on_start=lambda: events.append("start"),
        on_stop=lambda: events.append("stop"),
        on_toggle=lambda: events.append("toggle"),
    )
    return mgr, events


def test_vk_to_token() -> None:
    assert vk_to_token(0x20) == "space"
    assert vk_to_token(0xA2) == "ctrl"
    assert vk_to_token(0xA5) == "right_alt"
    assert vk_to_token(0x78) == "f9"
    assert vk_to_token(0x41) == "a"
    assert vk_to_token(0x5B) == "win"
    assert vk_to_token(0x5D) is None  # menu key: not tracked


def test_trigger_key_swallowed_only_during_combo() -> None:
    mgr, events = _manager("ctrl+space")
    # Plain Space reaches apps.
    assert mgr._press_token("space") is False
    assert mgr._release_token("space") is False
    # Ctrl itself is never swallowed; Space while Ctrl is held is.
    assert mgr._press_token("ctrl") is False
    assert mgr._press_token("space") is True
    assert mgr._press_token("space") is True  # auto-repeat
    assert mgr._release_token("ctrl") is False
    assert mgr._press_token("space") is True  # repeat after Ctrl let go
    assert mgr._release_token("space") is True
    assert events == ["start", "stop"]
    # Afterwards Space is normal again.
    assert mgr._press_token("space") is False
    assert mgr._release_token("space") is False


def test_space_held_before_ctrl_is_not_swallowed_on_release() -> None:
    mgr, _ = _manager("ctrl+space")
    assert mgr._press_token("space") is False
    mgr._press_token("ctrl")
    # Apps saw this Space go down, so they must also see it go up.
    assert mgr._release_token("space") is False


def test_modifier_only_hotkey_swallows_nothing() -> None:
    mgr, events = _manager("right_alt", mode="toggle")
    assert mgr._press_token("right_alt") is False
    assert mgr._release_token("right_alt") is False
    assert events == ["toggle"]


def test_win32_filter_suppresses_through_pynput() -> None:
    import types

    import pytest

    mgr, events = _manager("ctrl+space")

    class FakeListener:
        def suppress_event(self) -> None:
            raise RuntimeError("suppressed")

    mgr._listener = FakeListener()  # type: ignore[assignment]
    down, up = 0x0100, 0x0101

    def ev(vk: int, flags: int = 0) -> types.SimpleNamespace:
        return types.SimpleNamespace(vkCode=vk, flags=flags)

    assert mgr._win32_event_filter(down, ev(0x5D)) is True  # untracked key passes
    assert mgr._win32_event_filter(down, ev(0xA2)) is False  # ctrl handled, not suppressed
    with pytest.raises(RuntimeError):
        mgr._win32_event_filter(down, ev(0x20))  # space suppressed
    with pytest.raises(RuntimeError):
        mgr._win32_event_filter(up, ev(0x20))
    assert mgr._win32_event_filter(up, ev(0xA2)) is False
    assert events == ["start", "stop"]
    mgr._listener = None


def _fake_post(calls: list[tuple[str, dict]], replies: dict[str, object]):
    from pageflow.transcriber import TranscriptionError

    def fake(url, payload, headers, label, timeout, extractor):
        calls.append((url, payload))
        for model, reply in replies.items():
            if f"/{model}:" in url:
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise TranscriptionError("unexpected url")

    return fake


def _quota():
    from pageflow.transcriber import TranscriptionError

    return TranscriptionError("429", status=429, retryable=True)


def test_gemini_fast_single_call_by_default(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, {"gemini-3.5-flash-lite": "Hello bhai"}))
    res = T.transcribe_audio(b"RIFF", AppConfig(gemini_api_key="k", language_mode="hinglish"))
    assert res.text == "Hello bhai" and res.model == "gemini-3.5-flash-lite"
    assert len(calls) == 1 and "inlineData" in calls[0][1]["contents"][0]["parts"][0]


def test_gemini_quota_falls_back_to_next_model(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, {
        "gemini-3.5-flash-lite": _quota(),
        "gemini-flash-lite-latest": "From backup",
    }))
    res = T.transcribe_audio(b"RIFF", AppConfig(gemini_api_key="k"))
    assert res.text == "From backup" and res.model == "gemini-flash-lite-latest"


def test_gemini_all_general_models_out_uses_two_step(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    replies = {m: _quota() for m in T.GEMINI_MODELS}
    replies = {"gemini-3.5-transcribe": "um hello bhai", **replies}
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, replies))
    # Cleanup also hits the exhausted model, so the raw words come back.
    res = T.transcribe_audio(b"RIFF", AppConfig(gemini_api_key="k"))
    assert res.text == "um hello bhai"
    stt_payload = [p for u, p in calls if "/gemini-3.5-transcribe:" in u][0]
    assert "systemInstruction" not in stt_payload  # transcribe models reject it


def test_gemini_bad_key_does_not_try_other_models(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, {
        "gemini-3.5-flash-lite": T.TranscriptionError("bad key", status=403),
    }))
    try:
        T.transcribe_audio(b"RIFF", AppConfig(gemini_api_key="k"))
    except T.TranscriptionError as exc:
        assert "bad key" in str(exc)
    else:
        raise AssertionError("expected the key error")
    assert len(calls) == 1


def test_transcribe_model_picked_as_main_model(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, {
        "gemini-transcribe-1": "raw",
        "gemini-3.5-flash-lite": "Clean",
    }))
    cfg = AppConfig(gemini_api_key="k", gemini_model="gemini-transcribe-1")
    assert T.transcribe_audio(b"RIFF", cfg).text == "Clean"
    assert "/gemini-transcribe-1:" in calls[0][0]
    cleanup_payload = calls[1][1]
    assert cleanup_payload["contents"][0]["parts"][0]["text"] == "raw"
    assert "never answer" in cleanup_payload["systemInstruction"]["parts"][0]["text"]


def test_two_step_empty_transcript_skips_cleanup(monkeypatch) -> None:
    import pageflow.transcriber as T

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(T, "_post_json", _fake_post(calls, {"gemini-transcribe-1": "  "}))
    cfg = AppConfig(gemini_api_key="k", gemini_model="gemini-transcribe-1")
    assert T.transcribe_audio(b"RIFF", cfg).text == ""
    assert len(calls) == 1


def test_legacy_vaniflow_data_migrates(tmp_path: Path, monkeypatch) -> None:
    from pageflow.config import get_app_data_dir

    old = tmp_path / "VaniFlow"
    old.mkdir()
    (old / "config.json").write_text('{"language_mode": "hinglish"}', encoding="utf-8")
    monkeypatch.delenv("PAGEFLOW_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    new = get_app_data_dir()
    assert new == tmp_path / "PageFlow"
    assert AppConfig.load(new / "config.json").language_mode == "hinglish"
    assert (old / "config.json").exists()  # old copy kept


def test_compute_stats() -> None:
    from datetime import date

    from pageflow.dashboard import compute_stats

    def entry(text: str, day: str, secs: float) -> HistoryEntry:
        return HistoryEntry(text=text, language_mode="english", provider="gemini", model="m",
                            duration_sec=secs, timestamp=f"{day}T10:00:00")

    entries = [
        entry("one two three four", "2026-12-12", 2.0),
        entry("five six", "2026-12-11", 1.0),
        entry("seven", "2026-12-09", 3.0),  # gap on the 10th breaks the streak
    ]
    s = compute_stats(entries, today=date(2026, 12, 12))
    assert s.total_words == 7
    assert s.wpm == 70  # 7 words in 6 seconds
    assert s.streak_days == 2
    assert s.today_count == 1
    assert s.week_words == [0, 0, 0, 1, 0, 2, 4]

    # No dictation yet today: yesterday's streak still counts.
    assert compute_stats(entries[1:], today=date(2026, 12, 12)).streak_days == 1
    assert compute_stats([], today=date(2026, 12, 12)).wpm == 0


def test_history_remove(tmp_path: Path) -> None:
    store = HistoryStore(path=tmp_path / "h.json")
    a = HistoryEntry(text="same", language_mode="english", provider="g", model="m", duration_sec=1)
    b = HistoryEntry(text="same", language_mode="english", provider="g", model="m", duration_sec=1)
    store.add(a)
    store.add(b)
    store.remove(a)
    assert len(store.entries) == 1 and store.entries[0] is b


def test_dashboard_builds_and_autosaves(tmp_path: Path, monkeypatch) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PAGEFLOW_DATA_DIR", str(tmp_path))
    from PySide6.QtWidgets import QApplication

    from pageflow.dashboard import DashboardWindow

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(gemini_api_key="k", language_mode="auto")
    saved: list[AppConfig] = []
    win = DashboardWindow(cfg, HistoryStore(path=tmp_path / "h.json"))
    win.config_updated.connect(saved.append)
    win._on_language_changed("hinglish")
    win._save_timer.stop()
    win._save_settings()
    assert saved and saved[-1].language_mode == "hinglish"
    assert AppConfig.load(tmp_path / "config.json").language_mode == "hinglish"
    win.sync_language_badge("english")
    assert win.lang_cards["english"]._selected
    win.close()
    app.processEvents()


def test_ctrl_win_hotkey_fires_and_masks_start_menu(monkeypatch) -> None:
    import pageflow.hotkey as H

    masks: list[int] = []
    monkeypatch.setattr(H, "_send_menu_mask_key", lambda: masks.append(1))
    mgr, events = _manager("ctrl+win")
    assert mgr._press_token("ctrl") is False
    assert mgr._press_token("win") is False  # modifiers are never swallowed
    assert events == ["start"] and masks == [1]  # Start menu suppressed once
    mgr._press_token("win")  # auto-repeat does not re-fire
    mgr._release_token("win")
    mgr._release_token("ctrl")
    assert events == ["start", "stop"] and masks == [1]


def test_theme_switch_rebuilds_and_saves(tmp_path: Path, monkeypatch) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PAGEFLOW_DATA_DIR", str(tmp_path))
    from PySide6.QtWidgets import QApplication

    import pageflow.dashboard as D

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(gemini_api_key="k", theme="dark")
    win = D.DashboardWindow(cfg, HistoryStore(path=tmp_path / "h.json"))
    assert D.IS_DARK and D.PANEL == D.PALETTES["dark"]["PANEL"]
    win.sidebar.select(3, animate=False)
    win.theme_seg.set_value("light")
    win._on_theme_changed("light")
    app.processEvents()
    assert not D.IS_DARK and D.PANEL == D.PALETTES["light"]["PANEL"]
    assert win.stack.currentIndex() == 3  # stays on the same page
    assert AppConfig.load(tmp_path / "config.json").theme == "light"
    win.chk_animated_bg.setChecked(False)
    assert not win.panel._timer.isActive()
    win.close()
    D.apply_theme("dark")


def test_autostart_command_and_source_mode(monkeypatch) -> None:
    import sys

    from pageflow import autostart

    assert autostart.launch_command(r"C:\Apps\PageFlow\PageFlow.exe") == r'"C:\Apps\PageFlow\PageFlow.exe" --background'
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert not autostart.is_supported()
    try:
        autostart.set_enabled(True)
    except OSError as exc:
        assert "installed app" in str(exc)
    else:
        raise AssertionError("source checkout must not register itself")


class _FakeLiveSocket:
    """Stands in for the Live API socket: replies to setup and to activityEnd."""

    def __init__(self, final: str | None = "Hello there.", fail: bool = False) -> None:
        import json as _json

        self._json = _json
        self.sent: list[dict] = []
        self.inbox: list[str] = []
        self.final = final
        self.fail = fail

    def send(self, data: str) -> None:
        msg = self._json.loads(data)
        self.sent.append(msg)
        if "setup" in msg:
            self.inbox.append('{"setupComplete": {}}')
        elif msg.get("realtimeInput", {}).get("activityEnd") is not None:
            if self.fail:
                raise ConnectionError("server busy")
            self.inbox.append('{"serverContent": {"interimInputTranscription": {"text": "Um hello there"}}}')
            if self.final is not None:
                self.inbox.append(self._json.dumps({"serverContent": {"inputTranscription": {"text": self.final}}}))
            self.inbox.append('{"serverContent": {"generationComplete": true}}')

    def recv(self, timeout: float | None = None) -> str:
        if self.inbox:
            return self.inbox.pop(0)
        raise TimeoutError

    def close(self) -> None:
        pass


def _run_live(monkeypatch, sock: _FakeLiveSocket) -> str | None:
    from pageflow import live as live_mod

    monkeypatch.setattr(live_mod, "connect", lambda *a, **k: sock)
    session = live_mod.LiveTranscriber(AppConfig(gemini_api_key="k"))
    session.start()
    session.feed(np.zeros(4000, dtype=np.float32))
    return session.finish(timeout=2.0)


def test_live_stream_returns_final_text(monkeypatch) -> None:
    sock = _FakeLiveSocket()
    assert _run_live(monkeypatch, sock) == "Hello there."
    kinds = [next(iter(m)) for m in sock.sent]
    assert kinds[0] == "setup"
    assert sock.sent[0]["setup"]["inputAudioTranscription"]["mode"] == "SMART"
    audio = [m for m in sock.sent if "audio" in m.get("realtimeInput", {})]
    assert audio and audio[0]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"


def test_live_stream_uses_interim_when_no_final(monkeypatch) -> None:
    assert _run_live(monkeypatch, _FakeLiveSocket(final=None)) == "Um hello there"


def test_live_stream_failure_returns_none(monkeypatch) -> None:
    assert _run_live(monkeypatch, _FakeLiveSocket(fail=True)) is None


def test_live_text_cleanup_only_when_script_is_wrong() -> None:
    from pageflow.transcriber import live_text_needs_cleanup

    hinglish = AppConfig(language_mode="hinglish")
    assert not live_text_needs_cleanup("kal meeting rakhte hain", hinglish)
    assert live_text_needs_cleanup("कल मीटिंग रखते हैं", hinglish)
    assert not live_text_needs_cleanup("कल मीटिंग", AppConfig(language_mode="hindi"))
    assert live_text_needs_cleanup("kal meeting", AppConfig(language_mode="hindi"))
    assert not live_text_needs_cleanup("Hello", AppConfig(language_mode="auto"))
    # Custom words cost a cleanup call only when one seems to be spelled another way.
    vocab = AppConfig(language_mode="auto", custom_vocabulary="PageFlow, Neha Sharma")
    assert not live_text_needs_cleanup("Hello", vocab)
    assert not live_text_needs_cleanup("PageFlow is ready", vocab)
    assert live_text_needs_cleanup("page flow is ready", vocab)
    assert live_text_needs_cleanup("Ask Neha Sharmaa about it", vocab)
    assert live_text_needs_cleanup("Hello", AppConfig(custom_vocabulary="vani -> Vaani"))


def test_gemini_text_parts_join_without_extra_spaces() -> None:
    split = {"candidates": [{"content": {"parts": [{"text": "Ya"}, {"text": "ar kal "}, {"text": " milte hain"}]}}]}
    assert _extract_gemini_text(split) == "Yaar kal milte hain"
    with_thought = {"candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": "Hello"}]}}]}
    assert _extract_gemini_text(with_thought) == "Hello"


def test_old_live_model_setting_is_upgraded(tmp_path: Path) -> None:
    import json as _json

    from pageflow.config import LIVE_MODEL

    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(_json.dumps({"live_model": "gemini-transcribe-live-1"}), encoding="utf-8")
    assert AppConfig.load(cfg_file).live_model == LIVE_MODEL


def test_hinglish_prompt_keeps_english_words_in_english() -> None:
    prompt = build_system_prompt("hinglish", source="transcript")
    assert "transliterate" in prompt and "normal English spelling" in prompt


def _worker(monkeypatch, mode: str, online_error: bool, model_installed: bool = True):
    from pageflow import app as app_mod
    from pageflow.transcriber import TranscriptionError, TranscriptionResult

    def fake_online(wav, cfg):
        if online_error:
            raise TranscriptionError("Network error: no internet", retryable=True)
        return TranscriptionResult("online text", "gemini", "m", cfg.language_mode)

    monkeypatch.setattr(app_mod, "transcribe_audio", fake_online)
    monkeypatch.setattr(app_mod.offline, "is_available", lambda cfg: model_installed)
    monkeypatch.setattr(app_mod.offline, "transcribe_offline", lambda wav, cfg: ("offline text", "whisper-small (offline)"))
    return app_mod.TranscribeWorker(b"wav", 1.0, AppConfig(offline_mode=mode, live_streaming=False))


def test_offline_auto_used_only_when_online_fails(monkeypatch) -> None:
    assert _worker(monkeypatch, "auto", online_error=False)._transcribe().text == "online text"
    result = _worker(monkeypatch, "auto", online_error=True)._transcribe()
    assert result.text == "offline text" and result.provider == "offline"


def test_offline_always_skips_online_and_off_raises(monkeypatch) -> None:
    import pytest

    from pageflow.transcriber import TranscriptionError

    assert _worker(monkeypatch, "always", online_error=False)._transcribe().text == "offline text"
    with pytest.raises(TranscriptionError):
        _worker(monkeypatch, "off", online_error=True)._transcribe()
    with pytest.raises(TranscriptionError):
        _worker(monkeypatch, "auto", online_error=True, model_installed=False)._transcribe()


def test_offline_decode_options_and_cleanup() -> None:
    from pageflow import offline

    assert offline.decode_options("english") == ("en", None)
    assert offline.decode_options("hinglish") == ("en", offline.HINGLISH_PROMPT)
    assert offline.decode_options("hindi") == ("hi", offline.HINDI_PROMPT)
    assert offline.decode_options("auto") == (None, None)
    assert offline.clean_text("um, so uh  kal milte hain", remove_fillers=True) == "So kal milte hain"
    assert offline.clean_text("um hello", remove_fillers=False) == "Um hello"


def test_pop_sound_is_bundled_and_short() -> None:
    from pageflow.sounds import POP_WAV, play_pop

    with wave.open(str(POP_WAV)) as wf:
        assert wf.getnframes() / wf.getframerate() < 0.4
    play_pop()  # must never raise


def test_quota_limit_pauses_online_and_goes_offline(monkeypatch) -> None:
    from pageflow import app as app_mod
    from pageflow.transcriber import TranscriptionError

    monkeypatch.setattr(app_mod, "_online_paused_until", 0.0)
    calls = {"online": 0}

    def out_of_quota(wav, cfg):
        calls["online"] += 1
        raise TranscriptionError("limit", status=429, retryable=True, retry_after=3600.0)

    monkeypatch.setattr(app_mod, "transcribe_audio", out_of_quota)
    monkeypatch.setattr(app_mod.offline, "is_available", lambda cfg: True)
    monkeypatch.setattr(app_mod.offline, "transcribe_offline", lambda wav, cfg: ("offline text", "whisper-small (offline)"))
    cfg = AppConfig(offline_mode="auto", live_streaming=False)

    worker = app_mod.TranscribeWorker(b"wav", 1.0, cfg)
    notices: list[str] = []
    worker.notice.connect(notices.append)
    assert worker._transcribe().text == "offline text"
    assert notices and app_mod.online_paused()

    # While paused, Gemini is not called at all.
    assert app_mod.TranscribeWorker(b"wav", 1.0, cfg)._transcribe().text == "offline text"
    assert calls["online"] == 1

    # Once the pause ends, Gemini is tried again.
    monkeypatch.setattr(app_mod, "_online_paused_until", 0.0)
    app_mod.TranscribeWorker(b"wav", 1.0, cfg)._transcribe()
    assert calls["online"] == 2


def test_network_error_does_not_pause_online(monkeypatch) -> None:
    from pageflow import app as app_mod

    monkeypatch.setattr(app_mod, "_online_paused_until", 0.0)
    assert _worker(monkeypatch, "auto", online_error=True)._transcribe().text == "offline text"
    assert not app_mod.online_paused()


def test_quota_retry_after_parsing() -> None:
    from pageflow.transcriber import quota_retry_after

    per_minute = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"}]}}
    assert quota_retry_after(per_minute) == 41.0
    daily = {"error": {"details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "20s"},
    ]}}
    assert quota_retry_after(daily) == 3600.0
    assert quota_retry_after({"error": {}}) is None


def test_smooth_scroll_glides_to_target() -> None:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from pageflow.dashboard import SmoothScrollArea

    app = QApplication.instance() or QApplication([])
    area = SmoothScrollArea()
    inner = QWidget()
    inner.setMinimumHeight(3000)
    area.setWidget(inner)
    area.resize(400, 300)
    area.show()
    app.processEvents()
    bar = area.verticalScrollBar()
    assert bar.maximum() > 1000

    def notch(dy: int) -> None:
        ev = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(0, 0), QPoint(0, dy),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                         Qt.ScrollPhase.NoScrollPhase, False)
        area.wheelEvent(ev)

    notch(-120)
    notch(-120)  # second notch stacks onto the moving target
    assert area._target == 2 * SmoothScrollArea.STEP_PX
    assert bar.value() < area._target  # still gliding, not jumped
    area._anim.setCurrentTime(SmoothScrollArea.DURATION_MS)
    app.processEvents()
    assert bar.value() == 2 * SmoothScrollArea.STEP_PX

    notch(120 * 50)  # far past the top clamps to 0
    assert area._target == 0
    area.close()


def test_updater_version_compare_and_release_parsing() -> None:
    from pageflow import updater as U

    assert U.parse_version("v1.2.10") == (1, 2, 10)
    assert U.parse_version("1.1.0-beta") == (1, 1, 0)
    assert U.is_newer("v1.1.0", "1.0.0")
    assert U.is_newer("1.0.10", "1.0.9")
    assert not U.is_newer("v1.0.0", "1.0.0")
    assert not U.is_newer("garbage", "1.0.0")

    release = {
        "tag_name": "v1.2.0",
        "assets": [
            {"name": "PageFlow-1.2.0-win64.zip", "browser_download_url": "https://x/zip"},
            {"name": "PageFlow-Setup.exe", "browser_download_url": "https://x/setup", "digest": "sha256:ABC"},
        ],
    }
    info = U.parse_release(release)
    assert info is not None and info.version == "1.2.0" and info.setup_url == "https://x/setup"
    assert info.sha256 == "abc"
    assert U.parse_release({"tag_name": "v2.0.0", "assets": []}) is None
    assert U.parse_release({**release, "prerelease": True}) is None
    # A source checkout is not an installed copy, so it never updates itself.
    assert not U.can_update()


def test_updater_download_checks_digest(monkeypatch, tmp_path) -> None:
    import hashlib

    from pageflow import updater as U

    payload = b"MZ fake setup bytes"

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(U.urllib.request, "urlopen", lambda req, timeout=0: _Resp(payload))
    good = U.UpdateInfo("1.2.0", "https://x/setup", hashlib.sha256(payload).hexdigest())
    path = U.download_setup(good, dest_dir=tmp_path)
    assert path.read_bytes() == payload and path.name == "PageFlow-Setup-1.2.0.exe"

    bad = U.UpdateInfo("1.3.0", "https://x/setup", "0" * 64)
    try:
        U.download_setup(bad, dest_dir=tmp_path)
        raise AssertionError("expected UpdateError")
    except U.UpdateError:
        pass
    assert not (tmp_path / "PageFlow-Setup-1.3.0.exe").exists()
    assert not list(tmp_path.glob("*.part"))


def _command_manager(hotkey: str, command: str, mode: str = "hold") -> tuple[GlobalHotkeyManager, list[str]]:
    events: list[str] = []
    mgr = GlobalHotkeyManager(
        hotkey=hotkey,
        trigger_mode=mode,  # type: ignore[arg-type]
        on_start=lambda: events.append("start"),
        on_stop=lambda: events.append("stop"),
        on_toggle=lambda: events.append("toggle"),
        command_hotkey=command,
        on_command_start=lambda: events.append("command"),
        on_command_toggle=lambda: events.append("command_toggle"),
    )
    return mgr, events


def test_command_hotkey_upgrades_held_dictation() -> None:
    mgr, events = _command_manager("ctrl+win", "ctrl+win+alt")
    mgr._press_token("ctrl")
    mgr._press_token("win")
    mgr._press_token("alt")
    assert events == ["start", "command"]
    # Letting go of Alt ends the command; the dictation keys still held do nothing more.
    mgr._release_token("alt")
    mgr._release_token("win")
    mgr._release_token("ctrl")
    assert events == ["start", "command", "stop"]
    # A plain dictation afterwards still works.
    mgr._press_token("ctrl")
    mgr._press_token("win")
    mgr._release_token("win")
    mgr._release_token("ctrl")
    assert events == ["start", "command", "stop", "start", "stop"]


def test_command_hotkey_wins_when_both_match_at_once() -> None:
    mgr, events = _command_manager("ctrl+space", "ctrl+alt+space")
    mgr._press_token("ctrl")
    mgr._press_token("alt")
    assert mgr._press_token("space") is True  # swallowed
    assert events == ["command"]
    assert mgr._release_token("space") is True
    mgr._release_token("alt")
    mgr._release_token("ctrl")
    assert events == ["command", "stop"]


def test_command_hotkey_off_and_toggle_mode() -> None:
    mgr, events = _command_manager("ctrl+space", "")
    mgr._press_token("ctrl")
    mgr._press_token("alt")
    mgr._press_token("space")
    assert events == ["start"]

    mgr, events = _command_manager("ctrl+space", "f10", mode="toggle")
    mgr._press_token("f10")
    mgr._release_token("f10")
    assert events == ["command_toggle"]


def test_assistant_payload_and_reply_parsing() -> None:
    from pageflow.transcriber import build_gemini_assistant_payload, parse_assistant_reply, strip_code_fence

    payload = build_gemini_assistant_payload(b"RIFF", "hello wrld", "PageFlow")
    system = payload["systemInstruction"]["parts"][0]["text"]
    assert "ACTION" in system and "ANSWER" in system and "PageFlow" in system
    parts = payload["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "audio/wav"
    assert "hello wrld" in parts[1]["text"]
    assert "tools" not in payload
    assert build_gemini_assistant_payload(b"RIFF", "", search=True)["tools"] == [{"google_search": {}}]
    assert strip_code_fence("```text\nHi there\n```") == "Hi there"

    r = parse_assistant_reply("TEXT\nCould you please send it?", has_selection=True)
    assert (r.kind, r.text) == ("text", "Could you please send it?")
    r = parse_assistant_reply("ANSWER\nQ: What is 2+2?\n\n**4**", has_selection=False)
    assert (r.kind, r.question, r.text) == ("answer", "What is 2+2?", "**4**")
    r = parse_assistant_reply('ACTION {"action": "open_app", "name": "WhatsApp"}', has_selection=False)
    assert r.kind == "action" and r.actions == [{"action": "open_app", "name": "WhatsApp"}]
    r = parse_assistant_reply('ACTION [{"action": "open_app", "name": "Notepad"}, {"action": "wait", "seconds": 2}]', False)
    assert [a["action"] for a in r.actions] == ["open_app", "wait"]
    r = parse_assistant_reply("ANSWER\nQ: (nothing heard)", has_selection=False)
    assert (r.kind, r.text) == ("answer", "")
    # No keyword: a selection means an edit, otherwise an answer.
    assert parse_assistant_reply("Shorter text.", has_selection=True).kind == "text"
    assert parse_assistant_reply("Canberra.", has_selection=False).kind == "answer"


def test_learned_terms_from_corrections() -> None:
    from pageflow.learning import learned_terms, merge_vocabulary

    assert learned_terms("I met arjoon at the page flow office.", "I met Arjun at the PageFlow office.") == [
        "Arjun",
        "PageFlow",
    ]
    assert learned_terms("buy the iphone 15", "buy the iPhone 15") == ["iPhone"]
    # Everyday fixes and sentence-start capitals are not learned.
    assert learned_terms("their going home", "They are going home") == []
    assert learned_terms("Kal milte hain", "Kal milte hai") == []
    assert merge_vocabulary("PageFlow, Arjun", ["arjun", "Zephyr"]) == (
        "PageFlow, Arjun, Zephyr",
        ["Zephyr"],
    )


def test_history_update_saves(tmp_path) -> None:
    from pageflow.config import HistoryEntry, HistoryStore

    store = HistoryStore(path=tmp_path / "h.json")
    entry = HistoryEntry(text="old", language_mode="auto", provider="gemini", model="m", duration_sec=1.0)
    store.add(entry)
    store.update(entry, "new")
    assert HistoryStore(path=tmp_path / "h.json").entries[0].text == "new"


def test_mode_hotkey_equal_to_dictation_is_ignored() -> None:
    mgr, _ = _command_manager("ctrl+win", "ctrl+win+alt")
    mgr.update_config("ctrl+win", "hold", "ctrl+win")
    assert mgr._mode_keys["command"] == set()
    mgr.update_config("ctrl+win", "hold", "ctrl+win+alt")
    assert mgr._mode_keys["command"] == {"ctrl", "win", "alt"}


def test_file_reply_parsing_and_wav() -> None:
    import numpy as np

    from pageflow.filetranscribe import is_supported, parse_file_reply, samples_to_wav

    reply = "=== SUMMARY ===\n- Launch Friday\n=== TRANSCRIPT ===\nOkay team, quick update."
    assert parse_file_reply(reply) == ("Okay team, quick update.", "- Launch Friday")
    assert parse_file_reply("Plain transcript") == ("Plain transcript", "")
    assert is_supported("call.M4A") and is_supported("clip.mkv") and not is_supported("notes.txt")
    wav = samples_to_wav(np.zeros(16000, dtype=np.float32))
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 32000


def test_pc_actions_parse_and_match() -> None:
    from pageflow.actions import ActionError, find_app, normalize_url, parse_action, run_action

    assert parse_action('ACTION {"action": "open_app", "name": "WhatsApp"}') == {"action": "open_app", "name": "WhatsApp"}
    assert parse_action('```\nACTION {"action": "lock_pc"}\n```') == {"action": "lock_pc"}
    assert parse_action("Q: hi\n\nHello") is None
    assert parse_action("ACTION not json") is None

    apps = {
        "whatsapp": "5319275A.WhatsAppDesktop!App",
        "google chrome": "Chrome",
        "visual studio code": "Code",
        "uninstall chrome helper": "X",
        "calculator": "Calc!App",
    }
    assert find_app("WhatsApp app", apps) == ("whatsapp", "5319275A.WhatsAppDesktop!App")
    assert find_app("chrome", apps) == ("google chrome", "Chrome")
    assert find_app("VS Code", apps) == ("visual studio code", "Code")
    assert find_app("calculater", apps) == ("calculator", "Calc!App")
    assert find_app("telegram", apps) is None

    assert normalize_url("youtube.com") == "https://youtube.com"
    for bad in ("file:///C:/Windows", "javascript:alert(1)", "not a site"):
        try:
            normalize_url(bad)
        except ActionError:
            pass
        else:
            raise AssertionError(bad)
    try:
        run_action({"action": "delete_files", "path": "C:/"})
    except ActionError:
        pass
    else:
        raise AssertionError("unknown actions must be refused")



def test_site_search_files_and_contacts() -> None:
    from pageflow.actions import find_contact, parse_actions, parse_contacts, rank_files, site_search_url

    assert site_search_url("youtube", "lofi music") == "https://www.youtube.com/results?search_query=lofi+music"
    assert site_search_url("YouTube.com", "x") == "https://www.youtube.com/results?search_query=x"
    assert site_search_url("amazon", "boat earphones") == "https://www.amazon.in/s?k=boat+earphones"
    assert site_search_url("maps", "cafes near me") == "https://www.google.com/maps/search/cafes%20near%20me"
    assert site_search_url("myntra.com", "white shoes") == "https://www.google.com/search?q=site%3Amyntra.com+white+shoes"

    contacts = parse_contacts("Arjun Sharma: +91 98765 43210\nMom = 9876501234\nno number here\nShort: 123")
    assert contacts == {"arjun sharma": "919876543210", "mom": "9876501234"}
    assert find_contact("Arjun", contacts) == "919876543210"
    assert find_contact("mom", contacts) == "9876501234"
    assert find_contact("Priya", contacts) is None

    paths = [
        r"C:\Users\me\Documents\Resume 2024.docx",
        r"C:\Users\me\Downloads\resume.pdf",
        r"C:\Users\me\code\node_modules\x\resume.js",
        r"C:\Users\me\.cache\resume.txt",
        r"C:\Users\me\Pictures\resume.png",
    ]
    ranked = rank_files(paths, ["resume"], "any")
    assert ranked[0].endswith("resume.pdf") and not any("node_modules" in p or ".cache" in p for p in ranked)
    assert rank_files(paths, ["resume"], "pdf") == [r"C:\Users\me\Downloads\resume.pdf"]

    many = "ACTION [" + ",".join('{"action": "wait", "seconds": 1}' for _ in range(11)) + "]"
    assert len(parse_actions(many)) == 8  # capped at MAX_STEPS


def test_separate_ask_hotkey() -> None:
    from pageflow.hotkey import GlobalHotkeyManager

    m = GlobalHotkeyManager("ctrl+win", "hold", lambda: None, lambda: None, lambda: None,
                            command_hotkey="ctrl+win+alt", ask_hotkey="")
    assert m._mode_keys["ask"] == set()  # default: same as the command shortcut
    m.update_config("ctrl+win", "hold", "ctrl+win+alt", "ctrl+win+shift")
    assert m._mode_keys["ask"] and m._mode_keys["ask"] != m._mode_keys["command"]
    m.update_config("ctrl+win", "hold", "ctrl+win+alt", "ctrl+win+alt")
    assert m._mode_keys["ask"] == set()  # same keys as commands are ignored


def test_meetings_store_and_summary_helpers(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PAGEFLOW_DATA_DIR", str(tmp_path))
    from pageflow import meetings
    from pageflow.config import AppConfig
    from pageflow.filetranscribe import build_file_prompt

    raw = "Title: **Website launch plan**\n**Overview**\nWe planned it.\n**Key points**\n- one\n- two\n**Action items**\n- Asha: fix bug (by Friday)"
    title, summary = meetings.split_title(raw)
    assert title == "Website launch plan" and summary.startswith("**Overview**")
    assert meetings.summary_markdown(summary) == (
        "**Overview**\n\nWe planned it.\n\n**Key points**\n\n- one\n- two\n\n**Action items**\n\n- Asha: fix bug (by Friday)"
    )
    assert "**" not in meetings.plain_summary(summary)
    assert meetings.split_title("- just bullets") == ("", "- just bullets")

    m = meetings.new_meeting()
    m.title, m.summary, m.transcript, m.duration_sec = title, summary, "hello", 61.0
    m.save()
    loaded = meetings.load_meetings()
    assert [x.id for x in loaded] == [m.id] and loaded[0].title == title and loaded[0].done
    assert "Transcript" in loaded[0].as_text() and "Action items" in loaded[0].as_text()
    loaded[0].delete()
    assert meetings.load_meetings() == []

    prompt = build_file_prompt(AppConfig(), kind="meeting")
    assert "Action items" in prompt and "Title:" in prompt
    assert "Action items" not in build_file_prompt(AppConfig())


def test_summary_file_readers(tmp_path) -> None:
    import zipfile

    from pageflow.filetranscribe import can_summarize, read_text_file

    (tmp_path / "a.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nHi there.\n\n2\n00:00:03,500 --> 00:00:06,000\n<i>Sure.</i> Done.\n", encoding="utf-8")
    assert read_text_file(tmp_path / "a.srt") == "Hi there.\nSure. Done."
    (tmp_path / "a.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:02.000\n<v Asha>Launch is Friday.\n", encoding="utf-8")
    assert read_text_file(tmp_path / "a.vtt") == "Asha: Launch is Friday."
    (tmp_path / "a.html").write_text("<head><style>p{}</style></head><h1>Notes</h1><p>Budget &amp; ads</p><script>x()</script>", encoding="utf-8")
    assert read_text_file(tmp_path / "a.html") == "Notes\nBudget & ads"
    (tmp_path / "a.txt").write_bytes("Notes\nLaunch".encode("utf-16"))
    assert read_text_file(tmp_path / "a.txt") == "Notes\nLaunch"
    doc = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        "<w:p><w:r><w:t>Agenda</w:t></w:r></w:p><w:p><w:r><w:t>Fix </w:t></w:r><w:r><w:t>bug</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(tmp_path / "a.docx", "w") as z:
        z.writestr("word/document.xml", doc)
    assert read_text_file(tmp_path / "a.docx") == "Agenda\nFix bug"
    assert [can_summarize(x) for x in ("x.pdf", "x.MP3", "x.docx", "x.exe", "x.doc")] == [True, True, True, False, False]


def test_speaking_timeline_and_you_label() -> None:
    from pageflow.filetranscribe import meeting_context
    from pageflow.meetings import find_you, label_you, speaking_timeline

    # 0.1 s blocks: you speak 3 s, the call plays 4 s, you speak 2 s (with a little speaker leak).
    mic = [0.05] * 30 + [0.01] * 40 + [0.05] * 20
    call = [0.0] * 30 + [0.06] * 40 + [0.0] * 20
    assert speaking_timeline(mic, call) == "0:00-0:03 You\n0:03-0:07 Others\n0:07-0:09 You"
    tl = "0:00-0:06 You\n0:06-0:12 Others\n0:13-0:17 You\n0:18-0:31 Others\n0:32-0:37 You"
    text = "Speaker 1: hi Asha\nAsha: sales up\nSpeaker 1: Rahul?\nRahul: fixed\nNeha: complaints\nSpeaker 1: thanks"
    assert find_you(text, tl) == "Speaker 1"
    new, summary = label_you(text, "- Speaker 1: send deck\n- Speaker 10: x", tl)
    assert new.startswith("You: hi Asha") and "Asha: sales up" in new
    assert summary == "- You: send deck\n- Speaker 10: x"
    assert find_you("one voice only", tl) is None and label_you(text, "s", "") == (text, "s")
    assert "Asha, Rahul" in meeting_context("Asha; Rahul ,") and meeting_context("  ") == ""


def test_file_reply_either_order() -> None:
    from pageflow.filetranscribe import SUMMARY_MARK, TRANSCRIPT_MARK, parse_file_reply

    assert parse_file_reply(f"{SUMMARY_MARK}\n- a\n{TRANSCRIPT_MARK}\nhello") == ("hello", "- a")
    assert parse_file_reply(f"{TRANSCRIPT_MARK}\nhello\n{SUMMARY_MARK}\n- a") == ("hello", "- a")
    assert parse_file_reply("just text") == ("just text", "")


def test_providers_keys_and_stt_flow(monkeypatch) -> None:
    from pageflow import providers, transcriber
    from pageflow.config import AppConfig

    assert [p.id for p in providers.PROVIDERS][:2] == ["gemini", "openai"]
    assert providers.get("nope").id == "gemini" and providers.get("elevenlabs").speech_only
    assert 'fill="#FA520F"' in providers.logo_svg(providers.get("mistral"), "#fff")
    assert ">G</text>" in providers.logo_svg(providers.get("groq"), "#fff")
    assert providers.get("elevenlabs").headers("k") == {"xi-api-key": "k"}

    cfg = AppConfig(provider="groq", provider_keys={"groq": " gsk "})
    assert cfg.active_api_key() == "gsk" and cfg.active_model() == "llama-3.3-70b-versatile"
    cfg.provider_models["groq"] = "llama-3.1-8b-instant"
    assert cfg.active_model() == "llama-3.1-8b-instant"

    calls = []
    monkeypatch.setattr(transcriber, "_stt", lambda *a: "um hello world")
    monkeypatch.setattr(transcriber, "_chat", lambda p, k, m, s, u, t, l: calls.append(u) or "Hello world.")
    res = transcriber.transcribe_audio(b"wav", cfg)
    assert res.text == "Hello world." and calls == ["um hello world"] and res.model.startswith("whisper")

    def fail(*a):
        raise transcriber.TranscriptionError("down")
    monkeypatch.setattr(transcriber, "_chat", fail)
    assert transcriber.transcribe_audio(b"wav", cfg).text == "um hello world"  # raw kept when cleanup fails

    assert transcriber._error_detail({"detail": "Invalid API Key"}) == "Invalid API Key"
    assert transcriber._error_detail({"error": {"message": "bad"}}) == "bad"


def test_silence_is_not_sent(monkeypatch) -> None:
    import numpy as np
    import pytest

    from pageflow import filetranscribe
    from pageflow.audio import speech_seconds
    from pageflow.config import AppConfig

    sr = 16000
    rng = np.random.default_rng(0)
    hiss = rng.normal(0, 0.002, 4 * sr).astype(np.float32)
    assert speech_seconds(np.zeros(4 * sr, np.float32)) == 0.0
    assert speech_seconds(hiss) < 0.1
    assert speech_seconds(rng.normal(0, 0.02, 4 * sr).astype(np.float32)) < 0.1  # steady fan
    t = np.arange(sr) / sr
    voice = hiss.copy()
    voice[sr : 2 * sr] += (0.05 * np.sin(2 * np.pi * 180 * t)).astype(np.float32)
    assert 0.9 < speech_seconds(voice) < 1.1
    assert speech_seconds((hiss * 32768).astype(np.int16)) < 0.1  # int16 input

    monkeypatch.setattr(filetranscribe, "load_audio", lambda p: hiss)
    with pytest.raises(filetranscribe.TranscriptionError, match="No speech"):
        filetranscribe.transcribe_file("x.wav", AppConfig(), lambda m: None, kind="meeting")


def test_no_no_no_restarts_dictation() -> None:
    from pageflow.transcriber import apply_restart

    assert apply_restart("Meet on Monday. No, no, no. Meet on Tuesday at six.") == ("Meet on Tuesday at six.", True)
    assert apply_restart("a no no no b no no no no c") == ("C", True)
    assert apply_restart("kal milte hain nahi nahi nahi parso milte hain") == ("Parso milte hain", True)
    assert apply_restart("hello no no no") == ("", True)
    assert apply_restart("No no, that's fine.") == ("No no, that's fine.", False)  # two is normal speech
    assert apply_restart("I know no one, nobody, nothing.") == ("I know no one, nobody, nothing.", False)


def test_maths_in_live_text() -> None:
    from pageflow.config import AppConfig
    from pageflow.transcriber import live_text_needs_cleanup, tidy_maths

    assert tidy_maths("x^2 + 5x + 2x^2 = 0.") == "x² + 5x + 2x² = 0."
    assert tidy_maths("(a+b)^3 and e^(x+1) and 2^10") == "(a+b)³ and e^(x+1) and 2¹⁰"
    cfg = AppConfig(language_mode="english")
    assert live_text_needs_cleanup("x squared plus five x equals zero", cfg)
    assert live_text_needs_cleanup("x^2 + 2x + 3x^2 - 5x.", cfg)
    assert not live_text_needs_cleanup("I will call you after lunch.", cfg)


def test_new_pc_actions(monkeypatch, tmp_path) -> None:
    from datetime import datetime, timedelta

    from pageflow import actions, reminders
    from pageflow.transcriber import build_assistant_prompt

    assert actions.parse_emails("Asha: +91 98765 43210, asha@gmail.com\nRahul: 99\nBob: b@x.co") == {
        "asha": "asha@gmail.com", "bob": "b@x.co"}
    url = actions.calendar_event_url({"title": "Lunch with Asha", "start": "2026-12-15T13:00", "location": "Cafe"})
    assert "action=TEMPLATE" in url and "dates=20261215T130000/20261215T140000" in url and "text=Lunch%20with%20Asha" in url
    assert "dates=20261215/20261216" in actions.calendar_event_url({"title": "Holiday", "start": "2026-12-15"})

    monkeypatch.setenv("PAGEFLOW_DATA_DIR", str(tmp_path))
    reminders.reset_cache()
    r = actions.run_action({"action": "reminder", "text": "call mom", "in_minutes": 20})
    assert r.message.startswith("Reminder set for")
    actions.run_action({"action": "timer", "minutes": 5})
    assert len(reminders.pending()) == 2 and reminders.pop_due() == []
    due = reminders.pop_due(datetime.now() + timedelta(minutes=6))
    assert [d.kind for d in due] == ["timer"] and len(reminders.pending()) == 1
    reminders.reset_cache()
    assert len(reminders.pending()) == 1  # kept on disk
    assert "1 reminder" in actions.run_action({"action": "list_reminders"}).message
    assert actions.run_action({"action": "cancel_reminders"}).message == "Cancelled 1 reminder(s)"
    import pytest
    with pytest.raises(actions.ActionError):
        actions.run_action({"action": "reminder", "text": "x", "at": "2001-01-01T10:00"})
    reminders.reset_cache()

    prompt = build_assistant_prompt("", "Start work: open gmail.com, open Slack")
    assert "Start work: open gmail.com" in prompt and "Current local date and time" in prompt
    assert '"email_draft"' in prompt and '"window"' in prompt


def test_routine_rows_round_trip() -> None:
    from PySide6.QtWidgets import QApplication

    from pageflow.dashboard import RoutineList

    QApplication.instance() or QApplication([])
    text = "yono sbi : yonobusiness.sbi.bank.in/yonobusinesslogin\nnetflix:https://www.netflix.com/browse\nhttps://x.com"
    rows = RoutineList.parse(text)
    assert rows == [(["yono sbi"], "yonobusiness.sbi.bank.in/yonobusinesslogin"), (["netflix"], "https://www.netflix.com/browse")]
    lst = RoutineList()
    lst.set_text(text)
    lst._rows[0].chips._add("yono")
    lst._rows[0].chips._add("YONO")  # duplicate ignored
    lst._rows[1].chips.edit.setText("movies")  # typed but Enter not pressed yet: still kept
    assert lst.text() == (
        "yono sbi | yono: yonobusiness.sbi.bank.in/yonobusinesslogin\nnetflix | movies: https://www.netflix.com/browse"
    )
    assert RoutineList.parse(lst.text())[0] == (["yono sbi", "yono"], "yonobusiness.sbi.bank.in/yonobusinesslogin")


def test_contact_rows_round_trip() -> None:
    from PySide6.QtWidgets import QApplication

    from pageflow.actions import parse_contacts, parse_emails
    from pageflow.dashboard import ContactList

    QApplication.instance() or QApplication([])
    text = "Asha: +91 98765 43210, asha@gmail.com\nRahul: rahul@example.com\nMom = +91 91234 56789"
    assert ContactList.parse(text) == [
        ("Asha", "+91 98765 43210", "asha@gmail.com"), ("Rahul", "", "rahul@example.com"), ("Mom", "+91 91234 56789", "")]
    lst = ContactList()
    lst.set_text(text)
    lst._rows[1].number.setText("99887 66554")
    saved = lst.text()
    assert parse_contacts(saved)["rahul"] == "9988766554" and parse_emails(saved)["rahul"] == "rahul@example.com"
    assert parse_contacts(saved)["mom"] == "919123456789" and parse_emails(saved)["asha"] == "asha@gmail.com"


def test_composio_plan_and_safety() -> None:
    from pageflow import composio

    send = composio.Tool("GMAIL_SEND_EMAIL", "Send an email", {"properties": {"recipient_email": {}}})
    fetch = composio.Tool("GMAIL_FETCH_EMAILS", "Fetch emails")
    assert fetch.read_only and not send.read_only
    assert composio.Tool("SLACK_LIST_CHANNELS").read_only
    assert composio.Tool("NOTION_CREATE_PAGE", tags=["readOnlyHint"]).read_only
    assert composio.Tool("STRIPE_CREATE_PAYMENT_INTENT").blocked and not send.blocked
    raw = 'Here: {"tool": "GMAIL_SEND_EMAIL", "arguments": {"recipient_email": "r@x.com", "body": "Hi"}, "summary": "Send to r@x.com"}'
    plan = composio.parse_plan(raw, [send, fetch])
    assert isinstance(plan, composio.PlannedCall) and plan.tool is send and plan.arguments["body"] == "Hi"
    assert "Send to r@x.com" in composio.describe(plan) and "Recipient email: r@x.com" in composio.describe(plan)
    assert composio.parse_plan('{"ask": "Which channel?"}', [send]) == "Which channel?"
    try:
        composio.parse_plan('{"tool": "MADE_UP", "arguments": {}}', [send])
        raise AssertionError("unknown tool accepted")
    except composio.ComposioError:
        pass
    try:
        composio.execute("k", "u", composio.Tool("PAYPAL_SEND_PAYOUT"), {})
        raise AssertionError("payment ran")
    except composio.ComposioError as exc:
        assert "payments" in str(exc)


def test_app_task_prompt_only_with_key() -> None:
    from pageflow.config import AppConfig
    from pageflow.transcriber import _apps, build_assistant_prompt

    cfg = AppConfig(composio_apps="gmail,slack")
    assert _apps(cfg) == ""
    cfg.composio_api_key = "ak_test"
    assert "app_task" in build_assistant_prompt("", "", _apps(cfg)) and "gmail,slack" in build_assistant_prompt("", "", _apps(cfg))
    assert "app_task" not in build_assistant_prompt("", "", "")


def test_drafts_route_to_connected_apps() -> None:
    from pageflow.app import route_to_apps
    from pageflow.config import AppConfig

    steps = [{"action": "email_draft", "to": "Rahul", "subject": "Late", "body": "Ten minutes late"},
             {"action": "calendar_event", "title": "Lunch", "start": "2026-12-15T13:00"},
             {"action": "open_url", "url": "https://x.com"}]
    assert route_to_apps(steps, AppConfig(composio_apps="gmail")) == steps  # no key: unchanged
    out = route_to_apps(steps, AppConfig(composio_api_key="k", composio_apps="gmail"))
    assert out[0]["action"] == "app_task" and out[0]["app"] == "gmail" and "Rahul" in out[0]["task"]
    assert out[1]["action"] == "calendar_event" and out[2]["action"] == "open_url"


def test_unconnected_app_offers_connect(monkeypatch) -> None:
    from pageflow import app as app_mod, composio
    from pageflow.config import AppConfig
    from pageflow.transcriber import AssistantReply, _apps

    cfg = AppConfig(composio_api_key="k", composio_user_id="u", composio_apps="gmail")
    assert _apps(AppConfig(composio_api_key="k")) == "none yet"
    checks = []
    monkeypatch.setattr(composio, "connected_apps", lambda k, u: checks.append(1) or ["gmail"])
    monkeypatch.setattr(composio, "find_tools", lambda *a, **k: (_ for _ in ()).throw(AssertionError("searched")))
    reply = AssistantReply("action")
    app_mod.plan_app_tasks([{"action": "app_task", "app": "Google Calendar", "task": "add lunch at 1"}], cfg, reply)
    assert reply.connect_app == "googlecalendar" and "Google Calendar is not connected" in reply.answer_popup
    assert checks == [1] and not reply.pending  # re-checked once with Composio, nothing run


def test_rescue_cant_access_answer() -> None:
    from pageflow.composio import rescue_answer

    got = rescue_answer("What are my latest emails?", "PageFlow cannot check your emails directly yet.")
    assert got == {"action": "app_task", "app": "gmail", "task": "What are my latest emails?"}
    assert rescue_answer("Am I free tomorrow?", "I don't have access to your calendar.")["app"] == "googlecalendar"
    assert rescue_answer("What is the capital of France?", "I cannot be sure, but Paris.") is None
    assert rescue_answer("What are my latest emails?", "You have 3 new emails.") is None


def test_app_logos_bundled_and_render() -> None:
    from PySide6.QtWidgets import QApplication

    from pageflow import composio
    from pageflow.ui_icons import app_logo_pixmap

    QApplication.instance() or QApplication([])
    for slug, _c, _w in composio.POPULAR:
        data = composio.logo_bytes(slug)
        assert data, slug
        pix = app_logo_pixmap(data, 24, 2.0)
        assert pix is not None and not pix.toImage().isNull(), slug


def test_shortcut_presets_are_valid_and_unique() -> None:
    from pageflow.config import ASK_HOTKEY_PRESETS, COMMAND_HOTKEY_PRESETS, HOTKEY_PRESETS
    from pageflow.hotkey import _VK_TOKENS

    known = set(_VK_TOKENS.values()) | set("abcdefghijklmnopqrstuvwxyz0123456789")
    for presets in (HOTKEY_PRESETS, COMMAND_HOTKEY_PRESETS, ASK_HOTKEY_PRESETS):
        assert len(presets) == len(set(presets))
        for p in presets:
            assert all(k in known for k in p.split("+") if k), p
    assert len(COMMAND_HOTKEY_PRESETS) >= 10 and len(ASK_HOTKEY_PRESETS) >= 10


def test_call_detection_rules() -> None:
    from pageflow.calldetect import call_app

    assert call_app(["Zoom.exe"], []) == "Zoom"
    assert call_app(["MSTeams_8wekyb3d8bbwe"], []) == "Microsoft Teams"
    assert call_app(["5319275A.WhatsAppDesktop_cv1g1gvanyjgm"], []) == "WhatsApp"
    assert call_app(["brave.exe"], ["Inbox - Gmail", "Meet - abc-defg-hij"]) == "Google Meet"
    assert call_app(["brave.exe"], ["YouTube - Brave"]) == ""  # browser mic without a call window
    assert call_app(["PageFlow.exe"], ["Meet - x"]) == ""
    assert call_app([], ["Zoom Meeting"]) == ""  # nobody using the mic


def test_meeting_corpus_and_sources(tmp_path, monkeypatch) -> None:
    import numpy as np

    from pageflow import meetings

    a = meetings.Meeting(id="a", started=1_700_000_000, title="Pricing", summary="We chose 499.", transcript="x" * 50)
    b = meetings.Meeting(id="b", started=1_700_100_000, title="Hiring", summary="Hire Neha.", notes="ask about notice")
    empty = meetings.Meeting(id="c", started=1_700_200_000)
    text, used = meetings.corpus([b, empty, a], 10_000)
    assert used == [b, a] and "[1] Hiring" in text and "[2] Pricing" in text and "ask about notice" in text
    text, used = meetings.corpus([b, a], 650)
    assert used == [b]
    assert meetings.split_sources("We chose 499 (Pricing).\nSOURCES: 2, 2, 1") == ("We chose 499 (Pricing).", [2, 1])
    assert meetings.split_sources("Not found.") == ("Not found.", [])
    wav = meetings.samples_to_wav(np.zeros(1600, dtype=np.float32))
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 3200


def test_meeting_context_includes_notes() -> None:
    from pageflow.filetranscribe import meeting_context

    assert meeting_context() == ""
    ctx = meeting_context("Neha, Rahul", "Budget is 5 lakh")
    assert "Neha, Rahul" in ctx and "Budget is 5 lakh" in ctx


def test_composio_argument_types_fixed() -> None:
    from pageflow import composio

    schema = {
        "properties": {
            "recipient_email": {"type": "string", "description": "To"},
            "extra_recipients": {"type": "array", "items": {"type": "string"}},
            "cc": {"type": "array", "items": {"type": "string"}},
            "is_html": {"type": "boolean"},
            "attachment": {"anyOf": [{"type": "object"}, {"type": "null"}]},
        }
    }
    fixed = composio.coerce_arguments(
        {"recipient_email": ["a@x.com", "b@x.com"], "cc": "c@x.com, d@x.com", "is_html": "false"}, schema
    )
    assert fixed == {
        "recipient_email": "a@x.com",
        "extra_recipients": ["b@x.com"],
        "cc": ["c@x.com", "d@x.com"],
        "is_html": False,
    }
    text = composio.compact_schema(schema)
    assert "recipient_email (string): To" in text and "extra_recipients (array of string)" in text
    assert "attachment (object)" in text


def test_snippets_expand_only_whole_phrase() -> None:
    from pageflow import snippets

    items = [{"triggers": ["my address", "home address"], "text": "12 MG Road\nPune 411001"}, {"bad": 1}]
    assert snippets.expand("My address.", items) == "12 MG Road\nPune 411001"
    assert snippets.expand("Insert my home address", items) == "12 MG Road\nPune 411001"
    assert snippets.expand("Send it to my address tomorrow.", items) is None
    assert snippets.expand("", items) is None
    assert snippets.clean(items) == [items[0]]


def test_style_per_app() -> None:
    from pageflow import appstyle

    rules = [{"app": "WhatsApp", "style": "casual"}, {"app": "VS Code", "style": "code"},
             {"app": "Gmail", "style": "formal"}, {"app": "x", "style": "weird"}]
    assert appstyle.style_for(rules, "whatsapp.root.exe", "whatsapp") == "casual"
    assert appstyle.style_for(rules, "code.exe", "main.py - project") == "code"
    assert appstyle.style_for(rules, "chrome.exe", "inbox (3) - me@x.com - gmail") == "formal"
    assert appstyle.style_for(rules, "notepad.exe", "untitled") == ""
    assert appstyle.finish("see you at 5.", "casual") == "see you at 5"
    assert appstyle.finish("Wait...", "casual") == "Wait..."
    assert appstyle.finish("Dear Sir.", "formal") == "Dear Sir."


def test_style_rule_reaches_prompt() -> None:
    from pageflow.transcriber import build_system_prompt

    assert "chat app" in build_system_prompt("english", style_rule="Style: the text goes into a chat app.")
    assert "Style:" not in build_system_prompt("english")


def test_calendar_event_picking() -> None:
    from datetime import datetime, timezone

    from pageflow import composio

    now = datetime(2026, 12, 14, 10, 5, tzinfo=timezone.utc)
    items = [
        {"summary": "All day", "start": {"date": "2026-12-14"}, "end": {"date": "2026-12-15"}},
        {"summary": "Standup", "start": {"dateTime": "2026-12-14T10:00:00Z"}, "end": {"dateTime": "2026-12-14T10:30:00Z"},
         "attendees": [{"email": "me@x.com", "self": True}, {"email": "neha.k@x.com"},
                       {"email": "rahul@x.com", "displayName": "Rahul"}, {"email": "room@x.com", "resource": True}]},
        {"summary": "Later", "start": {"dateTime": "2026-12-14T12:00:00Z"}, "end": {"dateTime": "2026-12-14T13:00:00Z"}},
    ]
    ev = composio.pick_event(items, now)
    assert ev == {"title": "Standup", "people": ["Neha K", "Rahul"], "emails": ["neha.k@x.com", "rahul@x.com"]}
    assert composio.pick_event(items[2:], now) is None


def test_scratch_that() -> None:
    from pageflow import edits

    assert edits.is_scratch("Scratch that.") and edits.is_scratch("delete that") and edits.is_scratch("Isko hatao")
    assert not edits.is_scratch("Please delete that file from the folder.")
    assert edits.apply_scratch("Meet at five, scratch that, meet at six.") == ("Meet at six.", True)
    assert edits.apply_scratch("Remove that line please.") == ("Remove that line please.", False)
    assert edits.apply_scratch("Hello there scratch that") == ("", True)
    assert edits.typed_length("a\r\nb") == 3


def test_corrected_span_finds_user_fix() -> None:
    from pageflow.learning import learned_terms
    from pageflow.uia import corrected_span

    pasted = "We should ask the page flow team about the launch."
    field = "Hi Neha,\n\nWe should ask the PageFlow team about the launch.\n\nThanks"
    span = corrected_span(pasted, field)
    assert span == "We should ask the PageFlow team about the launch."
    assert learned_terms(pasted, span) == ["PageFlow"]
    assert corrected_span(pasted, "Hi Neha,\n" + pasted) == pasted
    assert corrected_span(pasted, "Something completely different in this box.") is None


def test_meeting_tasks_parse_and_calls() -> None:
    from pageflow import composio, meetings

    raw = 'Here: [{"task": "Send the deck", "owner": "You", "due": "2026-12-18"}, {"task": "", "owner": "x"},' \
          ' {"task": "Call printer", "owner": "", "due": "next week"}]'
    items = meetings.parse_tasks(raw)
    assert items == [
        {"task": "Send the deck", "owner": "You", "due": "2026-12-18"},
        {"task": "Call printer", "owner": "", "due": ""},
    ]
    assert meetings.parse_tasks("no json") == []
    todo = composio.task_calls("todoist", [{"task": "Send the deck", "due": "2026-12-18T17:00"}], notes="From: Sync")
    assert todo[0].tool.slug == "TODOIST_CREATE_TASK"
    assert todo[0].arguments == {"content": "Send the deck", "description": "From: Sync", "due_string": "2026-12-18 17:00"}
    gt = composio.task_calls("googletasks", [{"task": "Call printer", "due": "2026-12-21T11:00"}])
    assert gt[0].tool.slug == "GOOGLETASKS_INSERT_TASK"
    assert gt[0].arguments == {"title": "Call printer", "tasklist_id": "@default", "due": "2026-12-21"}
    assert composio.display_name("googletasks") == "Google Tasks"


def test_new_assistant_actions_are_listed() -> None:
    from pageflow.actions import ACTION_HELP

    assert '"briefing"' in ACTION_HELP and '"look_at_screen"' in ACTION_HELP


def test_whats_new_trims_release_notes() -> None:
    from pageflow import updater

    notes = "## What's new\r\n\r\n**Snippets.** Save text.\r\n\r\n**Fixes:**\r\n- One\r\n\r\n## Install\r\n\r\nDownload it."
    assert updater.whats_new(notes) == "**Snippets.** Save text.\n\n**Fixes:**\n- One"
    assert updater.TAG_API.format(version="1.4.0").endswith("/releases/tags/v1.4.0")


def test_commands_search_only_when_asked() -> None:
    from pageflow.transcriber import build_gemini_assistant_payload, parse_assistant_reply

    fast = build_gemini_assistant_payload(b"RIFF", "", offer_search=True)
    assert "tools" not in fast and "single line SEARCH" in fast["systemInstruction"]["parts"][0]["text"]
    slow = build_gemini_assistant_payload(b"RIFF", "", search=True, note="Web search is on now")
    assert slow["tools"] == [{"google_search": {}}]
    assert "single line SEARCH" not in slow["systemInstruction"]["parts"][0]["text"]
    assert slow["contents"][0]["parts"][1]["text"].endswith("Web search is on now")
    assert parse_assistant_reply("SEARCH", False).kind == "search"
    assert parse_assistant_reply("SEARCH\nsomething", False).kind != "search"


def test_casual_style_is_local() -> None:
    from pageflow import appstyle

    assert appstyle.LOCAL_STYLES <= set(appstyle.STYLE_RULES)
    assert appstyle.finish("See you soon.", "casual") == "See you soon"


def test_tour_steps_by_version() -> None:
    from pageflow import tour

    assert tour.steps_between("1.4.0", "1.5.0") == [s for s in tour.STEPS if s.version == "1.5.0"]
    assert tour.steps_between("1.5.0", "1.5.0") == []
    assert tour.steps_between("1.3.0", "1.4.0") == []
    assert all(0 <= s.page <= 9 or s.page == -1 for s in tour.STEPS)


def test_tour_targets_resolve(qtbot=None) -> None:
    from PySide6.QtWidgets import QApplication

    from pageflow import tour
    from pageflow.config import HistoryStore
    from pageflow.dashboard import DashboardWindow

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    cfg.save = lambda *a, **k: None  # type: ignore[method-assign]
    w = DashboardWindow(cfg, HistoryStore())
    for step in tour.STEPS:
        assert w._tour_target(step) is not None, step.target
    w.deleteLater()
    app.processEvents()


def test_memory_store_and_rules() -> None:
    from pageflow import memory

    memory.clear()
    assert memory.add("rahul is my manager.") == "Rahul is my manager"
    assert memory.add("Rahul is my manager") == "Rahul is my manager"  # duplicate replaced, not added
    assert memory.add("My card number is 4111111111111111") == ""
    assert memory.add("My password is hunter2") == ""
    memory.add("I live in Pune", "auto")
    assert [f["text"] for f in memory.load()] == ["Rahul is my manager", "I live in Pune"]
    assert "- Rahul is my manager" in memory.prompt_block()
    assert memory.forget("Pune") == ["I live in Pune"]
    memory.clear()
    assert memory.load() == [] and memory.prompt_block() == ""


def test_memory_lines_and_streamed_answers() -> None:
    from pageflow.transcriber import parse_assistant_reply, partial_answer, take_memory_lines

    raw = "ANSWER\nQ: Who is Rahul?\n\nYour manager.\nREMEMBER: Rahul is the user's manager"
    assert take_memory_lines(raw) == ("ANSWER\nQ: Who is Rahul?\n\nYour manager.", ["Rahul is the user's manager"])
    reply = parse_assistant_reply(raw, False)
    assert reply.kind == "answer" and reply.text == "Your manager." and reply.learned == ["Rahul is the user's manager"]
    acted = parse_assistant_reply('ACTION {"action": "open_app", "name": "Notepad"}\nREMEMBER: I use Notepad', False)
    assert acted.kind == "action" and acted.learned == ["I use Notepad"]
    assert partial_answer("ANSW") is None
    assert partial_answer("ANSWER\nQ: Hi") is None
    assert partial_answer("ANSWER\nQ: Hi?\n\nHello th") == ("Hi?", "Hello th")
    assert partial_answer("ANSWER\nQ: Hi?\n\nHello.\nREM") == ("Hi?", "Hello.")
    assert partial_answer("TEXT\nDear Neha") is None
    assert partial_answer("TEXT\nDear Neha,\nthanks", as_answer=True) == ("", "Dear Neha,\nthanks")


def test_memory_reaches_assistant_prompt() -> None:
    from pageflow import memory
    from pageflow.transcriber import build_assistant_prompt

    memory.clear()
    memory.add("Meera runs the Pune office")
    assert "- Meera runs the Pune office" in build_assistant_prompt(memory_on=True)
    assert "REMEMBER:" in build_assistant_prompt(memory_on=True)
    assert "Meera runs the Pune office" not in build_assistant_prompt(memory_on=False)
    memory.clear()


def test_reply_keyword_on_same_line_and_first_person_facts() -> None:
    from pageflow import memory
    from pageflow.transcriber import parse_assistant_reply, partial_answer

    r = parse_assistant_reply("ANSWER Q: What do you know?\n\nRahul is your manager.", False)
    assert r.kind == "answer" and r.question == "What do you know?" and r.text == "Rahul is your manager."
    assert partial_answer("ANSWER Q: Hi?\n\nHello") == ("Hi?", "Hello")
    assert memory.clean_fact("Rahul is the user's manager") == "Rahul is my manager"
    assert memory.clean_fact("The user is a doctor") == "I am a doctor"


def test_streamed_answer_reveals_word_by_word() -> None:
    import time

    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    from pageflow.ask_popup import AnswerPopup

    app = QApplication.instance() or QApplication([])
    popup = AnswerPopup()
    near = QRect(100, 100, 120, 36)
    full = "One two three four five six seven eight nine ten. **Bold** end."
    popup.stream_answer("Q?", full[:20], near)
    popup.finish_answer("Q?", full, near)
    assert popup.plain_answer() == "One two three four five six seven eight nine ten. Bold end."
    assert popup._shown < len(popup._tokens)  # not all at once
    end = time.time() + 5
    while popup._reveal.isActive() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert not popup._reveal.isActive()
    assert popup.answer.toPlainText().strip() == popup.plain_answer()
    popup.hide()


def test_streaming_reads_gemini_and_openai_events(monkeypatch) -> None:
    import json

    import httpx

    from pageflow import transcriber as T

    gemini_body = (
        'data: {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}\n\n'
        'data: {"candidates": [{"content": {"parts": [{"text": "lo there"}]}}]}\n\n'
    )
    openai_body = (
        ": OPENROUTER PROCESSING\n\n"
        'data: {"choices": [{"delta": {"role": "assistant"}}]}\n\n'
        'data: {"choices": [{"delta": {"content": "Hi "}}]}\n\n'
        'data: {"choices": [{"delta": {"content": "you"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen[str(request.url)] = body
        text = gemini_body if "streamGenerateContent" in str(request.url) else openai_body
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(T, "_client", lambda: client)
    parts: list[str] = []
    url = T.GEMINI_URL.format(model="m")
    assert T._post_text(url, {}, {}, "Gemini", 5, parts.append, gemini=True) == "Hello there"
    assert parts == ["Hel", "Hello there"]
    parts.clear()
    assert T._post_text("https://x/chat", {"model": "m"}, {}, "Openrouter", 5, parts.append, gemini=False) == "Hi you"
    assert parts == ["Hi ", "Hi you"]
    assert seen["https://x/chat"]["stream"] is True


def test_follow_up_history_reaches_the_model() -> None:
    from pageflow.transcriber import build_gemini_assistant_payload, history_messages, history_text

    hist = [("What is the capital of France?", "Paris.")]
    payload = build_gemini_assistant_payload(b"RIFF", "", history=hist)
    roles = [c["role"] for c in payload["contents"]]
    assert roles == ["user", "model", "user"]
    assert "Paris." in payload["contents"][1]["parts"][0]["text"]
    assert "follow-up" in payload["contents"][2]["parts"][-1]["text"]
    assert [m["role"] for m in history_messages(hist)] == ["user", "assistant"]
    assert "You answered: Paris." in history_text(hist)
    assert history_text([]) == ""
    single = build_gemini_assistant_payload(b"RIFF", "")
    assert len(single["contents"]) == 1


def test_remembered_names_join_dictation_vocabulary() -> None:
    from pageflow import memory

    facts = [
        {"text": "Priya is my sister"},
        {"text": "I work at Acme in Pune"},
        {"text": "Always sign emails as Sam"},
        {"text": "Rahul's team meets on Monday"},
    ]
    assert memory.names(facts) == ["Priya", "Acme", "Pune", "Sam", "Rahul"]
    memory.clear()
    memory.add("Priya is my sister")
    assert memory.with_names("PageFlow, priya") == "PageFlow, priya"
    assert memory.with_names("PageFlow") == "PageFlow, Priya"
    assert memory.with_names("") == "Priya"
    memory.clear()


def test_answer_label_is_dropped() -> None:
    from pageflow.transcriber import parse_assistant_reply

    r = parse_assistant_reply("ANSWER\nQ: How long is a leap year?\nA: 366 days.", False)
    assert r.question == "How long is a leap year?" and r.text == "366 days."


def test_screen_reply_points_at_listed_controls() -> None:
    from pageflow import screen
    from pageflow.uia import Control

    controls = [
        Control("button", "Save", (1100, 300, 1180, 330), True),
        Control("button", "Export PDF", (1200, 300, 1300, 330), True),
        Control("text", "Far away", (9000, 9000, 9100, 9050), False),  # outside the picture
    ]
    shot = screen.Shot(b"jpg", 1000, 200, 1000, 500, 800, 400, controls)
    assert shot.scale == 0.8
    text = screen.controls_text(shot)
    assert '#2 button "Export PDF" 160,80,240,104' in text and "Far away" not in text
    r = screen.parse_reply('It is in the toolbar.\nPOINT: #2 | Export', shot)
    assert r.answer == "It is in the toolbar." and r.point == (1200, 300, 1300, 330) and r.label == "Export"
    r = screen.parse_reply("Here.\nPOINT: 400,200", shot)
    assert r.point is not None and r.point[0] < 1500 < r.point[2] and r.point[1] < 450 < r.point[3]
    g = screen.parse_reply("GUIDE: make text bold\nSTEP: Click **Format**.\nPOINT: #1 | Format", shot)
    assert (g.goal, g.step, g.point) == ("make text bold", "Click **Format**.", (1100, 300, 1180, 330))
    assert screen.parse_reply("DONE: All set!", shot).done == "All set!"
    assert screen.parse_reply("POINT: #9", shot).point is None
    assert screen.visible_text("The answer.\nPOI") == "The answer."
    assert screen.visible_text("The answer.\nPOINT: #2 | Export") == "The answer."
    assert screen.is_guide("GUIDE: x\nSTEP: y") and not screen.is_guide("It is here.")
