"""Automatic updates from this project's GitHub releases.

The installed app asks GitHub for the latest release. If its version is newer,
it downloads that release's PageFlow-Setup.exe, checks the SHA-256 digest
GitHub publishes for the file, and runs it silently. The setup closes this
copy, installs the new version over it (keeping the offline model), and
starts PageFlow again with --updated.

Only a copy installed by PageFlow-Setup.exe updates itself: a source checkout
or a bare dist folder has no installer to update.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

REPO = "wiseman-77/pageflow"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
TAG_API = f"https://api.github.com/repos/{REPO}/releases/tags/v{{version}}"
RELEASE_PAGE = f"https://github.com/{REPO}/releases/tag/v{{version}}"
SETUP_ASSET = "PageFlow-Setup.exe"
CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000  # every 6 hours while running
FIRST_CHECK_DELAY_MS = 30 * 1000  # let startup finish first
UPDATED_FLAG = "--updated"
_USER_AGENT = "PageFlow-Updater"


class UpdateError(Exception):
    pass


@dataclass
class UpdateInfo:
    version: str
    setup_url: str
    sha256: str | None  # from GitHub's asset digest, when present


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.3' -> (1, 2, 3). Stops at the first part that is not a number."""
    parts: list[int] = []
    for piece in text.strip().lstrip("vV").split("."):
        digits = ""
        for ch in piece:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def is_newer(latest: str, current: str = __version__) -> bool:
    new, cur = parse_version(latest), parse_version(current)
    return bool(new) and new > cur


def install_dir() -> Path | None:
    """Folder of an installed copy (one with the setup's uninstaller), else None."""
    if not getattr(sys, "frozen", False):
        return None
    folder = Path(sys.executable).resolve().parent
    return folder if (folder / "unins000.exe").exists() else None


def can_update() -> bool:
    return sys.platform == "win32" and install_dir() is not None


def _get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_release(data: dict) -> UpdateInfo | None:
    """Pull the version and setup download out of a GitHub release JSON."""
    tag = str(data.get("tag_name") or "")
    if not tag or data.get("draft") or data.get("prerelease"):
        return None
    for asset in data.get("assets") or []:
        if asset.get("name") == SETUP_ASSET and asset.get("browser_download_url"):
            digest = str(asset.get("digest") or "")
            sha = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None
            return UpdateInfo(version=tag.lstrip("vV"), setup_url=asset["browser_download_url"], sha256=sha)
    return None


def check_for_update(current: str = __version__, timeout: float = 15.0) -> UpdateInfo | None:
    """The latest release if it is newer than `current`, else None. Raises on network errors."""
    info = parse_release(_get_json(LATEST_API, timeout))
    if info and is_newer(info.version, current):
        return info
    return None


def download_setup(info: UpdateInfo, dest_dir: Path | None = None, timeout: float = 60.0) -> Path:
    folder = dest_dir or Path(tempfile.gettempdir()) / "PageFlow-update"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"PageFlow-Setup-{info.version}.exe"
    partial = target.with_suffix(".part")
    digest = hashlib.sha256()
    req = urllib.request.Request(info.setup_url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(partial, "wb") as out:
        while chunk := resp.read(256 * 1024):
            digest.update(chunk)
            out.write(chunk)
    if info.sha256 and digest.hexdigest() != info.sha256:
        partial.unlink(missing_ok=True)
        raise UpdateError("Downloaded update failed its integrity check.")
    partial.replace(target)
    return target


def launch_installer(setup: Path) -> None:
    """Run the setup silently, detached, so it survives this app closing."""
    args = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/relaunch=1"]
    folder = install_dir()
    if folder is not None:
        args.append(f"/DIR={folder}")
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=flags, close_fds=True)


def whats_new(markdown: str) -> str:
    """The "What's new" part of release notes: drops the title and the install section."""
    keep, skipping = [], False
    for line in markdown.replace("\r\n", "\n").split("\n"):
        heading = line.lstrip("#").strip().lower() if line.startswith("#") else None
        if heading is not None:
            skipping = heading.startswith(("install", "download", "checksum", "sha"))
            if heading.startswith("what's new") or heading.startswith("whats new") or line.startswith("# "):
                continue  # the card has its own title
        if not skipping:
            keep.append(line)
    return "\n".join(keep).strip()


def release_notes(version: str = __version__, timeout: float = 15.0) -> str:
    """This version's release notes from GitHub, trimmed to what changed. Raises on network errors."""
    data = _get_json(TAG_API.format(version=version), timeout)
    return whats_new(str(data.get("body") or ""))
