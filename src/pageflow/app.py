"""Main application controller coordinating audio, hotkeys, transcription, pill & tray."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import get_args

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .audio import AudioRecorder
from .config import AppConfig, HistoryEntry, HistoryStore, LanguageMode
from . import actions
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
    finalize_live_text,
    prewarm,
    AssistantReply,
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

    def __init__(self, wav_bytes: bytes, duration_sec: float, config: AppConfig, ask_only: bool = False) -> None:
        super().__init__()
        self.wav_bytes = wav_bytes
        self.duration_sec = duration_sec
        self.config = config
        # The separate ask shortcut answers and acts, but never edits text.
        self.ask_only = ask_only

    def run(self) -> None:
        previous: str | None = None
        try:
            selected, previous = copy_selected_text()
            reply = run_voice_assistant(self.wav_bytes, selected, self.config)
            if self.ask_only and reply.kind == "text":
                reply.kind = "answer"
            if reply.kind == "action" and reply.actions:
                result = actions.run_actions(reply.actions, actions.parse_contacts(self.config.whatsapp_contacts))
                reply.text = result.message
                if result.popup:
                    reply.question, reply.answer_popup = result.popup_title, result.popup
            self.succeeded.emit(reply, self.duration_sec, bool(selected.strip()), previous)
        except (TranscriptionError, actions.ActionError) as exc:
            self.failed.emit(str(exc), previous)
        except Exception as exc:
            self.failed.emit(f"Unexpected error: {exc}", previous)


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
        self.answer_popup.insert_requested.connect(self._insert_answer)
        self.answer_popup.copy_requested.connect(self._copy_answer)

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

        self._update_worker: UpdateWorker | None = None
        self._pending_update: tuple[str, str] | None = None
        self._manual_check = False
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self.check_for_updates)
        if updater.can_update():
            QTimer.singleShot(updater.FIRST_CHECK_DELAY_MS, self.check_for_updates)
            self._update_timer.start(updater.CHECK_INTERVAL_MS)
        if updater.UPDATED_FLAG in sys.argv:
            QTimer.singleShot(1500, lambda: self._show_notice(f"PageFlow updated to version {__version__}."))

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
        return self.recorder.is_recording or bool(self._workers)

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
        self._mode = mode
        live = None
        if (
            mode == "dictation"
            and self.config.provider == "gemini"
            and self.config.live_streaming
            and not offline_only
        ):
            live = LiveTranscriber(self.config)
        try:
            self.recorder.start(
                device_index=self.config.mic_device_index,
                on_chunk=live.feed if live is not None else None,
            )
        except Exception as exc:
            self.pill.set_state("error", f"Mic error: {str(exc)[:22]}")
            return
        self._recording_started = time.monotonic()
        self.pill.set_state("recording")
        if mode in self.MODE_HINTS:
            self.pill.show_info(self.MODE_HINTS[mode])
        if self.config.sound_effects:
            play_pop()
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

        self.pill.set_state("processing")
        if self._mode in ("command", "ask"):
            ask_only, self._mode = self._mode == "ask", "dictation"
            command = CommandWorker(wav_bytes, duration, self.config, ask_only=ask_only)
            command.succeeded.connect(self._on_command_success)
            command.failed.connect(self._on_command_error)
            command.finished.connect(lambda w=command: self._release_worker(w))
            self._workers.add(command)
            command.start()
            return
        worker = TranscribeWorker(wav_bytes, duration, self.config, live)
        worker.succeeded.connect(self._on_transcription_success)
        worker.notice.connect(self._show_notice)
        worker.failed.connect(self._on_transcription_error)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._workers.add(worker)
        worker.start()

    def _show_notice(self, message: str) -> None:
        self.tray.showMessage("PageFlow", message, app_icon(), 4000)

    def _release_worker(self, worker: QThread) -> None:
        self._workers.discard(worker)
        worker.deleteLater()

    def _on_transcription_success(self, text: str, duration: float) -> None:
        cleaned = text.strip()
        if not cleaned:
            self.pill.set_state("idle")
            return

        paste_text_to_active_window(
            cleaned,
            auto_paste=self.config.auto_paste,
            restore_clipboard=self.config.restore_clipboard,
        )
        self.history.add(
            HistoryEntry(
                text=cleaned,
                language_mode=self.config.language_mode,
                provider=self.config.provider,
                model=self.config.active_model(),
                duration_sec=duration,
            )
        )
        self.dashboard.refresh_history()
        self.pill.set_state("done", "Pasted" if self.config.auto_paste else "Copied")

    def _on_command_success(self, reply: object, duration: float, had_selection: bool, previous: object) -> None:
        assert isinstance(reply, AssistantReply)
        prev = previous if isinstance(previous, str) else None
        if reply.kind == "action":
            self._restore_clipboard(prev)
            self.pill.set_state("done", reply.text)
            if reply.answer_popup:
                self.answer_popup.show_answer(reply.question, reply.answer_popup, self.pill.geometry())
            else:
                self.pill.show_info(reply.text, duration_ms=2200)
            return
        if reply.kind == "answer":
            self._restore_clipboard(prev)
            if not reply.text.strip():
                self.pill.set_state("error", "Nothing heard")
                return
            self.pill.set_state("done", "Answered")
            self.answer_popup.show_answer(reply.question, reply.text, self.pill.geometry())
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
        self.history.add(
            HistoryEntry(
                text=cleaned,
                language_mode=self.config.language_mode,
                provider=self.config.provider,
                model=reply.model or self.config.active_model(),
                duration_sec=duration,
            )
        )
        self.dashboard.refresh_history()
        if not self.config.auto_paste:
            label = "Copied"
        else:
            label = "Replaced" if had_selection else "Inserted"
        self.pill.set_state("done", label)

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
