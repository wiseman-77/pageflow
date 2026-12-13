# PageFlow

Voice dictation for Windows that understands English, Hindi and Hinglish.
Hold a shortcut, speak, let go: your words are typed into whatever app you are using.

## Download

Get **PageFlow-Setup.exe** from the [latest release](https://github.com/wiseman-77/pageflow/releases/latest) and run it.

- The setup is about 3 MB. It downloads the app (about 130 MB) and, if you keep the option ticked, the offline voice model (about 485 MB).
- It installs for your user only, in `%LOCALAPPDATA%\Programs\PageFlow`, with no admin prompt.
- PageFlow is not code-signed, so Windows SmartScreen may warn you. Click **More info**, then **Run anyway**.

PageFlow updates itself: when a new release is published, it downloads and installs it quietly, never during a dictation.

## Getting started

1. Open PageFlow. The dashboard opens and asks for an API key.
2. Get a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey) and paste it in **Settings > Transcription > API key**.
3. Click into any text box, hold **Ctrl+Space**, speak, and release. The text is pasted where your cursor is.

A small floating pill shows when PageFlow is listening and working. You can also start a dictation by clicking its mic.

## Features

- **Languages:** Auto, English, Hindi (Devanagari) and Hinglish (Hindi written in English letters). Cycle them from the pill or the tray menu.
- **Fast:** audio streams to Gemini while you speak, so text usually arrives under a second after you let go.
- **Clean text:** removes fillers like "um" and "uh", fixes punctuation, and keeps English words in English inside Hinglish.
- **Offline mode:** a local Whisper model transcribes on your PC.
  - *Auto* (default) uses it when there is no internet or the Gemini limit is reached, then switches back by itself.
  - *Always* keeps your voice on this PC. It is slower (about 8 s) and less accurate for Hinglish.
- **Shortcut:** hold-to-talk or press-to-toggle, with presets like Ctrl+Space, Ctrl+Win, Alt+Space and F9.
- **Commands:** select text in any app, hold Ctrl+Win+Alt and say what to change ("make it formal", "translate to Hindi", "turn this into bullet points"). With nothing selected, it writes new text at the cursor.
- **Ask & Control:** with the same shortcut (or a separate one), ask a question and get the answer in a popup, or tell your PC what to do:
  - open apps and websites, and search YouTube, Google, Amazon, Spotify, Maps and more
  - find files on your PC
  - draft a WhatsApp message (you press Enter to send)
  - multi-step tasks like "open Notepad and write a poem"
  - media keys, volume, folders and locking the PC

  It never deletes files, sends messages, buys anything or installs software.
- **Transcribe a file:** drop in a voice note, meeting or video and get a summary and transcript.
- **History:** every dictation is saved, with copy, edit and delete. Names you correct are learned as custom words.
- **Extras:** light and dark themes, a soft sound when recording starts and stops, start with Windows, and smooth scrolling.
- **Other providers:** OpenRouter can be used instead of Gemini.

## Privacy

- In online mode, your audio is sent to Google Gemini (or OpenRouter) to be transcribed.
- In offline mode, audio never leaves your PC.
- Your API key and settings are stored only on your PC, in `%APPDATA%\PageFlow\config.json`.

## Run from source

Requires Windows and Python 3.11.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start_pageflow.bat
```

For offline mode, put a faster-whisper model in `models\whisper-small` (or `models\whisper-base`), for example the files from [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small): `config.json`, `model.bin`, `tokenizer.json`, `vocabulary.txt`.

Run the tests:

```powershell
$env:QT_QPA_PLATFORM = "offscreen"; $env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m pytest -q tests
```

## Build and release

Building the installer needs [Inno Setup 7](https://jrsoftware.org/isinfo.php) and PyInstaller (`pip install pyinstaller`).

1. Raise `__version__` in `src/pageflow/__init__.py` and the numbers in `packaging/version_info.txt`.
2. Build the app: `.\packaging\build.ps1` (output in `dist\PageFlow`). Close PageFlow first if it runs from `dist`.
3. Build the installer: `.\packaging\build_installer.ps1`. This creates `release\PageFlow-<version>-win64.zip` and `release\PageFlow-Setup.exe`.
4. On GitHub, create a release with the tag `v<version>` (for example `v1.2.0`) and attach both files. Do not mark it as a pre-release.

Installed copies find the new release within a few hours and update themselves.

## Project layout

| Path | What it is |
|---|---|
| `src/pageflow/app.py` | Controller: shortcut, recording, transcription, tray, updates |
| `src/pageflow/dashboard.py` | Dashboard window (home, language, commands, ask, transcribe, history, settings) |
| `src/pageflow/floating_pill.py` | The floating status pill |
| `src/pageflow/transcriber.py` | Gemini and OpenRouter transcription and cleanup |
| `src/pageflow/live.py` | Live streaming transcription over WebSocket |
| `src/pageflow/offline.py` | Local Whisper transcription |
| `src/pageflow/actions.py` | The fixed list of PC actions for Ask & Control |
| `src/pageflow/ask_popup.py` | Answer popup |
| `src/pageflow/filetranscribe.py` | Transcribing audio and video files |
| `src/pageflow/learning.py` | Learning custom words from History edits |
| `src/pageflow/updater.py` | Automatic updates from GitHub releases |
| `packaging/` | PyInstaller spec, Inno Setup script, build scripts |
| `tests/` | Tests |
