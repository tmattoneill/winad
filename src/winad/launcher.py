"""Find, close and launch the target app with Chromium's remote debugging port turned on."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import plistlib
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
import xml.parsers.expat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from glob import glob
from pathlib import Path
from typing import Any

from winad import secrets
from winad.paths import data_dir
from winad.profiles import ExeSpec, Profile, expand_win_vars

_VERSION_NUMBERS = re.compile(r"\d+")


class LaunchError(RuntimeError):
    """The app could not be found, launched, or did not open its DevTools port."""


def _version_key(folder: Path) -> tuple[int, ...]:
    """'app-1.10.2' -> (1, 10, 2), so 1.10 sorts after 1.9 (plain string sorting gets this wrong)."""
    return tuple(int(n) for n in _VERSION_NUMBERS.findall(folder.name)) or (0,)


def _info_plist(app: Path) -> dict[str, Any] | None:
    """A macOS .app bundle's Contents/Info.plist, or None if it is missing or unreadable."""
    try:
        with (app / "Contents" / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, xml.parsers.expat.ExpatError):
        return None
    return info if isinstance(info, dict) else None


def _executable(candidate: Path) -> Path | None:
    """`candidate` if it is a file; for a macOS .app bundle, the binary its Info.plist names."""
    if candidate.is_file():
        return candidate
    if candidate.suffix.lower() == ".app" and candidate.is_dir():
        info = _info_plist(candidate) or {}
        name = info.get("CFBundleExecutable")
        if isinstance(name, str):
            binary = candidate / "Contents" / "MacOS" / name
            if binary.is_file():
                return binary
    return None


def _enclosing_bundle(exe: Path) -> Path | None:
    """The .app bundle an executable sits in (X.app/Contents/MacOS/X), if any."""
    contents = exe.parent.parent
    bundle = contents.parent
    in_bundle = exe.parent.name == "MacOS" and contents.name == "Contents"
    return bundle if in_bundle and bundle.suffix.lower() == ".app" else None


def resolve_exe(profile: Profile, env: dict[str, str] | None = None) -> Path:
    """Locate the real app executable (not the Update.exe stub) for a profile.

    exe.path or exe.name may name a macOS .app bundle; its binary is used.
    """
    spec = profile.exe
    if spec.path:
        explicit = _executable(Path(expand_win_vars(spec.path, env)))
        if explicit is not None:
            return explicit
        raise LaunchError(
            f"exe.path in the {profile.name} profile does not exist: "
            f"{expand_win_vars(spec.path, env)}"
        )

    roots = [Path(expand_win_vars(r, env)) for r in (spec.root, *spec.other_roots)]
    present = [r for r in roots if r.is_dir()]
    if not present:
        raise LaunchError(
            f"{profile.display_name} folder not found: {' or '.join(map(str, roots))}\n"
            f"Check where it is installed and set exe.root or exe.path in the profile."
        )
    for root in present:
        exe = _in_root(root, spec)
        if exe is not None:
            return exe
    raise LaunchError(
        f"Could not find {spec.name} in {' or '.join(map(str, present))}"
        f" or its {spec.version_dirs} folders.\n"
        f"Set exe.path in the {profile.name} profile to the full path."
    )


def _in_root(root: Path, spec: ExeSpec) -> Path | None:
    # Velopack installs (Medal today) keep the live version in current\.
    current = _executable(root / "current" / spec.name)
    if current is not None:
        return current

    # Squirrel installs keep one app-x.y.z folder per version; the newest wins.
    versioned = [Path(p) for p in glob(str(root / spec.version_dirs)) if Path(p).is_dir()]
    for folder in sorted(versioned, key=_version_key, reverse=True):
        exe = _executable(folder / spec.name)
        if exe is not None:
            return exe

    return _executable(root / spec.name)


_PACKAGE_VERSION = re.compile(r"-(\d+(?:\.\d+)+)-full\.nupkg$", re.IGNORECASE)


def app_version(exe: Path) -> str | None:
    """Best-effort app version: a Mac bundle's Info.plist, else the newest
    packages/*-full.nupkg (Velopack/Squirrel), else the app-x.y.z folder name."""
    bundle = _enclosing_bundle(exe)
    if bundle is not None:
        version = (_info_plist(bundle) or {}).get("CFBundleShortVersionString")
        return str(version) if version else None
    for root in (exe.parent.parent, exe.parent):
        packages = root / "packages"
        if packages.is_dir():
            versions = [
                m.group(1)
                for f in packages.glob("*-full.nupkg")
                if (m := _PACKAGE_VERSION.search(f.name))
            ]
            if versions:
                return max(versions, key=lambda v: tuple(int(n) for n in v.split(".")))
    match = re.fullmatch(r"app-(\d+(?:\.\d+)+)", exe.parent.name)
    return match.group(1) if match else None


def find_processes(
    patterns: Iterable[str],
    process_iter: Callable[..., Iterable[Any]] | None = None,
) -> list[Any]:
    """Return running processes whose name matches any glob pattern (case-insensitive)."""
    if process_iter is None:
        import psutil

        process_iter = psutil.process_iter
    lowered = [p.lower() for p in patterns]
    own_pid = os.getpid()
    found = []
    for proc in process_iter(["pid", "name"]):
        name = (proc.info.get("name") or "").lower()
        if proc.info.get("pid") == own_pid or not name:
            continue
        if any(fnmatch.fnmatch(name, pat) for pat in lowered):
            found.append(proc)
    return found


def close_processes(
    patterns: Iterable[str],
    timeout: float = 8.0,
    process_iter: Callable[..., Iterable[Any]] | None = None,
    wait_procs: Callable[..., tuple[list[Any], list[Any]]] | None = None,
) -> list[tuple[int, str]]:
    """Ask matching processes to exit, force-kill any still running after `timeout`.

    Returns (pid, name) for every process that was asked to close.
    """
    if wait_procs is None:
        import psutil

        wait_procs = psutil.wait_procs
    procs = find_processes(patterns, process_iter)
    closed = [(p.info["pid"], p.info["name"]) for p in procs]
    if not procs:
        return closed

    for proc in procs:
        _ignore_gone(proc.terminate)
    _, alive = wait_procs(procs, timeout=timeout)
    for proc in alive:
        _ignore_gone(proc.kill)
    if alive:
        wait_procs(alive, timeout=3)
    return closed


def _ignore_gone(action: Callable[[], Any]) -> None:
    """Run a psutil action, ignoring processes that already exited or we can't touch."""
    try:
        action()
    except Exception as exc:  # psutil.NoSuchProcess / AccessDenied, without importing psutil here
        if type(exc).__name__ not in ("NoSuchProcess", "AccessDenied", "ZombieProcess"):
            raise


async def wait_for_exit(
    patterns: Iterable[str],
    timeout: float,
    process_iter: Callable[..., Iterable[Any]] | None = None,
    poll: float = 1.0,
) -> bool:
    """Wait until no process matches (e.g. an updater finishing). True if they all exited."""
    patterns = list(patterns)
    if not patterns:
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not await asyncio.to_thread(find_processes, patterns, process_iter):
            return True
        await asyncio.sleep(poll)
    return False


def expand_launch_args(args: Iterable[str], env: dict[str, str] | None = None) -> list[str]:
    """Expand %VAR% in profile launch args. %WINAD_HOME% is always WinAd's data folder (set or
    not), so a browser profile can keep its own user-data-dir there."""
    env = dict(os.environ) if env is None else dict(env)
    env["WINAD_HOME"] = str(data_dir())
    return [expand_win_vars(a, env) for a in args]


def launch_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment to start the app with: ours, less WinAd's own keys.

    The app is a third party's program, and anything it starts inherits what we pass. It gets
    none of the keys WinAd reads from the environment (the known names and every name saved
    in secrets.env, see `winad.secrets`) and none of WinAd's own `WINAD_*` settings. Everything
    else stays: PATH, the profile folders and any proxy settings the app needs. `environ`
    defaults to the process environment, which is left unchanged.
    """
    names = {status.name for status in secrets.status()}
    env = dict(os.environ if environ is None else environ)
    return {k: v for k, v in env.items() if k not in names and not k.startswith("WINAD_")}


def launch(exe: Path, port: int, extra_args: Iterable[str] = ()) -> subprocess.Popen:
    """Start the app with the debugging port, detached so closing our terminal leaves it running."""
    args = [str(exe), f"--remote-debugging-port={port}", *expand_launch_args(extra_args)]
    # Keep Ctrl+C in our terminal away from the app. Windows: no console window and a new
    # process group (these flags are 0 elsewhere). macOS/Linux: a new session, otherwise the
    # app shares our terminal's process group and SIGINT kills it along with WinAd.
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    try:
        return subprocess.Popen(
            args,
            cwd=str(exe.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            start_new_session=os.name != "nt",
            close_fds=True,
            env=launch_env(),
        )
    except OSError as exc:
        raise LaunchError(f"Could not start {exe}: {exc}") from exc


# Talk to 127.0.0.1 directly: never route DevTools traffic through a system or env proxy.
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def devtools_version(port: int, timeout: float = 1.0) -> dict[str, Any]:
    """GET /json/version from the DevTools HTTP endpoint."""
    url = f"http://127.0.0.1:{port}/json/version"
    with _NO_PROXY_OPENER.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def port_in_use(port: int, timeout: float = 0.5) -> bool:
    """True if something already accepts connections on 127.0.0.1:port."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


@dataclass(frozen=True)
class PortOwner:
    """The process listening on the DevTools port."""

    pid: int
    name: str
    started: float  # epoch seconds

    def __str__(self) -> str:
        return f"{self.name} ({self.pid})"


def port_owner(port: int) -> PortOwner | None:
    """Who listens on 127.0.0.1:port, or None if we can't tell (macOS hides it without root)."""
    try:
        import psutil

        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != psutil.CONN_LISTEN or not conn.laddr or not conn.pid:
                continue
            if conn.laddr[1] == port and conn.laddr[0] in ("127.0.0.1", "0.0.0.0", "::"):
                proc = psutil.Process(conn.pid)
                return PortOwner(conn.pid, proc.name(), proc.create_time())
    except Exception:  # AccessDenied, or the process just went
        return None
    return None


def check_port_owner(port: int, exe: Path, launched_at: float) -> PortOwner | None:
    """After a launch, make sure the DevTools we reached is the launched app's, not another's.

    The port was free just before the launch, so a process started since then is ours (some
    apps restart themselves, so the pid alone proves nothing). An older process is only
    accepted if it is the same program. Returns the owner, or None if it can't be read.
    """
    owner = port_owner(port)
    if owner is None:
        return None
    same_program = Path(owner.name).stem.lower() == exe.stem.lower()
    if same_program or owner.started >= launched_at - 2.0:
        return owner
    raise LaunchError(
        f"WinAd launched {exe.name}, but port {port} belongs to {owner}. Nothing was captured.\n"
        f"Quit {owner.name} (check the system tray) and start the capture again."
    )


async def ensure_port_free(port: int, timeout: float = 5.0) -> None:
    """Refuse to launch onto a taken port: we would attach to whatever already holds it (say,
    a Medal left running with its debug port) and record the wrong app. Waits briefly, since an
    app we just closed can take a moment to let go."""
    deadline = time.monotonic() + timeout
    while await asyncio.to_thread(port_in_use, port):
        if time.monotonic() >= deadline:
            owner = await asyncio.to_thread(port_owner, port) or "another program"
            raise LaunchError(
                f"Port {port} is already in use by {owner}, so WinAd would capture that "
                "instead of the app you asked for.\n"
                "Quit it (check the system tray), or on the command line use another port: --port 9333."
            )
        await asyncio.sleep(0.25)


async def wait_for_devtools(
    port: int,
    timeout: float = 60.0,
    proc: subprocess.Popen | None = None,
    fetch: Callable[[int], dict[str, Any]] = devtools_version,
) -> dict[str, Any]:
    """Poll until the DevTools endpoint answers; return its /json/version info.

    Async with short polls so Ctrl+C stops it promptly. If the process we launched exits
    before the port opens, that usually means another copy was still running (the
    single-instance lock took our launch) or we started a stub.
    """
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    exited_note = ""
    while time.monotonic() < deadline:
        try:
            info = await asyncio.to_thread(fetch, port)
            if "webSocketDebuggerUrl" in info:
                return info
        except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError) as exc:
            last_error = exc
        if proc is not None and not exited_note and proc.poll() is not None:
            # Keep waiting a little: some apps relaunch themselves. But remember it for the error.
            exited_note = (
                f"\nThe launched process exited early (code {proc.returncode}). Usually another "
                "copy was still running (check the system tray), or the exe is a launcher stub."
            )
        await asyncio.sleep(0.5)
    raise LaunchError(
        f"DevTools did not open on port {port} within {timeout:.0f}s "
        f"(last error: {last_error}).{exited_note}\n"
        "If the app is running, it may be ignoring --remote-debugging-port."
    )
