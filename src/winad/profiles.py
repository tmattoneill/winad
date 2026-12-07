"""App profiles: how to find, close and launch a target Electron app."""

from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from winad.paths import data_dir, packaged_names, read_packaged_text

log = logging.getLogger(__name__)

_WIN_VAR = re.compile(r"%([^%]+)%")

# Optional per-OS sections in a profile. On that OS, each key in the section replaces the
# profile's own (exe as a whole, so a Windows exe.path never leaks into a Mac launch).
OS_SECTIONS = ("windows", "macos", "linux")


def current_os() -> str:
    """'windows', 'macos' or 'linux': which per-OS profile section applies here."""
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _for_os(raw: dict, os_name: str) -> dict:
    """The profile as seen on `os_name`: its OS section applied, every OS section removed."""
    section = raw.get(os_name) or {}
    if not isinstance(section, dict):
        raise ValueError(f"The {os_name} section of a profile must be a mapping")
    merged = {k: v for k, v in raw.items() if k not in OS_SECTIONS}
    merged.update(section)
    return merged


def expand_win_vars(value: str, env: dict[str, str] | None = None) -> str:
    """Expand Windows-style %VAR% references (and ~), on any OS.

    os.path.expandvars only understands %VAR% on Windows, which makes it untestable elsewhere.
    Unknown variables are left as they are, so the error message shows what was missing.
    """
    env = dict(os.environ) if env is None else env
    lowered = {k.lower(): v for k, v in env.items()}

    def repl(match: re.Match[str]) -> str:
        return lowered.get(match.group(1).lower(), match.group(0))

    return os.path.expanduser(_WIN_VAR.sub(repl, value))


@dataclass(frozen=True)
class ExeSpec:
    root: str = ""
    name: str = ""
    version_dirs: str = "app-*"
    path: str | None = None
    other_roots: tuple[str, ...] = ()  # tried in order when root doesn't hold the app


@dataclass(frozen=True)
class Profile:
    name: str
    display_name: str
    exe: ExeSpec
    close_first: tuple[str, ...] = ()
    launch_args: tuple[str, ...] = field(default_factory=tuple)
    # Processes that mean an update is being installed: wait for them before relaunching.
    updaters: tuple[str, ...] = ()
    # URL fragments of the app's ad pages. Requests from these targets and everything under
    # them (creative iframes, workers) are "ad context", even on unclassified hosts.
    ad_pages: tuple[str, ...] = ()
    # Domains whose ads.txt `winad enrich` fetches when a session's bid requests declare none.
    # Normally unnecessary: the domain comes from what the app's own bid requests say.
    ads_txt_domains: tuple[str, ...] = ()
    # What a capture does when the app exits mid-session: "relaunch" (an app that restarts
    # itself for updates) or "stop" (a browser: closing its window means you're done).
    on_exit: str = "relaunch"

    @classmethod
    def from_dict(cls, raw: dict, os_name: str | None = None) -> Profile:
        raw = _for_os(raw, os_name or current_os())
        exe_raw = raw.get("exe") or {}
        return cls(
            name=str(raw["name"]),
            display_name=str(raw.get("display_name") or raw["name"]),
            exe=ExeSpec(
                root=str(exe_raw.get("root", "")),
                name=str(exe_raw.get("name", "")),
                version_dirs=str(exe_raw.get("version_dirs", "app-*")),
                path=exe_raw.get("path"),
                other_roots=tuple(str(r) for r in (exe_raw.get("other_roots") or ())),
            ),
            close_first=tuple(raw.get("close_first") or ()),
            launch_args=tuple(str(a) for a in (raw.get("launch_args") or ())),
            updaters=tuple(str(u) for u in (raw.get("updaters") or ())),
            ad_pages=tuple(str(a) for a in (raw.get("ad_pages") or ())),
            ads_txt_domains=tuple(str(d).lower() for d in (raw.get("ads_txt_domains") or ())),
            on_exit=_on_exit(raw.get("on_exit")),
        )


def _on_exit(value: object) -> str:
    value = str(value or "relaunch")
    if value not in ("relaunch", "stop"):
        raise ValueError(f"on_exit must be 'relaunch' or 'stop', not {value!r}")
    return value


def load_profile(name_or_path: str, os_name: str | None = None) -> Profile:
    """Load a profile by name or by path to a .yaml file, for `os_name` (default: this OS).

    Lookup order for a name: the user's override folder (profiles/ in WinAd's data folder),
    then the profiles shipped with WinAd.
    """
    candidate = Path(name_or_path)
    if candidate.suffix.lower() in (".yaml", ".yml"):
        if not candidate.is_file():
            raise FileNotFoundError(f"Profile file not found: {candidate}")
        text = candidate.read_text(encoding="utf-8")
    else:
        override = data_dir() / "profiles" / f"{name_or_path}.yaml"
        if override.is_file():
            text = override.read_text(encoding="utf-8")
        else:
            try:
                text = read_packaged_text("config", "profiles", f"{name_or_path}.yaml")
            except FileNotFoundError:
                raise FileNotFoundError(
                    f"No profile named {name_or_path!r}. Looked in {override.parent} "
                    "and in WinAd's built-in profiles."
                ) from None
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"A profile must be a YAML mapping of settings, not {type(raw).__name__}")
    return Profile.from_dict(raw, os_name)


def list_profiles() -> list[Profile]:
    """Every loadable profile: the built-in ones plus the user's overrides and additions.
    A profile that fails to load is skipped with a warning (`load_profile` raises the same
    error when the profile is used)."""
    names = {Path(n).stem for n in packaged_names("config", "profiles") if n.endswith(".yaml")}
    override_dir = data_dir() / "profiles"
    if override_dir.is_dir():
        names |= {p.stem for p in override_dir.glob("*.yaml")}
    profiles = []
    for name in sorted(names):
        try:
            profiles.append(load_profile(name))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as e:
            # A wrongly shaped value (`exe: 5`, `close_first: 5`) surfaces as TypeError or
            # AttributeError from deep in `from_dict`, not as a ValueError.
            log.warning("Skipping profile %r: %s: %s", name, type(e).__name__, e)
    return profiles
