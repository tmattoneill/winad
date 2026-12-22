# WinAd: north star

This file holds only what every session must know: what WinAd is, its principles, its
conventions, and where everything else lives. Phase plans, findings, specs and decisions go in
`./project/` and are indexed below. Tasks go in `TODO.md`. When something here would grow beyond
a line or two, write it in a project doc and link it instead.

## What WinAd is

A local Windows tool that observes, stores and reports every advertising signal an Electron
desktop app sends or receives: Prebid.js and Prebid Server, Google Ad Manager, SSPs,
instream and outstream video, identity and data signals, consent. Medal (medal.tv's desktop
client) is the first target; nothing should be Medal-specific beyond its profile and rules.

It is a testing and troubleshooting tool for Matt (Medal ad ops / revenue) and a few Medal team
members, run only during test sessions. Matt is strong in Python and JS/TS and has long
Unix/macOS experience; Windows is the new part.

## Principles

1. **Observe, never modify.** WinAd launches the app with `--remote-debugging-port` and listens
   over the Chrome DevTools Protocol. No changes to the app, its binary, `app.asar` or its
   traffic. Injected page hooks are listeners only: never call `requestBids`, `refresh`, or set
   targeting.
2. **Capture every signal.** Ads, bids, video, IDs (ID5, RampID, UID2/EUID and the rest), consent
   and first-party data. Unknown things are recorded and flagged, never dropped.
3. **Recordings are private.** Captures hold cookies, IDs and personal targeting. Never commit
   them; only small, redacted fixtures go in `tests/fixtures/`.
4. **Tested against real traffic.** Logic is built and tested against recorded CDP sessions so it
   can be verified without launching the app.

## Conventions

- Python 3.14 via `uv` (`requires-python >=3.12`); the UI front end is TypeScript in `ui/`
  (Node only to build it, never at runtime).
- Before every commit: `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`,
  `uv run pyright` all pass; when `ui/` changed, also `npm run typecheck`, `npm run lint`,
  `npm test` there.
- Packaging-friendly (an `.exe` comes later): config and JS ship as package data, paths resolve
  through `winad.paths`, no dynamic imports.
- Data lives in `%LOCALAPPDATA%\WinAd\` (override with `WINAD_HOME`).
- Dev box: Windows 11 ARM64 VM (Parallels on an M4 Mac); Medal runs as x64 under emulation, so
  don't report its timings as Medal's own. Second box: native x64 Windows 10. Chrome capture
  also runs on macOS.

## Where things are

| Doc | What it holds |
| --- | --- |
| `project/README.md` | Index of project docs and how to add one |
| `project/plan.md` | Phases, milestones and acceptance criteria (summary of the full build plan) |
| `project/decisions.md` | Decisions log, newest first |
| `project/phase-0-probe.md` | Phase 0 results: what the first Medal probe showed |
| `project/phase-1-capture-core.md` | Phase 1 spec: design, modules, schema, tests, done criteria |
| `project/phase-2-explore.md` | Phase 2 spec and status: checks, hooks, parsers, creatives, HAR, report |
| `project/ui-phase-1.md` | UI Phase I build plan, file ownership, U0 as built (API, adding routes/screens) |
| `project/ui-ux-spec.md` | UI/UX spec for the WinAd terminal; Phase I mockups in `project/ui/canvases/` |
| `project/enrichment.md` | Optional enrichment (Sincera, wrapper baselines): scope rules, name mapping, milestones |
| `project/reference/aditude-insights-api.md` | Aditude Insights API v2 reference (key in `.env.local`) |
| `project/reference/sincera-api.md` | Sincera publisher API reference (key in `.env.local`) |
| `TODO.md` | Current tasks and backlog |
| `README.md` | Setup and usage for people running WinAd |

Code map: `src/winad/cli/` (commands), `probe.py` (Phase 0), `cdp/` (DevTools client,
session manager, replay, fixture redaction), `capture/` (network tracker, bodies, console,
pipeline, capture session), `storage/` (SQLite store, codec), `launcher.py`
(find/close/launch the app), `analysis/` (parsers, checks, findings, auctions, creatives and ad
video links), `core/outcome.py` (what counts as a failed request), `core/classifier.py` + `config/rules.yaml` (vendor rules),
`config/profiles/` (app profiles), `core/rules_overlay.py` (`rules.local.yaml` over the
shipped rules), `secrets.py` (API keys: env > `secrets.env` > dev `.env.local`), `api/`
(`winad ui` server: Starlette app, token auth, read-only store access, query language,
`routes/`, Admin panel `routes/admin.py`, `creative_joins.py` which links images to bids),
`enrich/` (optional reference data), `ui/` (React front end, builds to
`src/winad/ui_dist/`), `tools/make_fixture.py` (redacted test fixtures),
`tools/dashboard_export.py` (summary CSVs for the WinAd Run Review dashboard).

The full build plan lives in the "WinAd: Electron Ad Monitor Build Plan" doc in Matt's
claude.ai WinAd project; `project/plan.md` is the working summary.

<!-- DEVCTX:START -->
## Project Context (auto-updated by devctx)

> **IMPORTANT:** When starting a new conversation, greet the user with a brief summary of the project context below — current focus, branch, and any active todos. Keep it to 2-3 sentences. Do not skip this greeting.

**Current Focus:** Two lines of work. UI: YieldScope redesign merged to main (19 Dec); Codex is tidying it up on feat/next in C:\dev\winad (uncommitted). Advisor: A0 built and pushed on function/advisor (2e1f451, worktree C:\dev\winad-advisor): providers (local default, own Anthropic or OpenAI key), winad ask, winad advisor check. Next: try A0 against a real model, then A1 (read-only tools, redactor, tool loop). Plan: project/advisor.md.

**Branch:** `feat/next`
**Last Updated:** 22/12/2026, 09:52:58

### Active Todos
- [ ] [high] Smoke-test macOS launch path end-to-end now that feat/macos is merged (`main`)
- [ ] [high] Advisor: try A0 for real: Ollama with a Qwen2.5 instruct model on the x64 box and the ARM VM, an Anthropic key, an OpenAI key (winad advisor check, then winad ask) (`function/advisor`)
- [ ] [medium] Verify price-label changes render correctly across existing recorded sessions (`main`)
- [ ] [medium] Advisor A3: API route (SSE) and the Admin Advisor tab (add, test and remove a key) (`function/advisor`)
- [ ] [medium] Advisor A4: the Advisor pane in the YieldScope template, both themes, vitest tests and a reference.html sample (`function/advisor`)
- [ ] [medium] Advisor A2: reference pack and reference_search; floors per ad unit if missing (`function/advisor`)
- [ ] [medium] Review and commit uncommitted changes (`feat/next`)
- [ ] [low] Advisor A6 (later): SSO / OAuth sign-in (ant CLI token, then OIDC with PKCE for gateways, then OpenAI if supported) (`function/advisor`)
- [ ] [low] Advisor A5: project/advisor.md, decisions.md, README Set up the Advisor section, version bump (`function/advisor`)

<!-- DEVCTX:END -->
