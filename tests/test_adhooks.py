"""The injected ad hooks (hooks/adhooks.js) and the Python side that receives their events."""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fakes import FakeConn, attach_event, settle

from winad.capture.adevents import BINDING, PAYLOAD_CAP, AdEventCollector, hook_source
from winad.cdp.sessions import RESUME, SessionManager, setup_with_hooks
from winad.core.classifier import Classifier

NODE = shutil.which("node")

# Run the hook script in Node with a fake window, Prebid and GPT. Every method the hooks
# call on Prebid or pubads is recorded; the ones that change ad behaviour throw.
HARNESS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const sent = [];
const calls = [];
function tracked(name, obj) {
  return new Proxy(obj, {
    get(target, key) {
      const value = target[key];
      if (typeof value !== "function") return value;
      return (...args) => { calls.push(name + "." + String(key)); return value.apply(target, args); };
    },
  });
}
const forbidden = (what) => () => { throw new Error(what + " called"); };
const handlers = {};
const pbjs = tracked("pbjs", {
  version: "v9.19.0",
  onEvent(type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
  getEvents() {
    return [{ eventType: "auctionInit", args: { auctionId: "A0", timeout: 1800, adUnits: [
      { code: "ad-1", mediaTypes: { banner: { sizes: [[300, 250]] }, video: { context: "outstream", placement: 5 } },
        bids: [{ bidder: "ttd" }, { bidder: "kueezrtb" }] }] } }];
  },
  getConfig() {
    return { bidderTimeout: 1800,
      s2sConfig: [{ bidders: ["openx"], endpoint: { p1Consent: "https://pbs.example/openrtb2/auction" }, timeout: 1000 }],
      userSync: { userIds: [{ name: "id5Id" }] }, consentManagement: { gdpr: {} } };
  },
  getAdserverTargeting() { return { "ad-1": { hb_bidder: "kueezrtb", hb_pb: "0.40" } }; },
  requestBids: forbidden("requestBids"),
  setTargetingForGPTAsync: forbidden("setTargetingForGPTAsync"),
  setConfig: forbidden("setConfig"),
  que: [],
});
const gpt = {};
const pubads = tracked("pubads", {
  addEventListener(type, fn) { gpt[type] = fn; },
  getTargetingKeys() { return ["section"]; },
  getTargeting() { return ["clips"]; },
  clearTargeting: forbidden("clearTargeting"),
  refresh: forbidden("refresh"),
  setTargeting: forbidden("setTargeting"),
});
global.window = global;
window.__winad = (payload) => sent.push(JSON.parse(payload));
new Function(src)();  // injected before the page's scripts: no Prebid or GPT yet

setTimeout(() => {  // the page loads its libraries
  window._pbjsGlobals = ["pbjs"];
  window.pbjs = pbjs;
  window.googletag = { apiReady: true, getVersion: () => "2026112801", pubads: () => pubads, cmd: [] };
}, 50);

setTimeout(() => {  // an auction happens
  const fire = (type, args) => handlers[type].forEach((fn) => fn(args));
  fire("bidRequested", { auctionId: "A1", bidderCode: "ttd", src: "client",
    bids: [{ adUnitCode: "ad-1", bidId: "b1", mediaTypes: { banner: {} }, sizes: [[300, 250]] }] });
  fire("bidResponse", { auctionId: "A1", bidderCode: "kueezrtb", adUnitCode: "ad-1", cpm: 0.42, currency: "USD",
    originalCpm: 0.5, originalCurrency: "USD", width: 300, height: 250, mediaType: "banner", source: "client", timeToRespond: 312, adId: "x1",
    floorData: { floorValue: 0.25, floorRule: "ad-1|banner", floorRuleValue: 0.25, floorCurrency: "USD",
      cpmAfterAdjustments: 0.42, enforcements: { enforceJS: true }, matchedFields: { gptSlot: "/123/medal" } },
    meta: { advertiserDomains: ["brand.example"] } });
  fire("noBid", { auctionId: "A1", bidder: "ttd", adUnitCode: "ad-1", bidId: "b1" });
  fire("bidTimeout", [{ bidder: "openx", adUnitCode: "ad-1", auctionId: "A1" },
                      { bidder: "ix", adUnitCode: "ad-1", auctionId: "A1" }]);
  fire("auctionEnd", { auctionId: "A1", bidsReceived: [{}], noBids: [{}, {}], adUnitCodes: ["ad-1"] });
  fire("bidWon", { get auctionId() { throw new Error("boom"); } });  // must not throw into the page
  const slot = { getAdUnitPath: () => "/123/medal", getSlotElementId: () => "ad-1",
    getTargetingKeys: () => ["hb_bidder", "tier"],
    getTargeting: (k) => (k === "hb_bidder" ? ["kueezrtb"] : ["gold", "silver"]),
    getCategoryExclusions: () => ["gambling"],
    setTargeting: forbidden("slot.setTargeting"), clearTargeting: forbidden("slot.clearTargeting") };
  gpt.slotRequested({ slot });
  gpt.slotRenderEnded({ slot,
    isEmpty: false, size: [300, 250], lineItemId: 42, creativeId: 7, campaignId: 9, advertiserId: 3,
    creativeTemplateId: 11, sourceAgnosticCreativeId: 7, labelIds: [5, "x"], yieldGroupIds: [77],
    companyIds: null, slotContentChanged: true, responseIdentifier: "resp-1" });
  gpt.slotVisibilityChanged({ slot, inViewPercentage: 60 });
}, 400);

setTimeout(() => { console.log(JSON.stringify({ sent, calls })); process.exit(0); }, 600);
"""


@pytest.fixture(scope="module")
def hooks_run(tmp_path_factory: pytest.TempPathFactory) -> dict:
    if NODE is None:
        pytest.skip("node not installed")
    folder = tmp_path_factory.mktemp("hooks")
    script = folder / "adhooks.js"
    script.write_text(hook_source(), encoding="utf-8")
    harness = folder / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        [NODE, str(harness), str(script)], capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(out.stdout)


def by_type(sent: list[dict], lib: str, type_: str) -> list[dict]:
    return [e for e in sent if e["lib"] == lib and e["type"] == type_]


def test_hooks_only_read_and_listen(hooks_run: dict) -> None:
    allowed = {
        "pbjs.onEvent",
        "pbjs.getEvents",
        "pbjs.getConfig",
        "pbjs.getAdserverTargeting",
        "pubads.addEventListener",
        "pubads.getTargetingKeys",  # page-level key-values: reads
        "pubads.getTargeting",
    }
    assert set(hooks_run["calls"]) <= allowed
    assert "pbjs.onEvent" in hooks_run["calls"]


def test_source_never_calls_behaviour_changing_apis() -> None:
    code = "\n".join(
        line for line in hook_source().splitlines() if not line.strip().startswith("//")
    )
    calls = re.findall(
        r"\.(requestBids|refresh|setTargeting\w*|setConfig|display|destroySlots|enableServices)\s*\(",
        code,
    )
    assert calls == []


def test_prebid_instance_config_and_backfill(hooks_run: dict) -> None:
    sent = hooks_run["sent"]
    [instance] = by_type(sent, "prebid", "instance")
    assert instance["version"] == "v9.19.0" and instance["instance"] == "pbjs"
    assert instance["data"]["bidderTimeout"] == 1800
    assert instance["data"]["s2s"][0]["bidders"] == ["openx"]
    assert instance["data"]["userIds"] == ["id5Id"]
    [init] = by_type(sent, "prebid", "auctionInit")  # happened before the hooks attached
    assert init["backfill"] is True
    unit = init["data"]["adUnits"][0]
    assert unit["video"]["placement"] == 5 and unit["bidders"] == ["ttd", "kueezrtb"]


def test_prebid_auction_events(hooks_run: dict) -> None:
    sent = hooks_run["sent"]
    [requested] = by_type(sent, "prebid", "bidRequested")
    assert requested["data"]["bidder"] == "ttd" and requested["data"]["source"] == "client"
    [bid] = by_type(sent, "prebid", "bidResponse")
    assert bid["data"]["cpm"] == 0.42 and bid["data"]["size"] == "300x250"
    # Prebid's pre-adjustment price, where the Prebid version still sets it.
    assert (bid["data"]["originalCpm"], bid["data"]["originalCurrency"]) == (0.5, "USD")
    assert bid["data"]["meta"]["advertiserDomains"] == ["brand.example"]
    # The price floors module's floor for this bid: value, rule and currency only.
    assert bid["data"]["floor"] == {
        "value": 0.25, "rule": "ad-1|banner", "ruleValue": 0.25, "currency": "USD",
        "cpmAfterAdjustments": 0.42,
    }  # fmt: skip
    assert by_type(sent, "prebid", "noBid")[0]["data"]["bidder"] == "ttd"
    assert [e["data"]["bidder"] for e in by_type(sent, "prebid", "bidTimeout")] == ["openx", "ix"]
    [end] = by_type(sent, "prebid", "auctionEnd")
    assert end["data"]["noBids"] == 2
    assert end["data"]["targeting"]["ad-1"]["hb_bidder"] == "kueezrtb"


def test_a_failing_handler_reports_instead_of_throwing(hooks_run: dict) -> None:
    errors = by_type(hooks_run["sent"], "winad", "hookError")
    assert len(errors) == 1 and errors[0]["message"]


def test_gpt_render_events(hooks_run: dict) -> None:
    sent = hooks_run["sent"]
    assert by_type(sent, "gpt", "instance")[0]["version"] == "2026112801"
    [render] = by_type(sent, "gpt", "slotRenderEnded")
    data = render["data"]
    assert data["adUnitPath"] == "/123/medal" and data["isEmpty"] is False
    assert data["size"] == "300x250" and data["lineItemId"] == 42
    assert data["hb"] == {"hb_bidder": ["kueezrtb"]}
    # Every key-value on the slot, not only Prebid's, and everything GPT says about the render.
    assert data["targeting"] == {"hb_bidder": ["kueezrtb"], "tier": ["gold", "silver"]}
    assert data["categoryExclusions"] == ["gambling"]
    assert (data["campaignId"], data["advertiserId"], data["creativeTemplateId"]) == (9, 3, 11)
    assert data["labelIds"] == [5] and data["yieldGroupIds"] == [77] and data["companyIds"] is None
    assert data["slotContentChanged"] is True and data["responseIdentifier"] == "resp-1"
    [requested] = by_type(sent, "gpt", "slotRequested")
    assert requested["data"]["pageTargeting"] == {"section": ["clips"]}
    [seen] = by_type(sent, "gpt", "slotVisibilityChanged")
    assert seen["data"]["inViewPercentage"] == 60 and seen["data"]["adUnitPath"] == "/123/medal"


# -- Python side -------------------------------------------------------------------------


def test_setup_adds_binding_and_script_before_resume_on_pages_only() -> None:
    async def scenario():
        conn = FakeConn()
        manager = SessionManager(conn, setup=setup_with_hooks("/*hooks*/"))
        manager.register()
        conn.emit("Target.attachedToTarget", attach_event("P", "TP", "page"))
        conn.emit("Target.attachedToTarget", attach_event("F", "TF", "iframe"), "P")
        await settle()
        return conn

    conn = asyncio.run(scenario())
    page = [m for m, _, sid in conn.sent if sid == "P"]
    assert page.index("Runtime.addBinding") < page.index("Page.addScriptToEvaluateOnNewDocument")
    assert page.index("Page.addScriptToEvaluateOnNewDocument") < page.index(RESUME)
    frame = [m for m, _, sid in conn.sent if sid == "F"]
    assert "Page.addScriptToEvaluateOnNewDocument" not in frame and RESUME in frame


def test_collector_maps_events_to_records() -> None:
    conn = FakeConn()
    collector = AdEventCollector(conn, Classifier.load_default())
    records: list = []
    collector.sinks.append(records.append)
    collector.register()

    def call(event: dict, name: str = BINDING) -> None:
        conn.emit("Runtime.bindingCalled", {"name": name, "payload": json.dumps(event)}, "S1")

    call(
        {
            "lib": "prebid", "type": "bidResponse", "version": "9.19.0", "instance": "pbjs",
            "t": 1_700_000_000_500,
            "data": {"auctionId": "A1", "bidder": "ttd", "adUnitCode": "ad-1", "cpm": 0.5,
                     "currency": "USD", "size": "300x250", "mediaType": "banner",
                     "source": "s2s", "timeToRespond": 211},
        }
    )  # fmt: skip
    call({"lib": "gpt", "type": "slotRenderEnded", "data": {"adUnitPath": "/1/m", "isEmpty": True}})
    call({"lib": "prebid", "type": "noBid"}, name="somethingElse")  # not our binding
    conn.emit("Runtime.bindingCalled", {"name": BINDING, "payload": "{not json"}, "S1")

    bid, render, stub = records
    assert (bid.vendor, bid.bidder, bid.cpm, bid.source) == ("The Trade Desk", "ttd", 0.5, "s2s")
    assert bid.wall_time == 1_700_000_000.5 and bid.session_id == "S1"
    assert bid.payload is not None and bid.payload["data"]["timeToRespond"] == 211
    assert (render.library, render.ad_unit, render.status) == ("gpt", "/1/m", "empty")
    assert collector.counters["bad_json"] == 1
    assert (stub.library, stub.type, stub.session_id) == ("winad", "hookDropped", "S1")
    assert stub.payload is not None and stub.payload["reason"] == "bad_json"


def test_hook_source_is_packaged() -> None:
    source = hook_source()
    assert "__winad" in source and Path(__file__).exists()


# -- events over the size cap ---------------------------------------------------------------


def collect() -> tuple[FakeConn, AdEventCollector, list]:
    conn = FakeConn()
    collector = AdEventCollector(conn, Classifier.load_default())
    records: list = []
    collector.sinks.append(records.append)
    collector.register()
    return conn, collector, records


def send_raw(conn: FakeConn, raw: str) -> None:
    conn.emit("Runtime.bindingCalled", {"name": BINDING, "payload": raw}, "S1")


BIDDERS = [f"bidder{n:02d}" for n in range(25)]
UNITS = [f"ad-{n}" for n in range(10)]


def send_all_bids_targeting() -> dict:
    """What getAdserverTargeting returns with enableSendAllBids: the winner's keys plus a copy
    of every key for each bidder (hb_pb_bidder07 ...)."""
    unit = {
        "hb_bidder": "bidder00", "hb_adid": "ad00", "hb_pb": "0.50", "hb_size": "300x250",
        "hb_format": "banner", "hb_source": "client", "hb_cache_id": "c" * 36,
    }  # fmt: skip
    for bidder in BIDDERS:
        for key in ("hb_pb", "hb_adid", "hb_size", "hb_format", "hb_source", "hb_cache_id"):
            unit[f"{key}_{bidder}"[:20]] = "x" * 36
        unit[f"hb_bidder_{bidder}"[:20]] = bidder
    return {code: dict(unit) for code in UNITS}


def auction_end(targeting: dict) -> dict:
    return {
        "lib": "prebid", "type": "auctionEnd", "backfill": False, "instance": "pbjs",
        "version": "9.19.0",
        "data": {"auctionId": "A1", "timeout": 1800, "start": 1.7e12, "end": 1.7e12 + 1750,
                 "adUnitCodes": UNITS, "bidsReceived": 31, "noBids": 12, "targeting": targeting},
        "t": 1_700_000_000_500,
    }  # fmt: skip


def test_oversized_auction_end_is_kept_with_a_targeting_summary() -> None:
    conn, collector, records = collect()
    raw = json.dumps(auction_end(send_all_bids_targeting()), separators=(",", ":"))
    assert len(raw) > PAYLOAD_CAP  # the case from the code review: this used to vanish
    send_raw(conn, raw)

    [record] = records
    assert (record.library, record.type, record.auction_id) == ("prebid", "auctionEnd", "A1")
    assert record.wall_time == 1_700_000_000.5
    assert record.payload is not None
    data = record.payload["data"]
    # Everything the analysis reads from auctionEnd survives: the ad unit codes and, per unit,
    # the winner's keys (hb_adid joins the unit to its GAM request, hb_pb buckets it).
    assert data["adUnitCodes"] == UNITS and data["bidsReceived"] == 31 and data["timeout"] == 1800
    unit = data["targeting"]["ad-3"]
    assert unit["hb_adid"] == "ad00" and unit["hb_pb"] == "0.50" and unit["hb_bidder"] == "bidder00"
    assert unit["hb_size"] == "300x250" and unit["hb_cache_id"] == "c" * 36
    assert not any(key.startswith("hb_pb_") for key in unit)  # the per-bidder copies are cut
    # The record says it was cut, and why.
    cut = record.payload["truncated"]
    assert cut["original_bytes"] == len(raw) and cut["limit_bytes"] == PAYLOAD_CAP
    assert cut["fields"] == ["data.targeting"] and cut["keys_dropped"] > 0
    assert len(json.dumps(record.payload)) < PAYLOAD_CAP
    assert collector.counters["truncated"] == 1 and collector.counters["oversized"] == 0


def test_an_event_under_the_cap_is_stored_whole() -> None:
    conn, collector, records = collect()
    event = auction_end({"ad-0": {"hb_pb": "0.50", "hb_pb_ttd": "0.50"}})
    send_raw(conn, json.dumps(event))
    [record] = records
    assert record.payload is not None and "truncated" not in record.payload
    assert record.payload["data"]["targeting"]["ad-0"]["hb_pb_ttd"] == "0.50"


def test_another_oversized_field_is_cut_to_fit() -> None:
    conn, collector, records = collect()
    units = [
        {"code": f"ad-{n}", "mediaTypes": ["banner"], "bidders": BIDDERS * 3} for n in range(300)
    ]
    event = {"lib": "prebid", "type": "auctionInit", "instance": "pbjs",
             "data": {"auctionId": "A2", "timeout": 1800, "adUnits": units}, "t": 1_700_000_000_000}  # fmt: skip
    raw = json.dumps(event)
    assert len(raw) > PAYLOAD_CAP
    send_raw(conn, raw)

    [record] = records
    assert (record.type, record.auction_id) == ("auctionInit", "A2")
    assert record.payload is not None
    assert isinstance(record.payload["data"]["adUnits"], list)  # still a list: readers iterate it
    assert record.payload["data"]["timeout"] == 1800
    assert record.payload["truncated"]["fields"] == ["data.adUnits"]
    assert len(json.dumps(record.payload)) < PAYLOAD_CAP


def test_an_event_too_big_to_keep_becomes_a_stub() -> None:
    conn, collector, records = collect()
    head = '{"type":"auctionEnd","backfill":false,"lib":"prebid","instance":"pbjs","data":'
    raw = (
        head + '{"auctionId":"A9","blob":"' + "z" * (5 * 1024 * 1024) + '"}' + ',"t":1700000001500}'
    )
    send_raw(conn, raw)

    [stub] = records
    assert (stub.library, stub.type, stub.auction_id) == ("winad", "hookDropped", "A9")
    assert stub.wall_time == 1_700_000_001.5
    assert stub.payload == {
        "reason": "oversized", "bytes": len(raw), "lib": "prebid", "type": "auctionEnd",
        "auction_id": "A9",
    }  # fmt: skip
    assert collector.counters["oversized"] == 1


def test_an_event_that_stays_too_big_after_cutting_becomes_a_stub() -> None:
    conn, collector, records = collect()
    # Many small fields: none is worth cutting, but together they pass the cap.
    data = {"auctionId": "A8", **{f"field{n}": "y" * 500 for n in range(200)}}
    raw = json.dumps({"lib": "prebid", "type": "bidResponse", "data": data, "t": 1_700_000_000_000})
    assert len(raw) > PAYLOAD_CAP
    send_raw(conn, raw)

    [stub] = records
    assert (stub.library, stub.type, stub.auction_id) == ("winad", "hookDropped", "A8")
    assert stub.payload is not None and stub.payload["reason"] == "oversized"
    assert stub.payload["type"] == "bidResponse" and stub.payload["bytes"] == len(raw)
    assert collector.counters["oversized"] == 1 and collector.counters["truncated"] == 0


def test_malformed_payloads_become_stubs_with_a_reason() -> None:
    conn, collector, records = collect()
    send_raw(
        conn, '{"type":"bidResponse","lib":"prebid","data":{"auctionId":"A5","cpm":'
    )  # cut off
    send_raw(conn, "[1, 2, 3]")  # JSON, but not an event
    send_raw(conn, json.dumps({"lib": "gpt", "data": {}}))  # an event with no type

    cut, array, untyped = records
    assert [r.library for r in records] == ["winad"] * 3
    assert [r.type for r in records] == ["hookDropped"] * 3
    assert cut.payload is not None and cut.payload["reason"] == "bad_json"
    # The readable start of a cut-off event still says what it was.
    assert (cut.payload["lib"], cut.payload["type"], cut.auction_id) == (
        "prebid",
        "bidResponse",
        "A5",
    )
    assert array.payload is not None and array.payload["reason"] == "bad_event"
    assert untyped.payload is not None and untyped.payload["reason"] == "bad_event"
    assert collector.counters["bad_json"] == 1 and collector.counters["bad_event"] == 2
