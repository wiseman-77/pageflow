"""Read text aloud with the voices built into Windows.

PageFlow has no text-to-speech library of its own, so it runs Windows
PowerShell with System.Speech. The text goes in on standard input, never on
the command line, so nothing in it can run as a command.
"""

from __future__ import annotations

import base64
import re
import subprocess
import sys

_SCRIPT = r"""
[Console]::InputEncoding = [Text.Encoding]::UTF8
$t = [Console]::In.ReadToEnd()
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SetOutputToDefaultAudioDevice()
if ($t -match '[ऀ-ॿ]') {
    $v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'hi-IN' } | Select-Object -First 1
    if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }
}
$s.Speak($t)
"""


def speakable(text: str) -> str:
    """Plain words for the voice: markdown marks and link targets removed."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # [label](url) -> label
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.MULTILINE)
    return re.sub(r"[ \t]+", " ", text).strip()


class Speaker:
    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None

    def speak(self, text: str) -> bool:
        self.stop()
        words = speakable(text)
        if not words or sys.platform != "win32":
            return False
        encoded = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
        try:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert self._proc.stdin is not None
            self._proc.stdin.write(words.encode("utf-8"))
            self._proc.stdin.close()
        except OSError:
            self._proc = None
            return False
        return True

    def is_speaking(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.kill()
