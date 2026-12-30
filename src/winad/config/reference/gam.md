# Google Ad Manager in WinAd

What WinAd reads from Google Ad Manager (GAM) and Google Publisher Tag (GPT), and what each
value does and does not tell you. The Advisor's `ad_server` tool reports all of it.

## Two sources: the request and GPT's events

The request is the call to `/gampad/ads` on a doubleclick.net host. GPT sends one for display
slots; the IMA SDK or a VAST tag sends one for video. WinAd reads the ad units, sizes and
key-values from it. GPT's events come from the hooks: `slotRequested`, `slotResponseReceived`,
`slotRenderEnded`, `slotOnload`, `impressionViewable` and `slotVisibilityChanged`. What served
(line item, order, advertiser, creative) comes from `slotRenderEnded`.

## Ad unit path

A display request names its ad units through `iu_parts` and `enc_prev_ius`; WinAd rebuilds
each path, such as `/22887417833/medal_400x300`. The first part is the GAM network code. A video
request names one ad unit in `iu`. One display request with several slots is single request
architecture (SRA).

## Key-values

Slot-level key-values travel in `prev_scp`, one group per slot. Page-level key-values travel
in `cust_params` on a display request; on a video request `cust_params` holds that slot's
key-values. The Prebid keys start with `hb_`: `hb_bidder` (the winning bidder), `hb_pb` (the
GAM price bucket that line items match on), `hb_adid`, `hb_size`, `hb_format`, `hb_deal`,
`hb_cache_id` (video). Keys with a bidder suffix (`hb_pb_rubicon`) appear when the publisher
sends every bidder's values. New captures also keep each slot's key-values as GPT held them
(`targeting` on GPT events) and the page-level ones at `slotRequested`.

## What rendered

- Filled: `slotRenderEnded` with `isEmpty` false. Empty: `isEmpty` true; GAM returned no ad.
- Filled by Google's own demand: GPT's `isBackfill`. The ad came from AdX, AdSense or Open
  Bidding. It has no line item id and no price WinAd can see.
- Line item id, order id (`campaignId` in GPT), advertiser id and creative id name what
  served. They are ids in the publisher's GAM network; the names live in GAM. A Prebid line
  item is an ordinary line item: the slot's `hb_bidder` and `hb_pb` at render say which bid it
  stood for.
- `sourceAgnosticLineItemId` and `sourceAgnosticCreativeId` are set for reservation and
  backfill alike. Yield group ids name the Open Bidding or mediation groups involved.
- Viewable: `impressionViewable`, Active View's standard. Rendered is not viewable.

## Response headers

GAM's response to `/gampad/ads` carries `google-lineitem-id`, `google-creative-id`,
`google-mediationgroup-id` and `google-mediationtag-id`: one value per slot of the request, in
slot order. A positive number is an id in the publisher's network. Google sends -2 or -1 where
no reservation line item served the slot. WinAd keeps the number and does not say which case
it is; GPT's `slotRenderEnded` tells empty from Google demand. These headers work on sessions
with no hooks.

## Privacy and identity signals on the request

- `npa=1` non-personalised ads; `rdp=1` restricted data processing; `tfcd=1` child-directed;
  `tfua=1` under the age of consent; `ltd=1` limited ads.
- `gdpr`, `gdpr_consent` (the TC string), `addtl_consent`, `us_privacy`, `gpp`, `gpp_sid`.
- `ppid`: the publisher provided identifier. `a3p`: encrypted secure signals from ID
  providers. WinAd records that each was sent, never its value.

## Video settings

On a video request: `vpos` (preroll, midroll, postroll), `vpmute` (muted start), `vpa` (auto
or click to play), `plcmt` (the IAB placement type), `vad_type`, `ad_rule`, `min_ad_duration`
and `max_ad_duration`, `sdkv` (the IMA SDK version).

## Every other parameter

A request carries many parameters Google does not document. WinAd keeps the name of each one
sent (`request_parameters_seen`), so a new or missing parameter shows up when two sessions are
compared. It does not claim to know what the undocumented ones mean.

## What WinAd cannot see

Prices paid, AdX and Open Bidding bids, line item names, priorities and rates, pacing, and
anything decided inside GAM. Those are in GAM's own reports. GAM's display response body
(`ldjh`) is undocumented; WinAd reads only the ad unit and size from it.
