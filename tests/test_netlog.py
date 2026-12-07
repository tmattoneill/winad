"""tools/netlog.py: process roles and the comparison with a session (invented data)."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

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


# -- which addresses count as remote -------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "local"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("0.0.0.0", True),
        ("::ffff:127.0.0.1", True),  # a dual-stack socket reports an IPv4 peer like this
        ("10.0.0.5", True),
        ("::ffff:10.0.0.5", True),
        ("172.16.4.1", True),
        ("192.168.1.20", True),
        ("169.254.10.1", True),
        ("fe80::1", True),
        ("fe80::1%12", True),  # with a zone id, as Windows prints it
        ("fd12:3456::1", True),
        ("8.8.8.8", False),
        ("::ffff:8.8.8.8", False),
        ("172.32.0.1", False),  # just outside 172.16.0.0/12
        ("2606:4700:4700::1111", False),
        ("not an address", False),  # never hidden: it shows up as remote
    ],
)
def test_lan_and_loopback_addresses_are_local(address: str, local: bool) -> None:
    assert netlog.is_local(address) is local


def test_ipv4_mapped_addresses_become_plain_ipv4() -> None:
    assert netlog.plain_ip("::ffff:8.8.8.8") == "8.8.8.8"
    assert netlog.plain_ip("::FFFF:8.8.8.8") == "8.8.8.8"
    assert netlog.plain_ip("8.8.8.8") == "8.8.8.8"
    assert netlog.plain_ip("2606:4700:4700::1111") == "2606:4700:4700::1111"
    assert netlog.plain_ip("nonsense") == "nonsense"


def peer(ip: str, port: int = 443) -> SimpleNamespace:
    return SimpleNamespace(raddr=SimpleNamespace(ip=ip, port=port))


def test_remote_endpoint_skips_listeners_lan_and_loopback() -> None:
    assert netlog.remote_endpoint(SimpleNamespace(raddr=())) is None  # a listening socket
    assert netlog.remote_endpoint(peer("::ffff:192.168.1.9")) is None
    assert netlog.remote_endpoint(peer("::ffff:127.0.0.1")) is None
    assert netlog.remote_endpoint(peer("::ffff:8.8.8.8", 8443)) == ("8.8.8.8", 8443)
    assert netlog.remote_endpoint(peer("2606:4700:4700::1111")) == ("2606:4700:4700::1111", 443)


def test_compare_matches_a_mapped_address_in_the_store() -> None:
    db = sqlite3.connect(":memory:")
    db.executescript(
        """CREATE TABLE sessions (id, started_at, ended_at);
           CREATE TABLE runs (id, session_id);
           CREATE TABLE requests (run_id, remote_ip, host);
           INSERT INTO sessions VALUES (1, 100, 200);
           INSERT INTO runs VALUES (1, 1);
           INSERT INTO requests VALUES (1, '[::ffff:8.8.8.8]', 'a.example');"""
    )
    log = {"started": 90, "ended": 210, "connections": [
        {"role": "x", "ip": "8.8.8.8", "port": 443, "hosts": []},
    ]}  # fmt: skip
    assert [r["seen_ip"] for r in netlog.compare(log, db)] == [True]
