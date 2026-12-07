import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeConn, attach_event

from winad.capture.pipeline import Pipeline
from winad.capture.session import (
    APP_EXITED,
    DURATION,
    STOPPED,
    CaptureSession,
    LiveApp,
)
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
