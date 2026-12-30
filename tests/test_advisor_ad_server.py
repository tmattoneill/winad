"""The Advisor's ad_server tool: Google Ad Manager's ad units, key-values, line items, fill."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from test_advisor_tools import Scripted, local, openai_text, openai_tool, tiny_store

from winad.advisor import loop
from winad.advisor import tools as advisor_tools
from winad.advisor.redact import ResultRedactor
from winad.analysis.gam import parse_gam_request

LEADER, SIDE = "/22887417833/medal_728", "/22887417833/medal_300"
DISPLAY = (
    "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=22887417833,medal_728,medal_300"
    "&enc_prev_ius=/0/1,/0/2&prev_iu_szs=728x90,300x250|336x280"
    "&prev_scp=hb_bidder%3Drubicon%26hb_pb%3D1.20%26tier%3Dgold|hb_bidder%3Dix%26hb_pb%3D0.40"
    "&cust_params=section%3Dclips%26ppid%3DSECRETPPID0123456789%26contact%3Dmatt.private%40example.com"
    "&output=ldjh&gdpr=1&npa=1"
    "&ppid=SECRETPPID0123456789&a3p=EncSignals&correlator=1"
)
VIDEO = (
    "https://pubads.g.doubleclick.net/gampad/ads?iu=/22887417833/medal_video&sz=640x360"
    "&output=vast&vpos=preroll&vpmute=1&plcmt=2&cust_params=hb_bidder%3Dix"
)


def gam_store(path: Path) -> Path:
    tiny_store(path)
    db = sqlite3.connect(path)
    next_row = db.execute("SELECT MAX(id) FROM requests").fetchone()[0] + 1
    for i, (url, served) in enumerate(
        ((DISPLAY, {"line_item_ids": [6001, -2], "creative_ids": [138, -2]}), (VIDEO, None))
    ):
        row = next_row + i
        db.execute(
            "INSERT INTO requests (id, run_id, request_id, seq, hop, kind, url, host, vendor, category,"
            " status, outcome, wall_time) VALUES (?, 1, ?, 0, 0, 'http', ?, 'securepubads.g.doubleclick.net',"
            " 'Google Ad Manager', 'ad_server', 200, 'finished', ?)",
            (row, f"g{i}", url, 1300 + i),
        )
        db.execute(
            "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, 'gam_request', 2, ?)",
            (row, json.dumps(parse_gam_request(url))),
        )
        if served:
            db.execute(
                "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, 'gam_response', 2, ?)",
                (row, json.dumps({"slots": [], "served": served})),
            )

    def gpt(type_: str, unit: str, data: dict, status: str | None = None) -> None:
        db.execute(
            "INSERT INTO ad_events (run_id, library, type, ad_unit, status, payload, wall_time)"
            " VALUES (1, 'gpt', ?, ?, ?, ?, 1310)",
            (type_, unit, status, json.dumps({"data": {"adUnitPath": unit, **data}})),
        )

    line_item = {"isEmpty": False, "size": "728x90", "lineItemId": 6001, "campaignId": 501,
                 "advertiserId": 44, "creativeId": 138, "yieldGroupIds": [77],
                 "hb": {"hb_bidder": ["rubicon"]}}  # fmt: skip
    gpt("slotRenderEnded", LEADER, line_item, "filled")
    gpt("slotRenderEnded", LEADER, {**line_item, "creativeId": 139}, "filled")
    gpt("slotRenderEnded", LEADER, {"isEmpty": True}, "empty")
    gpt("impressionViewable", LEADER, {})
    gpt(
        "slotRenderEnded", SIDE, {"isEmpty": False, "isBackfill": True, "size": "300x250"}, "filled"
    )
    db.commit()
    db.close()
    return path


def test_ad_server_reports_units_line_items_and_signals(tmp_path: Path) -> None:
    ctx = advisor_tools.ToolContext.open(gam_store(tmp_path / "w.db"), 1)
    out = advisor_tools.run(ctx, "ad_server", {})
    assert out["requests"] == {"total": 2, "display": 1, "video": 1, "failed": 0,
                               "single_request_architecture": 1}  # fmt: skip
    assert (
        out["signals_on_requests"]["ppid"] == 1
        and out["signals_on_requests"]["secure_signals"] == 1
    )
    assert out["privacy_flags"] == {"non_personalized_ads": 1}
    assert out["consent_signals"] == {"gdpr=1": 1}
    assert out["served_per_slot"] == {"line_item": 1, "no_reservation_line_item (-2)": 1}
    assert out["video_settings"] == {"plcmt": {"2": 1}, "vpmute": {"1": 1}, "vpos": {"preroll": 1}}
    assert {"npa", "a3p", "prev_scp", "vpos"} <= set(out["request_parameters_seen"])

    units = {u["ad_unit"]: u for u in out["ad_units"]}
    leader = units[LEADER]
    assert (leader["requested"], leader["rendered"], leader["filled"], leader["empty"]) == (
        1,
        3,
        2,
        1,
    )
    assert leader["viewable"] == 1 and leader["sizes_requested"] == {"728x90": 1}
    assert leader["prebid_bidder_at_render"] == {"rubicon": 2}
    [item] = leader["line_items"]
    assert (item["line_item_id"], item["order_id"], item["advertiser_id"], item["renders"]) == (6001, 501, 44, 2)  # fmt: skip
    assert item["creative_ids"] == {"138": 1, "139": 1} and item["yield_group_ids"] == {"77": 2}
    assert leader["key_values"]["hb_pb"] == [["1.20", 1]]
    assert leader["key_values"]["tier"] == [["gold", 1]]
    side = units[SIDE]
    assert side["filled_by_google_demand"] == 1 and "line_items" not in side
    assert side["sizes_requested"] == {"300x250": 1, "336x280": 1}
    assert units["/22887417833/medal_video"]["key_values"] == {"hb_bidder": [["ix", 1]]}
    assert out["page_key_values"]["section"] == [["clips", 1]]

    one = advisor_tools.run(ctx, "ad_server", {"ad_unit": "MEDAL_300", "key": "hb_pb"})
    assert [u["ad_unit"] for u in one["ad_units"]] == [SIDE]
    assert one["ad_units"][0]["key_values"] == {"hb_pb": [["0.40", 1]]}
    assert one["page_key_values"] == {} and one["request_parameters_seen"] == []
    ctx.close()


def test_ad_server_keeps_the_ppid_from_the_model(tmp_path: Path) -> None:
    """A publisher can put the PPID in a key-value. Ad unit paths and prices stay readable;
    the identifier becomes a token."""
    ctx = advisor_tools.ToolContext.open(gam_store(tmp_path / "w.db"), 1)
    t = Scripted(openai_tool(("c1", "ad_server", {})), openai_text("Two ad units."))
    answer = loop.run(local(t), "What did GAM serve?", ctx, max_tokens=500)
    ctx.close()
    assert answer.steps[0].ok
    sent = "\n".join((r.body or b"").decode() for r in t.sent)
    assert "SECRETPPID0123456789" not in sent and "EncSignals" not in sent
    assert "matt.private@example.com" not in sent  # under an ordinary key: the text pass
    assert LEADER in sent and "1.20" in sent and "6001" in sent


def test_ad_server_on_an_old_session_says_to_reanalyse(tmp_path: Path) -> None:
    path = tiny_store(tmp_path / "w.db")
    db = sqlite3.connect(path)
    old = {"kind": "display", "slots": [{"ad_unit": LEADER, "sizes": [], "targeting": {}, "hb": {}}],
           "page_targeting": {}, "consent": {}}  # fmt: skip
    db.execute(
        "INSERT INTO parsed (request_row, parser, version, data) VALUES (1, 'gam_request', 1, ?)",
        (json.dumps(old),),
    )
    db.commit()
    db.close()
    ctx = advisor_tools.ToolContext.open(path, 1)
    out = advisor_tools.run(ctx, "ad_server", {})
    ctx.close()
    assert out["ad_units"][0]["requested"] == 1
    assert "winad analyse" in out["note"] and "No GPT render events" in out["note"]
    assert json.dumps(ResultRedactor()(out))
