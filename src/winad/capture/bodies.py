"""Fetch request and response bodies for ad traffic, the moment each request finishes.

Chromium keeps a response body only briefly (and drops it when its target goes away), so the
fetch is posted synchronously from the tracker's loadingFinished hook, on the session that
delivered the response. The request record is held until the fetch completes, so it is stored
with its body. Failures (evicted body, detached target, timeout) are recorded on the body.

Policy, for ad-classified requests and anything else the ad page (or a frame under it) loads:
- images: kept as creatives, once each, in the content-addressed blobs table; images under
  200 bytes are tracking pixels and only their size is recorded
- text (JSON, JavaScript, HTML, XML/VAST, playlists) from classified vendors: stored, capped at
  2 MB; from unclassified hosts only HTML documents (creative markup), JSON, and other text a
  page script fetches with XHR or fetch() (so a new bidder's bids survive until a rule names it)
- fonts and ad library scripts (Prebid, GPT): size, MIME and SHA-256 only
- media, or anything over the cap on the wire: not fetched; size and MIME only

With `full` (`winad capture --full`) every other HTTP response is kept too, up to FULL_CAP,
except video and audio. Ad images still go to the blobs table; everything else the policy above
would skip or only hash is stored as a plain body, so the app's own images never show up as
creatives.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
from collections import Counter, deque
from typing import Any

from winad.capture.network import NetworkTracker
from winad.capture.records import BodyRecord, RequestRecord
from winad.cdp.connection import CdpError
from winad.cdp.sessions import Connection
from winad.core.text import utf8_bytes

log = logging.getLogger(__name__)

STORE, HASH, SKIP, BLOB = "store", "hash", "skip", "blob"
DEFAULT_CAP = 2 * 1024 * 1024
FULL_CAP = 10 * 1024 * 1024  # Chromium's per-resource buffer (cdp.sessions.NETWORK_BUFFERS)
PIXEL_BYTES = 200  # images smaller than this are tracking pixels, not creatives

_TEXT_TYPES = (
    "application/json",
    "application/javascript",
    "application/x-javascript",
    "application/ecmascript",
    "application/xml",
    "application/x-www-form-urlencoded",
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/dash+xml",
)
_SCRIPTED_FETCH = ("XHR", "Fetch")  # CDP resource types of requests a page script makes
_FONT_TYPES = ("application/font", "application/x-font", "application/vnd.ms-fontobject")


def _worth_keeping_unclassified(mime: str, resource_type: str | None) -> bool:
    """Text from a host no rule names, seen under an ad page: keep what a bid could be in.

    A rule added later can then read bids from a new bidder out of the stored bodies. Scripts
    and stylesheets stay out (large, public, no bids), so ordinary page weight is not stored.
    """
    if resource_type == "Document":
        return True  # creative markup
    if mime == "application/json" or mime.endswith("+json"):
        return True
    return resource_type in _SCRIPTED_FETCH and "script" not in mime


def body_policy(
    mime_type: str | None,
    category: str | None,
    encoded_size: int | None,
    cap: int = DEFAULT_CAP,
    *,
    resource_type: str | None = None,
    decoded_size: int | None = None,
) -> str:
    """What to do with a response body. `category` None means an unclassified request from
    the ad page tree (classified-or-ad-context is decided by the caller)."""
    mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith(("video/", "audio/")) or (encoded_size or 0) > cap:
        return SKIP
    if mime.startswith("image/"):
        if decoded_size is not None and 0 < decoded_size < PIXEL_BYTES:
            return SKIP  # a tracking pixel
        return BLOB
    if mime.startswith("font/") or mime.startswith(_FONT_TYPES):
        return HASH
    is_text = mime.startswith("text/") or mime in _TEXT_TYPES or mime.endswith(("+json", "+xml"))
    if category is None:
        return STORE if is_text and _worth_keeping_unclassified(mime, resource_type) else SKIP
    if category == "ad_library" and "javascript" in mime:
        return HASH  # Prebid, GPT and the like: large, public, identified by hash
    return STORE if is_text else HASH


class BodyCollector:
    def __init__(
        self,
        conn: Connection,
        tracker: NetworkTracker,
        *,
        cap: int | None = None,
        max_concurrent: int = 16,
        timeout: float = 10.0,
        full: bool = False,
    ):
        self.conn = conn
        self.tracker = tracker
        self.full = full
        self.cap = cap if cap is not None else FULL_CAP if full else DEFAULT_CAP
        self.max_concurrent = max_concurrent
        self.timeout = timeout
        self.counters: Counter[str] = Counter()
        self._queue: deque[tuple[str, RequestRecord]] = deque()
        self._in_flight = 0
        # Running fetches and what each is for, so `abandon` can mark the right records.
        self._tasks: dict[asyncio.Task[Any], tuple[str, RequestRecord]] = {}

    def register(self) -> None:
        self.tracker.finished_hooks.append(self.on_finished)
        self.tracker.failed_hooks.append(self.on_failed)

    # -- hooks (synchronous, from the tracker) ----------------------------------------

    def _wanted(self, record: RequestRecord) -> bool:
        return record.kind == "http" and (self.full or record.is_ad or record.ad_context)

    def _policy(self, record: RequestRecord) -> str:
        policy = body_policy(
            record.mime_type,
            record.category,
            record.encoded_data_length,
            self.cap,
            resource_type=record.resource_type,
            decoded_size=record.data_length or None,
        )
        if not self.full or (policy == BLOB and (record.is_ad or record.ad_context)):
            return policy
        media = (record.mime_type or "").lower().startswith(("video/", "audio/"))
        return SKIP if media or (record.encoded_data_length or 0) > self.cap else STORE

    def on_finished(self, record: RequestRecord) -> None:
        if not self._wanted(record):
            return
        self._request_body(record)
        if (
            record.status in (204, 304)
            or record.encoded_data_length == 0
            and record.data_length == 0
        ):
            return
        policy = self._policy(record)
        if policy == SKIP:
            self.counters["response_skipped"] += 1
            record.bodies.append(
                BodyRecord(
                    "response", record.mime_type, record.encoded_data_length or 0, None, None
                )
            )
            return
        self._enqueue("response", record)

    def on_failed(self, record: RequestRecord) -> None:
        if self._wanted(record):
            self._request_body(record)

    def _request_body(self, record: RequestRecord) -> None:
        if record.post_data is not None:
            record.bodies.append(
                self._make("request", None, utf8_bytes(record.post_data), False, STORE)
            )
            self.counters["request_inline"] += 1
        elif record.has_post_data:
            self._enqueue("request", record)

    # -- fetching ---------------------------------------------------------------------

    def _enqueue(self, direction: str, record: RequestRecord) -> None:
        self.tracker.hold(record)
        self._queue.append((direction, record))
        self._pump()

    def _pump(self) -> None:
        while self._queue and self._in_flight < self.max_concurrent:
            direction, record = self._queue.popleft()
            self._in_flight += 1
            task = asyncio.ensure_future(self._fetch(direction, record))
            self._tasks[task] = (direction, record)
            task.add_done_callback(lambda done: self._tasks.pop(done, None))

    async def _fetch(self, direction: str, record: RequestRecord) -> None:
        if direction == "response":
            method, key, session = "Network.getResponseBody", "body", record.response_session_id
        else:
            method, key, session = "Network.getRequestPostData", "postData", record.session_id
        try:
            result = await asyncio.wait_for(
                self.conn.post(method, {"requestId": record.request_id}, session), self.timeout
            )
            if key not in result:
                raise CdpError(method, {"message": "no body in reply"})
            encoded = bool(result.get("base64Encoded"))
            raw = result[key]
            data = base64.b64decode(raw) if encoded else utf8_bytes(raw)
            mime = record.mime_type if direction == "response" else None
            # Same decision as before the fetch (size on the wire); a text body that is
            # larger once decoded is stored truncated, not dropped.
            policy = self._policy(record) if direction == "response" else STORE
            record.bodies.append(self._make(direction, mime, data, encoded, policy))
            self.counters[f"{direction}_{policy}"] += 1
        except (CdpError, ConnectionError, TimeoutError, binascii.Error) as exc:
            message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            if isinstance(exc, TimeoutError):
                message = f"timed out after {self.timeout:.0f}s"
            record.bodies.append(
                BodyRecord(direction, record.mime_type, 0, None, None, error=message)
            )
            self.counters[f"{direction}_error"] += 1
        except Exception as exc:
            # A bug here must not lose the body without trace: record why on the body.
            log.exception("Body fetch for %s failed", record.url)
            record.bodies.append(
                BodyRecord(
                    direction, record.mime_type, 0, None, None,
                    error=f"internal error: {type(exc).__name__}: {exc}",
                )
            )  # fmt: skip
            self.counters[f"{direction}_error"] += 1
        finally:
            self._in_flight -= 1
            self.tracker.release(record)
            self._pump()

    def _make(
        self, direction: str, mime: str | None, data: bytes, encoded: bool, policy: str
    ) -> BodyRecord:
        digest = hashlib.sha256(data).hexdigest()
        if policy == BLOB and len(data) <= self.cap:
            return BodyRecord(
                direction, mime, len(data), digest, data, base64=encoded, to_blob=True
            )
        if policy != STORE:
            return BodyRecord(direction, mime, len(data), digest, None, base64=encoded)
        truncated = len(data) > self.cap
        return BodyRecord(direction, mime, len(data), digest, data[: self.cap], truncated, encoded)

    def abandon(self, reason: str) -> None:
        """Give up on the fetches still waiting, at the end of a run.

        Each one's record gets a body carrying `reason` as its error, so a request cut off
        here never looks like an empty response. The fetches are cancelled, so a late answer
        cannot add a second body. Call it before the tracker closes its open requests.
        """
        waiting = list(self._queue)
        self._queue.clear()
        for task, fetch in self._tasks.items():
            if not task.done():  # a finished one only waits for its done callback
                task.cancel()
                waiting.append(fetch)
        for direction, record in waiting:
            record.bodies.append(
                BodyRecord(direction, record.mime_type, 0, None, None, error=reason)
            )
            self.counters[f"{direction}_error"] += 1

    async def drain(self, timeout: float = 5.0) -> None:
        """Wait for in-flight fetches (call before closing the tracker at session end)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while (self._tasks or self._queue) and asyncio.get_running_loop().time() < deadline:
            if self._tasks:
                await asyncio.wait(
                    set(self._tasks), timeout=max(0.0, deadline - asyncio.get_running_loop().time())
                )
            else:
                await asyncio.sleep(0)
