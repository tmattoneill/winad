"""The desktop capture shortcut opens the results only when the capture worked (review P2-19)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import winad_capture  # noqa: E402  # pyright: ignore[reportMissingImports]

from winad.cli import main as cli  # noqa: E402


class FakeApp:
    """Stands in for the typer app: records each call and returns what typer returns with
    standalone_mode=False (the exit code for typer.Exit, None for a command that just returns)."""

    def __init__(self, capture_result: int | None) -> None:
        self.capture_result = capture_result
        self.commands: list[str] = []

    def __call__(self, args: list[str], **kwargs: Any) -> int | None:
        assert kwargs == {"standalone_mode": False}
        self.commands.append(args[0])
        return self.capture_result if args[0] == "capture" else None


@pytest.fixture
def shortcut(monkeypatch: pytest.MonkeyPatch):
    def run(capture_result: int | None) -> tuple[int, list[str]]:
        fake = FakeApp(capture_result)
        monkeypatch.setattr(cli, "app", fake)
        monkeypatch.setattr(sys, "argv", ["winad_capture.py", "medal"])
        monkeypatch.setattr("builtins.input", lambda prompt="": "")
        return winad_capture.main(), fake.commands

    return run


@pytest.mark.parametrize("code", [1, 130])
def test_a_failed_capture_does_not_open_the_results(shortcut, code: int) -> None:
    """1 is a launch error, 130 an early Ctrl+C: typer returns both instead of raising."""
    result, commands = shortcut(code)
    assert commands == ["capture"]
    assert result == code


@pytest.mark.parametrize("code", [None, 0])
def test_a_finished_capture_opens_the_results(shortcut, code: int | None) -> None:
    result, commands = shortcut(code)
    assert commands == ["capture", "ui"]
    assert result == 0
