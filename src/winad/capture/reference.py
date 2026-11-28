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
    # Chromium reuses renderer request IDs ("<renderer>.<counter>") once a renderer is gone,
    # so a requestWillBeSent without redirectResponse always starts a new request.
    current: dict[str, int] = {}  # requestId -> index of its latest request
    outcome: dict[int, str] = {}  # request index -> "finished" / "failed" (first one wins)
    seen_network: set[str] = set()
    by_type: Counter[str] = Counter()
    requests = hops = redirects = websockets = late_terminal = 0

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
            if p.get("redirectResponse") and rid in current:
                redirects += 1
            else:
                current[rid] = requests
                requests += 1
                by_type[session_type.get(m.session_id or "", "browser")] += 1
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            index = current.get(rid)
            if index is None:
                continue
            # The first terminal event decides. A failed iframe navigation (e.g. DNS error)
            # is followed by loadingFinished for Chromium's error page in the child target.
            if index in outcome:
                late_terminal += 1
            else:
                outcome[index] = "finished" if method == "Network.loadingFinished" else "failed"
        elif method == "Network.webSocketCreated":
            websockets += 1

    finished = sum(1 for o in outcome.values() if o == "finished")
    failed = len(outcome) - finished
    return {
        "requests": requests,
        "hops": hops,
        "redirects": redirects,
        "finished": finished,
        "failed": failed,
        "open": requests - finished - failed,
        "websockets": websockets,
        "requests_by_target_type": dict(sorted(by_type.items())),
        "late_terminal_events": late_terminal,
        "reused_request_ids": requests - len(current),
        # Network events for requests whose requestWillBeSent we never saw (or that weren't
        # web requests, e.g. file:// scripts loaded before we attached).
        "other_request_ids": len(seen_network - current.keys()),
    }
