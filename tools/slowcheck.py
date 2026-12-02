"""Does WinAd slow the app? Measure the app from outside, with and without WinAd.

    uv run python tools/slowcheck.py --label without    (then start the app normally)
    uv run python tools/slowcheck.py --label with       (then start a WinAd capture)
    uv run python tools/slowcheck.py --summary          (compare every run so far)

Start it while the app is closed. It waits for the app to start, measures it for --duration
seconds and saves the result. Do the same thing in the app each time (best: nothing), and repeat
each kind of run at least twice, alternating, because ads differ from run to run.

It reads process CPU, memory and connection tables only: nothing is attached to the app. It
can't see bid timings without WinAd, so the remote addresses reached stand in for "did the same
amount of ad traffic happen".
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path
from typing import Any

import psutil
from netlog import LOCAL, role  # pyright: ignore[reportMissingImports]

from winad.launcher import find_processes
from winad.paths import data_dir
from winad.profiles import load_profile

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


def measure(patterns: tuple[str, ...], duration: float) -> dict[str, Any]:
    """CPU seconds, peak memory and remote addresses of the app from its start."""
    print("Waiting for the app to start...")
    while not find_processes(patterns):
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
    """One line per run, then the median of each label."""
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


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--label", help="kind of run, e.g. with or without")
    ap.add_argument("--profile", default="medal")
    ap.add_argument("--duration", type=float, default=240, help="seconds to measure")
    ap.add_argument("--summary", action="store_true", help="compare the saved runs")
    args = ap.parse_args()
    folder = data_dir() / "slowcheck"
    if not args.summary:
        if not args.label:
            ap.error("give --label (with or without) or --summary")
        patterns = tuple(load_profile(args.profile).close_first)
        if not patterns:
            ap.error(f"profile {args.profile} lists no processes (close_first)")
        if find_processes(patterns):
            ap.error("the app is already running: quit it fully (also from the tray) first")
        result = {"label": args.label, **measure(patterns, args.duration)}
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{Path(args.label).name}.json"
        path.write_text(json.dumps(result, indent=1), encoding="utf-8")
        print(f"Saved {path}")
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        print("No runs yet.")
        return
    print("\n".join(summarise([json.loads(f.read_text(encoding="utf-8")) for f in files])))


if __name__ == "__main__":
    main()
