"""Records produced by the collectors and written to the store.

Plain dataclasses: each is built up while events arrive and handed to a sink once complete
(insert-only: a record is never updated after it is emitted).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Outcomes
FINISHED = "finished"
FAILED = "failed"
REDIRECTED = "redirected"
INCOMPLETE = "incomplete"  # still open when its target detached or the session ended
WS_CLOSED = "closed"
WS_OPEN = "open"  # a WebSocket still connected when the session ended


@dataclass
class RequestRecord:
    """One HTTP request hop (each redirect is its own record), or one WebSocket."""

    request_id: str
    seq: int  # unique per request_id within a run (request IDs can be reused)
    hop: int  # position in the redirect chain, 0 = original request
    session_id: str | None  # session that reported the request (its target made it)
    kind: str = "http"  # "http" or "websocket"
    url: str = ""
    method: str = ""
    resource_type: str | None = None
    frame_id: str | None = None
    loader_id: str | None = None
    document_url: str | None = None
    initiator: dict[str, Any] | None = None
    vendor: str | None = None
    category: str | None = None
    partial: bool = False  # we never saw the request itself (attached after it started)
    # Made from the app's ad page or a target beneath it (see Profile.ad_pages)
    ad_context: bool = False

    # timing: wall clock (epoch seconds) plus Chromium's monotonic timestamps
    wall_time: float | None = None
    start_ts: float | None = None
    response_ts: float | None = None
    end_ts: float | None = None
    timing: dict[str, Any] | None = None

    # request
    request_headers: dict[str, Any] | None = None
    request_headers_raw: dict[str, Any] | None = None  # from ExtraInfo: as sent, with cookies
    request_extra: dict[str, Any] | None = None  # rest of requestWillBeSentExtraInfo
    has_post_data: bool = False
    post_data: str | None = None  # inline only; bodies.py fetches the rest

    # response
    response_session_id: str | None = None  # session that delivered the response/finish
    status: int | None = None
    status_text: str | None = None
    mime_type: str | None = None
    protocol: str | None = None
    remote_ip: str | None = None
    remote_port: int | None = None
    response_headers: dict[str, Any] | None = None
    response_headers_raw: dict[str, Any] | None = None  # from ExtraInfo: with set-cookie
    response_extra: dict[str, Any] | None = None  # rest of responseReceivedExtraInfo
    security: dict[str, Any] | None = None
    from_disk_cache: bool = False
    from_memory_cache: bool = False
    from_service_worker: bool = False
    from_prefetch_cache: bool = False
    expects_extra_info: bool = False

    # outcome
    outcome: str | None = None
    encoded_data_length: int | None = None
    data_length: int = 0  # decoded bytes, summed from dataReceived
    error_text: str | None = None
    canceled: bool = False
    blocked_reason: str | None = None
    cors_error: dict[str, Any] | None = None
    redirect_url: str | None = None  # where this hop redirected to

    # WebSocket only
    frames_sent: int = 0
    frames_received: int = 0
    frame_bytes: int = 0

    # bodies (filled by bodies.py; see BodyRecord)
    bodies: list[BodyRecord] = field(default_factory=list)

    @property
    def is_ad(self) -> bool:
        return self.category is not None


@dataclass
class BodyRecord:
    direction: str  # "request" or "response"
    mime_type: str | None
    size: int  # original size in bytes
    sha256: str | None
    data: bytes | None  # None when only metadata is kept (images, fonts, media)
    truncated: bool = False
    base64: bool = False  # the browser sent it base64-encoded (binary)
    error: str | None = None  # why it couldn't be fetched
    # Stored once in the content-addressed blobs table (creatives), not inline in bodies
    to_blob: bool = False


@dataclass
class FrameRecord:
    """A WebSocket frame on a tracked (ad-classified) socket."""

    request_id: str
    session_id: str | None
    direction: str  # "sent" or "received"
    ts: float
    opcode: int | None
    size: int
    payload: str
    truncated: bool = False


@dataclass
class ConsoleRecord:
    """A console message, uncaught exception or browser log entry, as DevTools shows them."""

    kind: str  # "console", "exception" or "log"
    level: str  # console type (log, warning, error, ...) or log level
    text: str
    session_id: str | None
    wall_time: float | None  # epoch seconds
    source: str | None = None  # log source (network, security, ...) or "console-api"
    url: str | None = None
    line: int | None = None
    column: int | None = None
    stack: list[dict[str, Any]] | None = None
    network_request_id: str | None = None  # Log entries about a request link to it
    truncated: bool = False


@dataclass
class AdEventRecord:
    """An event from an ad library in the page (Prebid, GPT), sent by the injected hooks."""

    library: str  # "prebid" or "gpt"
    type: str  # the library's event name: bidResponse, noBid, slotRenderEnded, ...
    session_id: str | None
    wall_time: float | None
    library_version: str | None = None
    instance: str | None = None  # Prebid global name (sites rename pbjs)
    auction_id: str | None = None
    ad_unit: str | None = None
    bidder: str | None = None  # Prebid bidder code as the page has it
    vendor: str | None = None  # bidder code mapped to a rules vendor name
    cpm: float | None = None
    currency: str | None = None
    size: str | None = None  # "300x250"
    media_type: str | None = None  # banner, video, native
    source: str | None = None  # Prebid: client or s2s
    time_to_respond: float | None = None  # ms
    status: str | None = None  # e.g. GPT empty/filled, Prebid rejection reason
    payload: dict[str, Any] | None = None  # everything the hook sent, for detail views
