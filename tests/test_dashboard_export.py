"""Auction detection used by tools/dashboard_export.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import dashboard_export  # noqa: E402

# Test-first spec: remove this skip in the commit that adds find_auctions.
if not hasattr(dashboard_export, "find_auctions"):
    pytest.skip("find_auctions not implemented yet", allow_module_level=True)

find_auctions = dashboard_export.find_auctions


def req(t, vendor, category, *, method="POST", rtype="Fetch", url="https://x.test/bid", target="A"):
    return {
        "wall_time": t,
        "vendor": vendor,
        "category": category,
        "method": method,
        "resource_type": rtype,
        "url": url,
        "outcome": "finished",
        "cdp_session_id": target,
    }


GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"


def test_bursts_become_auctions_with_refresh_and_page_load():
    rows = [
        req(8.6, "InMobi", "ssp", method="GET", rtype="XHR"),  # before the burst: not a bid
        req(9.3, "Prebid Server", "prebid_server"),
        req(9.5, "Kueez", "ssp"),
        req(9.5, "Kueez", "ssp"),
        req(9.6, "Magnite", "ssp", method="GET"),  # GET bid inside the burst counts
        req(10.3, "Google Ad Manager", "ad_server", method="GET", url=GAM),
        req(11.5, "Magnite", "ssp", method="GET"),  # within the tail
        req(13.8, "Sparteo", "ssp", method="GET", rtype="Image"),  # sync pixel
        req(34.7, "Prebid Server", "prebid_server"),
        req(35.0, "Kueez", "ssp"),
        req(35.5, "Google Ad Manager", "ad_server", method="GET", url=GAM),
        req(40.8, "Google Ad Manager", "ad_server", method="GET", url=GAM, target="B"),
        req(41.8, "Kueez", "ssp", target="B"),
    ]
    auctions = find_auctions(rows)
    assert [a["trigger"] for a in auctions] == ["page_load", "refresh", "page_load"]
    assert [a["start"] for a in auctions] == [9.3, 34.7, 40.8]
    assert auctions[0]["bids"] == {
        "Prebid Server": {"n": 1, "failed": 0},
        "Kueez": {"n": 2, "failed": 0},
        "Magnite": {"n": 2, "failed": 0},
    }
    assert [a["gam_calls"] for a in auctions] == [1, 1, 1]
    assert auctions[2]["target"] == "B"


def test_no_bid_traffic_means_no_auctions():
    rows = [req(1.0, "Criteo", "ssp", method="GET"), req(2.0, None, None, method="GET")]
    assert find_auctions(rows) == []
