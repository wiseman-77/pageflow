"""Record a call or meeting (your mic plus what plays through your speakers)
and keep the summaries.

Recording runs on its own thread and writes a 16 kHz mono WAV straight to
disk, so long meetings do not fill memory. The other people on a Zoom, Meet,
Teams or WhatsApp call are captured from the speaker output (WASAPI loopback,
through the soundcard package); your own voice comes from the microphone.
Both are mixed into one track.

Each meeting is stored in <data dir>/meetings as <id>.json (title, times,
summary, transcript) plus <id>.wav until the summary has been made.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import warnings
import wave
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from .config import get_app_data_dir

SAMPLE_RATE = 16000
BLOCK = 1600  # 0.1 s
MAX_SECONDS = 4 * 60 * 60  # stop by itself after 4 hours


class RecorderError(RuntimeError):
    pass


def meetings_dir() -> Path:
    path = get_app_data_dir() / "meetings"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ----- recording ---------------------------------------------------------


def list_speakers() -> list[str]:
    """Names of the output devices, for choosing where the call audio plays."""
    try:
        import soundcard as sc

        return [sp.name for sp in sc.all_speakers()]
    except Exception:
        return []


def _find_speaker(sc, name: str | None):
    if name:
        for sp in sc.all_speakers():
            if sp.name == name:
                return sp
    return sc.default_speaker()


# ----- who is speaking ------------------------------------------------------

SILENCE_RMS = 0.008  # below this a 0.1 s block counts as quiet
WINDOW_BLOCKS = 10  # 1 s windows for the timeline
MAX_TIMELINE_LINES = 400


def _clock(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


def speaking_timeline(mic_rms: list[float], call_rms: list[float], block_sec: float = BLOCK / SAMPLE_RATE) -> str:
    """Turn per-block loudness of the two sources into lines like "0:05-0:12 You".

    Your voice is only on the microphone; the other people are on the call
    audio (and may leak into the mic through speakers), so a block is "You"
    when the mic is loud and the call audio is quiet, and "Others" when the
    call audio is loud.
    """
    n = min(len(mic_rms), len(call_rms))
    if n == 0:
        return ""
    labels = []
    for i in range(n):
        if call_rms[i] > SILENCE_RMS:
            labels.append("Others")
        elif mic_rms[i] > SILENCE_RMS * 1.5:
            labels.append("You")
        else:
            labels.append("")
    window = WINDOW_BLOCKS
    while True:
        segments: list[list] = []  # [start_window, end_window, label]
        for w in range(0, n, window):
            chunk = [x for x in labels[w : w + window] if x]
            if len(chunk) < max(2, window // 5):
                continue
            label = max(set(chunk), key=chunk.count)
            idx = w // window
            if segments and segments[-1][2] == label and idx - segments[-1][1] <= 3:
                segments[-1][1] = idx + 1
            else:
                segments.append([idx, idx + 1, label])
        if len(segments) <= MAX_TIMELINE_LINES:
            break
        window *= 2  # long meeting: coarser windows
    span = window * block_sec
    return "\n".join(f"{_clock(a * span)}-{_clock(b * span)} {label}" for a, b, label in segments)


_LABEL_RE = re.compile(r"^\s*([^:\n\[\]]{1,40}?):\s")


def transcript_labels(transcript: str) -> list[str]:
    """Speaker label of each turn, in order."""
    labels = []
    for line in transcript.splitlines():
        m = _LABEL_RE.match(line)
        if m:
            labels.append(m.group(1).strip())
    return labels


def _collapse(seq: list[str]) -> list[str]:
    out: list[str] = []
    for x in seq:
        if not out or out[-1] != x:
            out.append(x)
    return out


def find_you(transcript: str, timeline: str) -> str | None:
    """The transcript label whose turns line up with the recorder's "You" spans.

    The recorder knows exactly when the microphone (the user) spoke and when
    the call audio played. Each label's turns, as a You/Others pattern, are
    compared with that timeline; a clear best match is the user.
    """
    spans = _collapse([line.split()[-1] for line in timeline.splitlines() if line.strip()])
    labels = transcript_labels(transcript)
    if "You" not in spans or "Others" not in spans or len(set(labels)) < 2:
        return None
    if "You" in labels:
        return None  # already labeled
    import difflib

    scores = []
    for label in dict.fromkeys(labels):
        pattern = _collapse(["You" if x == label else "Others" for x in labels])
        scores.append((difflib.SequenceMatcher(None, pattern, spans).ratio(), label))
    scores.sort(reverse=True)
    best, label = scores[0]
    runner_up = scores[1][0] if len(scores) > 1 else 0.0
    return label if best >= 0.75 and best - runner_up >= 0.1 else None


def label_you(transcript: str, summary: str, timeline: str) -> tuple[str, str]:
    """Rename the user's speaker label to "You" in the transcript and summary."""
    label = find_you(transcript, timeline) if timeline else None
    if not label:
        return transcript, summary
    head = re.compile(rf"^(\s*){re.escape(label)}:", re.MULTILINE)
    transcript = head.sub(r"\1You:", transcript)
    if label.lower().startswith("speaker"):
        summary = re.sub(rf"\b{re.escape(label)}\b(?!\d)", "You", summary)
    return transcript, summary


def _find_mic(sc, name: str | None):
    """The soundcard microphone matching a sounddevice name, else the default one."""
    if name:
        wanted = name.lower()[:24]
        for mic in sc.all_microphones(include_loopback=False):
            if mic.name.lower().startswith(wanted) or wanted in mic.name.lower():
                return mic
    return sc.default_microphone()


LIVE_MAX_BLOCKS = 3000  # about 5 minutes of 0.1 s blocks


def samples_to_wav(samples: np.ndarray) -> bytes:
    """16 kHz mono float samples as WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def corpus(items: list["Meeting"], max_chars: int) -> tuple[str, list["Meeting"]]:
    """Past meetings as numbered text for questions across meetings, newest first,
    trimmed to max_chars. Returns the text and the meetings it includes."""
    parts: list[str] = []
    used: list[Meeting] = []
    total = 0
    for m in items:
        if not m.done:
            continue
        when = datetime.fromtimestamp(m.started).strftime("%A %d %B %Y, %I:%M %p")
        body = [f"[{len(used) + 1}] {m.display_title()} ({when})"]
        if m.participants:
            body.append(f"People: {m.participants}")
        if m.summary:
            body.append("Summary:\n" + plain_summary(m.summary))
        if m.notes:
            body.append("User's notes:\n" + m.notes)
        if m.transcript:
            body.append("Transcript:\n" + m.transcript)
        text = "\n".join(body)
        room = max_chars - total
        if room < 600:
            break
        if len(text) > room:
            text = text[:room] + "\n(cut)"
        parts.append(text)
        used.append(m)
        total += len(text)
    return "\n\n=====\n\n".join(parts), used


TASKS_PROMPT = """List the action items from this meeting: things someone agreed or was asked to do.
Reply with JSON only: a list of objects {"task": "<short imperative, e.g. Send the pricing deck to Neha>",
"owner": "<who does it: You, a name, or empty if unclear>", "due": "<YYYY-MM-DD or YYYY-MM-DDTHH:MM, or empty>"}.
Work out due dates from the meeting date given ("by Friday", "tomorrow"). "You" is the user. At most 15 items.
Reply [] when there are none."""


def tasks_input(m: "Meeting") -> str:
    when = datetime.fromtimestamp(m.started).strftime("%A %d %B %Y, %H:%M")
    parts = [f"Meeting: {m.display_title()} ({when})"]
    if m.summary:
        parts.append("Summary:\n" + plain_summary(m.summary))
    if m.transcript:
        parts.append("Transcript:\n" + m.transcript[:30000])
    return "\n\n".join(parts)


def parse_tasks(raw: str) -> list[dict]:
    """[{"task", "owner", "due"}] from the model's JSON reply; bad items are dropped."""
    match = re.search(r"\[.*\]", raw or "", re.S)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not str(item.get("task") or "").strip():
            continue
        due = str(item.get("due") or "").strip()
        try:
            datetime.fromisoformat(due) if due else None
        except ValueError:
            due = ""
        out.append({"task": str(item["task"]).strip(), "owner": str(item.get("owner") or "").strip(), "due": due})
    return out[:15]


def split_sources(raw: str) -> tuple[str, list[int]]:
    """Split the answer from its last "SOURCES: 1, 3" line."""
    lines = raw.strip().splitlines()
    nums: list[int] = []
    for i in range(len(lines) - 1, -1, -1):
        match = re.match(r"^\W*sources?\W*:\s*(.*)$", lines[i].strip(), re.I)
        if match:
            nums = [int(n) for n in re.findall(r"\d+", match.group(1))]
            del lines[i]
            break
    return "\n".join(lines).strip(), list(dict.fromkeys(nums))


class MeetingRecorder:
    """Mixes the microphone and the speaker output into a WAV file."""

    def __init__(
        self,
        path: Path,
        mic_name: str | None = None,
        use_mic: bool = True,
        use_speakers: bool = True,
        speaker_name: str | None = None,
    ) -> None:
        if not (use_mic or use_speakers):
            raise RecorderError("Turn on the microphone or call audio.")
        self.path = path
        self.mic_name = mic_name
        self.use_mic = use_mic
        self.use_speakers = use_speakers
        self.speaker_name = speaker_name
        # Loudness of each source per 0.1 s block, for the speaking timeline.
        self.rms: dict[str, list[float]] = {"mic": [], "speakers": []}
        self.level = 0.0  # 0..1, for the meter
        self.frames = 0
        self.error = ""
        self.sources: list[str] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        # Mixed audio not yet given to the live transcript.
        self._live: list[np.ndarray] = []
        self._live_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="meeting-recorder", daemon=True)

    @property
    def elapsed(self) -> float:
        return self.frames / SAMPLE_RATE

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=8)
        if self.error and not self._thread.is_alive():
            raise RecorderError(self.error)

    def timeline(self) -> str:
        """Who spoke when, if both sources were recorded."""
        if len(self.sources) < 2:
            return ""
        return speaking_timeline(self.rms["mic"], self.rms["speakers"])

    def take_live_audio(self) -> np.ndarray:
        """The mixed audio recorded since the last call (16 kHz mono float)."""
        with self._live_lock:
            chunks, self._live = self._live, []
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)

    def stop(self) -> float:
        """Stop and close the file. Returns the length in seconds."""
        self._stop.set()
        self._thread.join(timeout=5)
        return self.elapsed

    def _open(self, sc):
        recorders = []
        if self.use_mic:
            try:
                mic = _find_mic(sc, self.mic_name)
                recorders.append(("mic", mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=BLOCK)))
            except Exception as exc:
                self.error = f"Microphone unavailable: {exc}"
        if self.use_speakers:
            try:
                speaker = _find_speaker(sc, self.speaker_name)
                loop = sc.get_microphone(id=str(speaker.name), include_loopback=True)
                recorders.append(("speakers", loop.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=BLOCK)))
            except Exception as exc:
                self.error = f"Call audio unavailable: {exc}"
        return recorders

    def _run(self) -> None:
        try:
            import soundcard as sc
        except Exception as exc:  # pragma: no cover - missing package
            self.error = f"Recording is not available: {exc}"
            self._ready.set()
            return
        # Loopback reports a gap whenever nothing is playing; that is expected.
        warnings.filterwarnings("ignore", message="data discontinuity")
        opened = []
        try:
            for name, rec in self._open(sc):
                try:
                    rec.__enter__()
                    opened.append((name, rec))
                except Exception as exc:
                    self.error = f"Could not open {name}: {exc}"
            if not opened:
                self.error = self.error or "No audio source could be opened."
                self._ready.set()
                return
            self.sources = [name for name, _ in opened]
            self.error = ""
            with wave.open(str(self.path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(SAMPLE_RATE)
                self._ready.set()
                while not self._stop.is_set() and self.frames < MAX_SECONDS * SAMPLE_RATE:
                    mix = np.zeros(BLOCK, dtype=np.float32)
                    for name, rec in opened:
                        data = rec.record(numframes=BLOCK)
                        block = np.asarray(data, dtype=np.float32).reshape(len(data), -1).mean(axis=1)[:BLOCK]
                        self.rms[name].append(float(np.sqrt(np.mean(block * block))) if len(block) else 0.0)
                        mix[: len(block)] += block
                    np.clip(mix, -1.0, 1.0, out=mix)
                    self.level = min(1.0, float(np.sqrt(np.mean(mix * mix))) * 6)
                    out.writeframes((mix * 32767).astype("<i2").tobytes())
                    with self._live_lock:
                        self._live.append(mix)
                        if len(self._live) > LIVE_MAX_BLOCKS:  # nobody is reading: keep only the latest
                            del self._live[: len(self._live) - LIVE_MAX_BLOCKS]
                    self.frames += BLOCK
        except Exception as exc:
            self.error = f"Recording stopped: {exc}"
        finally:
            for _, rec in opened:
                try:
                    rec.__exit__(None, None, None)
                except Exception:
                    pass
            self.level = 0.0
            self._ready.set()


# ----- saved meetings ------------------------------------------------------


@dataclass
class Meeting:
    id: str
    started: float  # epoch seconds
    duration_sec: float = 0.0
    title: str = ""
    summary: str = ""
    transcript: str = ""
    model: str = ""
    error: str = ""  # last summary error, while the audio is kept for a retry
    sources: list[str] = field(default_factory=list)
    source_path: str = ""  # a file the user chose to summarize (never deleted by PageFlow)
    source_name: str = ""
    participants: str = ""  # names typed by the user, comma separated
    timeline: str = ""  # "0:05-0:12 You" lines from the recorder
    notes: str = ""  # what the user typed during the call
    app: str = ""  # the call app, when PageFlow noticed the call starting
    emails: str = ""  # the other people's emails, from the calendar (for sending the notes)

    @property
    def audio_path(self) -> Path:
        return meetings_dir() / f"{self.id}.wav"

    @property
    def input_path(self) -> Path:
        """What gets summarized: the user's file, or our own recording."""
        return Path(self.source_path) if self.source_path else self.audio_path

    @property
    def json_path(self) -> Path:
        return meetings_dir() / f"{self.id}.json"

    @property
    def done(self) -> bool:
        return bool(self.transcript.strip() or self.summary.strip())

    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.source_name:
            return self.source_name
        return datetime.fromtimestamp(self.started).strftime("Meeting, %d %b %Y %I:%M %p").replace(" 0", " ")

    def save(self) -> None:
        tmp = self.json_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.json_path)

    def delete(self) -> None:
        # Only PageFlow's own files: a summarized file of the user's is left alone.
        for p in (self.json_path, self.audio_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    def as_text(self) -> str:
        when = datetime.fromtimestamp(self.started).strftime("%d %b %Y, %I:%M %p")
        parts = [self.display_title(), when, ""]
        if self.summary:
            parts += ["Summary", "", plain_summary(self.summary), ""]
        if self.transcript:
            parts += ["Transcript", "", self.transcript]
        return "\n".join(parts).strip() + "\n"


def new_meeting() -> Meeting:
    now = time.time()
    return Meeting(id=datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S"), started=now)


def load_meetings(limit: int = 50) -> list[Meeting]:
    """Saved meetings, newest first."""
    items: list[Meeting] = []
    for path in sorted(meetings_dir().glob("*.json"), reverse=True)[:limit]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            known = {k: v for k, v in data.items() if k in Meeting.__dataclass_fields__}
            items.append(Meeting(**known))
        except (OSError, ValueError, TypeError):
            continue
    return items


_TITLE_RE = re.compile(r"^\s*\**title\**\s*:\s*\**(.+?)\**\s*$", re.IGNORECASE)


def split_title(summary: str) -> tuple[str, str]:
    """Take a leading "Title: ..." line off the summary."""
    lines = summary.strip().splitlines()
    if lines:
        m = _TITLE_RE.match(lines[0])
        if m:
            return m.group(1).strip().strip('"'), "\n".join(lines[1:]).strip()
    return "", summary.strip()


def summary_markdown(summary: str) -> str:
    """Blank lines between blocks so headings and paragraphs do not run together
    (bullet lines stay together as one list)."""
    out: list[str] = []
    prev_bullet = False
    for line in summary.strip().splitlines():
        line = line.rstrip()
        if not line.strip():
            continue
        bullet = line.lstrip().startswith(("- ", "* "))
        if out:
            out.append("\n" if bullet and prev_bullet else "\n\n")
        out.append(line)
        prev_bullet = bullet
    return "".join(out)


def plain_summary(summary: str) -> str:
    """The markdown summary as plain text, for copying and saving."""
    return re.sub(r"\*\*(.+?)\*\*", r"\1", summary).strip()
