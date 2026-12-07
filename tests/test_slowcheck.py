"""tools/slowcheck.py: WinAd's own process and the summary (invented data); version agreement."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from winad import __version__

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))

import slowcheck  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).parent.parent


def test_only_a_capture_counts_as_winad() -> None:
    py = "C:/py/python.exe"
    assert slowcheck.is_winad([py, "C:/w/.venv/Scripts/winad.exe", "capture", "medal"])
    assert slowcheck.is_winad([py, "tools/winad_capture.py"])
    assert not slowcheck.is_winad([py, "tools/slowcheck.py", "--label", "with"])
    assert not slowcheck.is_winad(["uv.exe", "run", "winad.exe", "capture"])
    assert not slowcheck.is_winad([])


def test_summary_gives_the_median_per_label() -> None:
    def run(label: str, cpu: float, seconds: float = 240.4) -> dict:
        return {"label": label, "seconds": seconds, "app_cpu_s": cpu, "app_peak_mb": 1.0, "winad_cpu_s": 0.0,
                "system_cpu_percent": 5.0, "addresses": 9}  # fmt: skip

    lines = slowcheck.summarise(
        [run("with", 10), run("without", 4), run("with", 20), run("with", 1, 20.2)]
    )
    medians = lines[lines.index("median per label:") + 1 :]
    assert [m.split()[:4] for m in medians] == [
        ["with", "20s", "1", "1.0"],
        ["with", "240s", "2", "15.0"],
        ["without", "240s", "1", "4.0"],
    ]


def test_versions_agree() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    ui = json.loads((ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    assert project["version"] == ui["version"] == __version__


class FakeProcess:
    """Just enough of a psutil process for `measure`."""

    pid = 4242

    def __init__(self, addresses: list[str]) -> None:
        self.connections = [
            SimpleNamespace(raddr=SimpleNamespace(ip=a, port=443)) for a in addresses
        ]
        self.connections.append(SimpleNamespace(raddr=()))  # a listening socket

    def create_time(self) -> float:
        return 1.0

    def name(self) -> str:
        return "Medal.exe"

    def cmdline(self) -> list[str]:
        return ["Medal.exe", "--type=renderer"]

    def cpu_times(self) -> SimpleNamespace:
        return SimpleNamespace(user=1.0, system=0.5)

    def memory_info(self) -> SimpleNamespace:
        return SimpleNamespace(rss=5 * 1024 * 1024)

    def net_connections(self, kind: str = "tcp") -> list[SimpleNamespace]:
        return self.connections


def test_addresses_count_only_remote_hosts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = FakeProcess(
        [
            "127.0.0.1", "::ffff:127.0.0.1", "192.168.1.20", "::ffff:10.1.2.3", "fe80::1",
            "8.8.8.8", "::ffff:8.8.8.8", "1.1.1.1", "2606:4700:4700::1111",
        ]
    )  # fmt: skip
    monkeypatch.setattr(slowcheck, "find_processes", lambda patterns: [proc])
    monkeypatch.setattr(slowcheck, "winad_processes", lambda: [])
    monkeypatch.setattr(slowcheck, "POLL", 0)
    result = slowcheck.measure(("Medal.exe",), duration=0.01)
    # 8.8.8.8 (also seen as ::ffff:8.8.8.8), 1.1.1.1 and the IPv6 one; no loopback or LAN
    assert result["addresses"] == 3
