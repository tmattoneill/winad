# Plan

Working summary of the build plan. The full version, with the data model, API design and risk
register, is the "WinAd: Electron Ad Monitor Build Plan" doc in the claude.ai WinAd project.

## Architecture in one paragraph

Two capture taps feed one pipeline. The **observer tap** launches the app with
`--remote-debugging-port`, attaches to every page, iframe and worker over CDP (auto-attach,
flattened sessions, paused on start), and collects network, console and injected-hook events.
The **proxy tap** (later) routes the app through a local MITM proxy for traffic the observer
can't see, such as the Electron main process. The pipeline classifies requests by vendor and
category, parses ad protocols, stitches auctions and video timelines, and stores everything in
SQLite. A localhost API and the `winad` CLI read from the store; HAR files are exported from it.

## Phases

| Phase | Scope | Done when | Status |
| --- | --- | --- | --- |
| 0. Probe | Launch Medal with the flag, attach everywhere, print ad traffic, detect libraries | Observer tap proven on Medal | Done 28 Nov 2026 ([results](phase-0-probe.md)) |
| 1. Capture core | Session manager, full network correlation, bodies, console, SQLite store, reconnect | 2-hour Medal session, no missed first requests, counts match DevTools | Done 28 Nov; auto-update relaunch not yet seen live ([results](phase-1-capture-core.md)) |
| 2. Storage, HAR, API, CLI | HAR 1.2 export, REST + SSE API, CLI commands, retention | Start, tail and export a filtered HAR from the terminal | Planned |
| 3. Ad intelligence, video, identity | Rules, GAM/OpenRTB/VAST parsers, Prebid/GPT/JW Player/TCF hooks, auction and video stitching, ID propagation, ad-page targeting | Auctions, video plays and ID presence per bidder match what DevTools shows | Planned |
| 4. Proxy tap and hardening | mitmproxy-based tap, de-duplication, main-process traffic, load testing, packaging | Full day unattended with acceptable overhead | Planned |

Estimated total: 6–7 weeks of focused work for one developer.

## Known constraints

- Prebid 9.x now, 11.x in testing: capture a 9.x baseline before 11 ships.
- Video and identity are day-one requirements, built alongside display.
- WinAd runs only during test sessions; it is not an always-on service.
- HAR files are distributed manually; WinAd only writes them.
