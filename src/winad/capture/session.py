"""A capture session: launch the app with DevTools on, capture into the store, and keep
capturing across app restarts and updates until stopped.

One session holds one or more runs (one per app launch). When the DevTools connection drops
(Medal quit, crashed or restarted to update), the run ends, WinAd waits for any updater to
finish, closes leftover copies (an updated Medal restarts itself without our flag) and
relaunches with the debug port. At most `max_relaunches` per 10 minutes.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from winad import launcher
from winad.capture.bus import LiveBus
from winad.capture.pipeline import Output, Pipeline
from winad.cdp.connection import CdpError, Recorder
from winad.core.classifier import Classifier
from winad.profiles import Profile
from winad.storage.db import StoreWriter

APP_EXITED = "app exited"
HEARTBEAT_FAILED = "heartbeat failed"
DURATION = "duration reached"
STOPPED = "stopped by user"
RELAUNCH_WINDOW = 600.0
NO_PAGES_AFTER = 30.0  # a browser capture with no website by then gets a warning


class AppControl(Protocol):
    exe: Path | None

    async def start(self, first: bool) -> dict[str, Any]: ...
    async def after_exit(self) -> None: ...
    async def close(self) -> None: ...
    def app_version(self) -> str | None: ...
    @property
    def can_relaunch(self) -> bool: ...


class LiveApp:
    """Launch and relaunch the real app through winad.launcher."""

    def __init__(
        self,
        profile: Profile,
        port: int,
        *,
        launch_app: bool = True,
        exe_override: Path | None = None,
        out: Output | None = None,
    ):
        self.profile = profile
        self.port = port
        self.launch_app = launch_app
        self.exe_override = exe_override
        self.out = out
        self.exe: Path | None = None
        self.proc: subprocess.Popen | None = None

    @property
    def can_relaunch(self) -> bool:
        return self.launch_app

    async def start(self, first: bool) -> dict[str, Any]:
        proc = None
        launched_at = time.time()
        if self.launch_app:
            self.exe = self.exe_override or launcher.resolve_exe(self.profile)
            running = await asyncio.to_thread(launcher.find_processes, self.profile.close_first)
            if running:
                names = ", ".join(sorted({f"{p.info['name']} ({p.info['pid']})" for p in running}))
                self._say(f"Closing running processes: {names}")
                await asyncio.to_thread(launcher.close_processes, self.profile.close_first)
            await launcher.ensure_port_free(self.port)
            self._say(f"Launching {self.exe} with --remote-debugging-port={self.port}")
            launched_at = time.time()
            proc = self.proc = launcher.launch(self.exe, self.port, self.profile.launch_args)
        # Without launching, wait longer after an exit: someone has to restart it by hand.
        timeout = 60.0 if (self.launch_app or first) else 300.0
        info = await launcher.wait_for_devtools(self.port, timeout, proc)
        await self._check_owner(launched_at)
        return info

    async def _check_owner(self, launched_at: float) -> None:
        """Say which program we reached; refuse one that isn't the app WinAd launched."""
        if self.launch_app and self.exe is not None:
            try:
                owner = await asyncio.to_thread(
                    launcher.check_port_owner, self.port, self.exe, launched_at
                )
            except launcher.LaunchError:
                if self.proc is not None and self.proc.poll() is None:
                    await asyncio.to_thread(_end_process, self.proc)
                raise
        else:
            owner = await asyncio.to_thread(launcher.port_owner, self.port)
        if owner is not None:
            self._say(f"DevTools on port {self.port} belongs to {owner}")

    async def after_exit(self) -> None:
        if self.profile.updaters:
            if await asyncio.to_thread(launcher.find_processes, self.profile.updaters):
                self._say("Waiting for the updater to finish ...")
            await launcher.wait_for_exit(self.profile.updaters, timeout=180.0)
        await asyncio.sleep(2.0)  # let an auto-restarted copy appear so start() closes it

    async def close(self) -> None:
        """Quit the app at the end of the session, if WinAd launched it. An app WinAd only
        attached to (--no-launch) is left alone."""
        if not self.launch_app:
            return
        if not self.profile.close_first:
            # A browser profile closes nothing by name (that would close your own windows):
            # only the process WinAd started, if it is still the one running.
            if self.proc is not None and self.proc.poll() is None:
                self._say(f"Closing {self.profile.display_name} ...")
                await asyncio.to_thread(_end_process, self.proc)
            return
        if await asyncio.to_thread(launcher.find_processes, self.profile.close_first):
            self._say(f"Closing {self.profile.display_name} ...")
            await asyncio.to_thread(launcher.close_processes, self.profile.close_first)

    def app_version(self) -> str | None:
        return launcher.app_version(self.exe) if self.exe else None

    def _say(self, message: str) -> None:
        if self.out is not None:
            self.out.text(message)


ConnectFn = Callable[[str, Recorder | None], Awaitable[Any]]


@dataclass
class SessionResult:
    session_id: int
    reason: str
    runs: list[dict[str, Any]] = field(default_factory=list)
    writer: dict[str, Any] = field(default_factory=dict)


class CaptureSession:
    def __init__(
        self,
        profile: Profile,
        app: AppControl,
        db_path: Path,
        *,
        connect: ConnectFn,
        classifier: Classifier | None = None,
        label: str | None = None,
        duration: float = 0.0,
        on_exit: str = "relaunch",
        record_dir: Path | None = None,
        close_app: bool = False,
        out: Output | None = None,
        verbose: bool = False,
        full: bool = False,
        heartbeat_every: float = 30.0,
        health_every: float = 60.0,
        tick_every: float = 1.0,
        max_relaunches: int = 5,
        no_pages_after: float = NO_PAGES_AFTER,
        clock: Callable[[], float] = time.monotonic,
        bus: LiveBus | None = None,
    ):
        self.profile = profile
        # Live UI event bus (U2), passed to each run's pipeline; None outside `winad ui`.
        self.bus = bus
        self.session_id: int | None = None  # set once the session row exists
        self.app = app
        self.db_path = db_path
        self.connect = connect
        self.classifier = classifier or Classifier.load_default()
        self.label = label
        self.duration = duration
        self.on_exit = on_exit
        self.record_dir = record_dir
        # Quit the app when the user stops the session (Ctrl+C) or the duration is reached.
        self.close_app = close_app
        # Set once the session is saved, so a caller interrupted by Ctrl+C can still report it.
        self.result: SessionResult | None = None
        self.out = out
        self.verbose = verbose
        self.full = full
        self.heartbeat_every = heartbeat_every
        self.health_every = health_every
        self.tick_every = tick_every
        self.max_relaunches = max_relaunches
        self.no_pages_after = no_pages_after
        self._clock = clock

    async def run(self) -> SessionResult:
        writer = StoreWriter(self.db_path)
        await writer.start()
        session_id = await writer.call("begin_session", self.profile.name, self.label)
        self.session_id = session_id
        if self.bus is not None:
            self.bus.session(session_id)
        result = SessionResult(session_id, STOPPED)
        deadline = self._clock() + self.duration if self.duration > 0 else None
        relaunches: deque[float] = deque()
        try:
            first = True
            while True:
                reason, run_info = await self._one_run(
                    writer, session_id, first, deadline, len(result.runs) + 1
                )
                first = False
                result.runs.append(run_info)
                if reason not in (APP_EXITED, HEARTBEAT_FAILED):
                    result.reason = reason
                    break
                if self.on_exit == "stop":
                    result.reason = reason
                    break
                now = self._clock()
                while relaunches and now - relaunches[0] > RELAUNCH_WINDOW:
                    relaunches.popleft()
                if len(relaunches) >= self.max_relaunches:
                    result.reason = (
                        f"{reason}; relaunch limit ({self.max_relaunches} per 10 min) reached"
                    )
                    break
                relaunches.append(now)
                verb = "relaunching" if self.app.can_relaunch else "waiting for it to come back"
                self._say(
                    f"\n{self.profile.display_name} closed the DevTools connection ({reason}); {verb} ...",
                    "yellow",
                )
                await self.app.after_exit()
        except asyncio.CancelledError:
            _uncancel()
            result.reason = STOPPED
        except launcher.LaunchError as exc:
            result.reason = f"launch failed: {exc}"
            if not result.runs:
                await self._close(writer, session_id, result)
                raise
        await self._close(writer, session_id, result)
        self.result = result
        if self.close_app and result.reason in (STOPPED, DURATION):
            await self.app.close()
        return result

    async def _close(self, writer: StoreWriter, session_id: int, result: SessionResult) -> None:
        await writer.flush()
        result.writer = writer.stats()
        stats = {"runs": len(result.runs), "writer": result.writer}
        await writer.call("end_session", session_id, result.reason, stats)
        await writer.close()

    async def _one_run(
        self,
        writer: StoreWriter,
        session_id: int,
        first: bool,
        deadline: float | None,
        run_number: int,
    ) -> tuple[str, dict[str, Any]]:
        info = await self.app.start(first)
        recorder = None
        record_path = None
        if self.record_dir is not None:
            record_path = self.record_dir / f"session-{session_id}" / f"run-{run_number}-cdp.jsonl"
            recorder = Recorder(record_path)
        conn = await self.connect(info["webSocketDebuggerUrl"], recorder)
        run_id = await writer.call(
            "begin_run",
            session_id,
            browser=info.get("Browser"),
            user_agent=info.get("User-Agent"),
            app_version=self.app.app_version(),
            exe_path=str(self.app.exe) if self.app.exe else None,
            record_path=str(record_path) if record_path else None,
        )
        self._say(
            f"Run {run_number}: connected to {info.get('Browser')} (session {session_id}, run {run_id})",
            "bold green",
        )
        pipeline = Pipeline(
            conn,
            self.classifier,
            writer,
            run_id,
            out=self.out,
            verbose=self.verbose,
            on_close=recorder.close if recorder is not None else None,
            ad_pages=self.profile.ad_pages,
            bus=self.bus,
            full=self.full,
        )
        reason = STOPPED
        try:
            await pipeline.start()
            if first:
                self._say("Capturing. Use the app normally; press Ctrl+C to stop.\n", "bold")
            reason = await self._watch(conn, pipeline, deadline, writer)
        except asyncio.CancelledError:
            _uncancel()  # Ctrl+C: finish this run cleanly, then stop
            reason = STOPPED
        except (CdpError, ConnectionError, TimeoutError):
            reason = APP_EXITED if conn.closed.is_set() else HEARTBEAT_FAILED
        finally:
            connected = not conn.closed.is_set()
            with contextlib.suppress(asyncio.CancelledError):
                await pipeline.finish(reason, connected=connected)
                stats = pipeline.stats()
                await writer.call("end_run", run_id, reason, stats)
            with contextlib.suppress(Exception):
                await conn.close()
            if recorder is not None:
                recorder.close()
        return reason, {"run_id": run_id, "reason": reason, **pipeline.stats()}

    async def _watch(
        self, conn: Any, pipeline: Pipeline, deadline: float | None, writer: StoreWriter
    ) -> str:
        last_beat = last_health = started = self._clock()
        # Only browsers: an Electron app's own pages may all be file:// ones.
        check_pages = self.profile.on_exit == "stop"
        while True:
            if conn.closed.is_set():
                return APP_EXITED
            now = self._clock()
            if deadline is not None and now >= deadline:
                return DURATION
            pipeline.tick()
            if check_pages and now - started >= self.no_pages_after:
                check_pages = False
                if not _saw_website(pipeline):
                    self._say(
                        f"WARNING: no website seen yet in {self.profile.display_name}. If you are "
                        "already browsing, WinAd is not capturing that window: stop and check.",
                        "bold red",
                    )
            if now - last_beat >= self.heartbeat_every:
                try:
                    await conn.send("Browser.getVersion", timeout=10.0)
                except (CdpError, ConnectionError, TimeoutError):
                    return APP_EXITED if conn.closed.is_set() else HEARTBEAT_FAILED
                last_beat = self._clock()
            if now - last_health >= self.health_every:
                self._health(pipeline, writer)
                last_health = now
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(conn.closed.wait(), timeout=self.tick_every)

    def _health(self, pipeline: Pipeline, writer: StoreWriter) -> None:
        """A per-minute sample for soak tests: memory, backlog, open requests."""
        sample = {
            "t": round(time.time(), 1),
            "rss_mb": _rss_mb(),
            "queue": writer.queue.qsize(),
            "max_queue": writer.max_depth,
            "dropped": writer.dropped,
            "open_requests": pipeline.tracker.open_count,
            "live_targets": len(pipeline.sessions.live()),
            "records": pipeline.records,
        }
        pipeline.health.append(sample)
        if self.out is not None:
            self.out.line(
                "STA",
                "[winad]",
                f"{sample['rss_mb']} MB, queue {sample['queue']} (max {sample['max_queue']}), "
                f"dropped {sample['dropped']}, open requests {sample['open_requests']}, "
                f"targets {sample['live_targets']}, stored {sample['records']}",
                "dim",
            )

    def _say(self, message: str, style: str = "") -> None:
        if self.out is not None:
            self.out.text(message, style)


def _saw_website(pipeline: Pipeline) -> bool:
    """True if any page target, now or earlier in this run, is an http(s) page."""
    urls = [t.url for t in pipeline.sessions.targets.values() if t.type == "page"]
    return any(url.startswith(("http://", "https://")) for url in urls)


def _end_process(proc: subprocess.Popen, timeout: float = 8.0) -> None:
    """Terminate a process WinAd launched, killing it if it doesn't exit in time."""
    proc.terminate()
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(3)


def _rss_mb() -> float | None:
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / 2**20, 1)
    except Exception:  # pragma: no cover - psutil missing or access denied
        return None


def _uncancel() -> None:
    """Clear a Ctrl+C cancellation so the session can still be written out cleanly."""
    task = asyncio.current_task()
    if task is not None:
        task.uncancel()
