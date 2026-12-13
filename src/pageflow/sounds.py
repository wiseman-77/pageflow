"""Short UI sound effects (Windows)."""

from __future__ import annotations

import sys

from .ui_icons import ASSETS_DIR

POP_WAV = ASSETS_DIR / "sounds" / "pop.wav"


def play_pop() -> None:
    """Play the pop without blocking. Silently does nothing if sound is unavailable."""
    if sys.platform != "win32" or not POP_WAV.is_file():
        return
    try:
        import winsound

        winsound.PlaySound(str(POP_WAV), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass
