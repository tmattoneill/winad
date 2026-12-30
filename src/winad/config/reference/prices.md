# WinAd price names

WinAd uses one name for each price, on every screen, in the CLI and in the Advisor's answers.
None of them is what was paid. The full rules are in `project/ui-ux-spec.md`, section 3.

## Bidder's bid

What the SSP returned, in its own currency. WinAd reads it from the bidder's own HTTP response.
For a bidder called through Prebid Server it is that bidder's seat in the Prebid Server response
("Prebid Server's bid"). Where an older Prebid version still sets `originalCpm`, that is used
when no response body was captured. It is not converted, not adjusted and not paid.

## Prebid CPM

The CPM Prebid ran the auction on, from the `bidResponse` and `bidWon` hook events. Prebid has
already converted it to the ad server currency and passed it through the publisher's
`bidCpmAdjustment`. It differs from the bidder's bid whenever a conversion or an adjustment
applies. It is not paid.

## GAM price bucket

The Prebid CPM rounded down to the price granularity: the `hb_pb` value on the `/gampad/ads`
request, which GAM line items match on. It is not paid.

## Paid

The clearing price of the impression. WinAd cannot see it. Only the ad server's or the wrapper's
reports have it.

## Aditude CPM (all traffic)

A reference value from the Aditude Insights API when enrichment is set up: what production
traffic earned for the same bidder and ad unit in the 10-minute windows the session covers. It is
not this session's impressions.

## Why the bidder's bid and the Prebid CPM differ

Prebid's order is currency conversion, then the floors check, then `bidCpmAdjustment`, then the
price buckets, then the `bidResponse` event. Same currency and within 0.5%: Prebid used the
bidder's bid as it was. Same currency and a larger gap: a bid adjustment. Different currencies:
converted. A currency missing and a larger gap: unexplained. A bidder adjusted by a steady
percentage across a session gets the finding `bid.adjusted`; differences with no pattern get
`bid.price_mismatch`.

## Other observed values

- Prebid win: a `bidWon` hook event. Prebid won the line item; it is not a GAM impression.
- Rendered: `adRenderSucceeded`, or GPT `slotRenderEnded` with a slot that is not empty. Not
  the same as viewable.
- Viewable: GPT `impressionViewable`.
- Observed Prebid value: the sum of Prebid CPM / 1000 for wins that rendered, in the bid's
  currency. It is not revenue: it has no AdX, direct or Open Bidding prices, and it comes
  before any revenue share or discrepancy.
- Unpriced impression: a GPT slot rendered with no Prebid win. Its value is unknown, not zero.
- Value at risk: the best bid in an auction that ended without a render, and bids lost to
  timeouts, rejections and render failures. An upper bound.

## Rules for quoting money

Name which price a number is. A missing currency is shown as a bare number, never with a
currency sign. Session totals are quoted with their denominator (auctions, rendered
impressions, minutes), so a short test is not read as a rate card. Mixed currencies are kept
apart, never summed.
