"""Ad library events from the injected hooks (`hooks/adhooks.js`), via Runtime.bindingCalled.

The hooks send one JSON object per Prebid or GPT event through the `__winad` binding. This
collector turns them into `AdEventRecord`s: the columns the checks filter on (bidder, CPM,
size, ad unit, auction) plus the full payload for detail views.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable
from typing import Any

from winad.capture.records import AdEventRecord
from winad.cdp.sessions import Connection
from winad.core.classifier import Classifier
from winad.paths import read_packaged_text

log = logging.getLogger(__name__)

BINDING = "__winad"
PAYLOAD_CAP = 64 * 1024  # a getAdserverTargeting snapshot is a few KB; anything bigger is odd

AdEventSink = Callable[[AdEventRecord], None]


def hook_source() -> str:
    return read_packaged_text("hooks", "adhooks.js")


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


class AdEventCollector:
    def __init__(self, conn: Connection, classifier: Classifier):
        self.conn = conn
        self.classifier = classifier
        self.sinks: list[AdEventSink] = []
        self.counters: Counter[str] = Counter()

    def register(self) -> None:
        self.conn.on("Runtime.bindingCalled", self.on_binding)

    def on_binding(self, p: dict[str, Any], session_id: str | None) -> None:
        if p.get("name") != BINDING:
            return
        raw = p.get("payload") or ""
        if len(raw) > PAYLOAD_CAP:
            self.counters["oversized"] += 1
            return
        try:
            event = json.loads(raw)
        except ValueError:
            self.counters["bad_json"] += 1
            return
        if not isinstance(event, dict) or not event.get("type"):
            self.counters["bad_event"] += 1
            return
        record = self.to_record(event, session_id)
        self.counters[f"{record.library}_{record.type}"] += 1
        for sink in self.sinks:
            sink(record)

    def to_record(self, event: dict[str, Any], session_id: str | None) -> AdEventRecord:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        assert isinstance(data, dict)
        t = _float(event.get("t"))
        bidder = _str(data.get("bidder"))
        record = AdEventRecord(
            library=str(event.get("lib") or "unknown"),
            type=str(event["type"]),
            session_id=session_id,
            wall_time=t / 1000 if t is not None else None,
            library_version=_str(event.get("version")),
            instance=_str(event.get("instance")),
            auction_id=_str(data.get("auctionId")),
            ad_unit=_str(data.get("adUnitCode") or data.get("adUnitPath")),
            bidder=bidder,
            vendor=self.classifier.vendor_for_code(bidder),
            cpm=_float(data.get("cpm")),
            currency=_str(data.get("currency")),
            size=_str(data.get("size")),
            media_type=_str(data.get("mediaType")),
            source=_str(data.get("source")),
            time_to_respond=_float(data.get("timeToRespond")),
            payload={k: v for k, v in event.items() if k not in ("lib", "type", "t")},
        )
        if record.library == "gpt" and record.type == "slotRenderEnded":
            record.status = "empty" if data.get("isEmpty") else "filled"
        elif record.type == "bidRejected":
            record.status = _str(data.get("rejectionReason"))
        elif record.type == "adRenderFailed":
            record.status = _str(data.get("reason"))
        if event.get("backfill"):
            self.counters["backfilled"] += 1
        return record
