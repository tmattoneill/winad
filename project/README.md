# Project docs

See the [YieldScope browser design](yieldscope.md) for current visual conventions and theme controls.

Working documents for WinAd: plans, specs, findings and decisions. `CLAUDE.md` at the repo root
links here; it stays short and holds only north-star instructions.

| Doc | Status | What it holds |
| --- | --- | --- |
| [plan.md](plan.md) | Living | Phases, milestones, acceptance criteria |
| [decisions.md](decisions.md) | Living | Decisions log, newest first |
| [phase-0-probe.md](phase-0-probe.md) | Done | First Medal probe: approach validated, findings |
| [phase-1-capture-core.md](phase-1-capture-core.md) | Done | Phase 1 spec, soak results and findings |
| [phase-2-explore.md](phase-2-explore.md) | Built; live acceptance pending | Phase 2: checks, hooks, parsers, creatives, HAR, report |
| [ui-ux-spec.md](ui-ux-spec.md) | UI Phase I built; II not started | UI/UX for the WinAd terminal: screens, findings-first Brief, UI Phase I (five screens) and II; mockups in [ui/canvases](ui/canvases/README.md) |
| [ui-phase-1.md](ui-phase-1.md) | Built | UI Phase I build plan: decisions, file ownership for parallel agents, U0 as built (API endpoints, adding routes and screens, dev mode) |
| [advisor.md](advisor.md) | A0-A1 built; A2-A6 not started | Advisor: plain-language questions, providers (local default, your own key, SSO later), tools, privacy, milestones |
| [enrichment.md](enrichment.md) | E1-E3 built; E4-E6 not started | Optional enrichment: scope rules, sources, reference format, name mapping, milestones |
| [code-review-2026-12-05.md](code-review-2026-12-05.md) | Open | First full code review: findings ranked P1 to P3, with fixes |
| [reference/aditude-insights-api.md](reference/aditude-insights-api.md) | Reference | Aditude Insights API v2: endpoints, params, metrics, dimensions (text of `aditude_api_docs.pdf`) |
| [reference/sincera-api.md](reference/sincera-api.md) | Reference | Sincera publisher API: endpoint, auth, response fields, live findings |

## Adding a doc

- One doc per phase (`phase-N-<name>.md`) for its spec, then its results once done.
- Findings that change direction also get a line in `decisions.md`.
- Add the doc to the table above and to the table in `CLAUDE.md`.
- Never paste raw recordings, cookies, IDs or personal targeting values into these docs.
