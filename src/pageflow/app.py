"""Main application controller coordinating audio, hotkeys, transcription, pill & tray."""

from __future__ import annotations

import dataclasses
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import get_args

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .audio import AudioRecorder
from .config import AppConfig, HistoryEntry, HistoryStore, LanguageMode
from . import actions, appstyle, briefing, calldetect, composio, edits, memory, reminders, screen, snippets, uia
from .pointer import Pointer
from .learning import learned_terms
from .ask_popup import AnswerPopup
from .dashboard import DashboardWindow
from .floating_pill import FloatingPill
from .hotkey import GlobalHotkeyManager, copy_selected_text, paste_text_to_active_window
from . import __version__, offline, updater
from .live import LiveTranscriber
from .sounds import play_pop
from .transcriber import (
    TranscriptionError,
    TranscriptionResult,
    apply_restart,
    tidy_maths,
    finalize_live_text,
    prewarm,
    AssistantReply,
    ask_model_image,
    partial_answer,
    history_text,
    ask_model,
    run_voice_assistant,
    transcribe_audio,
)
from .ui_icons import app_icon

LANGUAGE_ORDER: list[LanguageMode] = list(get_args(LanguageMode))

# Named pipe used to keep one copy running: a second launch asks the first
# copy to show its dashboard, then exits.
INSTANCE_SERVER = "PageFlow-single-instance"
# Start hidden in the tray (for starting with Windows) instead of opening the dashboard.
BACKGROUND_FLAG = "--background"

# After Gemini reports a quota limit, dictation goes straight to the local
# model for this long (or the wait Gemini asks for, if longer) instead of
# failing through every online model first on each dictation.
MIN_QUOTA_PAUSE_SEC = 60.0
MIN_SPEECH_SECONDS = 0.25  # less voice than this counts as silence and is not sent
DEFAULT_QUOTA_PAUSE_SEC = 300.0
_online_paused_until = 0.0


def online_paused() -> bool:
    return time.monotonic() < _online_paused_until


def pause_online(seconds: float | None) -> None:
    global _online_paused_until
    wait = max(MIN_QUOTA_PAUSE_SEC, seconds if seconds else DEFAULT_QUOTA_PAUSE_SEC)
    _online_paused_until = time.monotonic() + wait


def uses_offline_now(config: AppConfig) -> bool:
    """True when this dictation should skip Gemini and use the local model."""
    if not offline.is_available(config):
        return False
    return config.offline_mode == "always" or (config.offline_mode == "auto" and online_paused())


class TranscribeWorker(QThread):
    succeeded = Signal(str, float)
    failed = Signal(str)
    notice = Signal(str)

    def __init__(
        self, wav_bytes: bytes, duration_sec: float, config: AppConfig, live: LiveTranscriber | None = None
    ) -> None:
        super().__init__()
        self.live = live
        self.wav_bytes = wav_bytes
        self.duration_sec = duration_sec
        self.config = config

    def run(self) -> None:
        try:
            result = self._transcribe()
            self.succeeded.emit(result.text, self.duration_sec)
        except TranscriptionError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Unexpected error: {exc}")


    def _transcribe_offline(self) -> TranscriptionResult:
        text, model = offline.transcribe_offline(self.wav_bytes, self.config)
        return TranscriptionResult(
            text=text, provider="offline", model=model, language_mode=self.config.language_mode
        )

    def _transcribe(self) -> TranscriptionResult:
        mode = self.config.offline_mode
        if uses_offline_now(self.config):
            if self.live is not None:
                self.live.cancel()
            return self._transcribe_offline()
        try:
            live_text = self.live.finish() if self.live is not None else None
            if live_text is not None:
                return finalize_live_text(live_text, self.config)
            # Streaming off or failed: send the recorded audio over HTTP.
            return transcribe_audio(self.wav_bytes, self.config)
        except TranscriptionError as exc:
            # No internet, quota used up or server trouble: the local model
            # still gives the user their text.
            if mode == "auto" and offline.is_available(self.config):
                if exc.status == 429:
                    pause_online(exc.retry_after)
                    self.notice.emit("Gemini limit reached. Using the offline model until it resets.")
                return self._transcribe_offline()
            raise


class CommandWorker(QThread):
    """The command shortcut: copy the selection, then let the model edit it,
    write text, answer a question or run a PC action."""

    succeeded = Signal(object, float, bool, object)  # AssistantReply, duration, had selection, previous clipboard
    failed = Signal(str, object)  # message, previous clipboard
    partial = Signal(str, str)  # question, the answer so far (shown while it streams in)

    def __init__(
        self,
        wav_bytes: bytes,
        duration_sec: float,
        config: AppConfig,
        ask_only: bool = False,
        window: int = 0,
        history: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__()
        self.history = history or []  # earlier questions and answers while the popup is open
        self.window = window  # the window in front when the shortcut was pressed (for "look at my screen")
        self.wav_bytes = wav_bytes
        self.duration_sec = duration_sec
        self.config = config
        # The separate ask shortcut answers and acts, but never edits text.
        self.ask_only = ask_only

    def run(self) -> None:
        previous: str | None = None
        try:
            selected, previous = copy_selected_text()
            reply = run_voice_assistant(
                self.wav_bytes, selected, self.config, on_partial=self._on_partial, history=self.history
            )
            if self.ask_only and reply.kind == "text":
                reply.kind = "answer"
            if self.config.memory_enabled:
                for fact in reply.learned:
                    stored = memory.add(fact, "auto")
                    if stored:
                        reply.remembered.append(stored)
            mem_steps = [s for s in reply.actions or [] if s.get("action") in ("remember", "forget", "show_memory")]
            if reply.kind == "action" and mem_steps:
                for step in mem_steps:
                    self._memory_step(step, reply)
                reply.actions = [s for s in reply.actions if s not in mem_steps]
                if not reply.actions:
                    self.succeeded.emit(reply, self.duration_sec, bool(selected.strip()), previous)
                    return
            if reply.kind == "answer" and self.config.composio_api_key.strip():
                rescued = composio.rescue_answer(reply.question, reply.text)
                if rescued:
                    reply.kind, reply.actions, reply.text = "action", [rescued], ""
            special = [s for s in reply.actions or [] if s.get("action") in ("briefing", "look_at_screen")]
            if reply.kind == "action" and special:
                self._special(special[0], reply)
                reply.actions = [s for s in reply.actions if s not in special]
                if not reply.actions:
                    self.succeeded.emit(reply, self.duration_sec, bool(selected.strip()), previous)
                    return
            if reply.kind == "action" and reply.actions:
                contacts = self.config.whatsapp_contacts
                reply.actions = route_to_apps(reply.actions, self.config)
                local = [s for s in reply.actions if s.get("action") != "app_task"]
                tasks = [s for s in reply.actions if s.get("action") == "app_task"]
                if local:
                    result = actions.run_actions(local, actions.parse_contacts(contacts), actions.parse_emails(contacts))
                    reply.text = result.message
                    if result.popup:
                        reply.question, reply.answer_popup = result.popup_title, result.popup
                if tasks:
                    plan_app_tasks(tasks, self.config, reply)
            self.succeeded.emit(reply, self.duration_sec, bool(selected.strip()), previous)
        except (TranscriptionError, actions.ActionError, composio.ComposioError) as exc:
            self.failed.emit(str(exc), previous)
        except Exception as exc:
            self.failed.emit(f"Unexpected error: {exc}", previous)


    _last_partial = 0.0

    def _on_partial(self, raw: str) -> None:
        """Pass the answer on as it streams in, at most about 20 times a second."""
        now = time.monotonic()
        if now - self._last_partial < 0.05:
            return
        shown = partial_answer(raw, as_answer=self.ask_only)
        if shown is not None:
            self._last_partial = now
            self.partial.emit(*shown)

    def _emit_partial(self, question: str, text: str) -> None:
        """A plain answer streaming in (the briefing, a question about the screen)."""
        now = time.monotonic()
        if now - self._last_partial >= 0.05 and text.strip():
            self._last_partial = now
            self.partial.emit(question, text.strip())

    def _memory_step(self, step: dict, reply: AssistantReply) -> None:
        """Remember, forget, or show what PageFlow remembers about the user."""
        kind, fact = step.get("action"), str(step.get("fact") or "").strip()
        if kind == "show_memory":
            facts = memory.load()
            reply.question = "What I remember about you"
            reply.answer_popup = (
                "\n".join(f"- {f['text']}" for f in facts)
                if facts
                else "Nothing yet. Say \u201cremember that ...\u201d and I\u2019ll keep it in mind."
            )
            if not self.config.memory_enabled:
                reply.answer_popup += "\n\n*Memory is turned off on the Ask & Control page.*"
            return
        if not self.config.memory_enabled:
            reply.question = "Memory is off"
            reply.answer_popup = "Turn on **Remember things about me** on the Ask & Control page first."
            return
        if kind == "remember":
            stored = memory.add(fact, "you")
            if stored:
                reply.remembered.append(stored)
                reply.text = "Remembered: " + stored[:40]
            else:
                reply.question = "Not saved"
                reply.answer_popup = "I don\u2019t keep passwords, card or account numbers, or other private details."
            return
        removed = memory.forget(fact)
        if removed:
            reply.text = "Forgotten"
            reply.remembered = []
            reply.question = "Forgotten"
            reply.answer_popup = "\n".join(f"- ~~{t}~~" for t in removed)
        else:
            reply.question = "Nothing to forget"
            reply.answer_popup = f"I don\u2019t remember anything about \u201c{fact}\u201d."

    def _special(self, step: dict, reply: AssistantReply) -> None:
        """The daily briefing and questions about the screen."""
        if step.get("action") == "briefing":
            data = briefing.collect(self.config)
            reply.answer_popup = ask_model(
                self.config, briefing.BRIEFING_PROMPT, briefing.briefing_input(data), 60.0,
                on_text=lambda text: self._emit_partial("Your day", text),
            )
            reply.question, reply.text, reply.speak = "Your day", "Your day", True
            return
        question = str(step.get("question") or reply.question or "What is on my screen?").strip()
        whole = bool(step.get("whole_screen"))
        shot = screen.capture(self.window, whole_screen=whole)
        if shot is None:
            raise actions.ActionError("Could not see the window. Click it and ask again.")

        def on_text(raw: str) -> None:
            if not screen.is_guide(raw):  # a guide shows on screen, not in the popup
                self._emit_partial(question, screen.visible_text(raw))

        if step.get("guide"):
            # Taken through it step by step: ask for the first step only.
            raw = ask_model_image(self.config, screen.GUIDE_PROMPT, screen.guide_input(question, [], shot), shot.jpeg)
            found = screen.parse_reply(raw, shot)
            if not found.done:
                found.goal = found.goal or question
                if not found.step and found.answer:
                    found.step = found.answer.splitlines()[0]
        else:
            raw = ask_model_image(
                self.config, screen.SCREEN_PROMPT, screen.question_input(question, shot, history_text(self.history)),
                shot.jpeg, on_text=on_text,
            )
            found = screen.parse_reply(raw, shot)
        if found.done and not found.goal:
            found.answer = found.done  # already there: nothing to guide
        reply.screen = found
        reply.answer_popup = found.answer if not found.goal else ""
        reply.question = question
        reply.text = "Guiding" if found.goal else "Answered"


APP_ANSWER_PROMPT = (
    "Answer the user's request using only this data from their app. Be brief and clear. Use a short "
    "markdown list for several items (sender, subject, time, and so on). Never show raw IDs or JSON."
)


def route_to_apps(steps: list[dict], config: AppConfig) -> list[dict]:
    """Email and calendar drafts go to the connected app instead (sent only after Approve)."""
    if not config.composio_api_key.strip():
        return steps
    apps = {a.strip() for a in config.composio_apps.split(",") if a.strip()}
    mail = next((a for a in ("gmail", "outlook") if a in apps), "")
    cal = next((a for a in ("googlecalendar", "outlook") if a in apps), "")
    out = []
    for step in steps:
        kind = step.get("action")
        if kind == "email_draft" and mail:
            task = (f"Send an email to {step.get('to', '')} with subject \"{step.get('subject', '')}\" "
                    f"and this body:\n{step.get('body', '')}")
            out.append({"action": "app_task", "app": mail, "task": task})
        elif kind == "calendar_event" and cal:
            details = ", ".join(f"{k}: {v}" for k, v in step.items() if k != "action" and v)
            out.append({"action": "app_task", "app": cal, "task": f"Create a calendar event ({details})"})
        else:
            out.append(step)
    return out


def plan_app_tasks(tasks: list[dict], config: AppConfig, reply: AssistantReply) -> None:
    """Work out each spoken app task. Reads run now and answer in the popup;
    anything that sends or changes something is kept for the user to approve."""
    key, uid = config.composio_api_key.strip(), config.composio_user_id.strip()
    if not key or not uid:
        raise composio.ComposioError("Add your Composio API key on the Ask & Control page to use your apps.")
    notes: list[str] = []
    pending: list[composio.PlannedCall] = []
    connected = {composio.norm(a) for a in config.composio_apps.split(",") if a.strip()}
    rechecked = False
    for step in tasks:
        app = composio.norm(str(step.get("app", "")))
        task = str(step.get("task", "")).strip()
        if not task:
            continue
        if app and app not in connected and not rechecked:
            # Maybe connected since the last check (for example on Composio's own site).
            rechecked = True
            apps = composio.connected_apps(key, uid)
            config.composio_apps = ",".join(apps)
            connected = {composio.norm(a) for a in apps}
        if app and app not in connected:
            name = composio.display_name(app)
            notes.append(f"**{name} is not connected yet.** Connect it once, then say the command again.")
            reply.connect_app = reply.connect_app or app
            continue
        tools = [t for t in composio.find_tools(key, uid, f"{app}: {task}" if app else task) if not t.blocked]
        if not tools:
            notes.append(f"No action found in {app or 'your apps'} for: {task}")
            continue
        raw = ask_model(config, composio.PLAN_PROMPT, composio.plan_prompt_input(task, tools, config.whatsapp_contacts))
        plan = composio.parse_plan(raw, tools)
        if isinstance(plan, str):
            notes.append(plan)
        elif plan.tool.read_only:
            data = composio.execute(key, uid, plan.tool, plan.arguments)
            composio.log_action(plan.summary, True, plan.tool.app)
            notes.append(ask_model(config, APP_ANSWER_PROMPT, f"Request: {task}\nData: {json.dumps(data, ensure_ascii=False)[:14000]}"))
        else:
            pending.append(plan)
    extra = "\n\n".join(notes)
    if pending:
        reply.pending = pending
        reply.question = "Approve this?" if len(pending) == 1 else f"Approve these {len(pending)} actions?"
        cards = "\n\n---\n\n".join(composio.describe(p) for p in pending)
        reply.answer_popup = (extra + "\n\n---\n\n" + cards) if extra else cards
        reply.text = "Waiting for approval"
    elif reply.connect_app and len(notes) == 1:
        reply.question = "Connect an app"
        reply.answer_popup = extra
        reply.text = "App not connected"
    elif notes:
        reply.question = reply.question or "From your apps"
        reply.answer_popup = (reply.answer_popup + "\n\n" + extra).strip()
        reply.text = "Done"


class FnThread(QThread):
    """Runs one function off the UI thread and hands back its result (None on error)."""

    done = Signal(object)

    def __init__(self, fn) -> None:
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception:
            result = None
        self.done.emit(result)


class AppPlanWorker(QThread):
    """Plans one app task (from a button rather than the voice) off the UI thread."""

    planned = Signal(object)  # AssistantReply
    failed = Signal(str)

    def __init__(self, app: str, task: str, config: AppConfig) -> None:
        super().__init__()
        self.app, self.task, self.config = app, task, config

    def run(self) -> None:
        reply = AssistantReply(kind="action", text="Done", question=self.task.split("\n", 1)[0][:80])
        try:
            plan_app_tasks([{"app": self.app, "task": self.task}], self.config, reply)
        except Exception as exc:
            self.failed.emit(str(exc) or "Could not prepare this.")
            return
        self.planned.emit(reply)


class AppTaskWorker(QThread):
    """Runs approved app actions off the UI thread."""

    finished_all = Signal(bool, str)  # all ok, markdown report

    def __init__(self, calls: list, config: AppConfig) -> None:
        super().__init__()
        self.calls = calls
        self.config = config

    def run(self) -> None:
        lines, ok = [], True
        key, uid = self.config.composio_api_key, self.config.composio_user_id
        for call in self.calls:
            try:
                composio.execute(key, uid, call.tool, call.arguments)
                lines.append(f"Done: {call.summary}")
                composio.log_action(call.summary, True, call.tool.app)
            except composio.ComposioError as exc:
                ok = False
                lines.append(f"Failed: {call.summary}\n\n{exc}")
                composio.log_action(call.summary, False, call.tool.app)
            except Exception as exc:
                ok = False
                lines.append(f"Failed: {call.summary}\n\nUnexpected error: {exc}")
                composio.log_action(call.summary, False, call.tool.app)
        self.finished_all.emit(ok, "\n\n".join(lines))


class _CallWorker(QThread):
    """Runs one network call off the UI thread."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateWorker(QThread):
    """Checks GitHub for a newer release and downloads its setup off the UI thread."""

    ready = Signal(str, str)  # setup path, version
    finished_check = Signal(str)  # "latest", "error: ..." or "found"

    def run(self) -> None:
        try:
            info = updater.check_for_update()
            if info is None:
                self.finished_check.emit("latest")
                return
            path = updater.download_setup(info)
        except Exception as exc:
            self.finished_check.emit(f"error: {exc}")
            return
        self.finished_check.emit("found")
        self.ready.emit(str(path), info.version)


class PageFlowController(QObject):
    """Bridges background hotkey/audio threads safely onto the Qt UI thread."""

    _sig_start = Signal()
    _sig_stop = Signal()
    _sig_toggle = Signal()
    _sig_command_start = Signal()
    _sig_command_toggle = Signal()
    _sig_ask_start = Signal()
    _sig_ask_toggle = Signal()
    _sig_level = Signal(float)

    def __init__(self, app: QApplication, show_dashboard: bool = True) -> None:
        super().__init__()
        self.app = app
        self.config = AppConfig.load()
        self.history = HistoryStore()
        # Hold a reference to every running worker so a new transcription never
        # drops a QThread that is still running (which would crash the app).
        self._workers: set[QThread] = set()
        self._live: LiveTranscriber | None = None
        # "dictation", "command" or "ask" for the recording in progress.
        self._mode = "dictation"
        self._recording_started = 0.0
        self._dictation_style = ""  # "", "formal", "casual" or "code" for the dictation in progress
        # The last dictation PageFlow typed: for "scratch that" and for learning from the user's fixes.
        self._last_paste: dict | None = None

        self.pill = FloatingPill()
        self.dashboard = DashboardWindow(self.config, self.history)
        self.recorder = AudioRecorder(on_level=self._sig_level.emit)
        self.hotkeys = GlobalHotkeyManager(
            hotkey=self.config.hotkey,
            trigger_mode=self.config.trigger_mode,
            on_start=self._sig_start.emit,
            on_stop=self._sig_stop.emit,
            on_toggle=self._sig_toggle.emit,
            command_hotkey=self.config.command_hotkey,
            on_command_start=self._sig_command_start.emit,
            on_command_toggle=self._sig_command_toggle.emit,
            ask_hotkey=self.config.ask_hotkey,
            on_ask_start=self._sig_ask_start.emit,
            on_ask_toggle=self._sig_ask_toggle.emit,
        )
        self.answer_popup = AnswerPopup()
        # Pointing at things on screen, and step-by-step guides.
        self.pointer = Pointer()
        self.pointer.advance.connect(self._guide_next)
        self.pointer.cancelled.connect(self._guide_stop)
        self._guide: dict | None = None
        self.answer_popup.insert_requested.connect(self._insert_answer)
        self.answer_popup.copy_requested.connect(self._copy_answer)
        self.answer_popup.approve_requested.connect(self._run_approved)
        self.answer_popup.connect_requested.connect(self._connect_app)
        self.answer_popup.offer_accepted.connect(self._take_call_notes)
        # Notice calls starting (Zoom, Teams, Meet ...) and offer to take notes.
        self._offered_call = ""  # the call already offered, so it is asked about once
        self._auto_call = ""  # the call PageFlow is taking notes for (stops when it ends)
        self._call_quiet = 0
        self._call_timer = QTimer(self)
        self._call_timer.setInterval(5000)
        self._call_timer.timeout.connect(self._check_call)
        self._call_timer.start()
        self._connect_wait: tuple[str, int] = ("", 0)
        self._connect_timer = QTimer(self)
        self._connect_timer.setInterval(5000)
        self._connect_timer.timeout.connect(self._check_connected)

        self._sig_start.connect(self.start_recording)
        self._sig_stop.connect(self.stop_and_transcribe)
        self._sig_toggle.connect(self.toggle_recording)
        self._sig_command_start.connect(self.start_command)
        self._sig_command_toggle.connect(self.toggle_command)
        self._sig_ask_start.connect(lambda: self.start_mode("ask"))
        self._sig_ask_toggle.connect(lambda: self.toggle_mode("ask"))
        self._sig_level.connect(self.pill.set_audio_level)

        self.pill.mic_clicked.connect(self.toggle_recording)
        self.pill.settings_clicked.connect(self.open_dashboard)
        self.pill.language_cycled.connect(self.cycle_language)
        self.pill.position_changed.connect(self._save_pill_position)

        self.dashboard.config_updated.connect(self._on_config_updated)
        self.dashboard.test_dictation_requested.connect(self.toggle_recording)
        self.dashboard.check_updates_requested.connect(lambda: self.check_for_updates(manual=True))
        self.dashboard.app_task_requested.connect(self._plan_app_task)
        self.dashboard.app_calls_requested.connect(self._approve_app_calls)

        self._setup_tray()
        self._apply_ui_meta()

        self.pill.place_default(self.config.pill_position)
        self.pill.show()
        self.hotkeys.start()

        # Opening the app shows the dashboard; a background start (with
        # Windows) still opens it if no API key is set up yet.
        if show_dashboard or not self.config.active_api_key():
            self.open_dashboard()
        if self.config.offline_mode == "always":
            offline.preload(self.config)
        if self.config.command_hotkey or self.config.ask_hotkey:
            actions.preload_apps()

        # Reminders and timers set by voice: checked every second.
        self._started_at = datetime.now()
        self._reminder_timer = QTimer(self)
        self._reminder_timer.timeout.connect(self._check_reminders)
        self._reminder_timer.start(1000)

        self._update_worker: UpdateWorker | None = None
        self._pending_update: tuple[str, str] | None = None
        self._manual_check = False
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self.check_for_updates)
        if updater.can_update():
            QTimer.singleShot(updater.FIRST_CHECK_DELAY_MS, self.check_for_updates)
            self._update_timer.start(updater.CHECK_INTERVAL_MS)
        if updater.UPDATED_FLAG in sys.argv:
            QTimer.singleShot(1500, lambda: self._show_notice(f"PageFlow updated to version {__version__}. Open PageFlow to see what's new."))

    # ----- reminders -----------------------------------------------------

    def _check_reminders(self) -> None:
        due = reminders.pop_due()
        if not due:
            return
        lines = []
        for r in due:
            missed = r.due_at < self._started_at
            note = f" *(missed at {r.due_at:%I:%M %p} while PageFlow was closed)*" if missed else ""
            lines.append(f"**{r.text}**{note}")
        title = "Timer done" if all(r.kind == "timer" for r in due) else "Reminder"
        self.answer_popup.show_answer(title, "\n\n".join(lines), self.pill.geometry())
        self.tray.showMessage("PageFlow", "  /  ".join(r.text for r in due), app_icon(), 8000)
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound("SystemNotification", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except Exception:
                pass

    # ----- updates -------------------------------------------------------

    def check_for_updates(self, manual: bool = False) -> None:
        """Look for a newer release. Automatic checks respect the setting; a
        manual check (from Settings) always runs and reports its result."""
        if not updater.can_update():
            if manual:
                self._report_update("Updates work in the installed PageFlow app.")
            return
        if not manual and not self.config.auto_update:
            return
        if self._update_worker is not None or self._pending_update is not None:
            if manual:
                self._report_update("Already updating...")
            return
        self._manual_check = manual
        worker = UpdateWorker(self)
        worker.ready.connect(self._on_update_ready)
        worker.finished_check.connect(self._on_update_checked)
        worker.finished.connect(self._release_update_worker)
        self._update_worker = worker
        if manual:
            self._report_update("Checking for updates...")
        worker.start()

    def _report_update(self, message: str) -> None:
        if self.dashboard.isVisible():
            self.dashboard.show_update_status(message)
        else:
            self._show_notice(message)

    def _release_update_worker(self) -> None:
        if self._update_worker is not None:
            self._update_worker.deleteLater()
        self._update_worker = None

    def _on_update_checked(self, result: str) -> None:
        if not self._manual_check:
            return
        if result == "latest":
            self._report_update(f"You have the latest version ({__version__}).")
        elif result.startswith("error"):
            self._report_update("Could not check for updates. Check your internet.")

    def _on_update_ready(self, path: str, version: str) -> None:
        self._pending_update = (path, version)
        self._install_update_when_idle()

    def _busy(self) -> bool:
        # A meeting recording counts too: the installer closes PageFlow, which would cut the call short.
        return self.recorder.is_recording or bool(self._workers) or self.dashboard.meeting_recording

    def _install_update_when_idle(self) -> None:
        """Never interrupt a dictation: wait until nothing is recording or transcribing."""
        if self._pending_update is None:
            return
        if self._busy():
            QTimer.singleShot(5000, self._install_update_when_idle)
            return
        path, version = self._pending_update
        self._show_notice(f"Updating PageFlow to version {version}. It will reopen in a moment.")
        try:
            updater.launch_installer(Path(path))
        except Exception as exc:
            self._pending_update = None
            self._show_notice(f"Update failed to start: {exc}")
            return
        QTimer.singleShot(2500, self.quit)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self.app)
        self.tray.setToolTip("PageFlow — AI Voice Dictation")

        menu = QMenu()
        open_act = QAction("Open Settings & History", menu)
        open_act.triggered.connect(self.open_dashboard)
        menu.addAction(open_act)

        toggle_pill_act = QAction("Show / Hide Floating Pill", menu)
        toggle_pill_act.triggered.connect(self._toggle_pill_visibility)
        menu.addAction(toggle_pill_act)

        cycle_lang_act = QAction("Cycle Language (Auto / EN / HI / Hinglish)", menu)
        cycle_lang_act.triggered.connect(self.cycle_language)
        menu.addAction(cycle_lang_act)

        if updater.can_update():
            update_act = QAction("Check for Updates", menu)
            update_act.triggered.connect(lambda: self.check_for_updates(manual=True))
            menu.addAction(update_act)

        menu.addSeparator()
        quit_act = QAction("Quit PageFlow", menu)
        quit_act.triggered.connect(self.quit)
        menu.addAction(quit_act)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_dashboard()

    def _toggle_pill_visibility(self) -> None:
        if self.pill.isVisible():
            self.pill.hide()
        else:
            self.pill.show()

    def _apply_ui_meta(self) -> None:
        self.pill.update_meta(self.config.hotkey, self.config.language_mode)

    def _save_pill_position(self, x: int, y: int) -> None:
        self.config.pill_position = [x, y]
        self.config.save()

    def _on_config_updated(self, new_config: AppConfig) -> None:
        self.config = new_config
        self.hotkeys.update_config(
            self.config.hotkey, self.config.trigger_mode, self.config.command_hotkey, self.config.ask_hotkey
        )
        if self.config.offline_mode == "always":
            offline.preload(self.config)
        self._apply_ui_meta()

    def open_dashboard(self) -> None:
        self.dashboard.show()
        self.dashboard.raise_()
        self.dashboard.activateWindow()

    def cycle_language(self) -> None:
        idx = LANGUAGE_ORDER.index(self.config.language_mode)
        next_mode = LANGUAGE_ORDER[(idx + 1) % len(LANGUAGE_ORDER)]
        self.config.language_mode = next_mode
        self.config.save()
        self._apply_ui_meta()
        self.dashboard.sync_language_badge(next_mode)

    def toggle_recording(self) -> None:
        if self.recorder.is_recording:
            self.stop_and_transcribe()
        else:
            self.start_recording()

    # ----- command and ask modes ----------------------------------------

    MODE_HINTS = {
        "command": "Listening: edit, write, ask or tell your PC what to do",
        "ask": "Listening: ask or tell your PC what to do",
    }

    def start_command(self) -> None:
        self.start_mode("command")

    def toggle_command(self) -> None:
        self.toggle_mode("command")

    def start_mode(self, mode: str) -> None:
        """Hold-mode command shortcut. During a dictation it
        switches that recording to the mode instead of starting a new one."""
        if self.recorder.is_recording:
            self._switch_mode(mode)
        else:
            self.start_recording(mode=mode)

    def toggle_mode(self, mode: str) -> None:
        if not self.recorder.is_recording:
            self.start_recording(mode=mode)
        elif self._mode == "dictation" and time.monotonic() - self._recording_started < 0.6:
            # The dictation keys were pressed first on the way to the mode keys.
            self._switch_mode(mode)
        else:
            self.stop_and_transcribe()

    def _switch_mode(self, mode: str) -> None:
        if self._mode == mode:
            return
        self._mode = mode
        live, self._live = self._live, None
        if live is not None:
            live.cancel()
        self.pill.show_info(self.MODE_HINTS[mode])

    def start_recording(self, mode: str = "dictation") -> None:
        if self.recorder.is_recording:
            return
        offline_only = uses_offline_now(self.config)
        if mode != "dictation" and (offline_only or not self.config.active_api_key()):
            self.pill.set_state("error", "Commands need an API key and internet")
            return
        if not self.config.active_api_key() and not offline_only:
            self.pill.set_state("error", "Add API key in Settings")
            self.open_dashboard()
            return
        if mode == "dictation":
            self._check_fix()  # one last look at the previous dictation before the next
        self._front_window = uia.foreground_window()  # for "what does this error mean?"
        self._mode = mode
        # The app in front decides the writing style (casual in WhatsApp, code in VS Code ...).
        self._dictation_style = ""
        if mode == "dictation" and self.config.app_styles:
            try:
                self._dictation_style = appstyle.style_for(self.config.app_styles, *appstyle.foreground_app())
            except Exception:
                self._dictation_style = ""
        live = None
        if (
            mode == "dictation"
            and self.config.provider == "gemini"
            and self.config.live_streaming
            and not offline_only
        ):
            live = LiveTranscriber(self.config)
        # Show the pill and play the pop first: opening the mic can take a few
        # hundred ms (Bluetooth headsets), and the press should feel instant.
        self.pill.set_state("recording")
        self.pill.repaint()
        if self.config.sound_effects:
            play_pop()
        try:
            self.recorder.start(
                device_index=self.config.mic_device_index,
                on_chunk=live.feed if live is not None else None,
            )
        except Exception as exc:
            self.pill.set_state("error", f"Mic error: {str(exc)[:22]}")
            return
        self._recording_started = time.monotonic()
        if mode in self.MODE_HINTS:
            self.pill.show_info(self.MODE_HINTS[mode])
        if live is not None:
            live.start()
            self._live = live
        if not offline_only:
            prewarm(self.config)  # keeps the HTTP fallback warm too

    def stop_and_transcribe(self) -> None:
        if not self.recorder.is_recording:
            return
        wav_bytes, duration = self.recorder.stop()
        if self.config.sound_effects:
            play_pop()  # after the mic stops, so it is not recorded
        live, self._live = self._live, None
        if duration < 0.25 or not wav_bytes:
            if live is not None:
                live.cancel()
            self.pill.set_state("idle")
            return
        if self.recorder.last_speech_seconds < MIN_SPEECH_SECONDS:
            # Silence: models make up text for it, so nothing is sent.
            if live is not None:
                live.cancel()
            self._mode = "dictation"
            self.pill.set_state("idle")
            self.pill.show_info("Nothing heard", duration_ms=1400)
            return

        self.pill.set_state("processing")
        if self._mode in ("command", "ask"):
            ask_only, self._mode = self._mode == "ask", "dictation"
            # While an answer is still open, the next question can follow up on it.
            if not self.answer_popup.isVisible() or self.answer_popup.waiting_for_user():
                self._conversation = []
            command = CommandWorker(
                wav_bytes, duration, self.config, ask_only=ask_only, window=getattr(self, "_front_window", 0),
                history=list(self._conversation),
            )
            command.succeeded.connect(self._on_command_success)
            command.partial.connect(self._on_command_partial)
            command.failed.connect(self._on_command_error)
            command.finished.connect(lambda w=command: self._release_worker(w))
            self._workers.add(command)
            command.start()
            return
        config = self.config
        if config.memory_enabled:
            # Remembered names (Priya, Acme) are spelled right in dictation too.
            try:
                vocab = memory.with_names(config.custom_vocabulary)
            except Exception:
                vocab = config.custom_vocabulary
            if vocab != config.custom_vocabulary:
                config = dataclasses.replace(config, custom_vocabulary=vocab)
        style = self._dictation_style
        # With a live transcript, a casual style is done locally (appstyle.finish), not by another model call.
        if style and not (live is not None and style in appstyle.LOCAL_STYLES):
            config = dataclasses.replace(config, style_rule=appstyle.STYLE_RULES[style])
        worker = TranscribeWorker(wav_bytes, duration, config, live)
        worker.succeeded.connect(self._on_transcription_success)
        worker.notice.connect(self._show_notice)
        worker.failed.connect(self._on_transcription_error)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _plan_app_task(self, app: str, task: str) -> None:
        """An app task from the dashboard (send meeting notes ...): plan it, then ask for approval."""
        worker = AppPlanWorker(app, task, self.config)
        worker.planned.connect(lambda reply: self._on_command_success(reply, 0.0, False, None))
        worker.failed.connect(lambda msg: self.answer_popup.show_answer("Something went wrong", msg, self.pill.geometry()))
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _approve_app_calls(self, app: str, calls: object) -> None:
        """Ready-made app actions (meeting to-dos): connect the app first if needed, then approve."""
        if not isinstance(calls, list) or not calls:
            return
        if not self.config.composio_api_key.strip():
            self.answer_popup.show_answer(
                "Connect your apps", "Add your Composio key on the **Apps** page to use Todoist or Google Tasks.",
                self.pill.geometry(),
            )
            return
        connected = {composio.norm(a) for a in self.config.composio_apps.split(",") if a.strip()}
        name = composio.display_name(app)
        if app not in connected:
            self.answer_popup.show_connect(
                f"Connect {name}", f"**{name} is not connected yet.** Connect it once, then add the tasks again.",
                app, name, self.pill.geometry(),
            )
            return
        cards = "\n\n---\n\n".join(composio.describe(c) for c in calls)
        question = "Add this task?" if len(calls) == 1 else f"Add these {len(calls)} tasks?"
        self.answer_popup.show_approval(question, cards, calls, self.pill.geometry())

    def _run_approved(self, calls: object) -> None:
        if not isinstance(calls, list) or not calls:
            return
        self.pill.show_info("Working...", duration_ms=4000)
        worker = AppTaskWorker(calls, self.config)
        worker.finished_all.connect(self._on_app_tasks_done)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _check_call(self) -> None:
        if not self.config.detect_calls:
            return
        app = calldetect.detect_call()
        if self.dashboard.meeting_recording:
            if self._auto_call:
                self._call_quiet = 0 if app else self._call_quiet + 1
                if self._call_quiet >= 4:  # about 20 s without the call: it ended
                    name, self._auto_call = self._auto_call, ""
                    self.dashboard.stop_call_notes()
                    self._show_notice(f"Your {name} call ended. The summary will be on the Summarize page.")
            return
        self._auto_call = ""
        if not app:
            self._offered_call = ""
            return
        if app == self._offered_call:
            return
        self._offered_call = app
        self.answer_popup.show_offer(
            f"{app} call started",
            "Want PageFlow to take notes? It records the call on this PC and writes a summary when it ends. "
            "Let the others know you are recording.",
            "Take notes",
            app,
            self.pill.geometry(),
            timeout_ms=45000,
        )

    def _take_call_notes(self, app: object) -> None:
        name = str(app)
        if self.dashboard.start_call_notes(name):
            self._auto_call, self._call_quiet = name, 0
            self.pill.show_info("Taking notes", duration_ms=2500)
            self._show_notice(f"Taking notes for your {name} call. Open Summarize to see the live transcript.")
        else:
            self._show_notice("Could not start recording. Open the Summarize page to check the audio settings.")

    def _connect_app(self, app: str) -> None:
        """Open the app's sign-in page, then watch until Composio shows it connected."""
        key, uid = self.config.composio_api_key.strip(), self.config.composio_user_id.strip()
        name = composio.display_name(app)
        self.pill.show_info(f"Opening {name} sign-in...", duration_ms=2500)
        worker = _CallWorker(lambda: composio.connect_link(key, uid, app))

        def opened(url: object) -> None:
            QDesktopServices.openUrl(QUrl(str(url)))
            self._connect_wait = (app, 36)  # check every 5 s, about 3 minutes
            self._connect_timer.start()

        worker.done.connect(opened)
        worker.failed.connect(lambda msg: self.answer_popup.show_answer("Could not connect", msg, self.pill.geometry()))
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _check_connected(self) -> None:
        app, left = self._connect_wait
        if not app or left <= 0:
            self._connect_timer.stop()
            return
        self._connect_wait = (app, left - 1)
        key, uid = self.config.composio_api_key.strip(), self.config.composio_user_id.strip()
        worker = _CallWorker(lambda: composio.connected_apps(key, uid))

        def got(apps: object) -> None:
            if not isinstance(apps, list) or self._connect_wait[0] != app:
                return
            if composio.norm(app) in {composio.norm(a) for a in apps}:
                self._connect_timer.stop()
                self._connect_wait = ("", 0)
                self.config.composio_apps = ",".join(apps)
                self.config.save()
                self.dashboard.refresh_composio_chips()
                self._show_notice(f"{composio.display_name(app)} is connected. Say your command again.")
                self.pill.show_info(f"{composio.display_name(app)} connected", duration_ms=2600)

        worker.done.connect(got)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _on_app_tasks_done(self, ok: bool, report: str) -> None:
        if ok and report.count("\n") == 0:
            self.pill.show_info(report.removeprefix("Done: ")[:60] or "Done", duration_ms=2600)
            return
        self.answer_popup.show_answer("Done" if ok else "Something went wrong", report, self.pill.geometry())

    def _show_notice(self, message: str) -> None:
        self.tray.showMessage("PageFlow", message, app_icon(), 4000)

    def _release_worker(self, worker: QThread) -> None:
        self._workers.discard(worker)
        worker.deleteLater()

    def _on_transcription_success(self, text: str, duration: float) -> None:
        if edits.is_scratch(text):
            self._scratch_last()
            return
        cleaned, restarted = apply_restart(text.strip())
        cleaned, scratched = edits.apply_scratch(cleaned)
        restarted = restarted or scratched
        cleaned = tidy_maths(cleaned)
        expanded = snippets.expand(cleaned, self.config.snippets) if cleaned else None
        if expanded is not None:
            cleaned = expanded
        else:
            cleaned = appstyle.finish(cleaned, getattr(self, "_dictation_style", ""))
        if not cleaned:
            self.pill.set_state("idle")
            if restarted:
                self.pill.show_info("Cleared", duration_ms=1400)
            return

        paste_text_to_active_window(
            cleaned,
            auto_paste=self.config.auto_paste,
            restore_clipboard=self.config.restore_clipboard,
        )
        entry = HistoryEntry(
            text=cleaned,
            language_mode=self.config.language_mode,
            provider=self.config.provider,
            model=self.config.active_model(),
            duration_sec=duration,
        )
        # The pill first: the history and dashboard work below must not delay it.
        self.pill.set_state("done", "Pasted" if self.config.auto_paste else "Copied")
        self.history.add(entry)
        self.dashboard.history_changed()
        self._last_paste = None
        if self.config.auto_paste:
            self._last_paste = {"text": cleaned, "hwnd": uia.foreground_window(), "time": time.monotonic(), "entry": entry}
            if self.config.learn_from_fixes:
                # Look for the user's own fixes a little later, and once more before the next dictation.
                for delay in (15000, 45000):
                    QTimer.singleShot(delay, lambda p=self._last_paste: self._check_fix(paste=p))

    # ----- "scratch that" and learning from fixes ------------------------------------

    def _scratch_last(self) -> None:
        """Remove the last dictation PageFlow typed, if it is still there as typed."""
        last = self._last_paste
        if (
            last is None
            or time.monotonic() - last["time"] > 600
            or uia.foreground_window() != last["hwnd"]
        ):
            self.pill.set_state("idle")
            self.pill.show_info("Nothing to remove here", duration_ms=1800)
            return
        self._last_paste = None

        def finish(field: object) -> None:
            text = last["text"]
            # When the box can be read, only delete if the dictation is still at its end as typed.
            if isinstance(field, str) and not field.replace("\r\n", "\n").rstrip().endswith(text.rstrip()):
                self.pill.set_state("idle")
                self.pill.show_info("It was changed, so it was left as is", duration_ms=2200)
                return
            if uia.foreground_window() != last["hwnd"]:
                self.pill.set_state("idle")
                return
            from pynput import keyboard

            controller = keyboard.Controller()
            for _ in range(min(edits.typed_length(text), 5000)):
                controller.press(keyboard.Key.backspace)
                controller.release(keyboard.Key.backspace)
            try:
                self.history.remove(last["entry"])
                self.dashboard.history_changed()
            except Exception:
                pass
            self.pill.set_state("done", "Removed")

        reader = FnThread(uia.focused_text)
        reader.done.connect(finish)
        reader.finished.connect(lambda w=reader: self._release_worker(w))
        self._workers.add(reader)
        reader.start()

    def _check_fix(self, paste: dict | None = None) -> None:
        """Read the text box the last dictation went into and learn words the user corrected."""
        last = self._last_paste
        if (
            last is None
            or last.get("learned")
            or (paste is not None and paste is not last)
            or not self.config.learn_from_fixes
            or not self.config.auto_paste
        ):
            return
        if uia.foreground_window() != last["hwnd"]:
            return

        def done(field: object) -> None:
            if not isinstance(field, str):
                return
            fixed = uia.corrected_span(last["text"], field)
            if not fixed or fixed == last["text"].strip():
                return
            terms = learned_terms(last["text"], fixed)
            if not terms:
                return
            added = self.dashboard.learn_correction(last["entry"], fixed)
            last["learned"] = True  # learn from each dictation once
            if added:
                self.pill.show_info("Learned: " + ", ".join(added)[:40], duration_ms=2600)

        reader = FnThread(uia.focused_text)
        reader.done.connect(done)
        reader.finished.connect(lambda w=reader: self._release_worker(w))
        self._workers.add(reader)
        reader.start()

    def _on_command_partial(self, question: str, answer: str) -> None:
        """An answer arriving word by word: show it straight away and keep it growing."""
        if getattr(self.pill, "_state", "") != "done":
            self.pill.set_state("done", "Answering")
        self.answer_popup.stream_answer(question, answer, self.pill.geometry())

    _conversation: list[tuple[str, str]] = []

    # Step-by-step guides: ring the next thing to click, wait for the click, look again.

    MAX_GUIDE_STEPS = 15

    def _guide_start(self, found: "screen.ScreenReply") -> None:
        self._guide = {"goal": found.goal, "done": [], "step": found.step, "busy": False, "n": 1}
        if not found.step:
            self._guide_next()  # the model named the goal only: look again for the first step
            return
        self.pointer.step(1, found.step, found.point, found.goal)

    def _guide_next(self) -> None:
        g = self._guide
        if g is None or g["busy"]:
            return
        if g["step"]:
            g["done"].append(g["step"])
        g["n"] = len(g["done"]) + 1
        if g["n"] > self.MAX_GUIDE_STEPS:
            self.pointer.finish("Stopping here: that was a lot of steps. Ask again to carry on.")
            self._guide = None
            return
        g["busy"] = True
        self.pointer.busy(g["n"])
        # Give the app a moment to react to the click before looking again.
        QTimer.singleShot(700, self._guide_look)

    def _guide_look(self) -> None:
        g = self._guide
        if g is None:
            return
        config, goal, done = self.config, g["goal"], list(g["done"])

        def work():
            try:
                shot = screen.capture(uia.foreground_window())
                if shot is None:
                    return "Could not see the window. Click it and ask again."
                raw = ask_model_image(config, screen.GUIDE_PROMPT, screen.guide_input(goal, done, shot), shot.jpeg)
                return screen.parse_reply(raw, shot)
            except Exception as exc:  # shown in the card
                return str(exc)[:160] or "Something went wrong."

        worker = FnThread(work)
        worker.done.connect(lambda result, token=g: self._guide_result(result, token))
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _guide_result(self, result: object, token: dict) -> None:
        g = self._guide
        if g is None or g is not token:
            return  # stopped meanwhile
        g["busy"] = False
        if isinstance(result, str) or result is None:
            self.pointer.finish(result or "Something went wrong.")
            self._guide = None
            return
        assert isinstance(result, screen.ScreenReply)
        if result.done or not (result.step or result.answer):
            self.pointer.finish(result.done or "Done.")
            self._guide = None
            return
        g["step"] = result.step or result.answer.splitlines()[0]
        self.pointer.step(g["n"], g["step"], result.point, g["goal"])

    def _guide_stop(self) -> None:
        self._guide = None
        self.pointer.hide()

    def _remember_exchange(self, question: str, answer: str) -> None:
        """Keep the question and answer, so a follow-up question can refer to them."""
        self._conversation = (self._conversation + [(question, answer)])[-4:]
        hotkey = self.config.ask_hotkey or self.config.command_hotkey
        names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win", "space": "Space", "right_alt": "Right Alt"}
        keys = " + ".join(names.get(k, k.upper()) for k in hotkey.split("+") if k)
        self.answer_popup.set_follow_up(len(self._conversation), keys)

    def _on_command_success(self, reply: object, duration: float, had_selection: bool, previous: object) -> None:
        assert isinstance(reply, AssistantReply)
        self.dashboard.refresh_memory()
        if reply.remembered and not reply.text.startswith("Remembered"):
            # Learned along the way: say so briefly, after the reply itself has shown.
            note = "Remembered: " + reply.remembered[-1]
            QTimer.singleShot(1800, lambda: self.pill.show_info(note[:48], duration_ms=2600))
        prev = previous if isinstance(previous, str) else None
        if reply.kind == "action":
            self._restore_clipboard(prev)
            if reply.connect_app and not reply.pending:
                self.pill.set_state("done", reply.text)
                self.answer_popup.show_connect(
                    reply.question, reply.answer_popup, reply.connect_app,
                    composio.display_name(reply.connect_app), self.pill.geometry()
                )
                return
            if reply.pending:
                self.pill.set_state("done", "Waiting for approval")
                self.answer_popup.show_approval(
                    reply.question, reply.answer_popup, reply.pending, self.pill.geometry()
                )
                return
            self.pill.set_state("done", reply.text)
            found = reply.screen if isinstance(reply.screen, screen.ScreenReply) else None
            if found is not None and found.goal:
                self.answer_popup.hide()
                self._guide_start(found)
                return
            if found is not None and found.point is not None:
                self.pointer.point(found.point, found.label)
            if reply.answer_popup:
                self._remember_exchange(reply.question, reply.answer_popup)
                self.answer_popup.finish_answer(reply.question, reply.answer_popup, self.pill.geometry())
                if reply.speak:
                    self.answer_popup.read_aloud()
            else:
                self.pill.show_info(reply.text, duration_ms=2200)
            return
        if reply.kind == "answer":
            self._restore_clipboard(prev)
            if not reply.text.strip():
                self.pill.set_state("error", "Nothing heard")
                return
            self.pill.set_state("done", "Answered")
            self._remember_exchange(reply.question, reply.text)
            self.answer_popup.finish_answer(reply.question, reply.text, self.pill.geometry())
            return

        cleaned = reply.text.strip()
        if not cleaned:
            self._restore_clipboard(prev)
            self.pill.set_state("error", "No instruction heard")
            return
        paste_text_to_active_window(
            cleaned,
            auto_paste=self.config.auto_paste,
            previous_clipboard=prev if self.config.auto_paste else None,
        )
        if not self.config.auto_paste:
            label = "Copied"
        else:
            label = "Replaced" if had_selection else "Inserted"
        self.pill.set_state("done", label)
        self.history.add(
            HistoryEntry(
                text=cleaned,
                language_mode=self.config.language_mode,
                provider=self.config.provider,
                model=reply.model or self.config.active_model(),
                duration_sec=duration,
            )
        )
        self.dashboard.history_changed()

    def _insert_answer(self, text: str) -> None:
        # The popup never takes focus, so this pastes into the user's window.
        QTimer.singleShot(
            80,
            lambda: paste_text_to_active_window(
                text, auto_paste=True, restore_clipboard=self.config.restore_clipboard
            ),
        )

    def _copy_answer(self, text: str) -> None:
        try:
            import pyperclip

            pyperclip.copy(text)
        except Exception:
            return
        self.pill.set_state("done", "Copied")

    def _on_command_error(self, message: str, previous: object) -> None:
        self._restore_clipboard(previous if isinstance(previous, str) else None)
        self.pill.set_state("error", message)

    @staticmethod
    def _restore_clipboard(previous: str | None) -> None:
        if previous is None:
            return
        try:
            import pyperclip

            pyperclip.copy(previous)
        except Exception:
            pass

    def _on_transcription_error(self, message: str) -> None:
        self.pill.set_state("error", message)

    def quit(self) -> None:
        self.hotkeys.stop()
        self.dashboard.shutdown()  # saves a meeting that is still recording
        if self.recorder.is_recording:
            self.recorder.stop()
        # Give in-flight transcriptions a bounded chance to finish before exit.
        for worker in list(self._workers):
            worker.wait(2000)
        self.tray.hide()
        self.app.quit()


def _signal_running_instance() -> bool:
    """Ask an already running PageFlow to show its dashboard. True if one answered."""
    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_SERVER)
    if not socket.waitForConnected(400):
        return False
    socket.write(b"show")
    socket.flush()
    socket.waitForBytesWritten(400)
    socket.disconnectFromServer()
    return True


def _listen_for_other_launches(controller: PageFlowController) -> QLocalServer:
    server = QLocalServer(controller)
    QLocalServer.removeServer(INSTANCE_SERVER)  # clears a stale name left by a crash (non-Windows)
    server.listen(INSTANCE_SERVER)

    def _on_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
        controller.pill.show()
        controller.open_dashboard()

    server.newConnection.connect(_on_connection)
    return server


def _set_windows_app_id() -> None:
    """Give the process its own taskbar identity so Windows shows the PageFlow
    icon instead of the Python one."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PageFlow.Dictation")
    except Exception:
        pass


def run_app() -> int:
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("PageFlow")
    app.setWindowIcon(app_icon())
    if _signal_running_instance():
        return 0
    controller = PageFlowController(app, show_dashboard=BACKGROUND_FLAG not in sys.argv)
    app._pageflow_controller = controller  # type: ignore[attr-defined]
    app._pageflow_server = _listen_for_other_launches(controller)  # type: ignore[attr-defined]
    return app.exec()
