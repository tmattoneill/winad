"""Capture control from the UI: start, stop and status of one in-process capture.

    POST /api/capture/start   {profile, label?, duration?}   -> status (409 if one is running)
    POST /api/capture/stop                                   -> status once saved and analysed
    GET  /api/capture/status                                 -> status
    GET  /api/capture/profiles                               -> apps a capture can start

The capture runs as a task in the server's event loop, exactly like `winad capture`: a
`CaptureSession` with `LiveApp` (launch the app with the debug port, relaunch after updates)
and `close_app=True` (stopping saves the session, then quits the app WinAd launched), then
analysis. Its pipeline publishes to the controller's `LiveBus`, which feeds the SSE stream
(`api/routes/live.py`) with in-flight requests and events within a second.

Only one capture at a time. The controller lives on `app.state.live`; `create_app(live=...)`
can pass one in (tests pass fakes for the app and the DevTools connection), otherwise it is
created on first use.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.api.body import json_body
from winad.api.freshness import clear_app_caches
from winad.api.store import ApiError, BadRequest
from winad.capture.bus import BidderBoard, LiveBus, Subscription, is_console_error
from winad.capture.session import AppControl, CaptureSession, ConnectFn, LiveApp, SessionResult
from winad.core.classifier import Classifier
from winad.launcher import LaunchError
from winad.profiles import Profile, list_profiles, load_profile

log = logging.getLogger(__name__)

DEFAULT_PORT = 9222
RECENT_EVENTS = 500
FEED_QUEUE = 50_000
STOP_WAIT_S = 120.0
_PROFILE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

AppFactory = Callable[[Profile, Any], AppControl]
Analyse = Callable[[Path, int, tuple[str, ...]], dict[str, int]]

# States: idle (never started) -> running -> analysing -> ended; error if it failed to start.
RUNNING = ("running",)


class _Messages:
    """`Output` for the capture: keeps the launcher's messages for the status endpoint."""

    def __init__(self, keep: int = 50):
        self.lines: deque[dict[str, Any]] = deque(maxlen=keep)

    def line(self, tag: str, label: str, message: str, style: str = "") -> None:
        if tag in ("STA",):
            self.lines.append({"t": time.time(), "text": f"{tag} {message}"})

    def text(self, message: str, style: str = "") -> None:
        if message.strip():
            self.lines.append({"t": time.time(), "text": message.strip()})


def _default_app(profile: Profile, out: Any) -> AppControl:
    return LiveApp(profile, DEFAULT_PORT, launch_app=True, out=out)


def _default_analyse(db_path: Path, session_id: int, ad_pages: tuple[str, ...]) -> dict[str, int]:
    from winad.analysis.run import analyse_session
    from winad.storage.db import Store

    store = Store(db_path)
    try:
        return analyse_session(store, session_id, ad_pages=ad_pages)
    finally:
        store.close()


class CaptureController:
    """Runs at most one capture inside the server and keeps the live model for it."""

    def __init__(
        self,
        db_path: Path,
        classifier: Classifier | None = None,
        *,
        app_factory: AppFactory | None = None,
        connect: ConnectFn | None = None,
        analyse: Analyse | None = None,
        profile_loader: Callable[[str], Profile] = load_profile,
        session_options: dict[str, Any] | None = None,
        on_analysed: Callable[[], None] | None = None,
    ):
        self.db_path = Path(db_path)
        # Called once analysis is over (done or failed): it rewrites rows in place, so the
        # server drops the results it cached while the analysis was running.
        self.on_analysed = on_analysed
        self.classifier = classifier or Classifier.load_default()
        self.app_factory = app_factory or _default_app
        self.connect = connect
        self.analyse = analyse or _default_analyse
        self.profile_loader = profile_loader
        self.session_options = session_options or {}
        self.bus = LiveBus()
        self.board = BidderBoard(self.classifier)
        self.recent: deque[dict[str, Any]] = deque(maxlen=RECENT_EVENTS)
        self.counters: dict[str, Any] = {}
        self.messages = _Messages()
        self.state = "idle"
        self.session: CaptureSession | None = None
        self.profile: Profile | None = None
        self.label: str | None = None
        self.duration = 0.0
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.result: SessionResult | None = None
        self.analysis: dict[str, int] | None = None
        self.error: str | None = None
        self.task: asyncio.Task[None] | None = None
        self._feed: asyncio.Task[None] | None = None
        self._sub: Subscription | None = None
        self._lock = asyncio.Lock()

    # -- state -------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self.state in RUNNING

    @property
    def session_id(self) -> int | None:
        return self.session.session_id if self.session is not None else None

    def status(self) -> dict[str, Any]:
        now = time.time()
        result = self.result
        return {
            "state": self.state,
            "running": self.running,
            "session_id": self.session_id,
            "profile": self.profile.name if self.profile else None,
            "label": self.label,
            "duration": self.duration or None,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "elapsed_s": round((self.ended_at or now) - self.started_at, 1)
            if self.started_at
            else None,
            "result": {
                "session_id": result.session_id,
                "reason": result.reason,
                "runs": len(result.runs),
                "written": result.writer.get("written"),
                "dropped": result.writer.get("dropped"),
            }
            if result is not None
            else None,
            "analysis": self.analysis,
            "error": self.error,
            "messages": list(self.messages.lines)[-20:],
            "counters": self.counters,
            "bus": {
                "subscribers": len(self.bus._subs),
                "published": self.bus.published,
                "dropped": self._sub.dropped if self._sub is not None else 0,
            },
        }

    # -- control -----------------------------------------------------------------------

    async def start(self, profile: str, label: str | None = None, duration: float = 0.0) -> None:
        async with self._lock:
            if self.running or self.state == "analysing":
                raise ApiError(409, "A capture is already running; stop it first.", "conflict")
            if not _PROFILE_NAME.match(profile):
                raise BadRequest(f"Not a profile name: {profile!r}")
            try:
                prof = self.profile_loader(profile)
            except FileNotFoundError:
                raise BadRequest(f"No profile called {profile!r}.") from None
            if self.connect is None:
                from winad.cdp.connection import connect

                self.connect = connect
            self.profile, self.label, self.duration = prof, label, duration
            self.board = BidderBoard(self.classifier)
            self.recent.clear()
            self.counters = {}
            self.messages = _Messages()
            self.result, self.analysis, self.error, self.ended_at = None, None, None, None
            self.started_at = time.time()
            self._sub = self.bus.subscribe(FEED_QUEUE)
            self._feed = asyncio.create_task(self._consume(self._sub), name="winad-live-feed")
            self.session = CaptureSession(
                prof,
                self.app_factory(prof, self.messages),
                self.db_path,
                connect=self.connect,
                classifier=self.classifier,
                label=label,
                duration=duration,
                close_app=True,
                on_exit=prof.on_exit,
                out=self.messages,
                bus=self.bus,
                **self.session_options,
            )
            self.state = "running"
            self.task = asyncio.create_task(self._run(self.session), name="winad-ui-capture")
            # Wait (briefly) for the session row, so the caller gets its id.
            for _ in range(100):
                if self.session.session_id is not None or self.task.done():
                    break
                await asyncio.sleep(0.02)

    async def stop(self) -> None:
        """Stop gracefully: the session is saved, the app closed, then analysis runs."""
        task = self.task
        if task is None or self.state not in ("running", "analysing"):
            raise ApiError(409, "No capture is running.", "conflict")
        if self.state == "running":
            task.cancel()  # CaptureSession turns this into a clean "stopped by user"
        await asyncio.wait({task}, timeout=STOP_WAIT_S)

    async def shutdown(self) -> None:
        """Server shutdown: stop a running capture so its session is saved."""
        if self.task is not None and not self.task.done():
            with contextlib.suppress(ApiError):
                await self.stop()

    async def _run(self, session: CaptureSession) -> None:
        try:
            result = await session.run()
            self.result = result
            self.state = "analysing"
            self.messages.text(f"Session {result.session_id} ended: {result.reason}. Analysing ...")
            assert self.profile is not None
            try:
                self.analysis = await asyncio.to_thread(
                    self.analyse, self.db_path, result.session_id, self.profile.ad_pages
                )
            except Exception as exc:  # analysis can be re-run with `winad analyse`
                log.exception("Analysis failed")
                self.error = f"analysis failed: {type(exc).__name__}: {exc}"
            finally:
                # Opening the Brief or Auctions while this ran cached results without the
                # parsed bids; a failed run may have left rows half rewritten.
                if self.on_analysed is not None:
                    self.on_analysed()
        except LaunchError as exc:
            self.error = f"launch failed: {exc}"
        except Exception as exc:
            log.exception("Capture failed")
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.ended_at = time.time()
            self.state = "error" if self.error and self.result is None else "ended"
            if self._sub is not None:
                self._sub.close()
            if self._feed is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._feed

    async def _consume(self, sub: Subscription) -> None:
        """Fold bus events into the live board and the recent-events tail."""
        while not sub.closed:
            for event in await sub.get(timeout=1.0):
                self.apply(event.kind, event.data)
        for event in sub.drain():
            self.apply(event.kind, event.data)

    def apply(self, kind: str, data: dict[str, Any]) -> None:
        if kind in ("request", "request_start", "ad_event"):
            self.board.add(data)
        if kind == "tick":
            self.counters = {k: v for k, v in data.items() if k not in ("kind", "t")}
        if kind in ("request", "ad_event") or (kind == "console" and is_console_error(data)):
            self.recent.append(data)


def get_controller(app: Any, *, create: bool = True) -> CaptureController | None:
    live = getattr(app.state, "live", None)
    if isinstance(live, CaptureController):
        if live.on_analysed is None:  # a controller passed to `create_app`
            live.on_analysed = lambda: clear_app_caches(app)
        return live
    if not create:
        return None
    live = CaptureController(
        app.state.db_path, app.state.classifier, on_analysed=lambda: clear_app_caches(app)
    )
    app.state.live = live
    return live


# -- routes --------------------------------------------------------------------------------


async def start(request: Request) -> JSONResponse:
    body = await json_body(request)
    profile = body.get("profile") or "medal"
    label = body.get("label")
    duration = body.get("duration") or 0
    if not isinstance(profile, str):
        raise BadRequest("profile must be a string.")
    if label is not None and not isinstance(label, str):
        raise BadRequest("label must be a string.")
    if not isinstance(duration, int | float) or isinstance(duration, bool) or duration < 0:
        raise BadRequest("duration must be a number of seconds (0: until stopped).")
    ctl = get_controller(request.app)
    assert ctl is not None
    await ctl.start(profile, (label or "").strip() or None, float(duration))
    return JSONResponse(ctl.status())


async def stop(request: Request) -> JSONResponse:
    ctl = get_controller(request.app, create=False)
    if ctl is None:
        raise ApiError(409, "No capture is running.", "conflict")
    await ctl.stop()
    return JSONResponse(ctl.status())


def profiles(request: Request) -> JSONResponse:
    """The apps a capture can be started for: [{name, display_name}]."""
    return JSONResponse(
        {"items": [{"name": p.name, "display_name": p.display_name} for p in list_profiles()]}
    )


def status(request: Request) -> JSONResponse:
    ctl = get_controller(request.app, create=False)
    if ctl is None:
        return JSONResponse({"state": "idle", "running": False, "session_id": None})
    return JSONResponse(ctl.status())


routes: list[BaseRoute] = [
    Route("/api/capture/start", start, methods=["POST"]),
    Route("/api/capture/stop", stop, methods=["POST"]),
    Route("/api/capture/status", status),
    Route("/api/capture/profiles", profiles),
]
