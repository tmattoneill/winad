"""Does WinAd slow the app? Measure the app from outside, with and without WinAd.

    tools/slowcheck.cmd                                 (does everything below, on Windows)
    uv run python tools/slowcheck.py --all              (the same: without, with, without, with)
    uv run python tools/slowcheck.py --all --duration 20 --repeats 1     (a quick rehearsal)
    uv run python tools/slowcheck.py --summary          (compare every run so far)
    uv run python tools/slowcheck.py --label without    (one run; you start the app yourself)

--all closes and starts the app itself, with and without a WinAd capture. Leave the app alone
while it runs. Single runs (--label) start while the app is closed and wait for it to start.
Ads differ from run to run, so each kind of run is repeated, alternating.

It reads process CPU, memory and connection tables only: nothing is attached to the app. It
can't see bid timings without WinAd, so the remote addresses reached stand in for "did the same
amount of ad traffic happen".
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import psutil
from netlog import LOCAL, role  # pyright: ignore[reportMissingImports]

from winad.launcher import close_processes, find_processes, resolve_exe
from winad.paths import data_dir
from winad.profiles import Profile, load_profile

POLL = 0.5  # seconds between samples
MB = 1024 * 1024


def is_winad(cmdline: list[str]) -> bool:
    """A WinAd capture's own Python process (not this tool, not the uv launcher)."""
    if not cmdline or "python" not in Path(cmdline[0]).name.lower():
        return False
    text = " ".join(cmdline).lower()
    return "winad_capture.py" in text or "winad.exe" in text or "-m winad" in text


def winad_processes() -> list[Any]:
    out = []
    for proc in psutil.process_iter(["cmdline"]):
        if is_winad(proc.info["cmdline"] or []):
            out.append(proc)
    return out


def measure(
    patterns: tuple[str, ...], duration: float, starter_failed: Callable[[], bool] = lambda: False
) -> dict[str, Any]:
    """CPU seconds, peak memory and remote addresses of the app from its start."""
    print("Waiting for the app to start...")
    while not find_processes(patterns):
        if starter_failed():
            raise SystemExit("The app never started: see the messages above or capture.log.")
        time.sleep(0.1)
    print(f"App seen. Measuring for {duration:.0f} s; leave it alone.")
    start = time.time()
    cpu: dict[tuple[int, float], tuple[str, float]] = {}  # last CPU total seen per process
    winad_first: dict[tuple[int, float], float] = {}
    winad_last: dict[tuple[int, float], float] = {}
    addresses: set[str] = set()
    peak = 0.0
    system: list[float] = []
    psutil.cpu_percent()
    while time.time() - start < duration:
        rss = 0
        for proc in find_processes(patterns):
            try:
                key = (proc.pid, proc.create_time())
                name = cpu[key][0] if key in cpu else role(proc.name(), proc.cmdline())
                times = proc.cpu_times()
                cpu[key] = (name, times.user + times.system)
                rss += proc.memory_info().rss
                for c in proc.net_connections(kind="tcp"):
                    if c.raddr and not c.raddr.ip.startswith(LOCAL):
                        addresses.add(c.raddr.ip)
            except psutil.Error:
                continue
        for proc in winad_processes():
            try:
                key = (proc.pid, proc.create_time())
                times = proc.cpu_times()
            except psutil.Error:
                continue
            total = times.user + times.system
            winad_first.setdefault(key, total)
            winad_last[key] = total
        peak = max(peak, rss / MB)
        system.append(psutil.cpu_percent())
        time.sleep(POLL)
    by_role: dict[str, float] = {}
    for name, seconds in cpu.values():
        by_role[name] = by_role.get(name, 0.0) + seconds
    return {
        "started": start,
        "seconds": time.time() - start,
        "app_cpu_s": sum(by_role.values()),
        "app_cpu_by_role_s": by_role,
        "app_peak_mb": peak,
        "winad_cpu_s": sum(winad_last[k] - winad_first[k] for k in winad_last),
        "system_cpu_percent": statistics.fmean(system) if system else 0.0,
        "addresses": len(addresses),
    }


def summarise(runs: list[dict[str, Any]]) -> list[str]:
    """One line per run, then the median of each label. Runs of different lengths (a short
    rehearsal) are kept apart."""
    runs = [{**r, "label": f"{r['label']} {round(r['seconds'], -1):.0f}s"} for r in runs]
    fields = ("app_cpu_s", "app_peak_mb", "winad_cpu_s", "system_cpu_percent", "addresses")
    head = f"{'label':<14}{'runs':>5}" + "".join(f"{f:>20}" for f in fields)
    lines = [head]
    for r in runs:
        lines.append(f"{r['label']:<14}{'':>5}" + "".join(f"{r[f]:>20.1f}" for f in fields))
    lines.append("median per label:")
    for label in sorted({r["label"] for r in runs}):
        same = [r for r in runs if r["label"] == label]
        medians = [statistics.median(r[f] for r in same) for f in fields]
        lines.append(f"{label:<14}{len(same):>5}" + "".join(f"{m:>20.1f}" for m in medians))
    return lines


def start_app(profile: Profile) -> None:
    """Start the app the normal way: no debugging port, so WinAd can't attach."""
    exe = resolve_exe(profile)
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        [str(exe)], cwd=str(exe.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=os.name != "nt",
    )  # fmt: skip


def start_capture(name: str, duration: float, log: Path) -> subprocess.Popen[bytes]:
    """`winad capture`, the normal kind, outlasting the measurement."""
    winad = Path(sys.executable).with_name("winad.exe" if os.name == "nt" else "winad")
    with log.open("ab") as out:
        return subprocess.Popen(
            [str(winad), "capture", name, "--duration", str(int(duration) + 45),
             "--label", "slowcheck", "--review", "no"],
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
        )  # fmt: skip


def save(folder: Path, label: str, result: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{Path(label).name}.json"
    path.write_text(json.dumps({"label": label, **result}, indent=1), encoding="utf-8")
    print(f"Saved {path}")


def _past(deadline: float) -> bool:
    return time.time() > deadline


def _measure_with_capture(profile: Profile, duration: float, log: Path) -> dict[str, Any]:
    capture = start_capture(profile.name, duration, log)
    try:
        return measure(profile.close_first, duration, lambda: capture.poll() is not None)
    finally:  # Ctrl+C reaches the capture too: let it save its session
        print("Waiting for the capture to save its session...")
        capture.wait()


def run_all(profile: Profile, folder: Path, duration: float, repeats: int) -> None:
    patterns = profile.close_first
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "capture.log"
    plan = ["without", "with"] * repeats
    for n, label in enumerate(plan, 1):
        print(f"\nRun {n} of {len(plan)}: {label} WinAd")
        close_processes(patterns)
        time.sleep(5)
        if label == "with":
            result = _measure_with_capture(profile, duration, log)
        else:
            start_app(profile)
            deadline = time.time() + 60
            result = measure(patterns, duration, partial(_past, deadline))
        save(folder, label, result)
    close_processes(patterns)


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--label", help="kind of run, e.g. with or without")
    ap.add_argument("--profile", default="medal")
    ap.add_argument("--duration", type=float, default=240, help="seconds to measure")
    ap.add_argument("--summary", action="store_true", help="compare the saved runs")
    ap.add_argument("--all", action="store_true", help="do every run, starting the app itself")
    ap.add_argument("--repeats", type=int, default=2, help="with --all: times each kind is run")
    args = ap.parse_args()
    folder = data_dir() / "slowcheck"
    if not args.summary:
        if not (args.label or args.all):
            ap.error("give --all, --label (with or without) or --summary")
        profile = load_profile(args.profile)
        patterns = profile.close_first
        if not patterns:
            ap.error(f"profile {args.profile} lists no processes (close_first)")
        if args.all:
            run_all(profile, folder, args.duration, args.repeats)
        elif find_processes(patterns):
            ap.error("the app is already running: quit it fully (also from the tray) first")
        else:
            save(folder, args.label, measure(patterns, args.duration))
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        print("No runs yet.")
        return
    print("\n".join(summarise([json.loads(f.read_text(encoding="utf-8")) for f in files])))


if __name__ == "__main__":
    main()
