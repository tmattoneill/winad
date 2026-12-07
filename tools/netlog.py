"""Which hosts does the app talk to that WinAd never saw?

    uv run python tools/netlog.py                 (Medal; start it, then start the capture)
    uv run python tools/netlog.py --compare FILE  (compare an earlier log again)

Polls the operating system for the TCP connections of the app's processes (and their children)
until Ctrl+C, then compares the remote addresses with the latest WinAd session. It reads
connection tables and the Windows DNS cache only: no packets, no contents, nothing changed.

Limits: connections shorter than the poll interval can be missed, UDP (QUIC) has no remote
address here, and one CDN address can serve many hosts, so "seen" means the address was seen.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from winad.launcher import find_processes
from winad.paths import data_dir
from winad.profiles import load_profile

POLL = 0.25  # seconds between connection polls
DNS_EVERY = 5.0  # seconds between DNS cache reads (entries expire, so read often)


def plain_ip(address: str) -> str:
    """An IPv4-mapped IPv6 address (`::ffff:192.0.2.1`, how a dual-stack socket reports an IPv4
    peer) as the plain IPv4 address. Anything else comes back unchanged."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return address


def is_local(address: str) -> bool:
    """Loopback, private (LAN), link-local or unspecified: traffic that stays off the internet.
    A string that is not an address counts as remote, so it is never hidden."""
    try:
        ip = ipaddress.ip_address(plain_ip(address))
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified


def remote_endpoint(conn: Any) -> tuple[str, int] | None:
    """(address, port) of a connection's far end, or None for a listener or a local peer."""
    if not conn.raddr:
        return None
    ip = plain_ip(conn.raddr.ip)
    return None if is_local(ip) else (ip, conn.raddr.port)


def role(name: str, cmdline: list[str]) -> str:
    """A process's part in the app. Chromium does all web traffic in its network service."""
    if any("network.mojom.NetworkService" in a for a in cmdline):
        return "network service"
    kind = next((a.partition("=")[2] for a in cmdline if a.startswith("--type=")), None)
    return kind or f"{name} (main)"


def dns_names() -> dict[str, set[str]]:
    """IP -> host names from the Windows DNS cache ({} elsewhere or on failure)."""
    if sys.platform != "win32":
        return {}
    script = (
        "Get-DnsClientCache | Where-Object { $_.Type -in 1,28 } |"
        " Select-Object Entry,Data | ConvertTo-Json -Compress"
    )
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=20, check=False,
        )  # fmt: skip
        rows = json.loads(done.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    out: dict[str, set[str]] = {}
    for row in rows if isinstance(rows, list) else [rows]:
        if row.get("Data") and row.get("Entry"):
            out.setdefault(row["Data"], set()).add(row["Entry"])
    return out


def processes(patterns: tuple[str, ...]) -> list[Any]:
    found = {p.pid: p for p in find_processes(patterns)}
    for proc in list(found.values()):
        try:
            found.update({c.pid: c for c in proc.children(recursive=True)})
        except psutil.Error:
            continue
    return list(found.values())


def watch(patterns: tuple[str, ...], duration: float) -> dict[str, Any]:
    seen: dict[tuple[str, str, int], dict[str, Any]] = {}
    names: dict[str, set[str]] = {}
    roles: dict[tuple[int, float], str] = {}
    start = time.time()
    last_dns = last_scan = 0.0
    procs: list[Any] = []
    try:
        while not duration or time.time() - start < duration:
            now = time.time()
            if now - last_scan >= 1.0:
                last_scan, procs = now, processes(patterns)
            for proc in procs:
                try:
                    key = (proc.pid, proc.create_time())
                    if key not in roles:
                        roles[key] = role(proc.name(), proc.cmdline())
                    conns = proc.net_connections(kind="tcp")
                except psutil.Error:
                    continue
                for c in conns:
                    endpoint = remote_endpoint(c)
                    if endpoint is None:
                        continue
                    entry = seen.setdefault((roles[key], *endpoint), {"first": now, "last": now})
                    entry["last"] = now
            if now - last_dns >= DNS_EVERY:
                last_dns = now
                for ip, hosts in dns_names().items():
                    names.setdefault(ip, set()).update(hosts)
            time.sleep(POLL)
    except KeyboardInterrupt:
        pass
    return {
        "started": start,
        "ended": time.time(),
        "connections": [
            {"role": r, "ip": ip, "port": port, "hosts": sorted(names.get(ip, ())), **times}
            for (r, ip, port), times in sorted(seen.items())
        ],
    }


def compare(log: dict[str, Any], db: sqlite3.Connection) -> list[dict[str, Any]]:
    """The log's connections, each marked with whether the sessions that overlap it saw the
    address (`seen_ip`) or any of its host names (`seen_host`)."""
    rows = db.execute(
        """SELECT DISTINCT q.remote_ip, q.host FROM requests q JOIN runs r ON r.id = q.run_id
           JOIN sessions s ON s.id = r.session_id
           WHERE s.started_at <= ? AND COALESCE(s.ended_at, ?) >= ?""",
        (log["ended"], log["ended"], log["started"]),
    ).fetchall()
    ips = {plain_ip((r[0] or "").strip("[]")) for r in rows}
    hosts = {r[1] for r in rows if r[1]}
    return [
        {**c, "seen_ip": c["ip"] in ips, "seen_host": bool(hosts & set(c["hosts"]))}
        for c in log["connections"]
    ]


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--profile", default="medal")
    ap.add_argument("--duration", type=float, default=0, help="seconds; 0 = until Ctrl+C")
    ap.add_argument("--compare", type=Path, help="compare this saved log; don't record")
    args = ap.parse_args()
    if args.compare:
        log = json.loads(args.compare.read_text(encoding="utf-8"))
    else:
        patterns = tuple(load_profile(args.profile).close_first)
        if not patterns:
            ap.error(f"profile {args.profile} lists no processes (close_first)")
        print("Logging connections. Now start the capture. Press Ctrl+C here when it has ended.")
        log = watch(patterns, args.duration)
        path = data_dir() / "netlog" / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(log, indent=1), encoding="utf-8")
        print(f"\nSaved {path} (private: keep it local)")
    db_path = data_dir() / "winad.db"
    if not db_path.exists():
        print("No WinAd database to compare with.")
        return
    db = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    rows = compare(log, db)
    db.close()
    missed = [r for r in rows if not (r["seen_ip"] or r["seen_host"])]
    print(f"{len(rows)} remote addresses by process, {len(missed)} not seen by WinAd:")
    for r in missed:
        print(f"  {r['role']:<24} {r['ip']}:{r['port']}  {', '.join(r['hosts']) or '(no name)'}")
    print("Captured addresses that the app's own (main) processes also used:")
    for r in rows:
        if r not in missed and r["role"].endswith("(main)"):
            print(f"  {r['role']:<24} {r['ip']}:{r['port']}  {', '.join(r['hosts'])}")


if __name__ == "__main__":
    main()
