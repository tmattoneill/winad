# UI Phase I: build plan

See the [YieldScope browser design](yieldscope.md) for current visual conventions and theme controls.

Status: **Built** (29 Nov 2026), branch `ui/dashboard`. Implements section 10 "UI Phase I"
of [ui-ux-spec.md](ui-ux-spec.md) (U0 to U4: Brief, Live, Auctions, Console, Creatives). The
spec is the source of truth for behaviour; this file records build decisions and who owns
which files while several agents work in parallel.

## Decisions

- **Stack** (spec section 8): Vite + React + TypeScript in `ui/`; TanStack Query for REST,
  Zustand for scope and filter state, hash routing (`#/s/<session>/<screen>`) so the static
  build needs no server-side routes. uPlot only where a time series needs it; waterfalls and
  bars are plain SVG/CSS. No component kit: a small in-repo set in `ui/src/components/`.
- **Look**: follow the Phase I canvases (`project/ui/canvases/`, PNGs in `png/`): Medal design
  tokens (`ds/medal/colors_and_type.css`, copied into `ui/src/styles/tokens.css`), dark,
  `--accent` for focus and primary actions, colour only for state with a glyph (● crit,
  ▲ warn, ✓ ok, i info). Monospace for every number and identifier (Consolas/Cascadia Code
  with system fallbacks; no font files shipped yet). 24 px rows. Mocks show sample data;
  screens show real data only.
- **Server**: Starlette + uvicorn in `src/winad/api/`, bound to `127.0.0.1` (`--listen` adds the
  LAN interface). A random per-launch token: the browser opens `/?token=...`, the server sets an
  HttpOnly cookie named `winad_token_<port>` (cookies ignore ports, so each server gets its own
  name and a second `winad ui` does not log out the first), and every `/api/*` call needs the
  cookie or an `X-WinAd-Token` header. Read-only over the session store (SQLite read-only connections), except capture start/stop
  and markers.
- **`winad ui [--session N] [--port 8765] [--no-browser] [--listen]`** starts the server and
  opens the default browser on the session (latest by default). The built front end ships in
  `src/winad/ui_dist/` as package data, resolved through `winad.paths`; no Node at runtime.
  If `ui_dist` is missing, `winad ui` says how to build it.
- **After a capture**: when the user stops a capture with Ctrl+C (or the duration ends), the
  capture launcher opens the UI on that session in the browser.
- **Query language** (spec section 6): one parser in `src/winad/core/query.py` (moved from `api/query.py`, which
  re-exports it, so `analysis/` does not depend on `api/`) compiling to a SQL
  WHERE clause plus parameters (never string-interpolated values). Phase I fields: free text,
  `vendor:`/`bidder:`, `cat:`, `host:`, `path:`, `method:`, `status:` (incl. `4xx`), `type:`,
  `ms>`/`ms<`, `is:failed`, `is:declined` (HTTP 451), `is:adctx`, `is:bid` (bid requests), `-` negation, commas for OR.
  Unknown fields are reported back, not silently ignored.
- **Findings** (U1) are computed from `analysis/checks.py` at request time for Phase I (no new
  table yet); mutes live in the browser's localStorage. The over-100% rate bug in `checks.py`
  (TODO.md) is fixed as part of U1, because the Brief shows those rates.
- **Checks before every commit**: the four Python checks, plus in `ui/`: `npm run typecheck`,
  `npm run lint`, `npm test`. The built `ui_dist/` is regenerated and committed only at
  integration, never by parallel agents (hashed file names would conflict).

## File ownership while agents run in parallel

Foundation (U0) creates every file below, with placeholders for the screen areas, so parallel
agents only edit files they own.

| Area | Back end (owns) | Front end (owns) |
| --- | --- | --- |
| U0 foundation | `api/app.py`, `api/auth.py`, `api/query.py`, `api/store.py`, `api/routes/sessions.py`, `api/routes/requests.py`, `cli` `winad ui` | `ui/` scaffold, `src/app/*`, `src/components/*`, `src/api/client.ts`, `src/api/core.ts`, `src/drawer/*` |
| U1 Findings + Brief | `analysis/findings.py`, `api/routes/findings.py`, fix in `analysis/checks.py` | `src/screens/brief/*`, `src/api/findings.ts` |
| U2 Live | `capture/bus.py`, `api/routes/live.py`, `api/routes/capture.py`, publish calls in `capture/pipeline.py` | `src/screens/live/*`, `src/api/live.ts` |
| U3 Console + Creatives | `api/routes/console.py`, `api/routes/creatives.py` | `src/screens/console/*`, `src/screens/creatives/*`, `src/api/console.ts`, `src/api/creatives.ts` |
| U4 Auctions | `analysis/auctions.py`, `api/routes/auctions.py` | `src/screens/auctions/*`, `src/api/auctions.ts` |

Each area's route module exposes `routes: list[BaseRoute]`; `api/app.py` mounts the fixed list
of modules (no dynamic imports). Each screen exports a default component; `src/app/screens.ts`
lists them. Tests: `tests/test_api_<area>.py` and `ui/src/**/*.test.ts(x)`.

## Progress

| Step | State |
| --- | --- |
| U0 foundation | **done** (29 Nov 2026), see "U0 as built" below |
| U1 Findings + Brief | **done** (29 Nov 2026): `analysis/findings.py` (every `checks.flags` flag plus ID provider failing, vendor console errors, late bids, capture trust, insights; evidence queries compiled and run), `GET /api/sessions/{id}/findings[?baseline=N\|none]` (cached until the session changes), Brief screen with keyboard, copy-as-note and localStorage mutes. Hook counts in `checks.py` are now per bid ID (no rate over 100%); failed-with-2xx rows stay failed, split by `failure_kind` |
| U2 Live | **done** (29 Nov 2026): `capture/bus.py` (LiveBus + BidderBoard), SSE `/api/live/stream` (bus, store polling ~1 s behind, or final snapshot), `/api/sessions/{id}/live/bidders`, `/api/capture/start|stop|status`; Live screen Bidders + Events modes |
| U3 Console + Creatives | **done** (29 Nov 2026): `/api/sessions/{id}/console` (grouped by normalised message, ad-vendor errors first, entries linked by network request id or the URL a CORS message quotes) and `/api/sessions/{id}/creatives` + `/api/creatives/{sha}` (images joined to bids by URL or frame, markup as text); on soak session 2 the LiveRamp CORS group (304) opens its failed requests; counts match `winad creatives` on sessions 2-5 |
| U4 Auctions | **done** (29 Nov 2026): `analysis/auctions.py` stitches hooks + PBS seats + GAM (hb_adid, else unit + time) at request time, cached per session; inferred fallback from `find_auctions` (moved there from `tools/dashboard_export.py`) |
| Integration polish | **done** (29 Nov 2026): ticker shows findings counts (critical / warn), nav badges (Brief = critical + warn, Auctions, Console errors); `SeverityGlyph` `insight` (◆); money below a cent keeps two significant figures everywhere (`fmtMoney`); shared `app/keys.ts` (`typing`, `useScreenKeys`) and `app/clipboard.ts` (`copyText`); `Table` column `className`/`wrap` and contained scroll-to-selected; Auctions list fits at 1440 and 1280 (compact columns, resizable split, ms column hides under 480 px); auction deep link `?a=<id>` (findings carry `auction`, e.g. `bid.late`); query compiler moved to `core/query.py`; lifespan stops a UI-started capture on server shutdown |
| Build committed (`ui_dist`) | **done** (29 Nov 2026): `src/winad/ui_dist/` un-ignored and committed; `winad ui` serves it from the package path (checked: index, asset, 401 without the token) |

## U0 as built

What the screen agents need. Everything here is in place and tested; extend it, don't edit
U0-owned files (ask first if one truly needs a change).

### Running it

- `uv run winad ui [--session N] [--port 8765] [--no-browser] [--listen] [--db PATH]` starts the
  server (next free port if 8765 is taken), prints and opens
  `http://127.0.0.1:PORT/?token=TOKEN#/s/N/brief`. It opens the store with `Store` once (which
  upgrades a schema-v1 store, like every command); the API itself only ever opens read-only
  connections and answers 409 on a v1 store.
- Build the front end: `cd ui && npm ci && npm run build` (writes `src/winad/ui_dist/`).
  `src/winad/ui_dist/` is committed: rebuild and commit it with any front-end change.
  `pyproject.toml` lists it as a hatch artifact so it ships in the wheel.
- Dev mode with hot reload: in one shell `WINAD_UI_TOKEN=dev uv run winad ui --no-browser`, in
  another `cd ui && WINAD_UI_TOKEN=dev npm run dev`, then open <http://127.0.0.1:5173/>. The Vite
  proxy forwards `/api` to 8765 (override with `WINAD_API`) and adds the token header.
  (PowerShell: `$env:WINAD_UI_TOKEN="dev"` first.) Alternatively open the dev page with
  `?token=...`; the client keeps it in sessionStorage and sends `X-WinAd-Token`.
- The hidden screen `#/s/N/_requests` (nav footer: "Requests (debug)") lists requests with the
  query bar applied; click a row to open the drawer.

### Endpoints (all `GET`, all need the token)

| Path | Returns |
| --- | --- |
| `/api/sessions` | `{items: [{id, label, profile, started_at, ended_at, end_reason, live, minutes, runs, requests, ad_requests, ad_context_requests, prebid_versions}]}`, newest first |
| `/api/sessions/{id}/summary` | `{session: {..., runs: [...]}, duration_s, requests, ad_requests, ad_share, ad_context_requests, failed_requests, console_errors, prebid_versions, hook_events, auctions, bids, bids_source, network_bids, wins, rendered, observed_value: {label, note, rendered_wins, values: [{currency, value, wins, ecpm, per_hour}]}}`. `{id}` may be `latest`. Findings counts are U1's to add (in its own endpoint). |
| `/api/sessions/{id}/requests?q=&sort=&cursor=&limit=&run=` | `{session_id, items: [row], total, next_cursor, query: {q, terms, errors: [{term, reason}]}}`. Sort keys: `time id ms status size vendor host method type`, `-` for descending. |
| `/api/requests/{row}` | `{request: {all columns, timing/initiator/security/cors_error decoded, path, failed}, target, headers: {request|response: {main|raw: {headers, extra}}}, bodies: {request|response: Body}, parsed: [{parser, version, data}], console: [...], redirects: [hops], websocket_frames}`. Body: `{mime_type, size, sha256, blob_sha256, truncated, error, is_image, encoding: text|base64|none, text, base64, clipped}` (text capped at 512 KB, binary at 256 KB). |
| `/api/blobs/{sha256}` | The blob; raster images with their type, anything else as an `application/octet-stream` attachment. Sandboxed CSP. SVG is `image/svg+xml` (inline, sandboxed) only for `<img>` loads; a navigation or frame gets the attachment. |

Errors are JSON `{error, message}`: 400 bad input, 401 no token, 404, 409 old schema, 503 no
database. Every response carries a strict CSP (`default-src 'self'`, no frames, no remote
images): the UI cannot load remote resources even by mistake.

### Back end: adding a route

- Put handlers in your module (`src/winad/api/routes/<area>.py`, already mounted) and append
  `Route("/api/...", handler)` to `routes`. Write plain `def` handlers (Starlette runs them in
  a thread pool) that read `request.app.state.db_path` / `.classifier` / `.live`.
- Helpers in `winad.api.store`: `connect(db_path)` (context manager, read-only, `sqlite3.Row`),
  `resolve_session(db, value)` (None/"latest" -> newest), `page_params(request.query_params)`
  -> `(limit, offset)` and `page(rows_fetched_with_limit_plus_1, limit, offset)` ->
  `(items, next_cursor)`, `loads()` for JSON columns, `body_json(db, body_row)` and
  `body_data(db, body_row)` for bodies, `columns(db, table)` for optional columns. Raise
  `NotFound`, `BadRequest` or `ApiError(status, message, code)`; app.py renders them.
- Filtering: `winad.core.query.compile_query(q, request.app.state.classifier.resolve)` returns
  `where` (over `requests q`), `params`, `errors`, `terms`. Echo `errors` back as the requests
  endpoint does. A screen that filters something other than requests (console, ad events)
  should add its fields in its own module, reusing `tokenize` and the error shape.
- Caching: analysis rewrites vendors, categories and parser output in place, so a cache key
  made of row counts and max ids misses it. Put `analysis_stamp(db, session_id)` from
  `winad.api.freshness` in the key of anything costly (findings, auctions); keep numbers for
  ended sessions in a `ClosedSessionCache` (the session list and summary do), which expires
  after a minute. Register a module-level cache with `register_cache`, so `clear_caches` (rules
  reload, re-analyse, the end of a UI capture's analysis) drops it too.
- Tests: `tests/test_api_<area>.py`; `tests/test_api_core.py` shows the fixture (replay the
  redacted recording, `analyse_session`, `TestClient(create_app(db, TOKEN, ui_dist=...))`,
  header `X-WinAd-Token`). The redacted fixture keeps no response bodies and no hook events, so
  build synthetic rows where needed (see `synthetic` and the observed-value test there).

### Front end: adding a screen

- Your screen file already exists (`ui/src/screens/<area>/<Name>.tsx`, default export, no props)
  and is listed in `ui/src/app/screens.ts`; just replace its body. Put CSS next to it and import
  it from the component.
- Scope and query: `const session = useScope((s) => s.session)`, likewise `s.q`, `s.run`
  (from `ui/src/app/store.ts`). Report how many rows the query matched and any bad terms with
  `useScope.getState().setFeedback({ text: "414 messages", errors })` (shown in the query bar).
- Open a request in the drawer from anywhere: `openRequest(row)` (exported from `app/store`).
- API: put types and hooks in your `ui/src/api/<area>.ts` using `apiGet` / `apiPost` from
  `api/client` and TanStack Query (`useQuery`, `useInfiniteQuery` with `next_cursor`), as in
  `api/core.ts`. Reuse `useSummary(session)` and `useSessions()` from `api/core`.
- Components (`ui/src/components/`): `Table` (columns with `render`, `sortKey`, `align`, `mono`;
  keyboard selection; `onSelect`/`onActivate`), `Chip`, `Tile` (KPI), `Meter`, `SeverityGlyph`
  (● ▲ ✓ i ◆ insight), `Money` (value + unit + source badge), `EmptyState`, `ErrorState`, and formatters
  in `components/format.ts` (`fmtInt`, `fmtCompact`, `fmtPct`, `fmtMs`, `fmtBytes`,
  `fmtDuration`, `fmtClock`, `fmtOffset`, `fmtMoney`). Global classes in
  `ui/src/styles/global.css`: `panel`, `panel-head`, `panel-body`, `btn` (`primary`, `.k` for a
  key hint), `mono`, `num`, `dim`, `mute`, `crit|warn|ok|info`, `pre.code`, `spacer`.
- Keys 1-9/0, `/` and `Esc` are global (`app/hotkeys.ts`); screen-local keys go through
  `useScreenKeys(handler)` from `app/keys.ts` (skips modifiers and typing in fields; `typing()`
  is exported too) and should not reuse those. Copy with `copyText()` from `app/clipboard.ts`.
- `Table` columns also take `className` (header and cells) and `wrap` (multi-line cells); the
  selected row is kept in view by scrolling the table only (`scrollSelected`, default on).
- The URL carries the selected auction (`#/s/5/auctions?a=<id>`, `useScope` `auction` /
  `setAuction`); a finding with `auction` links to it (Brief: click or `a`).
- Never render captured markup: ESLint rejects `dangerouslySetInnerHTML`; show HTML, XML and
  JS as text (`drawer/body.ts` has `bodyView`, `prettyJson`, `prettyAny`), images only via
  `blobUrl(sha)` from `api/client`.
- Tests: `ui/src/**/*.test.ts(x)` (vitest + jsdom + Testing Library); reset the store with
  `useScope.setState(initial, true)` as `app/urlSync.test.tsx` does.
- Session-independent pages: `#/admin/<tab>` (Admin panel, 30 Nov 2026) is parsed into
  `Route.admin` and the store's `admin`; `setRoute` keeps the session scope while it is set,
  `setScreen` leaves it, `useResolveLatest` skips it, and `App` renders it before the "no
  sessions" gate. Writes go through `apiPut` / `apiDelete` (client.ts); routes that take a
  body use `winad.api.body.json_body`, and local-only writes `require_loopback`.
