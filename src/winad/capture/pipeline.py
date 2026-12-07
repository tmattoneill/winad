"""Everything attached to one DevTools connection (one app run), live or replayed.

Session manager + network tracker + body and console collectors, feeding the store writer
and (optionally) the live terminal output.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from winad.capture.adevents import AdEventCollector, hook_source
from winad.capture.bodies import BodyCollector
from winad.capture.bus import BusTargets, LiveBus
from winad.capture.console import ConsoleCollector
from winad.capture.network import NetworkTracker
from winad.capture.records import AdEventRecord, ConsoleRecord, RequestRecord
from winad.cdp.connection import CdpError
from winad.cdp.sessions import (
    Connection,
    SessionManager,
    TargetListener,
    TargetState,
    default_setup,
    setup_with_hooks,
)
from winad.core.classifier import Classifier
from winad.core.outcome import is_failed
from winad.storage.db import StoreWriter

# Target types that only print with --verbose (Medal's ads create 100+ of these per session).
QUIET_TYPES = {"iframe", "worker", "service_worker", "shared_worker"}

# How long each start-up try waits for the app. An essential step that stalls is tried again
# with the next, longer timeout: under x64 emulation a browser can go quiet for a while.
START_TIMEOUTS = (30.0, 90.0, 180.0)

# How long shutdown waits for body fetches already under way. A healthy fetch answers in
# milliseconds, but a busy app under x64 emulation can take a few seconds with 16 in flight.
# A fetch still waiting after this gets an error on its body, so a short wait costs a
# recorded gap, not a silent one.
BODY_DRAIN_TIMEOUT = 5.0
BODY_CUT_OFF = "capture ended before the body arrived"


class Output(Protocol):
    def line(self, tag: str, label: str, message: str, style: str = "") -> None: ...
    def text(self, message: str, style: str = "") -> None: ...


class Pipeline(TargetListener):
    def __init__(
        self,
        conn: Connection,
        classifier: Classifier,
        writer: StoreWriter | None,
        run_id: int,
        *,
        clock: Callable[[], float] = time.time,
        out: Output | None = None,
        verbose: bool = False,
        on_close: Callable[[], None] | None = None,
        ad_pages: tuple[str, ...] = (),
        hooks: bool = True,
        bus: LiveBus | None = None,
        full: bool = False,
        start_timeouts: tuple[float, ...] = START_TIMEOUTS,
        drain_timeout: float = BODY_DRAIN_TIMEOUT,
    ):
        self.writer = writer
        self.out = out
        self.start_timeouts = start_timeouts
        self.drain_timeout = drain_timeout
        self.startup_errors: list[str] = []  # start-up steps that failed; the run went on
        # Live UI (U2): an observer only; publishing never blocks and is a no-op unsubscribed.
        self.bus = bus
        # Called just before open requests are closed at run end. The capture session stops
        # the raw recording here, so the recording holds exactly what the pipeline saw.
        self.on_close = on_close
        self.run_id = run_id
        setup = setup_with_hooks(hook_source()) if hooks else default_setup
        self.sessions = SessionManager(conn, setup=setup, clock=clock)
        self.tracker = NetworkTracker(conn, classifier, clock=clock)
        self.bodies = BodyCollector(conn, self.tracker, full=full)
        self.console = ConsoleCollector(conn)
        self.ad_events = AdEventCollector(conn, classifier)
        if ad_pages:
            self.tracker.ad_context = lambda r: self._is_ad_context(r, ad_pages)
        self.records = 0
        self.console_records = 0
        self.ad_event_records = 0
        self.health: list[dict[str, Any]] = []  # per-minute samples from the capture session

        self.sessions.register()
        self.tracker.register()
        self.bodies.register()
        self.console.register()
        self.ad_events.register()
        self.sessions.listen(self.tracker)
        self.sessions.listen(self)
        self.tracker.record_sinks.append(self._on_record)
        self.tracker.frame_sinks.append(lambda f: self._submit("frame", f))
        self.console.sinks.append(self._on_console)
        self.ad_events.sinks.append(self._on_ad_event)
        self._last_bus_tick = 0.0
        if bus is not None:
            # Registered after the tracker, so the request is already open and classified.
            conn.on("Network.requestWillBeSent", self._on_request_start)
            self.sessions.listen(BusTargets(bus))
        self.live = LiveOutput(out, self.sessions, verbose) if out is not None else None
        if self.live is not None:
            self.sessions.listen(self.live)

    async def start(self) -> None:
        """Run the start-up steps. A step that times out or is refused while the socket is open
        is recorded and shown, never raised: ending the run would relaunch, and the relaunch
        closes the app. Only a closed socket raises (ConnectionError), and the caller ends
        the run on that.

        Auto-attach and attaching to existing targets are essential (without them little or
        nothing is captured), so they are tried again with longer timeouts. Target discovery
        only feeds the late-attach fallback, so it gets one try.
        """
        if self.bus is not None:
            self.bus.run("begin", self.run_id)
        await self._start_step("Target.setDiscoverTargets", self.sessions.discover_targets, False)
        await self._start_step("Target.setAutoAttach", self.sessions.auto_attach, True)
        await self._start_step("Target.getTargets", self.sessions.attach_existing, True)

    async def _start_step(
        self, name: str, step: Callable[[float], Awaitable[None]], essential: bool
    ) -> None:
        timeouts = self.start_timeouts if essential else self.start_timeouts[:1]
        for attempt, timeout in enumerate(timeouts):
            try:
                await step(timeout)
                return
            except CdpError as exc:
                # The app answered: asking again will not change that.
                self._start_failed(name, f"refused: {exc.message}", essential)
                return
            except TimeoutError:
                if self.sessions.conn.closed.is_set():
                    raise ConnectionError(f"DevTools closed during {name}") from None
                if attempt + 1 < len(timeouts):
                    self._tell(
                        f"{name} has not been answered in {timeout:g} s; trying again "
                        f"with {timeouts[attempt + 1]:g} s ...",
                        "yellow",
                    )
        self._start_failed(
            name, f"no answer in {', '.join(f'{t:g}' for t in timeouts)} s", essential
        )

    def _start_failed(self, name: str, why: str, essential: bool) -> None:
        self.startup_errors.append(f"{name}: {why}")
        if essential:
            self._tell(
                f"WARNING: {name} failed ({why}). The app is still running and WinAd is "
                "still connected, but the capture may be incomplete.",
                "bold red",
            )
        else:
            self._tell(f"{name} failed ({why}); carrying on without it.", "yellow")

    def _tell(self, message: str, style: str) -> None:
        if self.out is not None:
            self.out.text(message, style)

    def tick(self) -> None:
        self.tracker.tick()
        if self.bus is not None and time.time() - self._last_bus_tick >= 0.9:
            self._last_bus_tick = time.time()
            self.bus.tick(
                {
                    "run_id": self.run_id,
                    "records": self.records,
                    "console": self.console_records,
                    "ad_events": self.ad_event_records,
                    "open_requests": self.tracker.open_count,
                    "live_targets": len(self.sessions.live()),
                }
            )

    async def finish(self, reason: str, *, connected: bool) -> None:
        """Close out the run: wait briefly for body fetches, close open requests, write targets."""
        if connected:
            await self.bodies.drain(timeout=self.drain_timeout)
        # Whatever is still waiting (slow answers, or a closed socket) is marked, not dropped.
        self.bodies.abandon(BODY_CUT_OFF)
        if self.on_close is not None:
            self.on_close()
        self.tracker.close_all(reason)
        for state in self.sessions.live():
            self._submit("target", state)  # still attached when the run ended
        await self.sessions.close()
        if self.bus is not None:
            self.bus.run("end", self.run_id, reason)

    def _is_ad_context(self, record: RequestRecord, ad_pages: tuple[str, ...]) -> bool:
        # The target tree catches creative iframes; document_url and the URL itself catch
        # the ad page's own requests before its target reports the navigation.
        if self.sessions.under_page(record.session_id, ad_pages):
            return True
        return any(p in (record.document_url or "") or p in record.url for p in ad_pages)

    def stats(self) -> dict[str, Any]:
        targets = list(self.sessions.targets.values())
        return {
            "records": self.records,
            "console": self.console_records,
            "ad_events": self.ad_event_records,
            "targets": len(targets),
            "late_attaches": sum(1 for t in targets if t.attached_late),
            "pauses": self.sessions.pause_stats(),
            "sessions": dict(self.sessions.counters),
            "network": dict(self.tracker.counters),
            "non_web_requests": dict(self.tracker.non_web),
            "bodies": dict(self.bodies.counters),
            "console_levels": dict(self.console.counters),
            "ad_event_types": dict(self.ad_events.counters),
            "startup_errors": list(self.startup_errors),
            "health": self.health,
        }

    # -- sinks ------------------------------------------------------------------------

    def target_detached(self, state: TargetState) -> None:
        self._submit("target", state)

    def _on_record(self, record: RequestRecord) -> None:
        self.records += 1
        self._submit("request", record)
        if self.live is not None:
            self.live.request(record)
        if self.bus is not None:
            self.bus.request_done(record, self.run_id)

    def _on_console(self, record: ConsoleRecord) -> None:
        self.console_records += 1
        self._submit("console", record)
        if self.live is not None:
            self.live.console(record)
        if self.bus is not None:
            self.bus.console(record, self.run_id)

    def _on_ad_event(self, record: AdEventRecord) -> None:
        self.ad_event_records += 1
        self._submit("ad_event", record)
        if self.live is not None:
            self.live.ad_event(record)
        if self.bus is not None:
            self.bus.ad_event(record, self.run_id)

    def _on_request_start(self, p: dict[str, Any], session_id: str | None) -> None:
        """Live bus only: a request just started (in flight until its record is emitted)."""
        bus = self.bus
        if bus is None or not bus.active:
            return
        entry = self.tracker._open.get(p.get("requestId", ""))
        record = entry.current if entry is not None and entry.hops else None
        bus.request_started(record, self.run_id)

    def _submit(self, kind: str, record: Any) -> None:
        if self.writer is not None:
            self.writer.submit(kind, self.run_id, record)


class LiveOutput(TargetListener):
    """Terminal lines while capturing: pages, ad requests, failures and console errors."""

    def __init__(self, out: Output, sessions: SessionManager, verbose: bool = False):
        self.out = out
        self.sessions = sessions
        self.verbose = verbose

    def _label(self, session_id: str | None) -> str:
        state = self.sessions.get(session_id)
        return state.label if state else "[browser]"

    def target_attached(self, state: TargetState) -> None:
        if self.verbose or state.attached_late or state.type not in QUIET_TYPES:
            late = "  (attached late)" if state.attached_late else ""
            self.out.line("ATT", state.label, f"{state.url}{late}", "yellow" if late else "cyan")

    def target_detached(self, state: TargetState) -> None:
        if self.verbose or state.type not in QUIET_TYPES:
            self.out.line("DET", state.label, "detached", "dim")

    def target_changed(self, state: TargetState, old_url: str) -> None:
        if self.verbose or state.type not in QUIET_TYPES:
            self.out.line("NAV", state.label, state.url, "cyan")

    def request(self, r: RequestRecord) -> None:
        # core.outcome is the one definition of "failed": a cancelled request (Medal reloads its
        # ad page often) and a legal decline (451) are not failures.
        bad = is_failed(r.outcome, r.status, r.canceled)
        if not (r.is_ad or self.verbose):
            return
        what = f"{r.category}/{r.vendor}" if r.is_ad else (r.resource_type or "request")
        if bad and r.outcome == "failed":
            reason = r.blocked_reason or r.error_text or "failed"
            status = f" {r.status}" if r.status else ""
            self.out.line(
                "FAIL", self._label(r.session_id), f"{reason}{status}  {what}  {r.url}", "red"
            )
            return
        size = _size(r.encoded_data_length)
        ms = f"{(r.end_ts - r.start_ts) * 1000:.0f}ms" if r.start_ts and r.end_ts else ""
        body = " +body" if any(b.data is not None for b in r.bodies) else ""
        status = r.status if r.status is not None else ("canceled" if r.canceled else r.outcome)
        style = "red" if bad else ("green" if r.is_ad else "")
        self.out.line(
            "REQ",
            self._label(r.session_id),
            f"{status} {r.method} {what} {size} {ms}{body}  {r.url}".replace("  ", " ", 1),
            style,
        )

    def console(self, c: ConsoleRecord) -> None:
        if c.level in ("error", "warning") or c.kind == "exception" or self.verbose:
            tag = {"console": "CON", "exception": "EXC", "log": "LOG"}[c.kind]
            style = "red" if c.level == "error" else ("yellow" if c.level == "warning" else "")
            first = c.text.splitlines()[0] if c.text else ""
            self.out.line(tag, self._label(c.session_id), f"{c.level}: {first}", style)

    def ad_event(self, e: AdEventRecord) -> None:
        who = e.bidder or ""
        where = e.ad_unit or ""
        backfill = "  (earlier)" if (e.payload or {}).get("backfill") else ""
        cut = (e.payload or {}).get("truncated")
        if isinstance(cut, dict):  # set by AdEventCollector; a page can send any payload
            self.out.line(
                "HOOK",
                self._label(e.session_id),
                f"cut {e.library} {e.type} from {_size(cut.get('original_bytes'))} to fit "
                f"({', '.join(cut.get('fields') or [])})",
                "yellow",
            )
        if e.type == "bidResponse":
            cpm = f"{e.cpm:.2f} {e.currency or ''}".strip() if e.cpm is not None else "?"
            ttr = f"  {e.time_to_respond:.0f} ms" if e.time_to_respond is not None else ""
            media = f" {e.media_type}" if e.media_type and e.media_type != "banner" else ""
            msg = f"{who} {e.size or ''}{media} {cpm}{ttr}  {where}{backfill}"
            self.out.line("BID", self._label(e.session_id), msg, "green")
        elif e.type == "noBid" and self.verbose:
            self.out.line("NOBID", self._label(e.session_id), f"{who}  {where}{backfill}", "dim")
        elif e.type == "bidTimeout":
            self.out.line("TMOUT", self._label(e.session_id), f"{who}  {where}{backfill}", "yellow")
        elif e.type == "bidWon":
            cpm = f"{e.cpm:.2f}" if e.cpm is not None else "?"
            self.out.line("WIN", self._label(e.session_id), f"{who} {cpm}  {where}", "bold green")
        elif e.type == "adRenderFailed":
            msg = f"{who} {e.status or ''}  {where}"
            self.out.line("RFAIL", self._label(e.session_id), msg, "bold red")
        elif e.library == "gpt" and e.type == "slotRenderEnded":
            data = (e.payload or {}).get("data") or {}
            detail = (
                "empty"
                if e.status == "empty"
                else f"{data.get('size') or ''} line item {data.get('lineItemId')}"
            )
            self.out.line("GAM", self._label(e.session_id), f"{where}  {detail}", "cyan")
        elif e.type == "instance":
            self.out.line(
                "LIB",
                self._label(e.session_id),
                f"{e.library} {e.library_version or ''} {e.instance or ''}",
                "magenta",
            )
        elif e.library == "winad" and e.type == "hookError":
            msg = str((e.payload or {}).get("message"))
            self.out.line("HOOK", self._label(e.session_id), f"hook error: {msg}", "red")
        elif e.library == "winad" and e.type == "hookDropped":
            detail = e.payload or {}
            what = f"{detail.get('lib') or ''} {detail.get('type') or 'event'}".strip()
            msg = f"dropped {what} ({detail.get('reason')}, {_size(detail.get('bytes'))}); stub stored"
            self.out.line("HOOK", self._label(e.session_id), msg, "red")


def _size(n: int | None) -> str:
    if n is None:
        return ""
    return f"{n / 1024:.1f}KB" if n >= 1024 else f"{n}B"
