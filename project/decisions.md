# Decisions

Newest first. One line each, with the reason. Link a project doc when there's more to say.

| Date | Decision | Why |
| --- | --- | --- |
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
