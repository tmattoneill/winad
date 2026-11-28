"""Phase 0 probe: can WinAd see the target app's ad traffic?

It launches the app with the debugging port, attaches to every page, webview, iframe and
worker before they run, prints ad requests and relevant console output live, detects which
ad libraries are on each page, records the raw CDP traffic, and ends with a verdict.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from winad.cdp.connection import CdpError
from winad.core.classifier import Classifier, Match

log = logging.getLogger(__name__)

# Applied at browser level and again inside every attached target, so iframes, webview
# guests and workers inside them are caught too. waitForDebuggerOnStart pauses each new
# target until we've enabled Network etc., so its first requests aren't missed.
AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}

# Top-level target types we attach to ourselves if auto-attach didn't pick them up.
TOP_LEVEL_TYPES = {"page", "webview", "service_worker", "shared_worker", "background_page", "other"}
# Types that have a DOM and support the Page domain and library detection.
PAGE_LIKE = {"page", "webview", "iframe", "background_page"}
# Target types that only print with --verbose (Medal's ads create 100+ of these per session).
QUIET_TYPES = {"iframe", "worker", "service_worker", "shared_worker"}

NETWORK_BUFFERS = {"maxTotalBufferSize": 100_000_000, "maxResourceBufferSize": 10_000_000}

AD_KEYWORDS = re.compile(
    r"prebid|pbjs|googletag|\bgpt\b|\bima\b|vast|id5|\bats\b|liveramp|rampid|uid2|\btcf\b|\bgpp\b|"
    r"\bbid|auction|aditude|outstream|instream",
    re.IGNORECASE,
)

# Runs inside each page/webview. Read-only: it inspects globals and never changes ad behaviour.
DETECT_JS = r"""
(() => {
  const r = { url: location.href };
  try {
    const names = Array.isArray(window._pbjsGlobals) ? window._pbjsGlobals
                : (window.pbjs ? ['pbjs'] : []);
    r.prebid = names.map((n) => {
      const p = window[n] || {};
      const out = { name: n, version: p.version || null, loaded: !!p.libLoaded };
      try { out.adUnits = (p.adUnits || []).length; } catch (e) {}
      try {
        out.bidders = [...new Set((p.adUnits || []).flatMap((u) => (u.bids || []).map((b) => b.bidder)))];
      } catch (e) {}
      try { out.eids = (p.getUserIdsAsEids ? p.getUserIdsAsEids() : []).map((e) => e.source); } catch (e) {}
      try {
        const c = p.getConfig ? p.getConfig() : {};
        const s2s = c.s2sConfig;
        out.s2s = Array.isArray(s2s) ? s2s.length > 0 : !!(s2s && Object.keys(s2s).length);
        out.bidderTimeout = c.bidderTimeout ?? null;
      } catch (e) {}
      return out;
    });
    const g = window.googletag;
    r.gpt = g && g.apiReady ? {
      version: g.getVersion ? g.getVersion() : null,
      slots: g.pubads ? g.pubads().getSlots().length : null,
    } : null;
    const ima = window.google && window.google.ima;
    r.ima = ima ? { version: ima.VERSION || null } : null;
    r.jwplayer = typeof window.jwplayer === 'function' ? { version: window.jwplayer.version || null } : null;
    r.tcf = typeof window.__tcfapi === 'function';
    r.gpp = typeof window.__gpp === 'function';
    r.idGlobals = { ats: !!window.ats, id5: !!(window.ID5 || window.id5), uid2: !!(window.__uid2 || window.UID2) };
    r.videoElements = document.querySelectorAll('video').length;
    r.iframes = document.querySelectorAll('iframe').length;
  } catch (e) {
    r.error = String(e);
  }
  return r;
})()
"""


class Connection(Protocol):
    """The parts of CdpConnection the probe uses (lets tests pass a fake)."""

    closed: asyncio.Event

    def on(self, method: str, handler: Any) -> None: ...
    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]: ...


class Output(Protocol):
    def line(self, tag: str, label: str, message: str, style: str = "") -> None: ...
    def text(self, message: str, style: str = "") -> None: ...


@dataclass
class TargetState:
    session_id: str
    target_id: str
    type: str
    url: str
    title: str
    attached_late: bool = False
    detached: bool = False
    detection: dict[str, Any] | None = None

    @property
    def label(self) -> str:
        if self.url.startswith("file:"):
            host = "app"  # the Electron app's own UI, loaded from disk
        else:
            host = urlsplit(self.url).hostname or self.url[:40] or self.title[:40]
        return f"[{self.type} {host}]".replace(" ]", "]")


@dataclass
class ProbeStats:
    requests_total: int = 0
    requests_by_target_type: Counter[str] = field(default_factory=Counter)
    ad_requests: Counter[str] = field(default_factory=Counter)  # "category / vendor" -> count
    ad_failures: Counter[str] = field(default_factory=Counter)
    unclassified_hosts: Counter[str] = field(default_factory=Counter)
    console_levels: Counter[str] = field(default_factory=Counter)
    exceptions: int = 0
    first_ad_request_s: float | None = None


class Probe:
    def __init__(
        self,
        conn: Connection,
        classifier: Classifier,
        out: Output,
        *,
        verbose: bool = False,
        all_console: bool = False,
        clock: Any = time.monotonic,
    ):
        self.conn = conn
        self.classifier = classifier
        self.out = out
        self.verbose = verbose
        self.all_console = all_console
        self._clock = clock
        self.t0 = clock()
        self.targets: dict[str, TargetState] = {}  # by session id
        self.attached_target_ids: set[str] = set()
        self.known_targets: dict[str, dict[str, Any]] = {}  # by target id
        self.requests: dict[tuple[str | None, str], tuple[str, Match]] = {}
        self.stats = ProbeStats()
        self._attaching: set[str] = set()
        self._background: set[asyncio.Task[Any]] = set()

    # -- setup ------------------------------------------------------------------------

    def register(self) -> None:
        on = self.conn.on
        on("Target.attachedToTarget", self.on_attached)
        on("Target.detachedFromTarget", self.on_detached)
        on("Target.targetCreated", self.on_target_created)
        on("Target.targetInfoChanged", self.on_target_info_changed)
        on("Network.requestWillBeSent", self.on_request)
        on("Network.responseReceived", self.on_response)
        on("Network.loadingFailed", self.on_loading_failed)
        on("Runtime.consoleAPICalled", self.on_console)
        on("Runtime.exceptionThrown", self.on_exception)
        on("Log.entryAdded", self.on_log_entry)

    async def start(self) -> None:
        await self.conn.send("Target.setDiscoverTargets", {"discover": True})
        await self.conn.send("Target.setAutoAttach", AUTO_ATTACH)
        result = await self.conn.send("Target.getTargets")
        for info in result.get("targetInfos", []):
            self.known_targets[info["targetId"]] = info
            if info.get("type") in TOP_LEVEL_TYPES:
                self._spawn(self._ensure_attached(info["targetId"], delay=1.5))

    def elapsed(self) -> float:
        return self._clock() - self.t0

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _ensure_attached(self, target_id: str, delay: float) -> None:
        """Attach to a target ourselves if auto-attach hasn't within `delay` seconds."""
        await asyncio.sleep(delay)
        if target_id in self.attached_target_ids or target_id in self._attaching:
            return
        info = self.known_targets.get(target_id)
        if info is None:
            return
        self._attaching.add(target_id)
        try:
            await self.conn.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
            # The resulting Target.attachedToTarget event carries no hint that we attached
            # manually, so mark it here.
            for state in self.targets.values():
                if state.target_id == target_id:
                    state.attached_late = True
        except CdpError as exc:
            log.debug("attachToTarget %s failed: %s", target_id, exc)
        finally:
            self._attaching.discard(target_id)

    # -- target events ----------------------------------------------------------------

    async def on_attached(self, params: dict[str, Any], parent_session: str | None) -> None:
        session_id = params["sessionId"]
        info = params["targetInfo"]
        target_id = info["targetId"]
        waiting = bool(params.get("waitingForDebugger"))
        if self._live_session_for(target_id) is not None:
            # Already attached through another path (e.g. a webview offered both at browser
            # level and by its host page). A second session would double-count everything,
            # so let the target run and drop the duplicate.
            if waiting:
                await self._try("Runtime.runIfWaitingForDebugger", {}, session_id)
            await self._try_browser("Target.detachFromTarget", {"sessionId": session_id})
            return
        late = target_id in self._attaching
        state = TargetState(
            session_id=session_id,
            target_id=target_id,
            type=info.get("type", "?"),
            url=info.get("url", ""),
            title=info.get("title", ""),
            attached_late=late,
        )
        self.targets[session_id] = state
        self.attached_target_ids.add(target_id)
        self.known_targets[target_id] = info
        # Ad creatives churn through dozens of short-lived iframes and workers; listing each
        # one buries the useful lines, so only pages (and anything attached late) print.
        if late or self.verbose or state.type not in QUIET_TYPES:
            note = "  (attached late: may have missed early requests)" if late else ""
            self.out.line(
                "ATT",
                state.label,
                f"{state.title or ''} {state.url}{note}".strip(),
                "yellow" if late else "cyan",
            )
        await self.setup_target(state, waiting=waiting)

    def _live_session_for(self, target_id: str) -> TargetState | None:
        for state in self.targets.values():
            if state.target_id == target_id and not state.detached:
                return state
        return None

    async def _try_browser(self, method: str, params: dict[str, Any]) -> dict | None:
        try:
            return await self.conn.send(method, params)
        except (CdpError, ConnectionError, TimeoutError) as exc:
            log.debug("%s: %s", method, exc)
            return None

    async def setup_target(self, state: TargetState, waiting: bool) -> None:
        """Enable the domains we need in a newly attached target, then let it run."""
        sid = state.session_id
        commands: list[tuple[str, dict[str, Any]]] = [
            ("Target.setAutoAttach", AUTO_ATTACH),
            ("Network.enable", NETWORK_BUFFERS),
            ("Runtime.enable", {}),
            ("Log.enable", {}),
        ]
        if state.type in PAGE_LIKE:
            commands.append(("Page.enable", {}))
        try:
            await asyncio.gather(*(self._try(m, p, sid) for m, p in commands))
        finally:
            # Always resume, even if something above failed, or the target stays frozen.
            if waiting:
                await self._try("Runtime.runIfWaitingForDebugger", {}, sid)

    async def _try(self, method: str, params: dict[str, Any], session_id: str) -> dict | None:
        """Send a command; some targets (e.g. workers) don't support every domain, so ignore that."""
        try:
            return await self.conn.send(method, params, session_id)
        except (CdpError, ConnectionError, TimeoutError) as exc:
            log.debug("%s in %s: %s", method, session_id, exc)
            return None

    def on_detached(self, params: dict[str, Any], _parent: str | None) -> None:
        state = self.targets.get(params.get("sessionId", ""))
        if state is None:
            return
        state.detached = True
        self.attached_target_ids.discard(state.target_id)
        if self.verbose or state.type not in QUIET_TYPES:
            self.out.line("DET", state.label, "detached", "dim")

    def on_target_created(self, params: dict[str, Any], _parent: str | None) -> None:
        info = params["targetInfo"]
        self.known_targets[info["targetId"]] = info
        if info.get("type") in TOP_LEVEL_TYPES:
            self._spawn(self._ensure_attached(info["targetId"], delay=1.5))

    def on_target_info_changed(self, params: dict[str, Any], _parent: str | None) -> None:
        info = params["targetInfo"]
        self.known_targets[info["targetId"]] = info
        for state in self.targets.values():
            if state.target_id == info["targetId"] and state.url != info.get("url", state.url):
                state.url = info.get("url", state.url)
                state.title = info.get("title", state.title)
                if self.verbose or state.type not in QUIET_TYPES:
                    self.out.line("NAV", state.label, state.url, "cyan")

    # -- network ----------------------------------------------------------------------

    def _target_label(self, session_id: str | None) -> str:
        state = self.targets.get(session_id or "")
        return state.label if state else "[browser]"

    def _target_type(self, session_id: str | None) -> str:
        state = self.targets.get(session_id or "")
        return state.type if state else "browser"

    def on_request(self, params: dict[str, Any], session_id: str | None) -> None:
        url = params.get("request", {}).get("url", "")
        if not url.startswith(("http:", "https:", "ws:", "wss:")):
            return
        self.stats.requests_total += 1
        self.stats.requests_by_target_type[self._target_type(session_id)] += 1
        match = self.classifier.classify(url)
        if match is None:
            host = urlsplit(url).hostname
            if host and not self.classifier.is_ignored(host):
                self.stats.unclassified_hosts[host] += 1
            return
        key = f"{match.category} / {match.vendor}"
        self.stats.ad_requests[key] += 1
        if self.stats.first_ad_request_s is None:
            self.stats.first_ad_request_s = self.elapsed()
        self.requests[(session_id, params["requestId"])] = (url, match)
        method = params.get("request", {}).get("method", "GET")
        redirect = " (redirect)" if params.get("redirectResponse") else ""
        self.out.line(
            "REQ",
            self._target_label(session_id),
            f"{method} {match.category}/{match.vendor}{redirect}  {url}",
            "green",
        )

    def on_response(self, params: dict[str, Any], session_id: str | None) -> None:
        entry = self.requests.get((session_id, params.get("requestId", "")))
        if entry is None:
            return
        status = params.get("response", {}).get("status", 0)
        if self.verbose or status >= 400:
            url, match = entry
            style = "red" if status >= 400 else "dim"
            self.out.line(
                "RSP", self._target_label(session_id), f"{status} {match.vendor}  {url}", style
            )

    def on_loading_failed(self, params: dict[str, Any], session_id: str | None) -> None:
        entry = self.requests.pop((session_id, params.get("requestId", "")), None)
        if entry is None:
            return
        url, match = entry
        reason = params.get("blockedReason") or params.get("errorText") or "failed"
        if params.get("canceled"):
            reason = f"canceled ({reason})"
        self.stats.ad_failures[f"{match.category} / {match.vendor}"] += 1
        self.out.line(
            "FAIL", self._target_label(session_id), f"{reason}  {match.vendor}  {url}", "red"
        )

    # -- console ----------------------------------------------------------------------

    def on_console(self, params: dict[str, Any], session_id: str | None) -> None:
        level = params.get("type", "log")
        self.stats.console_levels[level] += 1
        text = " ".join(_format_remote_object(a) for a in params.get("args", []))
        important = level in ("error", "warning", "assert")
        if self.all_console or important or AD_KEYWORDS.search(text):
            style = {"error": "red", "warning": "yellow", "assert": "red"}.get(level, "")
            self.out.line("CON", self._target_label(session_id), f"{level}: {text}", style)

    def on_exception(self, params: dict[str, Any], session_id: str | None) -> None:
        self.stats.exceptions += 1
        details = params.get("exceptionDetails", {})
        exc = details.get("exception", {})
        message = (exc.get("description") or details.get("text") or "exception").splitlines()[0]
        where = details.get("url", "")
        self.out.line("EXC", self._target_label(session_id), f"{message}  {where}".strip(), "red")

    def on_log_entry(self, params: dict[str, Any], session_id: str | None) -> None:
        entry = params.get("entry", {})
        level = entry.get("level", "info")
        if level in ("error", "warning") or self.all_console:
            text = (
                f"{entry.get('source', '')} {level}: {entry.get('text', '')} {entry.get('url', '')}"
            )
            self.out.line(
                "LOG",
                self._target_label(session_id),
                text.strip(),
                "red" if level == "error" else "yellow",
            )

    # -- library detection --------------------------------------------------------------

    async def detect_all(self, print_changes: bool = True) -> list[TargetState]:
        """Run DETECT_JS in every live page-like target; returns targets with results."""
        live = [s for s in self.targets.values() if s.type in PAGE_LIKE and not s.detached]
        await asyncio.gather(*(self._detect(s, print_changes) for s in live))
        return [s for s in live if s.detection is not None]

    async def _detect(self, state: TargetState, print_changes: bool) -> None:
        try:
            result = await self.conn.send(
                "Runtime.evaluate",
                {"expression": DETECT_JS, "returnByValue": True, "awaitPromise": False},
                state.session_id,
                timeout=5.0,
            )
        except (CdpError, ConnectionError, TimeoutError) as exc:
            log.debug("detection failed in %s: %s", state.label, exc)
            return
        value = result.get("result", {}).get("value")
        if not isinstance(value, dict):
            return
        previous = describe_detection(state.detection) if state.detection else ""
        state.detection = value
        # Compare the human summary, not the raw dict: counts like video elements change
        # constantly and would re-print the same libraries every check.
        summary = describe_detection(value)
        if print_changes and summary and summary != previous:
            self.out.line("LIB", state.label, summary, "magenta")

    async def detect_periodically(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            await self.detect_all(print_changes=True)

    # -- summary ------------------------------------------------------------------------

    def summary(self, browser_info: dict[str, Any]) -> dict[str, Any]:
        targets = list(self.targets.values())
        detections = [s for s in targets if s.detection]
        prebid = [
            (s, p)
            for s in detections
            for p in (s.detection or {}).get("prebid", [])
            if p.get("version")
        ]
        gpt = [s for s in detections if (s.detection or {}).get("gpt")]
        ima = [s for s in detections if (s.detection or {}).get("ima")]
        jw = [s for s in detections if (s.detection or {}).get("jwplayer")]
        # Where the ads actually live: any page-like target running Prebid or GPT.
        # (In Medal this is a medal.tv/ads/... page, not a <webview>.)
        ad_pages = [
            s
            for s in detections
            if (s.detection or {}).get("gpt") or (s.detection or {}).get("prebid")
        ]
        late = [s for s in targets if s.attached_late]
        st = self.stats
        return {
            "browser": browser_info.get("Browser"),
            "user_agent": browser_info.get("User-Agent"),
            "duration_s": round(self.elapsed(), 1),
            "targets": [
                {
                    "type": s.type,
                    "url": s.url,
                    "title": s.title,
                    "attached_late": s.attached_late,
                    "detection": s.detection,
                }
                for s in targets
            ],
            "targets_by_type": dict(Counter(s.type for s in targets)),
            "requests_total": st.requests_total,
            "requests_by_target_type": dict(st.requests_by_target_type),
            "ad_requests": dict(st.ad_requests.most_common()),
            "ad_failures": dict(st.ad_failures.most_common()),
            "top_unclassified_hosts": dict(st.unclassified_hosts.most_common(40)),
            "console_levels": dict(st.console_levels),
            "exceptions": st.exceptions,
            "first_ad_request_s": None
            if st.first_ad_request_s is None
            else round(st.first_ad_request_s, 2),
            "verdict": {
                "connected": True,
                "ad_pages": [{"target": s.label, "type": s.type, "url": s.url} for s in ad_pages],
                "prebid": [
                    {
                        "target": s.label,
                        **{k: p.get(k) for k in ("name", "version", "s2s", "bidders", "eids")},
                    }
                    for s, p in prebid
                ],
                "gpt": [s.label for s in gpt],
                "ima": [s.label for s in ima],
                "jwplayer": [s.label for s in jw],
                "ad_requests": sum(st.ad_requests.values()),
                "late_attaches": [s.label for s in late],
            },
        }


def describe_detection(d: dict[str, Any]) -> str:
    """One-line human summary of DETECT_JS output; empty if nothing ad-related was found."""
    parts = []
    for p in d.get("prebid") or []:
        bits = [f"Prebid {p.get('version') or '?'} ({p.get('name')})"]
        if p.get("adUnits") is not None:
            bits.append(f"{p['adUnits']} ad units")
        if p.get("bidders"):
            bits.append("bidders: " + ", ".join(p["bidders"]))
        if p.get("s2s") is not None:
            bits.append(f"s2s: {'yes' if p['s2s'] else 'no'}")
        if p.get("eids"):
            bits.append("eids: " + ", ".join(p["eids"]))
        parts.append("; ".join(bits))
    if d.get("gpt"):
        parts.append(f"GPT {d['gpt'].get('version') or ''} ({d['gpt'].get('slots')} slots)".strip())
    if d.get("ima"):
        parts.append(f"IMA {d['ima'].get('version') or ''}".strip())
    if d.get("jwplayer"):
        parts.append(f"JW Player {d['jwplayer'].get('version') or ''}".strip())
    flags = [name for name in ("tcf", "gpp") if d.get(name)]
    flags += [name for name, present in (d.get("idGlobals") or {}).items() if present]
    if flags and parts:
        parts.append("also: " + ", ".join(flags))
    elif flags:
        parts.append("ad-related globals: " + ", ".join(flags))
    return " | ".join(parts)


def _format_remote_object(obj: dict[str, Any]) -> str:
    if "value" in obj:
        value = obj["value"]
        return value if isinstance(value, str) else json.dumps(value)[:300]
    return str(obj.get("description") or obj.get("unserializableValue") or obj.get("type", ""))


def new_run_dir(base: Path) -> Path:
    run = base / "probe" / datetime.now().strftime("%Y%m%d-%H%M%S")
    run.mkdir(parents=True, exist_ok=True)
    return run


def print_verdict(out: Output, summary: dict[str, Any], run_dir: Path) -> None:
    v = summary["verdict"]
    out.text("")
    out.text("=== Probe summary ===", "bold")
    out.text(f"Browser: {summary.get('browser')}   duration: {summary['duration_s']}s")
    ok = "bold green"
    no = "bold red"
    warn = "bold yellow"
    out.text("OK   Connected to DevTools", ok)
    counts = ", ".join(f"{n} {t}" for t, n in sorted(summary.get("targets_by_type", {}).items()))
    out.text(f"OK   Targets attached: {counts or 'none'}", ok)
    if v["ad_pages"]:
        for page in v["ad_pages"]:
            out.text(f"OK   Ads run in {page['type']}: {page['url']}", ok)
    else:
        out.text("NO   No page with Prebid or GPT found (try a longer run)", no)
    if v["prebid"]:
        for p in v["prebid"]:
            out.text(
                f"OK   Prebid {p['version']} ({p['name']}) in {p['target']}; s2s: {p.get('s2s')}; "
                f"bidders: {', '.join(p.get('bidders') or []) or '?'}; "
                f"eids: {', '.join(p.get('eids') or []) or 'none yet'}",
                ok,
            )
    else:
        out.text("--   Prebid not detected (may load later; try a longer run)", warn)
    out.text(
        f"{'OK  ' if v['gpt'] else '--  '} GPT: {', '.join(v['gpt']) or 'not detected'}",
        ok if v["gpt"] else warn,
    )
    players = [f"IMA in {t}" for t in v["ima"]] + [
        f"JW Player in {t}" for t in v.get("jwplayer", [])
    ]
    out.text(
        f"{'OK  ' if players else '--  '} Video player: "
        + (", ".join(players) or "none seen (often loads only when a video ad plays)"),
        ok if players else warn,
    )
    first = summary.get("first_ad_request_s")
    out.text(
        f"{'OK  ' if v['ad_requests'] else 'NO  '} Ad requests captured: {v['ad_requests']}"
        + (f" (first at +{first}s)" if first is not None else ""),
        ok if v["ad_requests"] else no,
    )
    if v["late_attaches"]:
        out.text(
            f"WARN Attached late (may have missed early requests): {', '.join(v['late_attaches'])}",
            warn,
        )
    if summary["ad_requests"]:
        out.text("")
        out.text("Ad requests by category / vendor:", "bold")
        for key, count in summary["ad_requests"].items():
            out.text(f"  {count:>5}  {key}")
    if summary["top_unclassified_hosts"]:
        out.text("")
        out.text("Most common unclassified hosts (candidates for rules.yaml):", "bold")
        for host, count in list(summary["top_unclassified_hosts"].items())[:20]:
            out.text(f"  {count:>5}  {host}")
    out.text("")
    out.text(f"Saved to {run_dir}", "bold")
    out.text("  summary.json  - this summary plus per-target detection details")
    out.text("  cdp.jsonl     - raw CDP messages (becomes a test fixture; contains cookies/IDs)")


@contextlib.contextmanager
def write_summary(run_dir: Path):
    """Yields a dict to fill; writes it to summary.json on exit, even after errors."""
    data: dict[str, Any] = {}
    try:
        yield data
    finally:
        if data:
            (run_dir / "summary.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
