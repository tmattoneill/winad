"""tools/netlog.py: process roles and the comparison with a session (invented data)."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))

import netlog  # pyright: ignore[reportMissingImports]


def test_roles() -> None:
    service = ["Medal.exe", "--type=utility", "--utility-sub-type=network.mojom.NetworkService"]
    assert netlog.role("Medal.exe", service) == "network service"
    assert netlog.role("Medal.exe", ["Medal.exe", "--type=renderer"]) == "renderer"
    assert netlog.role("Medal.exe", ["Medal.exe"]) == "Medal.exe (main)"


def test_compare_uses_only_overlapping_sessions() -> None:
    db = sqlite3.connect(":memory:")
    db.executescript(
        """CREATE TABLE sessions (id, started_at, ended_at);
           CREATE TABLE runs (id, session_id);
           CREATE TABLE requests (run_id, remote_ip, host);
           INSERT INTO sessions VALUES (1, 100, 200), (2, 1, 50);
           INSERT INTO runs VALUES (1, 1), (2, 2);
           INSERT INTO requests VALUES (1, '[2001:db8::1]', 'a.example'),
             (1, '192.0.2.1', 'b.example'), (2, '192.0.2.9', 'old.example');"""
    )

    def conn(ip: str, *hosts: str) -> dict:
        return {"role": "x", "ip": ip, "port": 443, "hosts": list(hosts)}

    log = {"started": 90, "ended": 210, "connections": [
        conn("2001:db8::1"), conn("192.0.2.2", "b.example"), conn("192.0.2.9", "old.example"),
    ]}  # fmt: skip
    seen = [(r["seen_ip"], r["seen_host"]) for r in netlog.compare(log, db)]
    assert seen == [(True, False), (False, True), (False, False)]
