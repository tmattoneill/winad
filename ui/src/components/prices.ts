// Prices in words: one name per number, the same on every screen (project/ui-ux-spec.md,
// section 3). Mirrors src/winad/core/money.py; keep the two in step.
//
//   bidder's bid      what the SSP returned (its HTTP response, its Prebid Server seat, or
//                     Prebid's originalCpm), in its own currency
//   Prebid CPM        what Prebid ran the auction on: converted, then bidCpmAdjustment applied
//   GAM price bucket  hb_pb: the Prebid CPM rounded down to the price granularity
//   paid              the clearing price, which YieldScope never sees

import { fmtMoney } from "./format";

export const BIDDERS_BID = "bidder's bid";
export const PBS_BID = "Prebid Server's bid";
export const ORIGINAL_BID = "bidder's bid (Prebid originalCpm)";
export const PREBID_CPM = "Prebid CPM";
export const PRICE_BUCKET = "GAM price bucket";
export const NOT_PAID = "paid: not visible to YieldScope";

/** Header tooltips: what each number is, and that none of them is what was paid. */
export const PRICE_HELP = {
  prebid:
    "Prebid CPM: the price Prebid ran the auction on, after currency conversion and any bid adjustment. A bid, not what was paid.",
  bidder:
    "Bidder's bid: the price in the bidder's own response, before Prebid converts or adjusts it. Not what was paid.",
  bucket: "GAM price bucket (hb_pb): the Prebid CPM rounded down to the price granularity; what GAM line items match on. Not what was paid.",
} as const;

export type BidderBidVia = "bidder" | "pbs" | "prebid_original";

export interface BidderBid {
  cpm: number;
  currency: string | null;
  via: BidderBidVia;
}

/** How the Prebid CPM relates to the bidder's bid (analysis/auctions.py `price_step`). */
export interface PriceStep {
  kind: "same" | "adjusted" | "converted" | "unclear";
  pct: number | null;
}

export function bidderBidName(via: BidderBidVia | null | undefined): string {
  if (via === "pbs") return PBS_BID;
  if (via === "prebid_original") return ORIGINAL_BID;
  return BIDDERS_BID;
}

/** Why the Prebid CPM differs from the bidder's bid, in a few words ("" when it doesn't). */
export function stepText(step: PriceStep | null | undefined, bidderCurrency?: string | null): string {
  if (!step) return "";
  if (step.kind === "adjusted" && step.pct !== null) {
    return `${step.pct > 0 ? "+" : "−"}${Math.abs(step.pct)}% in Prebid`;
  }
  if (step.kind === "converted") return bidderCurrency ? `converted from ${bidderCurrency}` : "converted";
  if (step.kind === "unclear") return "differs, currency unknown";
  return "";
}

/** The full chain for a tooltip: "bidder's bid $1.60 → Prebid CPM $1.36 (−15% in Prebid) →
 * paid: not visible to YieldScope". Names a step only when YieldScope saw it. */
export function priceChain(bid: {
  cpm: number | null;
  currency: string | null;
  bidder_bid?: BidderBid | null;
  price_step?: PriceStep | null;
}, bucket?: string | null): string {
  const parts: string[] = [];
  const bb = bid.bidder_bid;
  if (bb) parts.push(`${bidderBidName(bb.via)} ${fmtMoney(bb.cpm, bb.currency)}`);
  if (bid.cpm !== null) {
    const why = stepText(bid.price_step, bb?.currency);
    parts.push(`${PREBID_CPM} ${fmtMoney(bid.cpm, bid.currency)}${why ? ` (${why})` : ""}`);
  }
  if (bucket !== undefined) parts.push(bucket ? `${PRICE_BUCKET} ${bucket}` : `${PRICE_BUCKET} not seen`);
  parts.push(NOT_PAID);
  return parts.join(" → ");
}
