"""CLI commands that write must not touch a session that is still capturing (review P2-16)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from winad.capture.records import RequestRecord
from winad.cli import main as cli
from winad.storage.db import Item, Store

runner = CliRunner()


def _session(db_path: Path, *, ended: bool) -> int:
    store = Store(db_path)
    session_id = store.begin_session("medal", None)
    store.begin_run(session_id)
    if ended:
        store.end_session(session_id, "test")
    store.close()
    return session_id


def _session_ids(db_path: Path) -> list[int]:
    store = Store(db_path)
    ids = [row["id"] for row in store.sessions(100)]
    store.close()
    return ids


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "winad.db"


@pytest.fixture
def analysed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replace the analysis with a recorder: the tests ask only whether it ran."""
    calls: list[int] = []

    def fake(db: Path, session_id: int) -> dict[str, int]:
        calls.append(session_id)
        return {}

    monkeypatch.setattr(cli, "_analyse", fake)
    return calls


def _run(*args: str, db_path: Path):
    return runner.invoke(cli.app, [*args, "--db", str(db_path)])


# -- analyse ---------------------------------------------------------------------------------


def test_analyse_refuses_a_session_that_has_not_ended(db_path: Path, analysed: list[int]) -> None:
    live = _session(db_path, ended=False)
    result = _run("analyse", str(live), db_path=db_path)
    assert result.exit_code != 0
    assert "--force" in result.output
    assert analysed == []


def test_analyse_refuses_the_latest_session_when_it_is_live(
    db_path: Path, analysed: list[int]
) -> None:
    _session(db_path, ended=True)
    _session(db_path, ended=False)
    result = _run("analyse", db_path=db_path)
    assert result.exit_code != 0
    assert analysed == []


def test_analyse_force_runs_on_a_session_that_has_not_ended(
    db_path: Path, analysed: list[int]
) -> None:
    live = _session(db_path, ended=False)
    result = _run("analyse", str(live), "--force", db_path=db_path)
    assert result.exit_code == 0, result.output
    assert analysed == [live]


def test_analyse_runs_on_an_ended_session(db_path: Path, analysed: list[int]) -> None:
    done = _session(db_path, ended=True)
    result = _run("analyse", str(done), db_path=db_path)
    assert result.exit_code == 0, result.output
    assert analysed == [done]


@pytest.mark.parametrize("force", [False, True])
def test_analyse_refuses_an_id_that_does_not_exist(
    db_path: Path, analysed: list[int], force: bool
) -> None:
    _session(db_path, ended=True)
    args = ["analyse", "99", *(["--force"] if force else [])]
    result = _run(*args, db_path=db_path)
    assert result.exit_code != 0
    assert "99" in result.output
    assert analysed == []


# -- check and report -------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["check", "report"])
def test_check_and_report_do_not_analyse_a_live_session(
    db_path: Path, analysed: list[int], command: str
) -> None:
    live = _session(db_path, ended=False)
    result = _run(command, "--session", str(live), db_path=db_path)
    assert result.exit_code != 0
    assert analysed == []
    assert f"winad analyse {live} --force" in result.output


@pytest.mark.parametrize("command", ["check", "report"])
def test_check_and_report_refuse_an_id_that_does_not_exist(
    db_path: Path, analysed: list[int], command: str
) -> None:
    _session(db_path, ended=True)
    result = _run(command, "--session", "99", db_path=db_path)
    assert result.exit_code != 0
    assert "99" in result.output
    assert analysed == []


@pytest.mark.parametrize("command", ["check", "report"])
def test_check_and_report_still_analyse_an_ended_session_with_no_parsed_rows(
    db_path: Path, analysed: list[int], command: str, tmp_path: Path
) -> None:
    done = _session(db_path, ended=True)
    args = [command, "--session", str(done)]
    if command == "report":
        args += ["--output", str(tmp_path / "report.html")]
    result = _run(*args, db_path=db_path)
    assert result.exit_code == 0, result.output
    assert analysed == [done]


def test_check_reads_a_crashed_session_once_it_has_been_analysed(
    db_path: Path, analysed: list[int]
) -> None:
    """The way out the refusal offers: `analyse --force`, then `check` reads without writing."""
    store = Store(db_path)
    session_id = store.begin_session("medal", None)
    run_id = store.begin_run(session_id)
    record = RequestRecord(request_id="1", seq=0, hop=0, session_id="s")
    record.url, record.method, record.status, record.wall_time = "https://a.test/x", "GET", 200, 1.0
    store.write_batch([Item("request", run_id, record)])
    row_id = store.db.execute("SELECT id FROM requests").fetchone()["id"]
    with store.transaction():
        store.db.execute(
            "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, 'unused', 1, '{}')",
            (row_id,),
        )
    store.close()
    result = _run("check", "--session", str(session_id), db_path=db_path)
    assert result.exit_code == 0, result.output
    assert analysed == []


# -- sessions delete --------------------------------------------------------------------------


def test_delete_refuses_a_session_that_has_not_ended(db_path: Path) -> None:
    live = _session(db_path, ended=False)
    result = _run("sessions", "delete", str(live), "--yes", db_path=db_path)
    assert result.exit_code != 0
    assert "--force" in result.output
    assert _session_ids(db_path) == [live]


def test_delete_refuses_the_whole_list_when_one_id_is_live(db_path: Path) -> None:
    done = _session(db_path, ended=True)
    live = _session(db_path, ended=False)
    result = _run("sessions", "delete", str(done), str(live), "--yes", db_path=db_path)
    assert result.exit_code != 0
    assert sorted(_session_ids(db_path)) == [done, live]


def test_delete_force_removes_a_session_that_has_not_ended(db_path: Path) -> None:
    live = _session(db_path, ended=False)
    result = _run("sessions", "delete", str(live), "--yes", "--force", db_path=db_path)
    assert result.exit_code == 0, result.output
    assert _session_ids(db_path) == []


@pytest.mark.parametrize("force", [False, True])
def test_delete_refuses_an_id_that_does_not_exist(db_path: Path, force: bool) -> None:
    done = _session(db_path, ended=True)
    args = ["sessions", "delete", str(done), "99", "--yes", *(["--force"] if force else [])]
    result = _run(*args, db_path=db_path)
    assert result.exit_code != 0
    assert "99" in result.output
    assert _session_ids(db_path) == [done]


def test_delete_removes_ended_sessions(db_path: Path) -> None:
    done = _session(db_path, ended=True)
    result = _run("sessions", "delete", str(done), "--yes", db_path=db_path)
    assert result.exit_code == 0, result.output
    assert _session_ids(db_path) == []
