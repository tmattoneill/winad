"""Prices in words: one name per number, the same in the CLI, findings, notes and the UI.

A bid passes through four prices and WinAd sees three (project/ui-ux-spec.md, section 3):

    BIDDERS_BID   what the SSP returned (its HTTP response, its Prebid Server seat, or
                  Prebid's originalCpm), in its own currency
    PREBID_CPM    what Prebid ran the auction on: converted, then bidCpmAdjustment applied
    PRICE_BUCKET  hb_pb: the Prebid CPM rounded down to the price granularity, sent to GAM
    paid          the clearing price, which WinAd never sees

The UI mirrors these names in ui/src/components/prices.ts; keep the two in step.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

BIDDERS_BID = "bidder's bid"
PBS_BID = "Prebid Server's bid"
ORIGINAL_BID = "bidder's bid (Prebid originalCpm)"
PREBID_CPM = "Prebid CPM"
PRICE_BUCKET = "GAM price bucket"
NOT_PAID = "paid: not visible to WinAd"

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}


def money(value: float, currency: str | None, *, cpm: bool = False) -> str:
    """Like the UI's fmtMoney: decimals adapt to size, so a tiny value is never "$0.000".
    CPMs get two decimals ("$0.20"). An unknown currency is a bare number, never "$"."""
    symbol = _SYMBOLS.get((currency or "").upper())
    a = abs(value)
    if cpm:
        digits = 2 if a >= 0.1 else 3
    else:
        digits = 0 if a >= 100 else 2 if a >= 1 else 3 if a >= 0.01 or a == 0 else 5
    text = f"{value:.{digits}f}"
    return f"{symbol}{text}" if symbol else f"{text} {currency or ''}".strip()


def bidder_bid_name(via: str | None) -> str:
    """Which "bidder's bid" this is: from the bidder, from Prebid Server, or from Prebid."""
    return {"pbs": PBS_BID, "prebid_original": ORIGINAL_BID}.get(via or "", BIDDERS_BID)


def step_text(step: Mapping[str, Any] | None, bidder_currency: str | None = None) -> str:
    """Why the Prebid CPM differs from the bidder's bid, in a few words ("" when it doesn't)."""
    if not step:
        return ""
    kind = step.get("kind")
    if kind == "adjusted" and step.get("pct") is not None:
        pct = float(step["pct"])
        return f"{'+' if pct > 0 else '−'}{abs(pct):g}% in Prebid"
    if kind == "converted":
        return f"converted from {bidder_currency}" if bidder_currency else "converted"
    if kind == "unclear":
        return "differs, currency unknown"
    return ""


def price_chain(bid: Mapping[str, Any], price_bucket: str | None) -> str:
    """The prices one winning bid went through, left to right, ending with what WinAd can't
    see: "bidder's bid $1.60 → Prebid CPM $1.36 (−15% in Prebid) → GAM price bucket 1.30 →
    paid: not visible to WinAd"."""
    parts = []
    bb = bid.get("bidder_bid")
    if bb and bb.get("cpm") is not None:
        parts.append(
            f"{bidder_bid_name(bb.get('via'))} {money(bb['cpm'], bb.get('currency'), cpm=True)}"
        )
    if bid.get("cpm") is not None:
        why = step_text(bid.get("price_step"), (bb or {}).get("currency"))
        cpm = money(bid["cpm"], bid.get("currency"), cpm=True)
        parts.append(f"{PREBID_CPM} {cpm}" + (f" ({why})" if why else ""))
    parts.append(f"{PRICE_BUCKET} {price_bucket}" if price_bucket else f"{PRICE_BUCKET} not seen")
    parts.append(NOT_PAID)
    return " → ".join(parts)
