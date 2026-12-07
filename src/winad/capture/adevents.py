"""Ad library events from the injected hooks (`hooks/adhooks.js`), via Runtime.bindingCalled.

The hooks send one JSON object per Prebid or GPT event through the `__winad` binding. This
collector turns them into `AdEventRecord`s: the columns the checks filter on (bidder, CPM,
size, ad unit, auction) plus the full payload for detail views.

An event over the size cap is cut down and kept, marked `truncated`. A payload that cannot be
kept (still too big, or not valid JSON) is stored as a `winad` `hookDropped` stub, so the loss
shows in the capture and in the live output.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from winad.capture.records import AdEventRecord
from winad.cdp.sessions import Connection
from winad.core.classifier import Classifier
from winad.paths import read_packaged_text

log = logging.getLogger(__name__)

BINDING = "__winad"
# A size guard for the store. The DevTools socket takes any size (max_size=None), so nothing
# on the wire needs it. An event over it is cut down and kept; only one that still will not
# fit becomes a stub.
PAYLOAD_CAP = 64 * 1024
PARSE_CAP = 4 * 1024 * 1024  # past this an event is not even parsed
BULKY_FIELD = 4096  # a field of `data` this big is worth cutting when its event is over the cap
KEPT_ITEMS = 20  # of a list cut down to fit

# For a stub, the readable start of an event says what it was. The hook writes `type` and
# `lib` before `data`, `auctionId` first in `data`, and `t` last.
_LIB = re.compile(r'"lib"\s*:\s*"([^"\\]{1,40})"')
_TYPE = re.compile(r'"type"\s*:\s*"([^"\\]{1,40})"')
_AUCTION_ID = re.compile(r'"auctionId"\s*:\s*"([^"\\]{1,200})"')
_TIME = re.compile(r'"t"\s*:\s*(\d+(?:\.\d+)?)\s*}\s*$')

AdEventSink = Callable[[AdEventRecord], None]


def hook_source() -> str:
    return read_packaged_text("hooks", "adhooks.js")


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _first_match(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found else None


def _is_bidder_copy(key: str, keys: dict[str, Any]) -> bool:
    """True for hb_pb_ttd when hb_pb is also a key. With enableSendAllBids Prebid adds a copy
    of every targeting key for each bidder, so a key that extends another one is such a copy."""
    return any(key[:i] in keys for i, char in enumerate(key) if char == "_" and i > 0)


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")))


class AdEventCollector:
    def __init__(
        self,
        conn: Connection,
        classifier: Classifier,
        clock: Callable[[], float] = time.time,
    ):
        self.conn = conn
        self.classifier = classifier
        self._clock = clock
        self.sinks: list[AdEventSink] = []
        self.counters: Counter[str] = Counter()

    def register(self) -> None:
        self.conn.on("Runtime.bindingCalled", self.on_binding)

    def on_binding(self, p: dict[str, Any], session_id: str | None) -> None:
        if p.get("name") != BINDING:
            return
        raw = p.get("payload") or ""
        size = len(raw)
        if size > PARSE_CAP:
            self.counters["oversized"] += 1
            self._emit(self._stub(raw, "oversized", session_id))
            return
        try:
            event = json.loads(raw)
        except (ValueError, RecursionError):  # the page can call the binding too
            self.counters["bad_json"] += 1
            self._emit(self._stub(raw, "bad_json", session_id))
            return
        if not isinstance(event, dict) or not event.get("type"):
            self.counters["bad_event"] += 1
            self._emit(self._stub(raw, "bad_event", session_id))
            return
        if size > PAYLOAD_CAP:
            if not self._cut_to_fit(event, size):
                self.counters["oversized"] += 1
                self._emit(self._stub(raw, "oversized", session_id))
                return
            self.counters["truncated"] += 1
        self._emit(self.to_record(event, session_id))

    def _emit(self, record: AdEventRecord) -> None:
        self.counters[f"{record.library}_{record.type}"] += 1
        for sink in self.sinks:
            sink(record)

    def _cut_to_fit(self, event: dict[str, Any], original_bytes: int) -> bool:
        """Cut the bulky part of an oversized event, in place, and mark it truncated.

        Returns False if it still does not fit. The cut keeps what the analysis reads: for
        auctionEnd that is the ad unit codes and, per unit, the winner's targeting keys. Only
        the per-bidder copies of those keys go (25 bidders on 10 units is most of 64 KB).
        Any other large field of `data` is emptied or shortened, keeping its type so that
        code which loops over it still works.
        """
        data = event.get("data")
        if not isinstance(data, dict):
            return False
        fields: list[str] = []
        keys_dropped = 0
        targeting = data.get("targeting")
        if isinstance(targeting, dict):
            for unit in targeting.values():
                if isinstance(unit, dict):
                    copies = [key for key in unit if _is_bidder_copy(key, unit)]
                    for key in copies:
                        del unit[key]
                    keys_dropped += len(copies)
            if keys_dropped:
                fields.append("data.targeting")
        if _json_size(event) > PAYLOAD_CAP:
            by_size = sorted(((_json_size(v), k) for k, v in data.items()), reverse=True)
            for field_size, key in by_size:
                if field_size < BULKY_FIELD or _json_size(event) <= PAYLOAD_CAP:
                    break
                value = data[key]
                if isinstance(value, list):
                    data[key] = value[:KEPT_ITEMS]
                elif isinstance(value, dict):
                    data[key] = {}
                elif isinstance(value, str):
                    data[key] = value[:BULKY_FIELD]
                else:
                    continue
                fields.append(f"data.{key}")
        event["truncated"] = {
            "original_bytes": original_bytes,
            "limit_bytes": PAYLOAD_CAP,
            "fields": fields,
            "keys_dropped": keys_dropped,
        }
        return _json_size(event) <= PAYLOAD_CAP

    def _stub(self, raw: str, reason: str, session_id: str | None) -> AdEventRecord:
        """A record for a payload that could not be kept, so the loss shows in the capture.

        It carries what is readable of the start of the payload: the library, the event type
        and the auction id. The record's own library is `winad`, so the analysis, which reads
        prebid and gpt events, never counts a stub as the event it stands for. The auction id
        column is set so a drop can be tied to its auction.
        """
        head = raw[:2048]
        auction_id = _first_match(_AUCTION_ID, head)
        sent_at = _TIME.search(raw[-80:])
        detail: dict[str, Any] = {
            "reason": reason,
            "bytes": len(raw),
            "lib": _first_match(_LIB, head),
            "type": _first_match(_TYPE, head),
            "auction_id": auction_id,
        }
        if reason != "oversized":
            detail["preview"] = raw[:120]  # the page can call the binding too: show who did
        return AdEventRecord(
            library="winad",
            type="hookDropped",
            session_id=session_id,
            wall_time=float(sent_at.group(1)) / 1000 if sent_at else self._clock(),
            auction_id=auction_id,
            payload={key: value for key, value in detail.items() if value is not None},
        )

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
