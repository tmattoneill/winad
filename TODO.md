# TODO

Current phase first, then backlog. Tick items off as they land; move finished phases' notes
into their `project/phase-*.md` doc.

Phase 1 (capture core) is done; its checklist is in [phase-1-capture-core.md](project/phase-1-capture-core.md#build-checklist).

## Code review, 5 Dec ([findings](project/code-review-2026-12-05.md))

- [x] P1 findings 1-11 and P2 findings 12-26 fixed and merged (PRs #3-#12, 7 Dec). Also: a start-up timeout no longer relaunches Medal, and `HEARTBEAT_FAILED` is gone
- [x] P3 findings and the follow-ups above fixed and merged (PRs #13-#19 plus two commits on main, 7 Dec). Browser check found and fixed two more: a restarted `winad ui` left open tabs on NOT REACHABLE, and its port probe moved to the next port after a quick restart
- [x] Re-run `winad analyse` on stored sessions (bid parser v6: sizes from ad objects only, USD default, `bid_id`; VAST parser v3). Done 17 Dec on the native box, sessions 1-12 (13-18 were captured with the current parsers); 4 and 9 have no ad traffic
- [ ] Check the price labels (`feat/price-labels`: one name per price, Prebid adjustments shown) look right across the existing recorded sessions
- [ ] Smoke-test the macOS launch path end to end now that `feat/macos` is merged (needs the Mac)
- [ ] A real Medal capture on the VM to check the capture fixes: slow heartbeats and start-up stalls must not close Medal; watch for `startup_errors` in the run stats and `HOOK` lines
- [ ] `winad ui` refuses to start with no database, so a first-time user never sees the UI's "No sessions yet" screen with Start capture
- [ ] A key for an enrichment source set only in the shell (`key_env` in `enrichment.yaml`) still reaches the launched app; the launcher may not import `winad.enrich`
- [ ] Not seen in a browser: the error boundaries (unit tests only)
- [ ] Deferred from P2: `(time, id)` cursors for live lists (finding 15); `run` on the findings, creatives and live routes (finding 21; those screens say "all runs" for now)
- [ ] Known redaction limits: a `/home/...` `:path` header fails the fixture check without being scrubbed; lower-case `c:/users/...` is not matched

## Advisor ([plan](project/advisor.md))

- [x] A0: providers (local, Anthropic key, OpenAI key, key checks), `winad ask` and `winad advisor check` against a stored session; fake-provider tests (20 Dec, `function/advisor`)
- [ ] Run `winad analyse` on stored sessions for bid parser v7 (`imp_floors`), so `floors` can report per ad unit
- [ ] Capture a session with the new hooks and check `prebid_floors_module` fills in (needs Medal's floors module on)
- [ ] Run `winad analyse` on stored sessions for GAM parser v2 (privacy flags, video settings, `served` from response headers)
- [ ] Capture a session with the new GPT hooks and check `ad_server` shows line items, orders and all key-values for Medal's ad units
- [ ] Decide whether to add the Ad Manager API as an enrichment source, for line item, order and advertiser names
- [ ] Try A0 for real: Ollama with `gemma4:12b` on the x64 box, or on the Mac mini over the LAN (`allow_lan`), then the ARM VM; an Anthropic key; an OpenAI key
- [x] A1: read-only captured-data tools, the redactor, the tool loop; golden tests on redacted fixtures (22 Dec; [as built](project/advisor.md#a1-as-built-22-dec))
- [ ] A2: reference pack and `reference_search`; floors per ad unit if missing
- [ ] A3: API route (SSE) and the Admin Advisor tab
- [ ] A4: the Advisor pane (YieldScope)
- [ ] A5: docs, README "Set up the Advisor", version bump
- [ ] A6 (later): SSO / OAuth sign-in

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

- [x] LiveRamp 401s explained (LiveRamp, 30 Nov): PID 13310 is Amazon's RTIS, not Medal's ATS; WinAd now labels it "Amazon (LiveRamp RTIS)" and checks RampID coverage before calling an ID provider failure serious
- [ ] Ask Amazon APS to approve medal.tv on its LiveRamp RTIS PID (APS bid requests carry no RampID)
- [x] Medal bid requests lose ~1.4 s client side (median 1,641 ms vs 205 ms for the same SSPs in Chrome; server wait equal at ~170 ms): rerun on the native box to tell x64 emulation from Medal's ad view (likely cause of the 60-87% timeouts). Done 2 Dec: three native runs had median SSP POSTs of 126, 109 and 92 ms and 29, 0 and 1 timeout events, so Medal's ad view isn't slow by itself; the VM is the likely cause (emulation or CPU not told apart)
- [x] Does Medal's main process carry ad traffic WinAd can't see? (2 Dec, `tools/netlog.py`, native session 2): no ad hosts found; main process reached medal.tv, LaunchDarkly and storage.googleapis.com. 7 Chromium addresses stayed unexplained; UDP and very short connections aren't covered
- [ ] Ask Medal whether LaunchDarkly flags control ad settings (the main process fetches them, so WinAd doesn't see them)
- [x] Check WinAd isn't slowing Medal: compare CPU and hosts with and without WinAd over a few repeats (attach pause median 54-88 ms on the native box). Done 17 Dec, `tools/slowcheck.py` on the native box, 8 runs of each, 4 min each, both orders: Medal CPU median 185 s either way, system CPU 24%, peak memory 5.2-5.3 GB; WinAd's own CPU median 10 s a run (about 4% of one core); 0 records dropped. Fewer remote addresses "with" when it ran second turned out to be run order: whichever launch comes second in a pair reaches fewer addresses (111-127 against 152-173), so don't compare back-to-back captures by host count
- [ ] `tools/slowcheck.py --all` always runs "without" first; add an option to reverse or interleave the order (17 Dec reversed runs used a one-off script)
- [x] DevTools parity (2 Dec, Chrome with `--full`, one news page, about 50 s): all 1,072 requests in the DevTools HAR were in WinAd, with every POST body; 33 more were only in WinAd (31 outside the HAR's time span, 2 unfinished). Not yet compared for Medal itself, or for pages with much video; `data:`, `blob:` and `file:` requests are only counted
- [x] Two failed requests had an HTTP status in DevTools but none in WinAd (403 blocked by ORB, 200 aborted): the status arrives in `responseReceivedExtraInfo` just after `loadingFailed`; a failed request that reached the network now waits up to 1 s for it
- [ ] Ad bodies lost when a frame closes first (32, 46 and 15 per native session, mostly HTML documents): left alone, since pausing responses would break "observe, never modify"; look at session 2's 0.3-0.6 s losses if the number grows
- [x] Ad videos showed "unknown": VPAID VASTs name the video in `AdParameters`, now read (2 Dec; all 14 Amazon videos in the three native sessions named after a re-analysis)
- [ ] Ad videos still poorly named: Google Campaign Manager files are all titled "In-Stream Video"; YouTube ads in GAM responses (one seen) sit in undocumented escaped JavaScript
- [x] Creatives matched 5 of 45 wins in a video-heavy session (8): all 45 now match, and ad videos are cards linked to the win that played them (2 Dec). Sessions captured before today need `winad analyse` for their Amazon videos
- [ ] Creatives: winning VASTs not yet linked to a video: 4 Intuit (Index Exchange via Amazon, session 1), 1 Kueez and 1 ASML (session 8); wins with no matching bid: TripleLift (2, session 2), Rubicon (1, session 3)
- [x] Google-filled ads missing from Creatives (2 Dec): now listed from GPT's `isBackfill` renders and the GAM response; works on stored sessions without re-analysis
- [ ] Creatives: filled GAM line items that aren't Prebid (direct or house ads, the 1x1s) are still not listed
- [ ] Creatives: images inside ad HTML as `data:` URIs are counted, not saved
- [x] Creatives: ad-sized images not linked to their ad (2 Dec): joined by one-off IDs and through nested pages, including the Post Office pieces
- [ ] Creatives: winning ads built from many pieces (Post Office) are linked, but each piece is its own card; group them
- [ ] Creatives: Amazon (APS) ads drawn outside Prebid are only loose images (4 ads in session 2, 1 in session 3)
- [ ] Creatives: one-off IDs show two TripleLift ads drawn in session 2 whose wins are the two still unmatched; use that to match wins
- [x] **Chrome capture** (`winad capture chrome`, Chrome - WebAds shortcut, Live screen app picker); sessions record the app and the sites visited. Smoke-tested: 45 s on medal.tv logged out, consent not given: page traffic only, no Prebid/GAM
- [ ] Capture medal.tv in Chrome signed in with consent given, and compare with a Medal app session (bidders, IDs, the LiveRamp pid 13310 call)
- [ ] Try Discord and Twitch as profiles (Discord is Electron like Medal; Twitch on the web via Chrome)
- [ ] Chrome's own UI targets (`chrome://omnibox-popup`) and built-in extension workers are attached: harmless (no network) but could be skipped
- [x] **Bug: bidder rates over 100% in `winad check`** (live sessions 4 and 5, 29 Nov): "CPMStar timed out on 8 of 6 bid requests (133.3%)", and "no bid" above "asked" (OpenX 40 of 16). Fixed in U1: `bidRequested` fires once per bidder per auction but outcomes fire per bid, so hook counts are now per bid ID (timeouts out of no-bids, late bids counted); `winad check` shows one source per row (`src` hook/net) plus the HTTP count
- [ ] Find out why sessions 4 and 5 ran slow: WinAd's attach pause median went from 282 ms (session 3) to 2.8 s and 1.6 s (p95 up to 6.4 s, max 10.8 s), bid request p95 from 0.9 s to 2-2.8 s, and Prebid timeouts from 0 to 245 and 37, while medal.tv API calls stayed at about 100-140 ms (so not the network). Add CPU (WinAd and Medal) to the capture health line, then rerun to tell VM CPU pressure from WinAd's own attach setup

- [ ] Run `tools/dashboard_export.py` on the soak sessions and load them into the WinAd Run Review dashboard (it shows the 45 s fixture for now)
- [ ] Watch for a Medal auto-update during a capture and confirm the relaunch (only crash and tray quit seen so far)
- [ ] Decide whether to trim stored data before Phase 2 retention (~440 MB per 2-hour session: initiator stacks, raw headers and cookies)
- [ ] Capture a Prebid 9.x baseline session before Prebid 11 goes live (date TBC)
- [x] Full desktop flow live: shortcut, use Medal, Ctrl+C: Medal closes and `winad ui` opens the session in the browser (confirmed session 6, 29 Nov; full lifecycle re-confirmed by Matt 30 Nov)
- [ ] Ctrl+C on `winad ui` while a capture started from the UI is running (tested with fakes only)

## UI Phase I follow-ups ([plan](project/ui-phase-1.md))

- [x] Bug: IX client bids misread (`htlb.casalemedia.com/openrtb/pbjs`): price is integer cents and `seatbid.seat` is IX's buyer seat ("1", "4996833", "233041"), but `analysis/bids.py` and `analysis/creatives.py` `_bids_with_markup` read them as dollars and bidder code; the error reaches findings (highest bid), checks, auctions and `winad creatives` (done 30 Nov: one normaliser, `bids.normalise_bids`, for both; IX price / 100, seat to `buyer_seat`; also PBS cached-VAST URLs, string prices and imp-size fallback; re-run `winad analyse` on old sessions)
- [x] SVG creatives (Criteo, Flashtalking icons) show as placeholders: `/api/blobs` serves SVG as a download; add a sanitised raster or an `<img>`-only SVG route (done 30 Nov: sandboxed `image/svg+xml` for `<img>` loads only, any other fetch destination still downloads; SVG sizes read, so small SVG icons are now hidden like PNG icons)
- [x] Auctions nav badge uses the hook auction count, so sessions without hooks (e.g. the soak) show none though the screen lists inferred auctions (done 30 Nov: summary `auctions` = hook + inferred via `count_auctions`, same split as the list; Findings KPI stays hook-based)
- [x] Bug: Auctions list and detail returned 500 when a bidder won with a bid that arrived after `auctionEnd` (session 7) (fixed 30 Nov)
- [x] Join client bidders to their request by the auction id (`tid`) many bidders put in the request, instead of vendor + time (done 30 Nov: bidId in the body first, then auction id + vendor, then vendor + time on what is left; PBS calls by auction id too; sessions 3-7 went from ~70% to 90-96% of client bidders joined, 68-87% by id; old sessions need `winad analyse` again for the request ids)
- [ ] Capture `transactionId` in the hooks so ad-unit-only bidders (smaato, smilewanted, 3lift, amspbs) can join by transaction id
- [ ] Bidder code aliases the classifier names wrongly or not at all, found by the bidId join: `vidazoo` sends to `prebid.cootlogix.com`, `dexerto` to `omni-dex.io`, `verve` to Smaato, `league-m` and `pubxai` to Nexx360, `rise` to Yellowblue; `teal` still joins nothing
- [ ] Findings "new / resolved since baseline" and `seen_in` across sessions (needs findings computed for the baseline too); a baseline picker in the UI
- [ ] Rules from the spec not built yet: rejected bids, price-bucket clipping, deal IDs never winning, duplicate client + s2s calls, consent differences
- [ ] Live: running-auction progress bars, `t` tree and `m` markers; start capture with profile/duration choice; bus-sourced tail lines can't open the drawer (no row id yet)
- [ ] Console findings card and Creatives "open winning auction" / export; VAST as a parsed tree

## Admin panel ([spec](project/ui-ux-spec.md))

- [x] Admin panel at `#/admin` (30 Nov): API keys in `<data dir>/secrets.env`, bidder codes with "unmapped codes seen" and one-click map, local rules and ignore hosts (`rules.local.yaml` overlay), buyers, enrichment sources and mappings; reload without restart; re-analyse a session (also re-resolves `ad_events.vendor`). Checked in a real browser and end to end on a copy of the data
- [ ] Map `verve` and `dexerto` in the panel once their companies are confirmed (79 and 52 events in session 7); promote stable local codes into the shipped `rules.yaml`
- [ ] Edit local rules in place (today: add and remove only); allow removing shipped ignore hosts
- [ ] Mapping coverage needs a prior `winad enrich` snapshot; offer to take one from the panel

## Backlog

- [ ] Library detection in all frames, not just each target's main frame (video players in creative iframes)
- [ ] Parse the ad page URL's targeting parameters (`ap`, `ppid`, `appState`, base64 `at`) as a data signal (Phase 3)
- [ ] JW Player event hooks for video (Phase 3); IMA second
- [ ] Identify unknown hosts: `ad-score.com`, `omni-dex.io`, `clean.gg`, owner of `cootlogix.com`
- [ ] Confirm Medal's outstream renderer, and whether Aditude's player is JW Player-based
- [ ] Option to launch the app onto the logged-in desktop when WinAd runs over SSH
- [ ] Flaky: `tests/test_capture_session.py::test_health_samples_recorded` fails about 1 run in 10 (timing)
- [ ] Two tests fail on Windows (x64 box, 17 Dec): `test_api_admin.py::test_a_mapping_path_that_leaves_by_a_symlink_is_refused` (creating a symlink needs Developer Mode or admin, WinError 1314; skip when it can't be made) and `test_dashboard_export.py::test_a_hash_or_question_mark_in_the_path_still_opens_that_store` (`?` is not allowed in Windows file names, WinError 123; use `#` only on Windows)
- [ ] Phase 3: parsers, hooks, auction and video stitching, ID propagation
- [ ] Phase 4: proxy tap, de-duplication, load testing, `.exe` packaging

## Done

- [x] Phase 0 probe: observer tap proven on Medal (28 Nov 2026), see [results](project/phase-0-probe.md)
