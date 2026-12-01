"""After a capture, `winad capture` offers to open the results (--review)."""

import pytest
import typer

from winad.cli import main as cli


def test_yes_and_no_never_ask(monkeypatch) -> None:
    def must_not_ask(*args, **kwargs):
        raise AssertionError("asked")

    monkeypatch.setattr(typer, "confirm", must_not_ask)
    assert cli._wants_review("yes", interactive=True) is True
    assert cli._wants_review("no", interactive=True) is False


def test_ask_without_a_terminal_never_blocks(monkeypatch) -> None:
    def must_not_ask(*args, **kwargs):
        raise AssertionError("asked")

    monkeypatch.setattr(typer, "confirm", must_not_ask)
    assert cli._wants_review("ask", interactive=False) is False


@pytest.mark.parametrize("answer", [True, False])
def test_ask_in_a_terminal_follows_the_answer(monkeypatch, answer: bool) -> None:
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: answer)
    assert cli._wants_review("ask", interactive=True) is answer


@pytest.mark.parametrize("error", [typer.Abort, KeyboardInterrupt, EOFError])
def test_ctrl_c_at_the_question_means_no(monkeypatch, error: type[BaseException]) -> None:
    def interrupted(*args, **kwargs):
        raise error()

    monkeypatch.setattr(typer, "confirm", interrupted)
    assert cli._wants_review("ask", interactive=True) is False
