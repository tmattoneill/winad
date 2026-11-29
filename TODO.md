# TODO

Current phase first, then backlog. Tick items off as they land; move finished phases' notes
into their `project/phase-*.md` doc.

## Phase 1: capture core ([spec](project/phase-1-capture-core.md))

- [x] Extract the session manager from `probe.py` into `winad/cdp/sessions.py`; probe uses it
  (also fixes the 30 s ad-page freeze: setup and resume are now posted back to back)
- [x] `tools/make_fixture.py`: cut and redact a short fixture from a recording (`winad/cdp/redact.py`, leak check)
- [x] `ReplayConnection` and reference counter (`winad/cdp/replay.py`, `winad/capture/reference.py`)
- [x] First fixture committed after review (`tests/fixtures/medal-startup-45s.redacted.jsonl.gz`)
- [x] Network request tracker: redirect hops, ExtraInfo pairing (both orders), timings, failures (`winad/capture/network.py`)
- [x] WebSocket tracking: one record per socket; frames stored for classified hosts
- [x] Body capture policy with caps; request bodies via `postData` / `getRequestPostData` (`winad/capture/bodies.py`)
- [x] Console, exception and log records (`winad/capture/console.py`)
- [x] SQLite store: schema v1, WAL, single writer task, migrations (`winad/storage/db.py`)
- [x] Body compression (zstd on 3.14, zlib fallback) (`winad/storage/codec.py`)
- [x] Capture session orchestration with relaunch on app exit or update (`winad/capture/session.py`)
- [x] CLI: `winad capture`, `sessions`, `requests`, `replay`, `verify`
- [x] Replay tests over redacted fixtures; all four Phase 0 recordings verify exactly
- [x] 2-hour soak test on the VM; counts match the raw recording ([results](project/phase-1-capture-core.md))

## Enrichment (optional) ([spec](project/enrichment.md))

- [x] E1 skeleton: `winad/enrich/` config, static registry, `enrichment.db`, reference format, `file` source, `winad enrich` (no-op without config); isolation tests
- [x] E2 mapping layer and `winad enrich map <source>` (`--stub`), tested against a synthetic wrapper file
- [x] E3 ads.txt source, `ads_txt` seller domains on vendor rules, the three ads.txt comparisons (`winad enrich compare`, `winad enrich map ads_txt`)
- [x] E1-E3 reviewed, tested live and merged to `main` (29 Nov)
- [ ] Vendor rules from the ads.txt work list, using observed hosts only: AMX also uses `amxrtb.com`; candidates seen in ad context: TrustedStack (`hb.trustedstack.com`), Infolinks, Rich Audience, ConnectAd, Yahoo (`hb.yahoo.net`), LoopMe. No host seen yet for Contxtful, Goldbach, Hivestack, Insticator, LeagueM, Motorik, PGAM, Rise, Teal, Videoheroes, Vistars, WP, Snack Media, OKO
- [ ] Ask Aditude why Nexx360 (610 bid requests in the soak), Criteo and Bidswitch get bid requests but aren't in medal.tv/ads.txt; find the seller domains for Cootlogix and Yellowblue
- [x] Bidder codes for Prebid bidders `winad check` shows as raw codes (live test, session 3, 29 Nov): add `rise` (Rise, `risecodes.com`), `teal` (Teal, `teal.works`), `league-m` (LeagueM, `league-m.de`), plus `verve` and `dexerto` once their companies are confirmed. Rise, Teal and LeagueM are ads.txt work-list sellers that bid through Prebid with no WinAd rule (done 29 Nov: rise, teal, league-m added; verve and dexerto still unconfirmed)
- [x] Fold `_s2s` server variants into their vendor in the shared bidder-code lookup (`Classifier.vendor_for_code`): `ix_s2s`, `rubicon_s2s`, `msft_s2s`, `unruly_s2s`, `rise_s2s` show as separate bidders in `winad check`; keep the client/server path visible, as the enrichment mapping layer does (done 29 Nov: in `vendor_for_code`; the mapping layer treats `_s2s` as a built-in server suffix)
- E4 (Sincera), E5 (Aditude) and E6 (surfacing) are not started

## Next

- [x] **Bug: bidder rates over 100% in `winad check`** (live sessions 4 and 5, 29 Nov): "CPMStar timed out on 8 of 6 bid requests (133.3%)", and "no bid" above "asked" (OpenX 40 of 16). Fixed in U1: `bidRequested` fires once per bidder per auction but outcomes fire per bid, so hook counts are now per bid ID (timeouts out of no-bids, late bids counted); `winad check` shows one source per row (`src` hook/net) plus the HTTP count
- [ ] Find out why sessions 4 and 5 ran slow: WinAd's attach pause median went from 282 ms (session 3) to 2.8 s and 1.6 s (p95 up to 6.4 s, max 10.8 s), bid request p95 from 0.9 s to 2-2.8 s, and Prebid timeouts from 0 to 245 and 37, while medal.tv API calls stayed at about 100-140 ms (so not the network). Add CPU (WinAd and Medal) to the capture health line, then rerun to tell VM CPU pressure from WinAd's own attach setup

- [ ] Run `tools/dashboard_export.py` on the soak sessions and load them into the WinAd Run Review dashboard (it shows the 45 s fixture for now)
- [ ] Watch for a Medal auto-update during a capture and confirm the relaunch (only crash and tray quit seen so far)
- [ ] Decide whether to trim stored data before Phase 2 retention (~440 MB per 2-hour session: initiator stacks, raw headers and cookies)
- [ ] Capture a Prebid 9.x baseline session before Prebid 11 goes live (date TBC)
- [x] Try the full desktop flow live: shortcut, use Medal, Ctrl+C: Medal closes and `winad ui` opens the session in the browser; also Ctrl+C on `winad ui` while a capture started from the UI is running (tested with fakes only) (desktop flow confirmed 29 Nov, session 6: session saved, Medal closed, UI opened; Ctrl+C on `winad ui` with a UI-started capture still untested live)

## UI Phase I follow-ups ([plan](project/ui-phase-1.md))

- [ ] Bug: `analysis/creatives.py` `_bids_with_markup` misreads IX / Prebid Server VAST responses (picks a non-bid node: prices 4 and 233041, size "23", seat "1"); `winad creatives` shows the same; the UI corrects it only where a hook creative id matches
- [ ] SVG creatives (Criteo, Flashtalking icons) show as placeholders: `/api/blobs` serves SVG as a download; add a sanitised raster or an `<img>`-only SVG route
- [ ] Auctions nav badge uses the hook auction count, so sessions without hooks (e.g. the soak) show none though the screen lists inferred auctions
- [ ] Join client bidders to their request by the auction id (`tid`) many bidders put in the request, instead of vendor + time
- [ ] Findings "new / resolved since baseline" and `seen_in` across sessions (needs findings computed for the baseline too); a baseline picker in the UI
- [ ] Rules from the spec not built yet: rejected bids, price-bucket clipping, deal IDs never winning, duplicate client + s2s calls, consent differences
- [ ] Live: running-auction progress bars, `t` tree and `m` markers; start capture with profile/duration choice; bus-sourced tail lines can't open the drawer (no row id yet)
- [ ] Console findings card and Creatives "open winning auction" / export; VAST as a parsed tree

## Backlog

- [ ] Library detection in all frames, not just each target's main frame (video players in creative iframes)
- [ ] Parse the ad page URL's targeting parameters (`ap`, `ppid`, `appState`, base64 `at`) as a data signal (Phase 3)
- [ ] JW Player event hooks for video (Phase 3); IMA second
- [ ] Identify unknown hosts: `ad-score.com`, `omni-dex.io`, `clean.gg`, owner of `cootlogix.com`
- [ ] Confirm Medal's outstream renderer, and whether Aditude's player is JW Player-based
- [ ] Option to launch the app onto the logged-in desktop when WinAd runs over SSH
- [ ] Flaky: `tests/test_capture_session.py::test_health_samples_recorded` fails about 1 run in 10 (timing)
- [ ] Phase 3: parsers, hooks, auction and video stitching, ID propagation
- [ ] Phase 4: proxy tap, de-duplication, load testing, `.exe` packaging

## Done

- [x] Phase 0 probe: observer tap proven on Medal (28 Nov 2026), see [results](project/phase-0-probe.md)
