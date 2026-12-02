import asyncio
from pathlib import Path

import pytest
from fakes import FakeConn

from winad.capture.network import NetworkTracker, compact_initiator
from winad.capture.records import FrameRecord, RequestRecord
from winad.capture.reference import reference_counts
from winad.cdp.recording import read_recording
from winad.cdp.replay import ReplayConnection
from winad.cdp.sessions import SessionManager, TargetState
from winad.core.classifier import Classifier

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Harness:
    def __init__(self, **kwargs) -> None:
        self.clock = Clock()
        self.conn = FakeConn()
        self.tracker = NetworkTracker(
            self.conn, Classifier.load_default(), clock=self.clock, **kwargs
        )
        self.tracker.register()
        self.records: list[RequestRecord] = []
        self.frames: list[FrameRecord] = []
        self.tracker.record_sinks.append(self.records.append)
        self.tracker.frame_sinks.append(self.frames.append)

    def emit(self, method: str, params: dict, session: str | None = "S1") -> None:
        self.conn.emit(f"Network.{method}", params, session)

    # event builders --------------------------------------------------------------------

    def request(
        self, rid: str, url: str = GAM, session: str = "S1", ts: float = 1.0, **extra
    ) -> None:
        params = {
            "requestId": rid,
            "loaderId": "L1",
            "frameId": "F1",
            "documentURL": "https://medal.tv/ads/x",
            "request": {"url": url, "method": "GET", "headers": {"Accept": "*/*"}},
            "timestamp": ts,
            "wallTime": 1_700_000_000.0 + ts,
            "type": "XHR",
            "initiator": {"type": "script"},
            **extra,
        }
        self.emit("requestWillBeSent", params, session)

    def redirect(
        self, rid: str, url: str, status: int = 302, session: str = "S1", ts: float = 2.0
    ) -> None:
        self.request(
            rid,
            url,
            session,
            ts,
            redirectResponse={
                "url": "x",
                "status": status,
                "headers": {"location": url},
                "encodedDataLength": 100,
            },
            redirectHasExtraInfo=True,
        )

    def response(
        self,
        rid: str,
        status: int = 200,
        session: str = "S1",
        extra_info: bool = True,
        url: str = GAM,
    ) -> None:
        response = {
            "url": url,
            "status": status,
            "statusText": "OK",
            "headers": {"content-type": "text/plain"},
            "mimeType": "text/plain",
            "protocol": "h2",
            "remoteIPAddress": "1.2.3.4",
            "remotePort": 443,
            "timing": {"requestTime": 1.0, "receiveHeadersEnd": 12.0},
            "securityDetails": {"protocol": "TLS 1.3", "cipher": "AES", "sanList": ["x"]},
        }
        self.emit(
            "responseReceived",
            {
                "requestId": rid,
                "timestamp": 3.0,
                "type": "XHR",
                "response": response,
                "hasExtraInfo": extra_info,
            },
            session,
        )

    def req_extra(self, rid: str, cookie: str = "a=1", session: str = "S1") -> None:
        self.emit(
            "requestWillBeSentExtraInfo",
            {"requestId": rid, "headers": {"cookie": cookie}, "associatedCookies": []},
            session,
        )

    def resp_extra(self, rid: str, status: int = 200, session: str = "S1") -> None:
        self.emit(
            "responseReceivedExtraInfo",
            {
                "requestId": rid,
                "statusCode": status,
                "headers": {"set-cookie": "b=2"},
                "headersText": "HTTP/1.1",
            },
            session,
        )

    def finish(self, rid: str, session: str = "S1", size: int = 500) -> None:
        self.emit(
            "dataReceived", {"requestId": rid, "dataLength": 400, "encodedDataLength": 300}, session
        )
        self.emit(
            "loadingFinished",
            {"requestId": rid, "timestamp": 4.0, "encodedDataLength": size},
            session,
        )


def test_simple_request_is_merged_and_classified() -> None:
    h = Harness()
    h.request("1")
    h.req_extra("1")
    h.response("1")
    h.resp_extra("1")
    assert h.records == []  # not finished yet
    h.finish("1")
    [r] = h.records
    assert (r.request_id, r.seq, r.hop, r.outcome) == ("1", 0, 0, "finished")
    assert r.vendor == "Google Ad Manager" and r.category == "ad_server"
    assert r.status == 200 and r.mime_type == "text/plain" and r.protocol == "h2"
    assert r.request_headers == {"Accept": "*/*"}
    assert r.request_headers_raw == {"cookie": "a=1"}
    assert r.response_headers_raw == {"set-cookie": "b=2"}
    assert r.response_extra == {"statusCode": 200}
    assert r.security == {"protocol": "TLS 1.3", "cipher": "AES"}
    assert r.encoded_data_length == 500 and r.data_length == 400
    assert r.wall_time == 1_700_000_001.0 and r.start_ts == 1.0 and r.end_ts == 4.0
    assert r.document_url == "https://medal.tv/ads/x" and r.frame_id == "F1"


def test_extra_info_before_the_request() -> None:
    h = Harness()
    h.req_extra("1", cookie="early=1")
    h.resp_extra("1")
    h.request("1")
    h.response("1")
    h.finish("1")
    [r] = h.records
    assert r.request_headers_raw == {"cookie": "early=1"}
    assert r.response_headers_raw == {"set-cookie": "b=2"}


def test_waits_for_expected_extra_info_then_gives_up() -> None:
    h = Harness(extra_info_grace=5.0)
    h.request("1")
    h.response("1", extra_info=True)
    h.finish("1")
    assert h.records == []  # ExtraInfo was promised
    h.clock.now = 4.0
    h.tracker.tick()
    assert h.records == []
    h.clock.now = 5.1
    h.tracker.tick()
    [r] = h.records
    assert r.response_headers_raw is None
    assert h.tracker.counters["extra_info_missing"] == 1


def test_late_extra_info_completes_the_record() -> None:
    h = Harness()
    h.request("1")
    h.response("1")
    h.finish("1")
    h.req_extra("1")
    assert h.records == []
    h.resp_extra("1")
    assert len(h.records) == 1


def test_five_hop_redirect_chain() -> None:
    h = Harness()
    urls = [f"https://sync{i}.example/s?u={i}" for i in range(5)]
    h.request("7", urls[0], ts=1.0)
    h.req_extra("7", cookie="hop0")
    for i in range(1, 5):
        h.resp_extra("7", status=302)
        h.redirect("7", urls[i], ts=1.0 + i)
        h.req_extra("7", cookie=f"hop{i}")
    h.response("7", status=200, url=urls[4])
    h.resp_extra("7", status=200)
    h.finish("7")
    assert [r.hop for r in h.records] == [0, 1, 2, 3, 4]
    assert [r.seq for r in h.records] == [0, 1, 2, 3, 4]
    assert [r.status for r in h.records] == [302, 302, 302, 302, 200]
    assert [r.outcome for r in h.records] == ["redirected"] * 4 + ["finished"]
    assert [r.url for r in h.records] == urls
    assert [r.redirect_url for r in h.records[:4]] == urls[1:]
    assert [r.request_headers_raw for r in h.records] == [{"cookie": f"hop{i}"} for i in range(5)]
    assert h.records[0].end_ts == 2.0 and h.records[0].encoded_data_length == 100
    assert h.tracker.counters["extra_info_status_mismatch"] == 0


def test_document_request_spanning_two_sessions() -> None:
    h = Harness()
    h.request("D1", "https://ads.example/frame.html", session="PAGE")
    h.response("D1", session="FRAME", extra_info=False, url="https://ads.example/frame.html")
    h.finish("D1", session="FRAME")
    [r] = h.records
    assert r.session_id == "PAGE" and r.response_session_id == "FRAME"
    assert r.outcome == "finished"


def test_failed_request() -> None:
    h = Harness()
    h.request("1")
    h.emit(
        "loadingFailed",
        {
            "requestId": "1",
            "timestamp": 2.0,
            "errorText": "net::ERR_ABORTED",
            "canceled": True,
            "type": "XHR",
        },
    )
    [r] = h.records
    assert r.outcome == "failed" and r.canceled and r.error_text == "net::ERR_ABORTED"


def test_orphans_and_non_web_requests() -> None:
    h = Harness()
    # Started before we attached: response and finish only.
    h.response("P1", url="https://late.example/x", extra_info=False)
    h.finish("P1")
    # The app's own scripts.
    h.request("F1", "file:///C:/app.asar/x.js")
    h.response("F1", extra_info=False, url="file:///C:/app.asar/x.js")
    h.finish("F1")
    h.response("F2", extra_info=False, url="file:///C:/app.asar/y.js")
    h.request("D1", "data:image/png;base64,AA")
    h.finish("NOPE")
    [r] = h.records
    assert r.partial and r.url == "https://late.example/x" and r.outcome == "finished"
    assert h.tracker.non_web == {"file": 2, "data": 1}
    assert h.tracker.counters["orphan_finish"] == 1


def test_detach_closes_requests_last_seen_in_that_target() -> None:
    h = Harness()
    h.request("1", session="CHILD")
    h.request("2", session="PAGE")
    state = TargetState("CHILD", "T", "iframe", "", "")
    h.tracker.target_detached(state)
    [r] = h.records
    assert r.request_id == "1" and r.outcome == "incomplete"
    assert r.error_text == "iframe target detached"
    assert h.tracker.open_count == 1


def test_close_all_closes_requests_and_sockets() -> None:
    h = Harness()
    h.request("1")
    h.emit("webSocketCreated", {"requestId": "W1", "url": "wss://api.example/rt"})
    h.tracker.close_all("session ended")
    outcomes = sorted((r.kind, r.outcome) for r in h.records)
    assert outcomes == [("http", "incomplete"), ("websocket", "open")]
    assert h.tracker.open_count == 0


def test_holds_delay_emission() -> None:
    h = Harness()
    held: list[RequestRecord] = []

    def hold(record: RequestRecord) -> None:
        h.tracker.hold(record)
        held.append(record)

    h.tracker.finished_hooks.append(hold)
    h.request("1")
    h.response("1", extra_info=False)
    h.finish("1")
    assert h.records == [] and len(held) == 1
    h.tracker.release(held[0])
    assert len(h.records) == 1


def test_reused_request_id_gets_a_new_seq() -> None:
    h = Harness()
    for _ in range(2):
        h.request("R")
        h.response("R", extra_info=False)
        h.finish("R")
    assert [(r.seq, r.hop) for r in h.records] == [(0, 0), (1, 0)]


def test_websocket_frames_only_for_ad_hosts() -> None:
    h = Harness(frame_payload_cap=4)
    h.emit("webSocketCreated", {"requestId": "W1", "url": "wss://chat-api.medal.tv/chat"})
    h.emit(
        "webSocketCreated", {"requestId": "W2", "url": "wss://securepubads.g.doubleclick.net/ws"}
    )
    h.emit(
        "webSocketWillSendHandshakeRequest",
        {"requestId": "W2", "timestamp": 1.0, "wallTime": 9.0, "request": {"headers": {"a": "b"}}},
    )
    h.emit(
        "webSocketHandshakeResponseReceived",
        {
            "requestId": "W2",
            "timestamp": 1.1,
            "response": {"status": 101, "statusText": "Switching", "headers": {}},
        },
    )
    for rid in ("W1", "W2"):
        h.emit(
            "webSocketFrameSent",
            {"requestId": rid, "timestamp": 2.0, "response": {"opcode": 1, "payloadData": "hello"}},
        )
        h.emit(
            "webSocketFrameReceived",
            {"requestId": rid, "timestamp": 2.1, "response": {"opcode": 1, "payloadData": "hi"}},
        )
        h.emit("webSocketClosed", {"requestId": rid, "timestamp": 3.0})
    assert [(f.direction, f.payload, f.truncated) for f in h.frames] == [
        ("sent", "hell", True),
        ("received", "hi", False),
    ]
    chat, ad = h.records
    assert (
        chat.kind == "websocket"
        and chat.frames_sent == 1
        and chat.frame_bytes == 7
        and not chat.is_ad
    )
    assert ad.status == 101 and ad.outcome == "closed" and ad.wall_time == 9.0


def test_compact_initiator_keeps_top_frames() -> None:
    frames = [
        {"functionName": f"f{i}", "url": "u", "lineNumber": i, "columnNumber": 0, "scriptId": "9"}
        for i in range(4)
    ]
    initiator = {
        "type": "script",
        "stack": {"callFrames": frames, "parent": {"callFrames": frames}},
    }
    out = compact_initiator(initiator, max_frames=5)
    assert out is not None and len(out["stack"]) == 5
    assert "scriptId" not in out["stack"][0]
    assert compact_initiator(None) is None


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_fixture_replay_matches_reference_counts() -> None:
    messages = read_recording(STARTUP)
    expected = reference_counts(messages)

    async def scenario():
        conn = ReplayConnection(messages)
        sessions = SessionManager(conn, clock=conn.clock)
        tracker = NetworkTracker(conn, Classifier.load_default(), clock=conn.clock)
        sessions.register()
        tracker.register()
        sessions.listen(tracker)
        records: list[RequestRecord] = []
        tracker.record_sinks.append(records.append)
        await conn.run()
        tracker.close_all()
        return tracker, records

    tracker, records = asyncio.run(scenario())
    http = [r for r in records if r.kind == "http" and not r.partial]
    assert len({r.request_id for r in http}) == expected["requests"]
    assert len(http) == expected["hops"]
    assert sum(1 for r in http if r.hop > 0) == expected["redirects"]
    finals = [r for r in http if r.outcome != "redirected"]
    assert sum(1 for r in finals if r.outcome == "finished") == expected["finished"]
    assert sum(1 for r in finals if r.outcome == "failed") == expected["failed"]
    assert sum(1 for r in records if r.kind == "websocket") == expected["websockets"]
    # Every request ID is either finished, failed, or closed as incomplete; none lost.
    assert tracker.open_count == 0
    # Raw headers reached most requests that promised them.
    promised = [r for r in http if r.expects_extra_info]
    with_raw = [r for r in promised if r.response_headers_raw is not None]
    assert len(with_raw) / len(promised) > 0.98
    # Ad traffic is the bulk of Medal's ad page.
    assert sum(1 for r in http if r.is_ad) > 300


def test_failed_request_gets_its_network_status_from_extra_info() -> None:
    h = Harness()
    h.request("1")
    h.req_extra("1")
    h.redirect("1", "https://b.example/next")
    h.req_extra("1")
    h.resp_extra("1", status=302)
    h.resp_extra("1", status=401)  # CORS failure: raw response, no responseReceived
    h.emit(
        "loadingFailed",
        {
            "requestId": "1",
            "timestamp": 3.0,
            "errorText": "net::ERR_FAILED",
            "corsErrorStatus": {"corsError": "MissingAllowOriginHeader"},
        },
    )
    first, second = h.records
    assert first.status == 302 and first.response_extra == {"statusCode": 302}
    assert second.status == 401 and second.outcome == "failed" and second.cors_error is not None


def test_failed_request_waits_briefly_for_a_status_that_follows() -> None:
    def fail(h: Harness, rid: str) -> None:
        error = {"requestId": rid, "timestamp": 3.0, "errorText": "net::ERR_BLOCKED_BY_ORB"}
        h.emit("loadingFailed", error)

    h = Harness()
    h.request("1")
    h.req_extra("1")
    fail(h, "1")
    assert h.records == []
    h.resp_extra("1", status=403)  # seen in Chrome: the status comes after loadingFailed
    assert [(r.status, r.outcome) for r in h.records] == [(403, "failed")]

    h = Harness()
    h.request("2")  # never reached the network (no request ExtraInfo): nothing to wait for
    fail(h, "2")
    assert len(h.records) == 1
    h.request("3")
    h.req_extra("3")
    fail(h, "3")
    h.clock.now = 1.1
    h.tracker.tick()
    assert [r.status for r in h.records] == [None, None]
    assert h.tracker.counters["extra_info_missing"] == 0  # none was promised


def test_revalidation_304_is_not_a_mismatch() -> None:
    h = Harness()
    h.request("1")
    h.response("1", status=200)
    h.resp_extra("1", status=304)
    h.req_extra("1")
    h.finish("1")
    [r] = h.records
    assert r.status == 200 and r.response_extra == {"statusCode": 304}
    assert h.tracker.counters["revalidated_304"] == 1
    assert h.tracker.counters["extra_info_status_mismatch"] == 0


def test_request_extra_matched_by_request_time_not_order() -> None:
    h = Harness()
    h.request("1", "https://a.example/1")
    # Hop 0 is a cached redirect (no request ExtraInfo); hop 1 went to the network.
    h.emit(
        "requestWillBeSent",
        {
            "requestId": "1",
            "request": {"url": "https://a.example/2", "method": "GET"},
            "timestamp": 2.0,
            "redirectResponse": {"status": 301, "headers": {}, "timing": {"requestTime": 1.0}},
        },
    )
    h.emit(
        "requestWillBeSentExtraInfo",
        {"requestId": "1", "headers": {"cookie": "hop1"}, "connectTiming": {"requestTime": 2.5}},
    )
    h.emit(
        "responseReceived",
        {
            "requestId": "1",
            "timestamp": 3.0,
            "response": {"status": 200, "headers": {}, "timing": {"requestTime": 2.5}},
        },
    )
    h.finish("1")
    first, second = h.records
    assert first.request_headers_raw is None
    assert second.request_headers_raw == {"cookie": "hop1"}


def test_failed_navigation_then_error_page_finish_stays_failed() -> None:
    h = Harness()
    h.request("D", "https://t.example/min.html", session="PAGE")
    h.emit("loadingFailed", {"requestId": "D", "errorText": "net::ERR_NAME_NOT_RESOLVED"}, "PAGE")
    h.emit("loadingFinished", {"requestId": "D", "encodedDataLength": 0}, "FRAME")
    [r] = h.records
    assert r.outcome == "failed" and r.error_text == "net::ERR_NAME_NOT_RESOLVED"
    assert h.tracker.counters["orphan_finish"] == 1


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_fixture_requests_marked_ad_context_from_the_ad_page_tree() -> None:
    from winad.capture.pipeline import Pipeline
    from winad.cdp.replay import ReplayConnection
    from winad.core.classifier import Classifier

    records: list = []

    async def scenario():
        conn = ReplayConnection(read_recording(STARTUP))
        pipeline = Pipeline(
            conn, Classifier.load_default(), None, 1, clock=conn.clock, ad_pages=("medal.tv/ads/",)
        )
        pipeline.tracker.record_sinks.append(records.append)
        await conn.run()
        await pipeline.finish("test", connected=False)

    asyncio.run(scenario())
    ad = [r for r in records if r.ad_context]
    assert ad and len(ad) < len(records)
    # The ad page's own document, the auction traffic and unclassified creative hosts are in;
    # the app's own UI traffic is not.
    assert any("medal.tv/ads/" in r.url for r in ad)
    assert any(r.category == "prebid_server" for r in ad)
    assert any(r.category is None for r in ad)
    assert not any(r.ad_context for r in records if "api-v2.medal.tv" in r.url)
