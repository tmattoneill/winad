"""Attach to every target in the app, before it runs, and keep a registry of them.

One browser-level websocket in flattened mode sees every page, webview, iframe and worker.
Auto-attach with waitForDebuggerOnStart pauses each new target until we have enabled the
domains we need, so its first request is never missed. Each attached target gets auto-attach
too, so out-of-process iframes and workers inside it are caught recursively.

The setup commands and the final Runtime.runIfWaitingForDebugger are posted back to back
without waiting for replies. Chromium processes them in order, so the domains are on before
the target runs. Waiting for each reply first does not work: for a new page Chromium answers
the enable commands only after the target resumes, so the target sat paused for the full
30 s command timeout (seen on Medal's ad page in every Phase 0 recording).
"""

from __future__ import annotations

import asyncio
import logging
import statistics
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from winad.cdp.connection import CdpError

log = logging.getLogger(__name__)

# Applied at browser level and again inside every attached target.
AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}

# Top-level target types we attach to ourselves if auto-attach didn't pick them up.
TOP_LEVEL_TYPES = {"page", "webview", "service_worker", "shared_worker", "background_page", "other"}
# Types that have a DOM and support the Page domain.
PAGE_LIKE = {"page", "webview", "iframe", "background_page"}

# Large buffers so response bodies are still there when we ask for them.
NETWORK_BUFFERS = {"maxTotalBufferSize": 100_000_000, "maxResourceBufferSize": 10_000_000}

RESUME = "Runtime.runIfWaitingForDebugger"


class Connection(Protocol):
    """The parts of CdpConnection the session manager uses (lets tests pass a fake)."""

    closed: asyncio.Event

    def on(self, method: str, handler: Any) -> None: ...
    def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> asyncio.Future[dict[str, Any]]: ...
    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]: ...


@dataclass
class TargetState:
    session_id: str
    target_id: str
    type: str
    url: str
    title: str
    parent_session: str | None = None
    attached_late: bool = False
    detached: bool = False
    waiting: bool = False
    attached_at: float = 0.0  # session manager clock (monotonic seconds)
    detached_at: float | None = None
    paused_ms: float | None = None  # attach -> resume acknowledged; None if never paused
    setup_errors: list[str] = field(default_factory=list)
    detection: dict[str, Any] | None = None

    @property
    def label(self) -> str:
        if self.url.startswith("file:"):
            host = "app"  # the Electron app's own UI, loaded from disk
        else:
            host = urlsplit(self.url).hostname or self.url[:40] or self.title[:40]
        return f"[{self.type} {host}]".replace(" ]", "]")


class TargetListener:
    """Receives target lifecycle events. Override the methods you need."""

    def target_attached(self, state: TargetState) -> None:
        return None

    def target_detached(self, state: TargetState) -> None:
        return None

    def target_changed(self, state: TargetState, old_url: str) -> None:
        return None


SetupCommands = Callable[[TargetState], list[tuple[str, dict[str, Any]]]]


def default_setup(state: TargetState) -> list[tuple[str, dict[str, Any]]]:
    """Domains enabled in every attached target, in order, before it resumes."""
    commands: list[tuple[str, dict[str, Any]]] = [
        ("Target.setAutoAttach", AUTO_ATTACH),
        ("Network.enable", NETWORK_BUFFERS),
        ("Runtime.enable", {}),
        ("Log.enable", {}),
    ]
    if state.type in PAGE_LIKE:
        commands.append(("Page.enable", {}))
    return commands


# Targets that get the ad hooks: the app's pages (Medal's ad page is one). Creative
# iframes are left alone; they number in the hundreds and don't run Prebid or GPT.
HOOK_TYPES = {"page", "webview"}


def setup_with_hooks(source: str, binding: str = "__winad") -> SetupCommands:
    """default_setup plus the read-only ad hooks: a binding for their events and the script,
    registered before the target resumes so it runs before the page's own scripts."""

    def setup(state: TargetState) -> list[tuple[str, dict[str, Any]]]:
        commands = default_setup(state)
        if state.type in HOOK_TYPES:
            commands += [
                ("Runtime.addBinding", {"name": binding}),
                (
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": source, "runImmediately": True},
                ),
            ]
        return commands

    return setup


class SessionManager:
    def __init__(
        self,
        conn: Connection,
        *,
        setup: SetupCommands = default_setup,
        clock: Callable[[], float] = time.monotonic,
        late_attach_delay: float = 1.5,
    ):
        self.conn = conn
        self.setup = setup
        self._clock = clock
        self.late_attach_delay = late_attach_delay
        self.targets: dict[str, TargetState] = {}  # by session id, including detached ones
        self.known_targets: dict[str, dict[str, Any]] = {}  # targetInfo by target id
        self.counters: Counter[str] = Counter()
        self._listeners: list[TargetListener] = []
        self._live_by_target: dict[str, TargetState] = {}
        self._attaching: set[str] = set()
        self._background: set[asyncio.Task[Any]] = set()

    # -- setup ------------------------------------------------------------------------

    def listen(self, listener: TargetListener) -> None:
        self._listeners.append(listener)

    def register(self) -> None:
        on = self.conn.on
        on("Target.attachedToTarget", self.on_attached)
        on("Target.detachedFromTarget", self.on_detached)
        on("Target.targetCreated", self.on_target_created)
        on("Target.targetInfoChanged", self.on_target_info_changed)

    async def start(self, timeout: float = 30.0) -> None:
        """Run the three start-up steps in order; the first failure raises. A caller that must
        go on past a failed step runs them one at a time (see `Pipeline.start`)."""
        await self.discover_targets(timeout)
        await self.auto_attach(timeout)
        await self.attach_existing(timeout)

    async def discover_targets(self, timeout: float = 30.0) -> None:
        """Ask for targetCreated events. Only the late-attach fallback needs them."""
        await self.conn.send("Target.setDiscoverTargets", {"discover": True}, timeout=timeout)

    async def auto_attach(self, timeout: float = 30.0) -> None:
        """Attach to every new target, paused until our setup is in. Without it, only
        targets we attach to ourselves are captured."""
        await self.conn.send("Target.setAutoAttach", AUTO_ATTACH, timeout=timeout)

    async def attach_existing(self, timeout: float = 30.0) -> None:
        """Attach to targets that exist already and that auto-attach did not pick up."""
        result = await self.conn.send("Target.getTargets", timeout=timeout)
        for info in result.get("targetInfos", []):
            self.known_targets[info["targetId"]] = info
            if info.get("type") in TOP_LEVEL_TYPES:
                self._spawn(self._ensure_attached(info["targetId"]))

    async def close(self) -> None:
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)

    # -- queries ----------------------------------------------------------------------

    def get(self, session_id: str | None) -> TargetState | None:
        return self.targets.get(session_id or "")

    def live(self) -> list[TargetState]:
        return list(self._live_by_target.values())

    def under_page(self, session_id: str | None, url_parts: tuple[str, ...]) -> bool:
        """True if this target, or any target above it, has a URL containing one of
        `url_parts` (e.g. Medal's ad page and every creative iframe beneath it)."""
        state = self.get(session_id)
        for _ in range(64):  # parent chains are short; guard against a cycle
            if state is None:
                return False
            if any(part in (state.url or "") for part in url_parts):
                return True
            state = self.get(state.parent_session)
        return False

    def pause_stats(self) -> dict[str, Any]:
        """How long targets sat paused waiting for us: the cost WinAd adds to the app."""
        paused = sorted(s.paused_ms for s in self.targets.values() if s.paused_ms is not None)
        if not paused:
            return {"count": 0}
        p95 = paused[min(len(paused) - 1, round(0.95 * (len(paused) - 1)))]
        return {
            "count": len(paused),
            "median_ms": round(statistics.median(paused), 1),
            "p95_ms": round(p95, 1),
            "max_ms": round(paused[-1], 1),
        }

    # -- target events ----------------------------------------------------------------

    def on_attached(self, params: dict[str, Any], parent_session: str | None) -> None:
        session_id = params["sessionId"]
        info = params["targetInfo"]
        target_id = info["targetId"]
        waiting = bool(params.get("waitingForDebugger"))
        if target_id in self._live_by_target:
            # Already attached through another path (e.g. offered both at browser level and
            # by its host page). A second session would double-count everything, so let
            # the target run and drop the duplicate.
            self.counters["duplicate_attach"] += 1
            if waiting:
                self._post(RESUME, {}, session_id)
            self._post("Target.detachFromTarget", {"sessionId": session_id}, None)
            return
        state = TargetState(
            session_id=session_id,
            target_id=target_id,
            type=info.get("type", "?"),
            url=info.get("url", ""),
            title=info.get("title", ""),
            parent_session=parent_session,
            attached_late=target_id in self._attaching,
            waiting=waiting,
            attached_at=self._clock(),
        )
        self.targets[session_id] = state
        self._live_by_target[target_id] = state
        self.known_targets[target_id] = info
        self.counters["attached"] += 1
        if state.attached_late:
            self.counters["attached_late"] += 1

        # Post everything back to back; never await between setup and resume.
        for method, cmd_params in self.setup(state):
            future = self._post(method, cmd_params, session_id)
            if future is not None:
                future.add_done_callback(self._setup_done(state, method))
        if waiting:
            future = self._post(RESUME, {}, session_id)
            if future is not None:
                future.add_done_callback(self._resume_done(state))

        for listener in self._listeners:
            _notify(listener.target_attached, state)

    def on_detached(self, params: dict[str, Any], _parent: str | None) -> None:
        state = self.targets.get(params.get("sessionId", ""))
        if state is None or state.detached:
            return
        state.detached = True
        state.detached_at = self._clock()
        if self._live_by_target.get(state.target_id) is state:
            del self._live_by_target[state.target_id]
        for listener in self._listeners:
            _notify(listener.target_detached, state)

    def on_target_created(self, params: dict[str, Any], _parent: str | None) -> None:
        info = params["targetInfo"]
        self.known_targets[info["targetId"]] = info
        if info.get("type") in TOP_LEVEL_TYPES:
            self._spawn(self._ensure_attached(info["targetId"]))

    def on_target_info_changed(self, params: dict[str, Any], _parent: str | None) -> None:
        info = params["targetInfo"]
        self.known_targets[info["targetId"]] = info
        state = self._live_by_target.get(info["targetId"])
        if state is None:
            return
        new_url = info.get("url", state.url)
        state.title = info.get("title", state.title)
        if new_url != state.url:
            old_url, state.url = state.url, new_url
            for listener in self._listeners:
                _notify(lambda s, old=old_url, fn=listener.target_changed: fn(s, old), state)

    # -- internals --------------------------------------------------------------------

    def _post(
        self, method: str, params: dict[str, Any], session_id: str | None
    ) -> asyncio.Future[dict[str, Any]] | None:
        try:
            future = self.conn.post(method, params, session_id)
        except ConnectionError as exc:
            log.debug("%s not sent: %s", method, exc)
            return None
        # Retrieve failures of fire-and-forget commands so asyncio doesn't warn about them.
        future.add_done_callback(_consume)
        return future

    def _setup_done(self, state: TargetState, method: str) -> Callable[[asyncio.Future], None]:
        def done(future: asyncio.Future) -> None:
            if future.cancelled():
                return
            exc = future.exception()
            if exc is not None:
                # Workers don't support every domain; record it and carry on.
                state.setup_errors.append(f"{method}: {getattr(exc, 'message', exc)}")
                log.debug("%s in %s: %s", method, state.label, exc)

        return done

    def _resume_done(self, state: TargetState) -> Callable[[asyncio.Future], None]:
        def done(future: asyncio.Future) -> None:
            if future.cancelled():
                return
            exc = future.exception()
            if exc is not None:
                state.setup_errors.append(f"{RESUME}: {getattr(exc, 'message', exc)}")
                self.counters["resume_failed"] += 1
                return
            state.paused_ms = (self._clock() - state.attached_at) * 1000

        return done

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _ensure_attached(self, target_id: str) -> None:
        """Attach to a target ourselves if auto-attach hasn't within the grace delay."""
        await asyncio.sleep(self.late_attach_delay)
        if target_id in self._live_by_target or target_id in self._attaching:
            return
        if target_id not in self.known_targets:
            return
        self._attaching.add(target_id)
        try:
            await self.conn.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
            # Normally Target.attachedToTarget arrives before this reply and on_attached
            # marks it late; this covers the reverse order.
            state = self._live_by_target.get(target_id)
            if state is not None and not state.attached_late:
                state.attached_late = True
                self.counters["attached_late"] += 1
        except (CdpError, ConnectionError, TimeoutError) as exc:
            log.debug("attachToTarget %s failed: %s", target_id, exc)
        finally:
            self._attaching.discard(target_id)


def _consume(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()


def _notify(callback: Callable[[TargetState], None], state: TargetState) -> None:
    try:
        callback(state)
    except Exception:
        log.exception("Target listener failed")
