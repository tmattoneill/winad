"""bid.adjusted and bid.price_mismatch: judging each bidder's Prebid CPMs against its own bids."""

from __future__ import annotations

from typing import Any

import pytest

from winad.analysis import findings


class FakeContext:
    """Just what _price_findings reads; stitching is stubbed below."""

    db = None
    session_id = 1
    classifier = None
    auctions = {f"A{i}" for i in range(10)}

    def vendor_terms(self, names: list[str]) -> str:
        return "vendor:" + ",".join(names)

    def evidence(
        self, query: str | None, count: int, label: str, source: str, **extra: Any
    ) -> dict:
        return {"query": query, "count": count, "label": label, "source": source}


def auction(
    aid: str, code: str, vendor: str | None, prices: list[tuple[float, str | None, float, str]]
):
    bids = []
    for bidders_bid, bidders_cur, prebid_cpm, prebid_cur in prices:
        from winad.analysis.auctions import price_step

        bids.append({
            "cpm": prebid_cpm, "currency": prebid_cur, "unit": "div-1",
            "bidder_bid": {"cpm": bidders_bid, "currency": bidders_cur, "via": "bidder"},
            "price_step": price_step(bidders_bid, bidders_cur, prebid_cpm, prebid_cur),
        })  # fmt: skip
    return {"id": aid, "confidence": "hook",
            "bidders": [{"code": code, "vendor": vendor, "bids": bids}]}  # fmt: skip


def run(monkeypatch: pytest.MonkeyPatch, auctions: list[dict]) -> list[findings.Finding]:
    monkeypatch.setattr(findings, "stitch_session", lambda db, sid, classifier: auctions)
    return findings._price_findings(FakeContext())  # type: ignore[arg-type]


def test_steady_cut_is_an_adjustment(monkeypatch: pytest.MonkeyPatch) -> None:
    auctions = [auction(f"A{i}", "pubmatic", "PubMatic", [(2.0 + i, "USD", (2.0 + i) * 0.85, "USD")])
                for i in range(4)]  # fmt: skip
    [f] = run(monkeypatch, auctions)
    assert (f.rule, f.severity, f.subject) == ("bid.adjusted", "info", "pubmatic")
    assert f.title == "Prebid lowers PubMatic's bids by 15% before the auction"
    assert "Neither number is what was paid" in f.detail
    assert f.impact["auctions_affected"] == 4 and f.items[0]["pct"] == -15.0


def test_raise_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    auctions = [
        auction(f"A{i}", "ttd", "The Trade Desk", [(1.0, "USD", 1.1, "USD")]) for i in range(3)
    ]
    [f] = run(monkeypatch, auctions)
    assert (f.rule, f.severity) == ("bid.adjusted", "warn")
    assert f.title == "Prebid raises The Trade Desk (ttd)'s bids by 10% before the auction"


def test_no_pattern_is_a_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    prices = [(1.0, "USD", 0.7, "USD"), (1.0, "USD", 1.0, "USD"), (1.0, "USD", 0.95, "USD"),
              (1.0, None, 1.3, "USD")]  # fmt: skip
    [f] = run(monkeypatch, [auction("A1", "ix", "Index Exchange", prices)])
    assert (f.rule, f.severity) == ("bid.price_mismatch", "warn")
    assert "1 name no currency" in f.detail


def test_same_prices_conversions_and_thin_evidence_say_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    same = auction("A1", "ix", "Index Exchange", [(1.36, "USD", 1.36, "USD")] * 5)
    converted = auction("A2", "ozone", "Ozone", [(1.0, "EUR", 1.08, "USD")] * 5)
    thin = auction("A3", "criteo", "Criteo", [(1.0, "USD", 0.5, "USD")] * 2)
    assert run(monkeypatch, [same, converted, thin]) == []
