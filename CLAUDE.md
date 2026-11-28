# WinAd: context for Claude Code

WinAd observes, stores and reports the advertising traffic of an Electron desktop app on Windows,
starting with Medal (medal.tv's desktop client). It launches the app with Chromium's
`--remote-debugging-port` and listens over the Chrome DevTools Protocol (CDP). It never modifies
the app, its binary or its traffic. Hooks injected into pages are listeners only: never call
`requestBids`, `refresh` or change targeting.

Owner: Matt (Medal ad ops / revenue). Strong in Python and JS/TS; new to C#. This is a testing
and troubleshooting tool for a handful of Medal team members, run only during test sessions.

Full build plan (phases, data model, API, risks): the "WinAd: Electron Ad Monitor Build Plan"
doc in the claude.ai WinAd project. Summary below.

## Stack and conventions

- Python 3.14 via `uv` (`requires-python >=3.12`). Windows 11 ARM64 VM in Parallels; Medal is x64
  under emulation, which is fine since WinAd talks to it over a local port.
- `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`, `uv run pyright` must all pass
  before committing. Write tests against recorded CDP traffic where possible.
- Keep v0–v1 Python only (no Node/TS until a front end exists). A packaged `.exe` comes later,
  so: ship config/JS as package data, resolve paths through `winad.paths`, no dynamic imports.
- Data lives in `%LOCALAPPDATA%\WinAd\` (override with `WINAD_HOME`). Never commit recordings:
  `cdp.jsonl` holds cookies, IDs and the user's first-party targeting.

## Where things are

- `src/winad/cli/main.py`: `winad` command (`probe` today)
- `src/winad/probe.py`: Phase 0 probe (attach, live output, library detection, summary/verdict)
- `src/winad/cdp/connection.py`: CDP client over one websocket in flattened mode + recorder
- `src/winad/launcher.py`: resolve exe from `app-x.y.z` folders, close running copies,
  relaunch with the debug port, wait for DevTools
- `src/winad/core/classifier.py` + `config/rules.yaml`: URL -> vendor/category; `ignore_hosts`
  keeps first-party traffic out of reports
- `src/winad/config/profiles/medal.yaml`: Medal app profile

## What the first probe showed (28 Nov 2026)

- Observer approach works: auto-attach with pause-on-start, nothing attached late.
- Medal's UI is a `file://` page from `app.asar`. Ads run in a separate page target that loads
  `https://medal.tv/ads/billboard_multi_large?...` about 65 s after launch and reloads when app
  focus changes. Not a `<webview>`. Each session spawns 100+ short-lived creative iframes (OOPIFs).
- The ad page URL carries first-party targeting: placement (`ap`), `ppid`, `uid`, `appState`,
  and `at` (base64 JSON: game/genre interests, age range, ad key-values). Parse it as a data signal.
- Prebid.js 9.19.0 (`pbjs`), 4 ad units, bidderTimeout 1800 ms, s2s on. 34 bidder codes; 11
  have `_s2s` twins. s2s goes to several hosted Prebid Servers (Magnite's
  `prebid-server.rubiconproject.com`, `amspbs.com`, `a.bids.ws`, `prebidsrvr.cootlogix.com`).
  Prebid 11 is in testing; capture a 9.x baseline before it ships.
- GPT with 3 slots; TCF and GPP present; ATS and ID5 globals present.
- eids reaching Prebid: id5-sync.com, liveramp.com, euid.eu, pubcid.org, criteo.com, google.com,
  medal.tv. (EUID, not UID2: EU user.)
- Video: JW Player 8.51 VAST plugin loaded (not Google IMA); DV360 VAST, 2mdn media, FreeWheel
  seen. Video hooks should target JW Player first. Instream and outstream are both in scope.

## Next: Phase 1 (capture core)

Session manager in `winad.cdp`, full network correlation (redirect chains, ExtraInfo headers,
timings, failures, WebSockets), ad-only body capture with size caps, console/exceptions/log,
SQLite store (WAL, one writer task), reconnect after Medal restarts or updates. Done when a
2-hour Medal session runs with no missed first requests and request counts match DevTools.
