import asyncio

from fakes import Collect, FakeConn, attach_event, settle

from winad.core.classifier import Classifier
from winad.probe import Probe, describe_detection


def make_probe(conn=None):
    conn = conn or FakeConn()
    out = Collect()
    probe = Probe(conn, Classifier.load_default(), out, clock=lambda: 0.0)
    probe.register()
    return probe, conn, out


def attach(probe, conn, event, parent=None):
    """Deliver Target.attachedToTarget the way the connection's reader does."""
    conn.emit("Target.attachedToTarget", event, parent)


def test_attach_enables_domains_before_resuming() -> None:
    async def scenario():
        probe, conn, out = make_probe()
        attach(probe, conn, attach_event())
        return conn, out

    conn, out = asyncio.run(scenario())
    methods = conn.methods("S1")
    assert methods[-1] == "Runtime.runIfWaitingForDebugger"
    for needed in (
        "Target.setAutoAttach",
        "Network.enable",
        "Runtime.enable",
        "Log.enable",
        "Page.enable",
    ):
        assert needed in methods
        assert methods.index(needed) < methods.index("Runtime.runIfWaitingForDebugger")
    assert out.lines[0][0] == "ATT"


def test_ad_requests_counted_and_printed() -> None:
    probe, conn, out = make_probe()

    async def scenario():
        attach(probe, conn, attach_event())

    asyncio.run(scenario())
    probe.on_request(
        {
            "requestId": "1",
            "request": {
                "url": "https://securepubads.g.doubleclick.net/gampad/ads?x=1",
                "method": "GET",
            },
        },
        "S1",
    )
    probe.on_request({"requestId": "2", "request": {"url": "https://other.example/api/x"}}, "S1")
    probe.on_request({"requestId": "3", "request": {"url": "data:image/png;base64,AA"}}, "S1")
    assert probe.stats.requests_total == 2
    assert probe.stats.ad_requests["ad_server / Google Ad Manager"] == 1
    assert probe.stats.unclassified_hosts["other.example"] == 1
    assert probe.stats.requests_by_target_type["webview"] == 2
    assert any(tag == "REQ" and "Google Ad Manager" in msg for tag, _, msg in out.lines)


def test_failed_ad_request_reported() -> None:
    probe, _, out = make_probe()
    probe.on_request(
        {"requestId": "9", "request": {"url": "https://id5-sync.com/g/v2/1.json"}}, None
    )
    probe.on_loading_failed({"requestId": "9", "errorText": "net::ERR_BLOCKED_BY_CLIENT"}, None)
    assert probe.stats.ad_failures["identity / ID5"] == 1
    assert out.lines[-1][0] == "FAIL"


def test_console_filtering() -> None:
    probe, _, out = make_probe()
    probe.on_console({"type": "log", "args": [{"type": "string", "value": "clip saved"}]}, None)
    probe.on_console(
        {"type": "log", "args": [{"type": "string", "value": "PREBID: auction started"}]}, None
    )
    probe.on_console({"type": "error", "args": [{"type": "string", "value": "boom"}]}, None)
    printed = [msg for tag, _, msg in out.lines if tag == "CON"]
    assert printed == ["log: PREBID: auction started", "error: boom"]
    assert probe.stats.console_levels["log"] == 2


def test_detection_and_verdict() -> None:
    detection = {
        "url": "https://ads.example.com/",
        "prebid": [
            {
                "name": "pbjs",
                "version": "v9.41.0",
                "loaded": True,
                "adUnits": 2,
                "bidders": ["ix", "rubicon"],
                "eids": ["id5-sync.com", "liveramp.com"],
                "s2s": True,
            }
        ],
        "gpt": {"version": "2024", "slots": 2},
        "ima": None,
        "tcf": True,
    }
    conn = FakeConn(
        results={"Runtime.evaluate": {"result": {"type": "object", "value": detection}}}
    )
    probe, conn, out = make_probe(conn)

    async def scenario():
        attach(probe, conn, attach_event())
        await settle()
        await probe.detect_all()

    asyncio.run(scenario())
    assert any(tag == "LIB" and "Prebid v9.41.0" in msg for tag, _, msg in out.lines)
    verdict = probe.summary({"Browser": "Chrome/130"})["verdict"]
    assert verdict["ad_pages"][0]["url"] == "https://ads.example.com/"
    assert verdict["prebid"][0]["version"] == "v9.41.0"
    assert verdict["prebid"][0]["s2s"] is True
    assert verdict["gpt"] and not verdict["ima"]


def test_describe_detection_empty_page() -> None:
    assert describe_detection({"url": "x", "prebid": [], "gpt": None, "ima": None}) == ""


def test_library_line_not_repeated_when_only_counts_change() -> None:
    base = {"url": "x", "prebid": [{"name": "pbjs", "version": "v9.0.0"}], "videoElements": 0}
    conn = FakeConn(results={"Runtime.evaluate": {"result": {"value": base}}})
    probe, conn, out = make_probe(conn)

    async def scenario():
        attach(probe, conn, attach_event())
        await settle()
        await probe.detect_all()
        conn.results["Runtime.evaluate"] = {"result": {"value": {**base, "videoElements": 3}}}
        await probe.detect_all()

    asyncio.run(scenario())
    assert len([1 for tag, _, _ in out.lines if tag == "LIB"]) == 1


def test_iframes_attach_quietly_but_pages_print() -> None:
    probe, conn, out = make_probe()

    async def scenario():
        attach(probe, conn, attach_event(session="S1", target="T1", type_="page"))
        attach(probe, conn, attach_event(session="S2", target="T2", type_="iframe"), "S1")

    asyncio.run(scenario())
    assert [label for tag, label, _ in out.lines if tag == "ATT"] == ["[page ads.example.com]"]
    assert probe.summary({})["targets_by_type"] == {"page": 1, "iframe": 1}


def test_first_party_hosts_not_listed_as_unclassified() -> None:
    probe, _, _ = make_probe()
    probe.on_request({"requestId": "1", "request": {"url": "https://cdn.medal.tv/x.js"}}, None)
    probe.on_request({"requestId": "2", "request": {"url": "https://new-vendor.example/x"}}, None)
    assert dict(probe.stats.unclassified_hosts) == {"new-vendor.example": 1}


def test_print_verdict_smoke(tmp_path) -> None:
    from winad.probe import print_verdict

    detection = {
        "prebid": [{"name": "pbjs", "version": "v9.19.0", "s2s": True, "bidders": ["ix"]}],
        "gpt": {"version": "1", "slots": 3},
        "jwplayer": {"version": "8.51.19"},
    }
    conn = FakeConn(results={"Runtime.evaluate": {"result": {"value": detection}}})
    probe, _, out = make_probe(conn)

    async def scenario():
        attach(probe, conn, attach_event(type_="page"))
        await settle()
        await probe.detect_all()

    asyncio.run(scenario())
    print_verdict(out, probe.summary({"Browser": "Chrome/152"}), tmp_path)
    text = "\n".join(msg for tag, _, msg in out.lines if tag == "TEXT")
    assert "Ads run in page: https://ads.example.com/" in text
    assert "Prebid v9.19.0" in text
    assert "JW Player in [page ads.example.com]" in text


def test_summary_reports_pause_times() -> None:
    async def scenario():
        probe, conn, _ = make_probe()
        attach(probe, conn, attach_event(type_="page"))
        await settle()
        return probe

    probe = asyncio.run(scenario())
    summary = probe.summary({})
    assert summary["pauses"]["count"] == 1
    assert summary["targets"][0]["paused_ms"] is not None
    assert summary["session_counters"]["attached"] == 1
