# Phase 2: explore a session (spec and status)

**Goal:** after a Medal session of a few minutes, answer "is this working?" and "what is it
doing?" without SQL. WinAd is the glass-bottomed boat on Medal's ad stack: fire it up, run
Medal, then explore what the capture shows. Keep the actual ads.

Re-cut on 28 Nov 2026 from the build plan's "Storage, HAR, API, CLI" phase (see
[decisions](decisions.md)):
- **Explore surface:** CLI plus a self-contained HTML report. The REST + SSE API waits for a
  live UI.
- **Prebid and GPT hooks** pulled forward from Phase 3, with the network parsers the checks
  need.
- **Enrichment** (Sincera, Aditude) designed for, built when there is access.
- **Storage:** sessions are minutes long (about 45 MB per 10 minutes), so nothing is trimmed.

**Done when:**
- `winad check ttd` shows TTD's direct bids (bid or no bid), Prebid Server seat bids, buys
  through other SSPs and syncs, matching a manual query.
- For OpenRTB bidders, hook bidResponse/noBid counts agree with the parsed network responses.
- `winad check video` shows each funnel step, or the break.
- `winad creatives --out` writes the served creatives; the HAR imports into Edge/Chrome
  DevTools; `winad report` opens in a browser.
- Medal's ad page still loads in about 8–9 s with the hooks injected; `winad verify` still
  matches.

## Status (28 Nov 2026)

M0–M7 built, tested (255 tests) and pushed. **M8 live acceptance is pending:** a 10-minute
Medal capture with the hooks, then every command below. Until then the hooks have run only
in Node against fake Prebid/GPT objects, and the checks only on the Phase 1 soak.

| Milestone | What | Commit |
| --- | --- | --- |
| M0 | Bidder codes, buyer hosts, ad context (`ad_pages` in the profile) | `4a5845b` |
| M1 | Schema v2: `ad_events`, `parsed`, `blobs`, `requests.ad_context` | `03d5af2` |
| M2 | Read-only Prebid and GPT hooks (`hooks/adhooks.js`) | `d313906` |
| M3 | Parsers: bids (OpenRTB + custom formats), VAST, GAM, IDs | `a6f7343` |
| M4 | `winad check` (overview, vendor, video, ids) | `fd3a165`, `5975ae7` |
| M5 | Creatives: images kept once, bid markup, VAST media | `c86bc09` |
| M6 | HAR export, `winad tail`, retention | `c325dbf` |
| M7 | `winad report` (HTML) | `0d93f1a` |

## Commands

```powershell
uv run winad capture medal --duration 600 --label my-check   # analysed automatically at the end
uv run winad check                       # overview: bidders, other vendors, flags
uv run winad check ttd                   # one vendor (bidder code or part of a name)
uv run winad check video                 # video funnel, and where it breaks
uv run winad check ids                   # user IDs per bidder
uv run winad creatives --out C:\temp\ads # creatives: images, bid markup (.txt), VAST media
uv run winad report                      # HTML report in %LOCALAPPDATA%\WinAd\reports\
uv run winad har -o ads.har --vendor kueez
uv run winad tail --vendor ttd           # from a second terminal during a capture
uv run winad analyse 3                   # re-run parsers and current rules on session 3
uv run winad sessions delete 3           # or: winad prune --older-than 14d
```

## Design

- **Hooks** (`src/winad/hooks/adhooks.js`) are injected into page targets with
  `Runtime.addBinding` and `Page.addScriptToEvaluateOnNewDocument`, posted in the existing
  setup batch before the target resumes. They poll for the page's own `_pbjsGlobals` and
  `googletag`, never create globals or stub queues, and only call `onEvent`, `getEvents`,
  `getConfig`, `getAdserverTargeting` and `pubads().addEventListener`. Prebid: auctionInit,
  bidRequested, bidResponse, noBid, bidTimeout, bidRejected, auctionEnd (with a targeting
  snapshot), bidWon, adRenderSucceeded/Failed, plus a config snapshot and `getEvents()`
  back-fill. GPT: slotRequested, slotResponseReceived, slotRenderEnded, slotOnload,
  impressionViewable. A Node test runs the real script against fakes that throw on any
  behaviour-changing call.
- **Analysis runs over the store**, after capture and replay or with `winad analyse`, and
  can be re-run. It re-applies the current vendor rules to the session (rules improve after a
  capture) and rebuilds ad context from the stored target tree for older sessions. Parsed
  output goes to the `parsed` table.
- **Bid parsing:** OpenRTB exactly (Prebid Server and about half the client bidders); other
  formats through a generic walk for bid-like objects (positive price or CPM). 204, an empty
  body or no bid-like object counts as no bid. Buyers (DSPs) are recognised by hosts inside
  each bid (`buyers` in `rules.yaml`).
- **Creatives:** images from ad vendors or the ad page tree go into the content-addressed
  `blobs` table (stored once by SHA-256, with dimensions); images under 200 bytes are
  pixels and aren't fetched. Ad HTML is exported as `.html.txt` and shown escaped in the
  report, never rendered, because rendering it would fire tracking.
- **Retention:** capture first deletes unlabelled sessions older than 14 days
  (`--keep-days`); labelled sessions are kept until deleted. Deleting a session removes its
  raw recordings too (only files under WinAd's captures folder).

## What the checks found in the Phase 1 soak (2 h, 28 Nov)

Run against a copy of the soak database after the fact (no hooks then):
- **13 bidders were asked but never bid**, including OpenX (723), CPMStar, Smaato (846
  each), Nexx360 (602), Xandr, Amazon, OneTag, Sparteo and TripleLift.
- **The Trade Desk:** 278 direct bid requests (banner, $0.02 floor), all answered with
  empty 200s; it bought 11 impressions through Prebid Server and PubMatic (Ticketmaster
  creatives); 67 sync requests, all OK.
- **LiveRamp:** 309 of 329 requests failed; the console shows 304 CORS blocks on
  `api.rlcdn.com/api/identity/envelope`, so the RampID envelope may never be fetched.
  **Corrected 30 Nov 2026:** those calls are Amazon's LiveRamp RTIS integration (PID 13310,
  from apstag), which LiveRamp rejects with 401 "origin not allowed" because medal.tv is not
  on Amazon's approved domains. Medal's own ATS (PID 14471, `/v2/`) returns 200 every time,
  and RampID is in 90-96% of bid requests (sessions 2-7); APS requests are the ones without it.
- **Video:** about 5,100 bid requests offered video (mostly outstream, placement 5); 11
  video bids came back; no GAM video (VAST) request was made. 17 VAST responses (DBM,
  StackAdapt, RhythmOne): all 56 impression pixels fired, but only 11 of 21 ads with
  quartile tracking fired `start`, so about half the video ads that loaded never played.
- **IDs:** Amazon, Vidazoo and Equativ bid requests carry none of the IDs (ID5, RampID,
  SharedID, EUID, Criteo, PAIR) that 96% of other bid requests carry (Amazon's format may
  pass them differently).

## M8: live acceptance (to do)

1. `uv run winad capture medal --duration 600 --label phase2-acceptance`, using Medal
   normally. Expect `LIB prebid …`, then `BID`/`GAM` lines; the ad page within about 9 s.
2. `winad check`, `winad check ttd`, `winad check video`, `winad check ids`: compare TTD and
   one OpenRTB bidder with a manual query.
3. `winad creatives --out …`, `winad report`, `winad har -o ads.har`, then import the HAR
   into Edge DevTools (Network > Import).
4. `winad verify` on a `--record` run.
5. Cut a new redacted fixture with hook events and bid bodies (`tools/make_fixture.py`);
   Matt reviews the leak report before it is committed.

## Deferred

- REST + SSE API and token auth, when a live UI is wanted.
- Enrichment: an `enrichment` cache table and `winad enrich` once there is a Sincera token
  or an Aditude API; only non-personal values (domains, seller IDs) are sent out.
- Phase 3: auction stitching across hooks, PBS and GAM; identity storage events; IMA and
  JW Player event hooks; the CDP Media domain.
