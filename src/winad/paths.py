"""Where WinAd keeps its data, and how it finds files shipped inside the package.

Everything goes through these helpers so the same code works from a source checkout,
an installed package, or a packaged .exe later.
"""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path


def data_dir() -> Path:
    """Root folder for captures, probe runs and user overrides.

    Windows: %LOCALAPPDATA%\\WinAd. Elsewhere: ~/.local/share/winad.
    Set WINAD_HOME to override (handy for tests).
    """
    override = os.environ.get("WINAD_HOME")
    if override:
        base = Path(override)
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / "WinAd"
    else:
        base = Path.home() / ".local" / "share" / "winad"
    base.mkdir(parents=True, exist_ok=True)
    return base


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
