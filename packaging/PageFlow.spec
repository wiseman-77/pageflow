# PyInstaller spec for PageFlow. Build from the project root:
#   .venv\Scripts\python.exe -m PyInstaller packaging\PageFlow.spec --noconfirm
# Output: dist\PageFlow\PageFlow.exe (one folder; starts faster than one-file).

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    # Offline mode: faster-whisper ships its VAD model as package data, and
    # ctranslate2 has no PyInstaller hook for its DLLs. The Whisper models
    # themselves stay in <project>/models and are not bundled.
    datas=[(str(SRC / "pageflow" / "assets"), "pageflow/assets")] + collect_data_files("faster_whisper"),
    binaries=collect_dynamic_libs("ctranslate2"),
    hiddenimports=[
        "pynput.keyboard._win32",
        "pynput.mouse._win32",
        "PySide6.QtSvg",
        "PySide6.QtNetwork",
    ],
    excludes=["pytest", "tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PageFlow",
    icon=str(SRC / "pageflow" / "assets" / "pageflow.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="PageFlow", upx=False)
