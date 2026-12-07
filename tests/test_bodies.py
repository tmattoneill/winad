import asyncio
import base64
import hashlib

import pytest
from fakes import FakeConn, settle

from winad.capture.bodies import BLOB, HASH, SKIP, STORE, BodyCollector, body_policy
from winad.capture.network import NetworkTracker
from winad.capture.records import RequestRecord
from winad.cdp.connection import CdpError
from winad.cdp.sessions import TargetState
from winad.core.classifier import Classifier
from winad.storage.codec import DEFAULT_CODEC, compress, decompress

GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"
PBS = "https://prebid-server.rubiconproject.com/openrtb2/auction"


@pytest.mark.parametrize(
    ("mime", "category", "size", "expected"),
    [
        ("application/json", "prebid_server", 1000, STORE),
        ("text/xml; charset=utf-8", "video", 1000, STORE),
        ("application/vnd.apple.mpegurl", "video", 1000, STORE),
        ("application/javascript", "ssp", 1000, STORE),
        ("application/javascript", "ad_library", 1000, HASH),
        ("image/gif", "identity", 43, BLOB),  # creative; pixels are judged by decoded size
        ("application/javascript", None, 1000, SKIP),  # unclassified ad-page script
        ("font/woff2", "ad_tech", 10, HASH),
        ("video/mp4", "video", 1000, SKIP),
        ("application/json", "ssp", 3 * 1024 * 1024, SKIP),
        ("application/octet-stream", "ssp", 10, HASH),
        (None, "ssp", 10, HASH),
    ],
)
def test_body_policy(mime, category, size, expected) -> None:
    assert body_policy(mime, category, size) == expected


class Harness:
    def __init__(self, respond=None, held=None, **kwargs) -> None:
        self.conn = FakeConn(respond=respond, held=held)
        self.tracker = NetworkTracker(self.conn, Classifier.load_default(), clock=lambda: 0.0)
        self.tracker.register()
        self.bodies = BodyCollector(self.conn, self.tracker, **kwargs)
        self.bodies.register()
        self.records: list[RequestRecord] = []
        self.tracker.record_sinks.append(self.records.append)

    def request(
        self,
        rid: str,
        url: str = GAM,
        session: str = "PAGE",
        post: str | None = None,
        has_post: bool = False,
    ) -> None:
        request = {"url": url, "method": "POST" if post or has_post else "GET", "headers": {}}
        if post is not None:
            request["postData"] = post
        if post is not None or has_post:
            request["hasPostData"] = True
        self.conn.emit(
            "Network.requestWillBeSent",
            {"requestId": rid, "request": request, "timestamp": 1.0},
            session,
        )

    def finish(
        self,
        rid: str,
        mime: str = "application/json",
        session: str = "FRAME",
        size: int = 100,
        status: int = 200,
    ) -> None:
        response = {"url": "x", "status": status, "headers": {}, "mimeType": mime}
        self.conn.emit(
            "Network.responseReceived",
            {"requestId": rid, "response": response, "hasExtraInfo": False},
            session,
        )
        self.conn.emit("Network.dataReceived", {"requestId": rid, "dataLength": size}, session)
        self.conn.emit(
            "Network.loadingFinished", {"requestId": rid, "encodedDataLength": size}, session
        )


def body_reply(text: str = '{"bid": 1}', b64: bool = False):
    def respond(method, params, session):
        if method == "Network.getResponseBody":
            return {
                "body": base64.b64encode(text.encode()).decode() if b64 else text,
                "base64Encoded": b64,
            }
        return None

    return respond


def test_ad_response_body_fetched_from_the_delivering_session_and_stored() -> None:
    async def scenario():
        h = Harness(respond=body_reply())
        h.request("1")
        h.finish("1", session="FRAME")
        await settle()
        return h

    h = asyncio.run(scenario())
    assert ("Network.getResponseBody", {"requestId": "1"}, "FRAME") in h.conn.sent
    [record] = h.records
    [body] = record.bodies
    assert body.direction == "response" and body.data == b'{"bid": 1}'
    assert body.size == 10 and body.sha256 == hashlib.sha256(b'{"bid": 1}').hexdigest()
    assert not body.truncated


def test_record_waits_for_its_body() -> None:
    async def scenario():
        h = Harness(held={"Network.getResponseBody"})
        h.request("1")
        h.finish("1")
        await settle()
        assert h.records == []
        h.conn.futures[-1].set_result({"body": "ok", "base64Encoded": False})
        await settle()
        return h

    h = asyncio.run(scenario())
    assert h.records[0].bodies[0].data == b"ok"


def test_images_are_kept_once_as_creatives_and_pixels_skipped() -> None:
    png = base64.b64encode(bytes.fromhex("89504e470d0a1a0a") + b"x" * 500).decode()

    async def scenario():
        h = Harness(respond=lambda m, p, s: {"body": png, "base64Encoded": True})
        h.request("1")
        h.finish("1", mime="image/png", size=508)
        h.request("2")
        h.finish("2", mime="image/gif", size=43)  # a tracking pixel: not fetched
        await settle()
        return h

    h = asyncio.run(scenario())
    by_id = {r.request_id: r for r in h.records}
    [creative] = by_id["1"].bodies
    assert (
        creative.to_blob
        and creative.data is not None
        and creative.data.startswith(bytes.fromhex("89504e47"))
    )
    assert creative.size == 508 and creative.sha256
    [pixel] = by_id["2"].bodies
    assert pixel.data is None and pixel.sha256 is None and not pixel.to_blob


def test_full_keeps_bodies_outside_ad_traffic() -> None:
    def record(mime: str, *, ad_context: bool = False) -> RequestRecord:
        r = RequestRecord(request_id="r", seq=0, hop=0, session_id="s")
        r.url, r.mime_type, r.ad_context = "https://api.app.example/x", mime, ad_context
        r.encoded_data_length = r.data_length = 5000
        return r

    normal, full = Harness().bodies, Harness(full=True).bodies
    assert not normal._wanted(record("application/json"))
    assert full._wanted(record("application/json"))
    assert full._policy(record("application/json")) == STORE
    assert full._policy(record("image/png")) == STORE  # not a blob: never listed as a creative
    assert full._policy(record("image/png", ad_context=True)) == BLOB
    assert full._policy(record("font/woff2")) == STORE
    assert full._policy(record("video/mp4")) == SKIP


def test_body_policy_for_unclassified_ad_page_requests() -> None:
    assert body_policy("text/html", None, 1000, resource_type="Document") == STORE
    assert body_policy("text/html", None, 1000, resource_type="Script") == SKIP
    assert body_policy("image/jpeg", None, 20_000, decoded_size=20_000) == BLOB
    assert body_policy("image/gif", None, 43, decoded_size=43) == SKIP


@pytest.mark.parametrize(
    ("mime", "resource_type", "expected"),
    [
        # A bidder no rule names yet: its bids must stay recoverable once a rule is added.
        ("application/json", "XHR", STORE),
        ("application/json; charset=utf-8", "Fetch", STORE),
        ("application/vnd.api+json", "Other", STORE),
        ("application/json", None, STORE),
        ("text/xml", "XHR", STORE),  # VAST fetched by script
        ("text/plain", "Fetch", STORE),
        # Code, styles and binary stay out: large, public and not a bid.
        ("application/javascript", "XHR", SKIP),
        ("text/javascript", "Fetch", SKIP),
        ("application/javascript", "Script", SKIP),
        ("text/css", "Stylesheet", SKIP),
        ("text/plain", "Script", SKIP),
        ("application/octet-stream", "XHR", SKIP),
        ("video/mp4", "XHR", SKIP),
    ],
)
def test_body_policy_keeps_json_and_xhr_from_unclassified_ad_page_hosts(
    mime: str, resource_type: str | None, expected: str
) -> None:
    assert body_policy(mime, None, 1000, resource_type=resource_type) == expected


def test_unclassified_json_over_the_cap_is_still_skipped() -> None:
    assert body_policy("application/json", None, 3 * 1024 * 1024, resource_type="XHR") == SKIP


def test_unclassified_xhr_json_is_stored_under_an_ad_page_and_ignored_elsewhere() -> None:
    async def scenario(under_ad_page: bool):
        h = Harness(respond=body_reply('{"seatbid": []}'))
        if under_ad_page:
            h.tracker.ad_context = lambda r: "ads.example" in (r.document_url or "")
        h.conn.emit(
            "Network.requestWillBeSent",
            {
                "requestId": "1",
                "request": {"url": "https://newbidder.example/auction", "method": "GET"},
                "documentURL": "https://ads.example/page.html",
                "type": "XHR",
                "timestamp": 1.0,
            },
            "PAGE",
        )
        h.finish("1")
        await settle()
        return h

    [body] = asyncio.run(scenario(True)).records[0].bodies
    assert body.data == b'{"seatbid": []}' and body.error is None
    assert asyncio.run(scenario(False)).records[0].bodies == []  # not ad traffic: as before


def test_media_is_not_fetched() -> None:
    async def scenario():
        h = Harness(respond=body_reply())
        h.request("1", "https://rr3.c.2mdn.net/videoplayback/x")
        h.finish("1", mime="video/mp4", size=1_000_000)
        await settle()
        return h

    h = asyncio.run(scenario())
    assert "Network.getResponseBody" not in [m for m, _, _ in h.conn.sent]
    [body] = h.records[0].bodies
    assert body.data is None and body.sha256 is None and body.size == 1_000_000


def test_non_ad_requests_are_left_alone() -> None:
    async def scenario():
        h = Harness(respond=body_reply())
        h.request("1", "https://api.medal.tv/feed", post='{"x":1}')
        h.finish("1")
        await settle()
        return h

    h = asyncio.run(scenario())
    assert h.records[0].bodies == []
    assert "Network.getResponseBody" not in [m for m, _, _ in h.conn.sent]


def test_large_text_body_truncated() -> None:
    async def scenario():
        h = Harness(respond=body_reply("x" * 50), cap=20)
        h.request("1")
        h.finish("1", size=10)
        await settle()
        return h

    [body] = asyncio.run(scenario()).records[0].bodies
    assert body.truncated and body.data == b"x" * 20 and body.size == 50


def test_fetch_error_is_recorded() -> None:
    def respond(method, params, session):
        if method == "Network.getResponseBody":
            return CdpError(
                method, {"code": -32000, "message": "No resource with given identifier found"}
            )
        return None

    async def scenario():
        h = Harness(respond=respond)
        h.request("1")
        h.finish("1")
        await settle()
        return h

    h = asyncio.run(scenario())
    [body] = h.records[0].bodies
    assert body.error == "No resource with given identifier found" and body.data is None
    assert h.bodies.counters["response_error"] == 1


def test_detach_during_fetch_records_the_error() -> None:
    async def scenario():
        h = Harness(held={"Network.getResponseBody"})
        h.request("1", session="FRAME")
        h.finish("1", session="FRAME")
        await settle()
        h.tracker.target_detached(TargetState("FRAME", "T", "iframe", "", ""))
        assert h.records == []  # held until the fetch settles
        h.conn.futures[-1].set_exception(
            ConnectionError("target detached while waiting for Network.getResponseBody")
        )
        await settle()
        return h

    h = asyncio.run(scenario())
    [record] = h.records
    assert record.outcome == "finished" and "target detached" in (record.bodies[0].error or "")


def test_abandon_records_an_error_on_pending_and_queued_bodies() -> None:
    async def scenario():
        h = Harness(held={"Network.getResponseBody"}, max_concurrent=1)
        for rid in ("1", "2"):  # "1" is in flight, "2" is waiting for a free slot
            h.request(rid)
            h.finish(rid)
        await settle()
        assert h.records == []
        h.bodies.abandon("capture ended before the body arrived")
        h.tracker.close_all("test")
        await settle()
        for future in h.conn.futures:  # a late answer must not add a second body
            if not future.done():
                future.set_result({"body": "late", "base64Encoded": False})
        await settle()
        return h

    h = asyncio.run(scenario())
    assert sorted(r.request_id for r in h.records) == ["1", "2"]
    for record in h.records:
        [body] = record.bodies
        assert body.direction == "response" and body.data is None and body.sha256 is None
        assert body.error == "capture ended before the body arrived"
    assert h.bodies.counters["response_error"] == 2
    assert len([m for m, _, _ in h.conn.sent if m == "Network.getResponseBody"]) == 1


def test_abandon_leaves_finished_fetches_alone() -> None:
    async def scenario():
        h = Harness(respond=body_reply())
        h.request("1")
        h.finish("1")
        await settle()
        h.bodies.abandon("capture ended before the body arrived")
        return h

    [body] = asyncio.run(scenario()).records[0].bodies
    assert body.data == b'{"bid": 1}' and body.error is None


def test_request_bodies_inline_and_fetched() -> None:
    def respond(method, params, session):
        if method == "Network.getRequestPostData":
            return {"postData": '{"imp":[]}'}
        return body_reply()(method, params, session)

    async def scenario():
        h = Harness(respond=respond)
        h.request("1", PBS, post='{"id":"a"}')
        h.finish("1")
        h.request("2", PBS, session="PAGE", has_post=True)
        h.conn.emit(
            "Network.loadingFailed", {"requestId": "2", "errorText": "net::ERR_TIMED_OUT"}, "PAGE"
        )
        await settle()
        return h

    h = asyncio.run(scenario())
    first, second = h.records
    assert [(b.direction, b.data) for b in first.bodies] == [
        ("request", b'{"id":"a"}'),
        ("response", b'{"bid": 1}'),
    ]
    assert ("Network.getRequestPostData", {"requestId": "2"}, "PAGE") in h.conn.sent
    assert second.outcome == "failed" and second.bodies[0].data == b'{"imp":[]}'


def test_at_most_n_fetches_in_flight() -> None:
    async def scenario():
        h = Harness(held={"Network.getResponseBody"}, max_concurrent=3)
        for i in range(5):
            h.request(str(i))
            h.finish(str(i))
        await settle()
        posted = [m for m, _, _ in h.conn.sent if m == "Network.getResponseBody"]
        assert len(posted) == 3
        h.conn.futures[-1].set_result({"body": "x"})
        await settle()
        posted = [m for m, _, _ in h.conn.sent if m == "Network.getResponseBody"]
        assert len(posted) == 4
        for f in h.conn.futures:
            if not f.done():
                f.set_result({"body": "y"})
        await settle()
        for f in h.conn.futures:
            if not f.done():
                f.set_result({"body": "z"})
        await h.bodies.drain(timeout=1.0)
        return h

    h = asyncio.run(scenario())
    assert len(h.records) == 5 and all(r.bodies for r in h.records)


def test_no_body_for_204_and_empty_responses() -> None:
    async def scenario():
        h = Harness(respond=body_reply())
        h.request("1")
        h.finish("1", status=204, size=0)
        await settle()
        return h

    h = asyncio.run(scenario())
    assert h.records[0].bodies == []


@pytest.mark.parametrize("codec", ["zlib", "none", DEFAULT_CODEC])
def test_codec_round_trip(codec: str) -> None:
    data = b'{"seatbid":[{"bid":[{"price":1.23}]}]}' * 50
    packed = compress(data, codec)
    assert decompress(packed, codec) == data
    if codec != "none":
        assert len(packed) < len(data)


def test_body_with_a_lone_surrogate_is_kept() -> None:
    async def scenario():
        h = Harness(respond=body_reply('{"ad": "cut \ud83d"}'))
        h.request("1", post='{"q": "\ud83d"}')
        h.finish("1")
        await settle()
        return h

    h = asyncio.run(scenario())
    [record] = h.records
    request_body, response_body = record.bodies
    assert request_body.data == '{"q": "�"}'.encode()
    assert response_body.data == '{"ad": "cut �"}'.encode() and response_body.error is None


def test_unexpected_fetch_failure_is_recorded_on_the_body() -> None:
    def respond(method, params, session):
        if method == "Network.getResponseBody":
            return {"body": 42, "base64Encoded": False}  # not a string: .encode fails
        return None

    async def scenario():
        h = Harness(respond=respond)
        h.request("1")
        h.finish("1")
        await settle()
        return h

    h = asyncio.run(scenario())
    [body] = h.records[0].bodies
    assert body.data is None and (body.error or "").startswith("internal error")
    assert h.bodies.counters["response_error"] == 1
