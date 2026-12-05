"""tools/slowcheck.py: WinAd's own process and the summary (invented data); version agreement."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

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
