"""tools/make_fixture.py: a failed check must leave nothing behind for git to pick up."""

from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from winad.cdp.redact import Redactor


def load_tool() -> Any:
    """tools/ is not a package, so load the script by path."""
    path = Path(__file__).resolve().parents[1] / "tools" / "make_fixture.py"
    spec = importlib.util.spec_from_file_location("make_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


make_fixture = load_tool()


def write_recording(path: Path, console_text: str) -> None:
    rows = [
        {"t": 1.0, "dir": "out", "msg": {"id": 1, "method": "Runtime.enable"}},
        {"t": 2.0, "dir": "in", "msg": {"id": 1, "result": {}}},
        {
            "t": 3.0,
            "dir": "in",
            "msg": {
                "method": "Runtime.consoleAPICalled",
                "params": {"type": "log", "args": [{"type": "string", "value": console_text}]},
            },
        },
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


def leave_values_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Break the redactor on purpose so the check has something to catch."""

    def unchanged(self: Redactor, msg: dict[str, Any]) -> dict[str, Any]:
        return msg

    monkeypatch.setattr(Redactor, "message", unchanged)


def test_clean_run_writes_the_fixture(tmp_path: Path) -> None:
    recording = tmp_path / "cdp.jsonl"
    write_recording(recording, "peer 80.249.28.178 connected")
    out = tmp_path / "fixtures" / "ok.redacted.jsonl.gz"
    assert make_fixture.main([str(recording), str(out)]) == 0
    text = gzip.decompress(out.read_bytes()).decode("utf-8")
    assert "80.249.28.178" not in text and len(text.splitlines()) == 3
    assert [p.name for p in out.parent.iterdir()] == [out.name]


def test_failed_check_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recording = tmp_path / "cdp.jsonl"
    write_recording(recording, "peer 80.249.28.178 connected")
    leave_values_alone(monkeypatch)
    out = tmp_path / "fixtures" / "bad.redacted.jsonl.gz"
    assert make_fixture.main([str(recording), str(out)]) == 2
    assert not out.parent.exists()  # not even the folder: nothing for git to find


def test_failed_check_keeps_an_earlier_good_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "cdp.jsonl"
    write_recording(recording, "peer 80.249.28.178 connected")
    out = tmp_path / "fixtures" / "kept.redacted.jsonl.gz"
    assert make_fixture.main([str(recording), str(out)]) == 0
    good = out.read_bytes()
    leave_values_alone(monkeypatch)
    assert make_fixture.main([str(recording), str(out)]) == 2
    assert out.read_bytes() == good


def test_oversize_fixture_is_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = tmp_path / "cdp.jsonl"
    write_recording(recording, "fine")
    monkeypatch.setattr(make_fixture, "MAX_FIXTURE_KB", 0)
    out = tmp_path / "fixtures" / "big.redacted.jsonl.gz"
    assert make_fixture.main([str(recording), str(out)]) == 3
    assert not out.exists()
