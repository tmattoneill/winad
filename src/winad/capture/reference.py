"""Reference counts from a raw recording, computed the simplest possible way.

This is deliberately independent of the network tracker: it is what the tracker's output is
checked against (in tests and by `winad verify`). Keep it naive; if the two disagree, the
recording is the truth.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from winad.cdp.recording import RecordedMessage

WEB_SCHEMES = ("http:", "https:", "ws:", "wss:")


def reference_counts(messages: Iterable[RecordedMessage]) -> dict[str, Any]:
    session_type: dict[str, str] = {}
    requests: set[str] = set()
    finished: set[str] = set()
    failed: set[str] = set()
    seen_network: set[str] = set()
    by_type: Counter[str] = Counter()
    hops = redirects = websockets = late_terminal = 0

    for m in messages:
        if not m.is_event:
            continue
        method, p = m.method, m.params
        if method == "Target.attachedToTarget":
            session_type[p["sessionId"]] = p["targetInfo"].get("type", "?")
            continue
        if not method or not method.startswith("Network."):
            continue
        rid = p.get("requestId")
        if rid is None:
            continue
        seen_network.add(rid)
        if method == "Network.requestWillBeSent":
            if not p.get("request", {}).get("url", "").startswith(WEB_SCHEMES):
                continue
            hops += 1
            if p.get("redirectResponse"):
                redirects += 1
            if rid not in requests:
                requests.add(rid)
                by_type[session_type.get(m.session_id or "", "browser")] += 1
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            # The first terminal event decides. A failed iframe navigation (e.g. DNS error)
            # is followed by loadingFinished for Chromium's error page in the child target.
            if rid in finished or rid in failed:
                late_terminal += 1
            elif method == "Network.loadingFinished":
                finished.add(rid)
            else:
                failed.add(rid)
        elif method == "Network.webSocketCreated":
            websockets += 1

    return {
        "requests": len(requests),
        "hops": hops,
        "redirects": redirects,
        "finished": len(finished & requests),
        "failed": len(failed & requests),
        "open": len(requests - finished - failed),
        "websockets": websockets,
        "requests_by_target_type": dict(sorted(by_type.items())),
        "late_terminal_events": late_terminal,
        # Network events for requests whose requestWillBeSent we never saw (or that weren't
        # web requests, e.g. file:// scripts loaded before we attached).
        "other_request_ids": len(seen_network - requests),
    }
