import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fakes import Collect, FakeConn, attach_event

from winad.capture.pipeline import LiveOutput, Pipeline
from winad.capture.records import RequestRecord
from winad.capture.session import (
    APP_EXITED,
    DURATION,
    STOPPED,
    CaptureSession,
    LiveApp,
)
from winad.cdp.sessions import SessionManager
from winad.core.classifier import Classifier
from winad.profiles import ExeSpec, Profile
from winad.storage.db import Store

PROFILE = Profile(name="medal", display_name="Medal", exe=ExeSpec(root="x", name="Medal.exe"))
GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"


class ClosableConn(FakeConn):
    async def close(self) -> None:
        self.closed.set()


class FakeApp:
    exe: Path | None = Path("C:/Medal/current/Medal.exe")

    def __init__(self) -> None:
        self.starts = 0
        self.exits = 0
        self.closes = 0

    @property
    def can_relaunch(self) -> bool:
        return True

    async def start(self, first: bool) -> dict[str, Any]:
        self.starts += 1
        return {
            "webSocketDebuggerUrl": f"ws://127.0.0.1:9222/{self.starts}",
            "Browser": "Chrome/152",
        }

    async def after_exit(self) -> None:
        self.exits += 1

    async def close(self) -> None:
        self.closes += 1

    def app_version(self) -> str | None:
        return "2648.669.1"


def make(tmp_path: Path, plan, **kwargs) -> tuple[CaptureSession, FakeApp, list[ClosableConn]]:
    """`plan(n, conn)` runs for the n-th connection (1-based) right after connecting."""
    conns: list[ClosableConn] = []

    async def connect(url: str, recorder) -> ClosableConn:
        conn = ClosableConn(**kwargs.pop("conn_kwargs", {}))
        conns.append(conn)
        plan(len(conns), conn)
        return conn

    app = FakeApp()
    session = CaptureSession(
        PROFILE,
        app,
        tmp_path / "w.db",
        connect=connect,
        tick_every=0.01,
        heartbeat_every=kwargs.pop("heartbeat_every", 30.0),
        **kwargs,
    )
    return session, app, conns


def close_after(conn: ClosableConn, delay: float) -> None:
    asyncio.get_running_loop().call_later(delay, conn.closed.set)


def test_runs_until_duration_and_stores_traffic(tmp_path: Path) -> None:
    def plan(n: int, conn: ClosableConn) -> None:
        def traffic() -> None:
            conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
            conn.emit(
                "Network.requestWillBeSent",
                {
                    "requestId": "1",
                    "request": {"url": GAM, "method": "GET"},
                    "timestamp": 1.0,
                    "wallTime": 1.7e9,
                },
                "S1",
            )
            conn.emit(
                "Network.loadingFailed",
                {"requestId": "1", "errorText": "net::ERR_ABORTED", "canceled": True},
                "S1",
            )
            conn.emit(
                "Runtime.consoleAPICalled",
                {
                    "type": "error",
                    "args": [{"type": "string", "value": "boom"}],
                    "timestamp": 1.7e12,
                },
                "S1",
            )

        asyncio.get_running_loop().call_later(0.02, traffic)

    session, app, _ = make(tmp_path, plan, duration=0.2, label="t1")
    result = asyncio.run(session.run())
    assert result.reason == DURATION and len(result.runs) == 1 and app.starts == 1
    assert (
        result.writer["written"] == 3 and result.writer["dropped"] == 0
    )  # request, console, target
    store = Store(tmp_path / "w.db")
    [s] = store.sessions()
    assert (
        s["label"] == "t1"
        and s["end_reason"] == DURATION
        and s["requests"] == 1
        and s["console_errors"] == 1
    )
    [run] = store.runs(s["id"])
    assert (
        run["end_reason"] == DURATION
        and run["app_version"] == "2648.669.1"
        and run["browser"] == "Chrome/152"
    )
    assert store.requests()[0]["outcome"] == "failed"
    assert store.db.execute("SELECT type FROM targets").fetchone()[0] == "page"
    store.close()


def test_a_new_database_does_not_reuse_an_old_recording(tmp_path: Path) -> None:
    """Session numbers restart in a new database, so session-1/run-1 may already exist."""
    old = tmp_path / "rec" / "session-1" / "run-1-cdp.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text("an older database's recording\n")
    session, _, _ = make(tmp_path, lambda n, c: None, duration=0.1, record_dir=tmp_path / "rec")
    result = asyncio.run(session.run())
    store = Store(tmp_path / "w.db")
    [run] = store.runs(result.session_id)
    store.close()
    stored = Path(run["record_path"])
    assert stored != old and stored.is_file() and stored.parent == old.parent
    assert old.read_text() == "an older database's recording\n"


def test_relaunches_after_the_app_exits(tmp_path: Path) -> None:
    def plan(n: int, conn: ClosableConn) -> None:
        if n == 1:
            close_after(conn, 0.05)

    session, app, conns = make(tmp_path, plan, duration=0.4)
    result = asyncio.run(session.run())
    assert [r["reason"] for r in result.runs] == [APP_EXITED, DURATION]
    assert app.starts == 2 and app.exits == 1
    store = Store(tmp_path / "w.db")
    assert [r["end_reason"] for r in store.runs(result.session_id)] == [APP_EXITED, DURATION]
    store.close()


def test_on_exit_stop(tmp_path: Path) -> None:
    session, app, _ = make(tmp_path, lambda n, c: close_after(c, 0.03), on_exit="stop")
    result = asyncio.run(session.run())
    assert result.reason == APP_EXITED and app.starts == 1


def test_relaunch_limit(tmp_path: Path) -> None:
    session, app, _ = make(tmp_path, lambda n, c: c.closed.set(), max_relaunches=2)
    result = asyncio.run(session.run())
    assert "relaunch limit" in result.reason
    assert app.starts == 3 and len(result.runs) == 3


def test_error_reply_to_heartbeat_is_still_alive(tmp_path: Path) -> None:
    def plan(n: int, conn: ClosableConn) -> None:
        conn.failing.add("Browser.getVersion")

    session, app, _ = make(tmp_path, plan, duration=0.2, heartbeat_every=0.02)
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1


def test_slow_heartbeats_never_end_the_run(tmp_path: Path) -> None:
    """Under x64 emulation a 10 s stall is ordinary; ending the run would make the relaunch
    close every copy of the app. While the socket is open, keep capturing."""
    said: list[str] = []

    class Out:
        def text(self, message: str, style: str = "") -> None:
            said.append(message)

        def line(self, *args: Any) -> None:
            pass

    def plan(n: int, conn: ClosableConn) -> None:
        conn.held.add("Browser.getVersion")

    session, app, _ = make(
        tmp_path, plan, duration=0.4, heartbeat_every=0.01, heartbeat_timeout=0.01, out=Out()
    )
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1 and app.exits == 0
    assert [r["reason"] for r in result.runs] == [DURATION]
    assert any("has not answered DevTools" in m for m in said)


class Said:
    """What the session tells the user."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def text(self, message: str, style: str = "") -> None:
        self.messages.append(message)

    def line(self, *args: Any) -> None:
        pass


START_TIMEOUTS = (0.02, 0.04, 0.08)  # the start-up timeouts, short enough for a test


def test_a_stalled_optional_start_up_step_does_not_end_the_run(tmp_path: Path) -> None:
    """A start-up command that times out while the socket is open must not end the run: the
    relaunch would close the app. Target discovery is only a fallback, so the run goes on
    after one try, and the failure is recorded and shown."""
    said = Said()

    def plan(n: int, conn: ClosableConn) -> None:
        conn.held.add("Target.setDiscoverTargets")

    session, app, conns = make(
        tmp_path, plan, duration=0.4, start_timeouts=START_TIMEOUTS, out=said
    )
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1 and app.exits == 0
    [run] = result.runs
    assert run["reason"] == DURATION
    [error] = run["startup_errors"]
    assert "Target.setDiscoverTargets" in error and "no answer" in error
    sent = conns[0].methods()
    assert sent.count("Target.setDiscoverTargets") == 1  # optional: one try
    assert "Target.setAutoAttach" in sent and "Target.getTargets" in sent  # the rest still ran
    assert any("Target.setDiscoverTargets" in m for m in said.messages)
    store = Store(tmp_path / "w.db")
    assert json.loads(store.runs(result.session_id)[0]["stats"])["startup_errors"] == [error]
    store.close()


def test_a_stalled_essential_step_is_retried_with_a_longer_timeout(tmp_path: Path) -> None:
    said = Said()
    timeouts: list[float] = []
    answered = 0

    def respond(method: str, params: dict, session_id: str | None) -> dict | None:
        nonlocal answered
        if method == "Target.setAutoAttach" and session_id is None:
            answered += 1
            return {} if answered >= 3 else None  # answers on the third try
        return None

    def plan(n: int, conn: ClosableConn) -> None:
        conn.held.add("Target.setAutoAttach")
        conn.respond = respond
        send = conn.send

        async def recording_send(method, params=None, session_id=None, timeout=30.0):
            if method == "Target.setAutoAttach":
                timeouts.append(timeout)
            return await send(method, params, session_id, timeout)

        conn.send = recording_send  # type: ignore[method-assign]

    session, app, conns = make(
        tmp_path, plan, duration=0.4, start_timeouts=START_TIMEOUTS, out=said
    )
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1 and app.exits == 0
    assert timeouts == list(START_TIMEOUTS)
    assert result.runs[0]["startup_errors"] == []
    assert any("trying again" in m for m in said.messages)
    assert "Target.getTargets" in conns[0].methods()  # the steps after it still ran


def test_an_essential_step_that_never_answers_still_keeps_the_app_open(tmp_path: Path) -> None:
    """Without auto-attach nothing is captured, but the app is not ours to close: say so
    loudly, record it, and keep the run going so the socket's owner decides."""
    said = Said()

    def plan(n: int, conn: ClosableConn) -> None:
        conn.held.update({"Target.setAutoAttach", "Target.getTargets"})

    session, app, conns = make(
        tmp_path, plan, duration=0.5, start_timeouts=START_TIMEOUTS, out=said
    )
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1 and app.exits == 0
    assert [r["reason"] for r in result.runs] == [DURATION]
    errors = result.runs[0]["startup_errors"]
    assert (
        len(errors) == 2
        and "Target.setAutoAttach" in errors[0]
        and "Target.getTargets" in errors[1]
    )
    assert conns[0].methods().count("Target.setAutoAttach") == len(START_TIMEOUTS)
    assert any("incomplete" in m for m in said.messages)


def test_an_error_reply_to_a_start_up_step_is_recorded_not_retried(tmp_path: Path) -> None:
    def plan(n: int, conn: ClosableConn) -> None:
        conn.failing.add("Target.getTargets")

    session, app, conns = make(tmp_path, plan, duration=0.3, start_timeouts=START_TIMEOUTS)
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.starts == 1
    [error] = result.runs[0]["startup_errors"]
    assert "Target.getTargets" in error and "not found" in error
    assert conns[0].methods().count("Target.getTargets") == 1


def test_a_socket_that_closes_during_start_up_still_ends_the_run(tmp_path: Path) -> None:
    """Only a closed socket ends a run: that is how an app that quit during start-up shows."""

    def plan(n: int, conn: ClosableConn) -> None:
        if n == 1:
            conn.held.add("Target.setAutoAttach")
            close_after(conn, 0.01)

    session, app, _ = make(tmp_path, plan, duration=0.5, start_timeouts=START_TIMEOUTS)
    result = asyncio.run(session.run())
    assert [r["reason"] for r in result.runs] == [APP_EXITED, DURATION]
    assert app.starts == 2 and app.exits == 1
    assert result.runs[0]["startup_errors"] == []  # an exit is not a start-up failure


def test_failed_connect_still_ends_the_session(tmp_path: Path) -> None:
    async def connect(url: str, recorder) -> ClosableConn:
        raise RuntimeError("handshake failed")

    session = CaptureSession(PROFILE, FakeApp(), tmp_path / "w.db", connect=connect)
    with pytest.raises(RuntimeError, match="handshake"):
        asyncio.run(session.run())
    [row] = Store(tmp_path / "w.db").sessions()
    assert row["ended_at"] is not None and "handshake failed" in row["end_reason"]
    assert not [t for t in threading.enumerate() if t.name.startswith("winad-db")]


def test_failed_reconnect_ends_the_session_with_what_was_captured(tmp_path: Path) -> None:
    calls = 0

    async def connect(url: str, recorder) -> ClosableConn:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("handshake failed")
        conn = ClosableConn()
        close_after(conn, 0.05)
        return conn

    app = FakeApp()
    session = CaptureSession(PROFILE, app, tmp_path / "w.db", connect=connect, tick_every=0.01)
    result = asyncio.run(session.run())
    assert result.reason.startswith("failed: RuntimeError") and len(result.runs) == 1
    assert session.result is result and app.closes == 0
    [row] = Store(tmp_path / "w.db").sessions()
    assert row["ended_at"] is not None and row["end_reason"] == result.reason


def test_health_samples_recorded(tmp_path: Path) -> None:
    session, _, _ = make(tmp_path, lambda n, c: None, duration=0.15, health_every=0.03)
    result = asyncio.run(session.run())
    samples = result.runs[0]["health"]
    assert len(samples) >= 2
    assert {"rss_mb", "queue", "dropped", "open_requests", "live_targets", "records"} <= samples[
        0
    ].keys()


def test_recording_stops_before_open_requests_are_closed() -> None:
    """Anything recorded after close_all would be in the recording but not the store, and
    `winad verify` would report it (seen once: a request arriving as the socket closed)."""
    open_at_stop: list[int] = []

    async def scenario() -> None:
        conn = FakeConn()
        pipeline = Pipeline(
            conn,
            Classifier.load_default(),
            None,
            1,
            on_close=lambda: open_at_stop.append(pipeline.tracker.open_count),
        )
        conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
        conn.emit(
            "Network.requestWillBeSent",
            {"requestId": "1", "request": {"url": GAM, "method": "GET"}, "timestamp": 1.0},
            "S1",
        )
        await pipeline.finish("test", connected=False)
        assert pipeline.tracker.open_count == 0

    asyncio.run(scenario())
    assert open_at_stop == [1]


def test_body_still_pending_at_shutdown_is_stored_with_an_error() -> None:
    """A held request used to be stored with no body and no error: it looked like an empty
    response. The error says the fetch was cut off."""
    stored: list[RequestRecord] = []

    async def scenario() -> None:
        conn = FakeConn(held={"Network.getResponseBody"})
        pipeline = Pipeline(conn, Classifier.load_default(), None, 1, drain_timeout=0.05)
        pipeline.tracker.record_sinks.append(stored.append)
        conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
        conn.emit(
            "Network.requestWillBeSent",
            {"requestId": "1", "request": {"url": GAM, "method": "GET"}, "timestamp": 1.0},
            "S1",
        )
        response = {"url": GAM, "status": 200, "headers": {}, "mimeType": "application/json"}
        conn.emit(
            "Network.responseReceived",
            {"requestId": "1", "response": response, "hasExtraInfo": False},
            "S1",
        )
        conn.emit("Network.loadingFinished", {"requestId": "1", "encodedDataLength": 40}, "S1")
        await asyncio.sleep(0)
        await pipeline.finish("test", connected=True)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    [record] = stored
    [body] = record.bodies
    assert body.direction == "response" and body.data is None
    assert body.error == "capture ended before the body arrived"


def test_ad_hook_events_are_stored(tmp_path: Path) -> None:
    def plan(n: int, conn: ClosableConn) -> None:
        def traffic() -> None:
            conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
            payload = {
                "lib": "prebid",
                "type": "noBid",
                "version": "9.19.0",
                "t": 1.7e12,
                "data": {"auctionId": "A1", "bidder": "ttd", "adUnitCode": "ad-1"},
            }
            conn.emit(
                "Runtime.bindingCalled", {"name": "__winad", "payload": json.dumps(payload)}, "S1"
            )

        asyncio.get_running_loop().call_later(0.02, traffic)

    session, _, conns = make(tmp_path, plan, duration=0.2)
    result = asyncio.run(session.run())
    # The page got the hooks before it was resumed.
    page = conns[0].methods("S1")
    assert page.index("Page.addScriptToEvaluateOnNewDocument") < page.index(
        "Runtime.runIfWaitingForDebugger"
    )
    assert result.runs[0]["ad_events"] == 1
    store = Store(tmp_path / "w.db")
    [event] = store.ad_events(result.session_id)
    assert (event["type"], event["bidder"], event["vendor"]) == ("noBid", "ttd", "The Trade Desk")
    store.close()


def test_oversized_hook_events_are_stored_and_the_user_is_told(tmp_path: Path) -> None:
    lines: list[tuple[str, str]] = []

    class Out:
        def text(self, message: str, style: str = "") -> None:
            pass

        def line(self, tag: str, label: str, message: str, style: str = "") -> None:
            lines.append((tag, message))

    copies = {f"hb_pb_b{n:04d}": "0.50" for n in range(4000)}  # over 64 KB in all
    unit = {"hb_adid": "ad00", "hb_pb": "0.50", **copies}
    end = {
        "lib": "prebid", "type": "auctionEnd", "t": 1.7e12,
        "data": {"auctionId": "A1", "adUnitCodes": ["ad-1"], "targeting": {"ad-1": unit}},
    }  # fmt: skip

    def plan(n: int, conn: ClosableConn) -> None:
        def traffic() -> None:
            conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
            for payload in (json.dumps(end), "{not json"):
                conn.emit("Runtime.bindingCalled", {"name": "__winad", "payload": payload}, "S1")

        asyncio.get_running_loop().call_later(0.02, traffic)

    session, _, _ = make(tmp_path, plan, duration=0.2, out=Out())
    result = asyncio.run(session.run())
    assert result.runs[0]["ad_events"] == 2
    store = Store(tmp_path / "w.db")
    kept, stub = store.ad_events(result.session_id)
    assert (kept["type"], kept["auction_id"]) == ("auctionEnd", "A1")
    assert kept["payload"]["truncated"]["fields"] == ["data.targeting"]
    assert (stub["library"], stub["type"]) == ("winad", "hookDropped")
    store.close()
    tags = [tag for tag, _ in lines]
    assert tags.count("HOOK") == 2
    assert any("cut" in m and "auctionEnd" in m for _, m in lines)
    assert any("dropped" in m and "bad_json" in m for _, m in lines)


class StyledOut(Collect):
    def __init__(self) -> None:
        super().__init__()
        self.styles: list[str] = []

    def line(self, tag, label, message, style="") -> None:
        super().line(tag, label, message, style)
        self.styles.append(style)


def live_line(**fields: Any) -> tuple[str, str, str]:
    """The (tag, message, style) the live console prints for one finished ad request."""
    out = StyledOut()
    record = RequestRecord(
        request_id="1", seq=1, hop=0, session_id="S1", url=GAM, method="GET", category="ad_server"
    )
    for name, value in fields.items():
        setattr(record, name, value)
    LiveOutput(out, SessionManager(FakeConn())).request(record)
    [(tag, _, message)] = out.lines
    return tag, message, out.styles[0]


def test_live_console_does_not_show_a_cancelled_request_as_failed() -> None:
    """core.outcome is the one definition of failed. Medal reloads its ad page often, and
    those cancelled requests are not failures (review finding 22)."""
    tag, message, style = live_line(outcome="failed", canceled=True, error_text="net::ERR_ABORTED")
    assert tag == "REQ" and "canceled" in message and "failed" not in message
    assert style == "green"


def test_live_console_shows_a_4xx_and_a_network_error_as_failed() -> None:
    tag, message, style = live_line(outcome="finished", status=404)
    assert tag == "REQ" and message.startswith("404") and style == "red"
    tag, message, style = live_line(outcome="failed", error_text="net::ERR_NAME_NOT_RESOLVED")
    assert tag == "FAIL" and "ERR_NAME_NOT_RESOLVED" in message and style == "red"
    assert live_line(outcome="finished", status=200)[2] == "green"
    assert live_line(outcome="finished", status=451)[2] == "green"  # a legal decline is an answer


# -- ending a session ------------------------------------------------------------------------


def test_app_is_closed_when_the_duration_ends(tmp_path: Path) -> None:
    session, app, _ = make(tmp_path, lambda n, c: None, duration=0.1, close_app=True)
    result = asyncio.run(session.run())
    assert result.reason == DURATION and app.closes == 1
    assert session.result is result


def test_app_is_left_running_unless_asked(tmp_path: Path) -> None:
    session, app, _ = make(tmp_path, lambda n, c: None, duration=0.1)
    asyncio.run(session.run())
    assert app.closes == 0


def test_ctrl_c_saves_the_session_then_closes_the_app(tmp_path: Path) -> None:
    session, app, _ = make(tmp_path, lambda n, c: None, close_app=True)

    async def main():
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.1)
        task.cancel()  # what asyncio.run does on Ctrl+C
        return await task

    result = asyncio.run(main())
    assert result.reason == STOPPED and app.closes == 1 and session.result is result
    store = Store(tmp_path / "w.db")
    [s] = store.sessions()
    assert s["end_reason"] == STOPPED and s["ended_at"] is not None
    store.close()


def test_app_that_exited_by_itself_is_not_closed_again(tmp_path: Path) -> None:
    session, app, _ = make(
        tmp_path, lambda n, c: close_after(c, 0.02), on_exit="stop", close_app=True
    )
    result = asyncio.run(session.run())
    assert result.reason == APP_EXITED and app.closes == 0


def test_live_app_close_only_closes_an_app_it_launched(monkeypatch) -> None:
    from winad import launcher

    closed: list[tuple[str, ...]] = []
    monkeypatch.setattr(launcher, "find_processes", lambda patterns: ["Medal.exe"])
    monkeypatch.setattr(
        launcher, "close_processes", lambda patterns: closed.append(tuple(patterns))
    )
    profile = Profile(
        name="medal", display_name="Medal", exe=ExeSpec(root="x", name="Medal.exe"),
        close_first=("Medal*.exe",),
    )  # fmt: skip
    asyncio.run(LiveApp(profile, 9222, launch_app=False).close())
    assert closed == []
    asyncio.run(LiveApp(profile, 9222, launch_app=True).close())
    assert closed == [("Medal*.exe",)]


class _FakeProc:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self) -> int | None:
        return 0 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:  # pragma: no cover - only if terminate hangs
        self.terminated = True


def test_close_without_close_first_ends_only_own_process(monkeypatch) -> None:
    """A browser profile never closes processes by name, only the one WinAd launched."""
    from winad import launcher

    by_name: list[tuple[str, ...]] = []
    monkeypatch.setattr(launcher, "find_processes", lambda patterns: ["chrome.exe"])
    monkeypatch.setattr(
        launcher, "close_processes", lambda patterns: by_name.append(tuple(patterns))
    )
    profile = Profile(name="chrome", display_name="Chrome", exe=ExeSpec(root="x", name="c.exe"))
    app = LiveApp(profile, 9222, launch_app=True)
    asyncio.run(app.close())  # nothing launched yet: nothing to close
    proc = _FakeProc()
    app.proc = proc  # type: ignore[assignment]
    asyncio.run(app.close())
    assert proc.terminated
    assert by_name == []


def test_live_app_refuses_to_launch_onto_a_taken_port(monkeypatch) -> None:
    """A Medal left running on 9222 must not be captured as Chrome."""
    import socket

    import pytest

    from winad import launcher

    launched: list[int] = []
    monkeypatch.setattr(launcher, "launch", lambda exe, port, args: launched.append(port))
    monkeypatch.setattr(launcher, "find_processes", lambda patterns: [])
    real = launcher.ensure_port_free
    monkeypatch.setattr(launcher, "ensure_port_free", lambda port: real(port, timeout=0))
    profile = Profile(name="chrome", display_name="Chrome", exe=ExeSpec(root="x", name="c.exe"))
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        app = LiveApp(profile, port, exe_override=Path("c.exe"))
        with pytest.raises(launcher.LaunchError, match=f"Port {port} is already in use"):
            asyncio.run(app.start(first=True))
    assert launched == []
    asyncio.run(real(port, timeout=0))  # free again: no error


def test_browser_capture_warns_when_no_website_is_seen(tmp_path: Path) -> None:
    from dataclasses import replace

    class Out:
        def __init__(self) -> None:
            self.texts: list[str] = []

        def line(self, tag: str, label: str, message: str, style: str = "") -> None: ...

        def text(self, message: str, style: str = "") -> None:
            self.texts.append(message)

    def warned(name: str, url: str, on_exit: str) -> bool:
        def plan(n: int, conn: ClosableConn) -> None:
            event = attach_event(session="S1", type_="page")
            event["targetInfo"]["url"] = url
            asyncio.get_running_loop().call_later(0.01, conn.emit, "Target.attachedToTarget", event)

        out = Out()
        folder = tmp_path / name
        folder.mkdir()
        session, _, _ = make(folder, plan, duration=0.3, out=out, no_pages_after=0.1)
        session.profile = replace(PROFILE, on_exit=on_exit)
        asyncio.run(session.run())
        return any("no website seen" in t for t in out.texts)

    assert warned("wrong", "file:///C:/Medal/renderer.min.html", "stop")
    assert not warned("site", "https://www.example.com/", "stop")
    assert not warned("electron", "file:///C:/Medal/renderer.min.html", "relaunch")
