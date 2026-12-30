# WinAd glossary

How WinAd names what it captures. WinAd watches one app on one machine through the Chrome
DevTools Protocol; it never changes the app or its traffic.

## Session, run and capture

A capture is one use of `winad capture`. It stores a session. A session holds one or more runs:
a new run starts each time the app is launched or relaunched during the capture. Sessions are
numbered; `winad sessions` lists them. A session with no end time is still capturing.

## Hooks and network: the two sources

WinAd sees an auction two ways. The network source is the HTTP traffic: bid requests, bid
responses, Prebid Server calls, GAM requests. The hook source is Prebid's and GPT's own events,
read by listeners WinAd adds to the page (`auctionInit`, `bidRequested`, `bidResponse`, `noBid`,
`bidTimeout`, `bidWon`, `adRenderSucceeded`, GPT slot events). Tables mark each row's source as
`hook` or `net`. Hook counts are per bid id: `bidRequested` fires once per bidder per auction,
while outcomes fire per bid.

## Auctions: hook and inferred

An auction with confidence `hook` was reported by Prebid's events. An `inferred` auction was
built from traffic alone, for sessions or pages where the hooks saw nothing. A `partial` auction
is one the hooks saw only part of: a late attach misses `auctionInit`; a capture that stops
first misses `auctionEnd`.

## How a bidder is joined to its bid request

In order of strength: `bid_id` (the request body carries one of the bidder's Prebid bid ids),
`tid` (the body carries the auction id and the request is the bidder's vendor), then
`vendor+time` (the bidder's vendor, starting within a second after its `bidRequested` event).
Prebid Server calls join by auction id, else by falling inside the auction's window.

## Vendors, bidder codes and rules

A vendor is a company, named by WinAd's rules from a request's host and path. A bidder code is
Prebid's name for an adapter (`ttd`, `ix`, `rubicon`); the rules map codes to vendors, and a
`_s2s` suffix means the same vendor called through Prebid Server. A host with no rule is
"unclassified"; a code with no vendor is "unmapped". Rules live in `rules.yaml`, with local
changes in `rules.local.yaml`.

## The four ways a vendor shows up

Bidding directly (seen in the network and in Prebid's events), being called by Prebid Server,
buying impressions through another SSP (spotted from the DSP's hosts inside a winning bid), and
ID syncs.

## Findings and flags

Findings are WinAd's ranked list of problems and insights for a session, each with evidence, an
impact and a next step. Severities are critical, warn, info and insight. `winad check` prints
the same things as flags. Capture trust says how far the capture itself can be relied on.

## Video funnel

Video is followed step by step: video slots offered in bid requests, video bids returned,
Prebid cache, the GAM video request, VAST responses, the video player loading, media files
requested, tracking fired. WinAd says at which step it stops.

## IDs and consent

WinAd reports which user ID sources (ID5, RampID, UID2, SharedID, EUID and others) each
bidder's bid requests carried, as a share of that bidder's requests, and the consent signals on
GAM requests. It never shows ID values to the Advisor.

## Floors

A floor in a bid request is what the bidder was told the minimum price is (`imp.bidfloor` in
OpenRTB). The Prebid floors module's floor is the value Prebid checked a bid against. Both are
in the request's or the bid's own currency.

## Limits to keep in mind

WinAd sees one machine's traffic during a test session. Timings from the ARM64 virtual machine,
where the app runs under x64 emulation, are not the app's own. Traffic from an Electron app's
main process is not visible. Back-to-back captures should not be compared by host count.
