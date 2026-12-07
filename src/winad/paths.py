"""Where WinAd keeps its data, and how it finds files shipped inside the package.

Everything goes through these helpers so the same code works from a source checkout,
an installed package, or a packaged .exe later.
"""

from __future__ import annotations

import os
import stat
import sys
from importlib import resources
from pathlib import Path


def data_dir() -> Path:
    """Root folder for captures, probe runs and user overrides.

    Windows: %LOCALAPPDATA%\\WinAd. Elsewhere: ~/.local/share/winad.
    Set WINAD_HOME to override (handy for tests).

    Captures hold cookies, IDs and personal targeting, so on macOS and Linux the folder is
    mode 0700 whatever the umask. Windows keeps the per-user ACL of %LOCALAPPDATA%.
    """
    override = os.environ.get("WINAD_HOME")
    if override:
        base = Path(override)
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / "WinAd"
    else:
        base = Path.home() / ".local" / "share" / "winad"
    _make_data_dir(base, tighten=not override)
    return base


def _make_data_dir(base: Path, *, tighten: bool) -> None:
    """Create the data folder, private to this user on macOS and Linux (Windows is left to
    the ACL it inherits from %LOCALAPPDATA%).

    `tighten` also drops group and other access from a folder that already exists, which is
    how an earlier WinAd left it (the umask's mode). Only the default folder gets that: a
    WINAD_HOME the user chose may be shared on purpose, a symlink points somewhere WinAd did
    not make, and a folder owned by someone else is not ours to change.
    """
    if sys.platform == "win32":
        base.mkdir(parents=True, exist_ok=True)
        return
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not tighten:
        return
    try:
        info = base.lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077:
            base.chmod(stat.S_IMODE(info.st_mode) & ~0o077)
    except OSError:
        pass  # read-only or odd filesystem: the mode is a safeguard, not a reason to stop


def read_packaged_text(*parts: str) -> str:
    """Read a text file shipped inside the winad package, e.g. ("config", "rules.yaml")."""
    node = resources.files("winad")
    for part in parts:
        node = node.joinpath(part)
    return node.read_text(encoding="utf-8")


def packaged_names(*parts: str) -> list[str]:
    """File names in a folder shipped inside the winad package, e.g. ("config", "profiles")."""
    node = resources.files("winad")
    for part in parts:
        node = node.joinpath(part)
    return sorted(child.name for child in node.iterdir() if child.is_file())


def ui_dist_dir() -> Path:
    """The built front end (`ui/` builds into src/winad/ui_dist), shipped as package data.
    May not exist in a source checkout until `cd ui && npm ci && npm run build`."""
    return Path(str(resources.files("winad").joinpath("ui_dist")))
