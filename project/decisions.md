# Decisions

Newest first. One line each, with the reason. Link a project doc when there's more to say.

| Date | Decision | Why |
| --- | --- | --- |
| 2026-11-30 | Bid responses are read by one normaliser (`bids.normalise_bids`) for both stored bids and creatives markup; endpoint quirks are keyed on the bid request's host (IX client `casalemedia.com`: price in cents, seat is a buyer seat kept as `buyer_seat`) | Two parsers drifted and both misread IX by 100x; PBS `ix_s2s` bids are in dollars, so the host, not the seat, decides |
| 2026-11-30 | Local rule changes live in `<data dir>/rules.local.yaml`, an overlay merged over the packaged rules (codes merged, null deletes; ignore hosts added; buyers replaced by name; local rules first; `disable` drops a vendor's packaged rules); a full `rules.yaml` override is still honoured as the base | Users get WinAd's rule updates and keep their own edits; the Admin panel writes only the difference |
| 2026-11-30 | API keys are stored in plain `<data dir>/secrets.env` (`NAME=value`, atomic write, mode 600 on POSIX); lookup is env, then that file, then the repo `.env.local` only from a source checkout; status is masked and never returns values | Chosen by Matt over DPAPI / keychain: cross-platform (macOS later) with no new dependency; plaintext protected by per-user permissions |
| 2026-11-30 | The UI may write the user's config files (rules overlay, secrets, enrichment, mappings), never the packaged ones and never captures: each write validated first, atomic, previous file kept as `.bak`; secret writes only from loopback clients | Hand-editing YAML was the slowest step of a spot check (unknown bidder codes); validation keeps a bad edit from breaking classification |
| 2026-11-30 | `api/routes/admin.py` may import `winad.enrich`, lazily inside its enrichment handlers only (the isolation test now allows it and checks that importing the API does not load enrich) | The Admin panel manages enrichment sources and mappings; capture, analysis and every other route still never load it |
| 2026-11-30 | Re-analyse re-resolves `ad_events.vendor` from bidder codes (CLI and UI) | Codes mapped after a capture left stored hook events unattributed |
| 2026-11-29 | The UI is a local web app (React + TypeScript in `ui/`, Starlette API in `winad/api/`, `winad ui`); its build in `src/winad/ui_dist/` is committed and ships as package data | No Node at runtime or in the `.exe`; reachable from the Mac host with `--listen` ([spec](ui-ux-spec.md), [plan](ui-phase-1.md)) |
| 2026-11-29 | UI findings are computed from `checks.py` at request time and cached per session (no findings table yet); mutes live in the browser | Phase I needs ranking and evidence, not cross-session history; a table comes with Compare |
| 2026-11-29 | Prebid hook counts are per bid ID: `bidRequested` fires once per bidder per auction but outcomes fire per bid, and every timeout also fires `noBid`; timeouts are taken out of no-bids | Rates mixed units and went over 100% on live sessions 4 and 5 |
| 2026-11-29 | `outcome='failed'` counts as failed even with a 2xx status | Those rows are browser blocks after the server answered (ORB, CORS), e.g. LiveRamp's envelope; `failure_kind()` names them |
| 2026-11-29 | The query compiler lives in `winad/core/query.py` (re-exported by `api/query.py`) | Analysis (findings evidence) and the API share it without analysis depending on the API |
| 2026-11-29 | Ctrl+C in a capture ends the session, quits the app WinAd launched, and (from the desktop launcher) opens the session in `winad ui` | A user-controlled end to a session; clicking X only hides Medal in the tray |
| 2026-11-29 | `cli/main.py` is the one module outside `winad/enrich/` that may import it, and only lazily inside the `enrich` command; a test enforces this | `winad enrich` must be registered somewhere; every other command must not load enrichment ([spec](enrichment.md)) |
| 2026-11-29 | The publisher's ads.txt is a table-stakes reference: first enrichment source built, no key or config, fetched for the domains the app's own bid requests declare; vendor rules gain `ads_txt` seller domains | Public and present for every deployment; checks seller authorisation and surfaces vendors the classifier lacks ([spec](enrichment.md)) |
| 2026-11-29 | Name mapping between a wrapper's values and WinAd vendors is a per-deployment file, applied at comparison time, with unmapped values flagged and coverage shown | Aditude reports Prebid codes and channel labels; WinAd uses company names; fixes must reach old sessions ([spec](enrichment.md)) |
| 2026-11-29 | Enrichment is optional and deployment-owned: off without config, own data file, no Medal or Aditude values in the package; it only adds reference values beside something WinAd observed | WinAd's value is the on-machine view; wrapper and Sincera reporting already exist and are not rebuilt here ([spec](enrichment.md)) |
| 2026-11-28 | Phase 2 re-cut around exploring a session: checks, hooks, parsers, creatives, HAR, HTML report; REST + SSE API and enrichment deferred | Sessions are minutes-long spot checks ("is this working?"); a live UI isn't needed yet ([spec](phase-2-explore.md)) |
| 2026-11-28 | Read-only Prebid and GPT hooks in Phase 2, not Phase 3 | Exact per-bidder outcomes for client bidders; network parsing alone is best-effort for custom formats |
| 2026-11-28 | Analysis runs over the store and is re-runnable; it re-applies current vendor rules to stored rows | Rules improve after a capture; old sessions stay explorable |
| 2026-11-28 | Keep creatives: images stored once by SHA-256; ad HTML exported and shown only as text | "A data store of actual ads"; rendering ad HTML would fire impression and tracking pixels |
| 2026-11-28 | No trimming of stored data; capture prunes unlabelled sessions older than 14 days | About 45 MB per 10-minute session; labelled sessions are kept until deleted |
| 2026-11-28 | A `requestWillBeSent` without a redirect always starts a new request, even for a known requestId; counts use first hops, not distinct IDs | Chromium reuses renderer request IDs for unrelated requests minutes later (seen 25 times in the soak) |
| 2026-11-28 | The raw recording stops when the pipeline closes open requests at run end | Otherwise `winad verify` reports messages the pipeline never saw |
| 2026-11-28 | Insert-only store: each record written once, when complete; live output comes from memory | Simple single-writer store; no partial rows to reconcile |
| 2026-11-28 | Key requests by requestId per app run, not (session, requestId) | Iframe documents and worker scripts start in one target and finish in another |
| 2026-11-28 | When the app exits mid-capture, relaunch it (max 5 per 10 min); `--on-exit stop` to end instead | Medal restarts itself without the debug flag after updates |
| 2026-11-28 | Post target setup and resume back to back; never await setup replies before resuming | Awaiting froze Medal's ad page for 30 s per load ([phase 0 correction](phase-0-probe.md)) |
| 2026-11-28 | Measure attach overhead as WinAd latency (attach → resume sent) separately from Chromium's resume ack | Ack time reflects Chromium's queue under load, which WinAd can't control |
| 2026-11-28 | `CLAUDE.md` holds north-star instructions only; phase docs and findings live in `./project/`; tasks in `TODO.md` | Keep every session's starting context small and stable |
| 2026-11-28 | Develop and run on the Windows 11 ARM64 VM; build with Claude Code there | Launching and observing Medal only works next to Medal |
| 2026-11-28 | Video hooks target JW Player first, IMA second | Probe saw JW Player's VAST plugin, not IMA ([phase 0](phase-0-probe.md)) |
| 2026-11-28 | Treat the ad page URL's targeting parameters as a data signal | It carries Medal's first-party targeting (placement, PPID, interests, age range) |
| 2026-11-28 | Identify ad pages by Prebid/GPT presence, not target type | Medal's ads run in a `page` target, not a `<webview>` |
| 2026-11-28 | Observer (CDP) tap first; proxy tap in Phase 4 | Richest signal (console, Prebid/GPT internals, frame attribution); no certificate needed |
| 2026-11-28 | Python 3.14 + uv for v0–v1; `.exe` packaging later | Matt can read, debug and own it; nothing here needs C#'s strengths |
| 2026-11-28 | Capture raw (no redaction at capture time); optional `--redact` on export | Inspecting IDs and cookies is the point; data comes from test profiles |
| 2026-11-28 | Video (instream and outstream) and identity signals are in scope from day one | Rolling out video; ID5 and RampID via ATS are live |
| 2026-11-28 | No changes to the target app; launch flags and network routing only | No access to Medal's code; WinAd must work for any Electron app |
