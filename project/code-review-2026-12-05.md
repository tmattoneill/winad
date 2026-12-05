# Code review, 5 December 2026

The first full review of WinAd, at `main` `b523632` (v0.9.0 plus the 3 December merges). Six
reviewers each read one area in full: capture (`cdp/`, `capture/`, `storage/`, `hooks/`,
launcher), analysis and `core/`, the API and CLI, enrichment with `export/` and `tools/`, the UI
shell and data layer, and the UI screens. Most findings were reproduced with scratch scripts
against synthetic input; the top five were re-checked against the code by hand. No real capture
was run and nothing was tested on Windows.

**Verdict.** The code is in good shape for its age. The security basics hold: no SQL injection,
token auth is sound, captured creatives never run as script in the UI, and the injected hooks
only listen. The real weaknesses fall into four groups:

1. **Error paths in capture lose data.** One bad record rolls back a batch of up to 500, a
   locked database stalls the writer for minutes, and a failed connect leaves the session open.
2. **Silent fallbacks in analysis give confident wrong answers.** A missing body reads as a
   no-bid, GET bidders and Amazon APS are never parsed, and some valid VAST is rejected whole.
3. **Fixture redaction has holes its own check cannot see.** Decimal lat/lon, IPv6, short
   header secrets, macOS home paths and keyed fields in response bodies all pass through.
4. **Views go stale or rescan whole sessions.** Caches miss analysis changes, and several 3 to
   5 second polls do full scans that grow with capture size.

Severity: **P1** loses data, gives wrong answers or leaks private data. **P2** misleads the user
or breaks under load. **P3** is small.

## P1: fix first

### Capture

1. **One bad record loses its whole batch.** `storage/db.py:347-368` (`write_batch`) catches
   only `sqlite3.Error`. A `UnicodeEncodeError` from a lone UTF-16 surrogate (a console string
   cut mid-emoji, which Chromium sends as `\ud83d`) escapes, rolls back the transaction, and
   `StoreWriter._write` counts the whole batch as failed. Reproduced: 20 requests plus one such
   console row stored 0 rows. The same encode risk sits in `capture/bodies.py:159` and `:193`,
   where `_fetch` does not catch it and the body vanishes with no error recorded.
   **Fix:** sanitise strings at insert (`encode("utf-8", "replace")`), and wrap each item in a
   SAVEPOINT with a broad `except` so one bad record costs one record.

2. **A locked database stalls the writer for minutes.** `storage/db.py:365-367` treats
   `OperationalError` ("database is locked", "disk is full") as a bad row, so each row waits the
   full 5 s `busy_timeout` before it is dropped. Reproduced: 2 rows took 10.4 s. A 500-row batch
   would hold the DB thread for about 40 minutes, the 50k queue fills, and `submit` drops
   silently (`db.py:788`). Any other writer triggers it: a UI session delete, `winad analyse` on
   another session, a VACUUM.
   **Fix:** catch only `IntegrityError` and `DataError` per row. On `OperationalError` roll back
   and retry the batch with backoff.

3. **A failed connect leaves the session open and the writer running.**
   `capture/session.py:212-249` handles only `CancelledError` and `LaunchError`. Any other
   exception, such as the websocket handshake failing because the app restarted, skips `_close`:
   no flush, no `end_session`, no writer close. Reproduced: `ended_at` stayed NULL and the DB
   thread stayed alive. Under `winad ui` the thread and connection leak and the session shows
   as live forever.
   **Fix:** wrap the run loop in try/finally that always flushes, closes the writer and ends
   the session with the error.

4. **One slow heartbeat kills Medal.** `capture/session.py:346-351`. A single `Browser.getVersion`
   that takes over 10 s returns `HEARTBEAT_FAILED`, which is treated as an exit, so
   `LiveApp.start` closes every `Medal*.exe` and relaunches. A 10 s stall is plausible under x64
   emulation on the ARM VM, which is the box the current bid-latency work runs on.
   **Fix:** require several missed heartbeats in a row, and never kill an app whose DevTools
   socket is still open.

### Analysis

5. **A missing body counts as a no-bid.** `analysis/bids.py:383`, reached from `run.py:171-176`.
   `analyse_session` joins only bodies with data, so when a body fetch failed or was skipped,
   `parse_bid_response(None, 200)` returns `{"format": "empty", "no_bid": true}`. That inflates
   no-bids, gives PBS calls zero seats, and in hook-less sessions can drive the critical "No
   bidder bid at all" finding.
   **Fix:** return unparsed when the body is absent. Keep "empty no-bid" for a stored empty body
   or a 204.

6. **GET bidders are never parsed.** `analysis/run.py:167` parses bids only for POST requests
   with a body. Sharethrough, Sonobi, GumGum, Kargo, Yieldmo and Adform can use GET, so their
   bids are missing from the overview, creatives, buyers and price pairing.
   **Fix:** also parse JSON responses to GET requests in `BID_CATEGORIES`, and count bid-category
   responses that stay unparsed rather than dropping them.

7. **Amazon APS bids read as no-bids.** `analysis/bids.py:48` and `:359` recognise a bid only by
   a numeric price key. APS returns `slots[].amznbid` with an encoded price, so with five or
   more APS calls and no hooks, `flags()` says APS "never bid". The response shape comes from
   ad-tech knowledge; no real APS response is in the repo.
   **Fix:** treat an `amznbid` slot as a bid with unknown price, and flag unpriced bids rather
   than counting them as no-bids.

8. **Valid VAST with an HTML companion is rejected whole.** `analysis/vast.py:68` searches the
   entire document for `<!DOCTYPE` or `<!ENTITY`, including CDATA, so a companion
   `HTMLResource` holding an HTML page drops the ad's media files, impressions and tracking.
   **Fix:** run the DOCTYPE/ENTITY test only on the prolog before `<VAST`.

9. **GAM video tracking shows every event as fired.** `analysis/checks.py:721-732` matches
   tracking URLs on host and path only. GAM puts all events on `/pagead/interaction/` and tells
   them apart by `label=`, so one fired event marks start, quartiles and complete as fired.
   **Fix:** when several expected URLs share host and path, compare `label`, `event` or `e` too.

### Privacy

10. **Fixture redaction misses whole classes of private data, and the leak check misses them
    too.** All in `cdp/redact.py`, used by `tools/make_fixture.py`:
    - Floats pass through untouched (`:403`), so `lat` and `lon` in `SENSITIVE_KEYS` do nothing
      in JSON bodies. Precise coordinates survive.
    - Response bodies and console text go through pattern-only `text()` (`:236-245`, `:465`), so
      `SENSITIVE_KEYS` never applies there. Short IDs such as `uid`, `sharedId` and `pubcid`
      survive.
    - No IPv6 pattern in `text()` or `check_lines`.
    - `SENSITIVE_HEADERS` runs after `harmless()` (`:352-354`), so short values such as
      `Authorization: Bearer abc` or `x-api-key: abcd1234` pass through verbatim.
    - `_USER_PATH` matches only Windows paths (`:89`, `:210`, `:572`). `/Users/<name>` and
      `/home/<name>` pass on macOS when the username is short.

    The committed fixture `tests/fixtures/medal-startup-45s.redacted.jsonl.gz` was scanned and
    is clean. These are gaps in the redactor, not a known leak.
    **Fix:** redact floats under sensitive keys, walk JSON response bodies with `_json`, add IPv6
    and macOS path patterns to both `text()` and `check_lines`, and test sensitive headers
    before `harmless()`.

11. **A failed redaction check leaves the leaking file where git will take it.**
    `tools/make_fixture.py:48-76` writes the fixture before running the check, so exit 2 or 3
    leaves it in `tests/fixtures/`. `.gitignore` covers `*.jsonl` and `*.zip` there but not the
    `*.redacted.jsonl.gz` the tool writes. It also misses `*.har`: `winad har -o ads.har` (the
    README example) writes cookies and bodies unredacted into the current folder.
    **Fix:** write to a temp name and rename only on a clean check. Add `*.har`, `*.db` and
    `captures/` to `.gitignore`.

## P2: fix soon

### Freshness and load

12. **Caches miss analysis changes.** The findings cache key (`api/routes/findings.py:51-72`) and
    the auctions key (`routes/auctions.py:75-92`) change only with new rows, but analysis
    rewrites vendors and parsed rows in place. `_clear_caches` runs only from the Admin routes.
    Opening Brief while a capture's analysis is still running caches findings without bids, and
    a terminal `winad analyse` after a rules edit leaves old vendor names in the UI. On the
    client, `useRequestDetail` (`ui/src/api/core.ts:285`) uses `staleTime: Infinity`, so a
    request opened during capture shows "No parser output" after analysis.
    **Fix:** add an analysis stamp to the cache keys, clear caches after the capture's analysis,
    and drop `Infinity` or invalidate `["request"]` when a capture ends.

13. **Polls rescan whole sessions.** `/api/sessions` (polled every 5 s on Live) runs four
    correlated `COUNT(*)` subqueries per session. `/summary` (every 3 s) rescans events and
    parsed rows. `StoreFeed.poll` reads the whole session on every `/live/bidders` call.
    `useShellCounts` polls findings every 10 s on every screen while live, which competes for
    the GIL with the capture when it runs in the same process. See `api/routes/sessions.py:70-84`,
    `routes/live.py:326-368`, `ui/src/app/counts.ts:34`.
    **Fix:** one grouped query for the session list, cache closed sessions by `MAX(id)`, bound
    `StoreFeed`'s first read, and take badge counts from the summary.

14. **Auction stitching is quadratic.** `analysis/auctions.py:854` (also `:903`, `:915`, `:1082`)
    rescans every row from the start for each bidder in each auction. 1600 auctions took 14.4 s.
    It runs on every auctions-list request and again inside the Brief's findings.
    **Fix:** rows are sorted by time, so use `bisect` to jump to the window, and index GAM rows
    by target.

15. **Live lists repeat rows on "Load more".** Auctions, Requests and Console page by offset
    while new rows arrive at the top (`ui/src/api/auctions.ts:249-262`, `core.ts:265-278`,
    `console.ts:159-178`). Page 2 repeats rows already shown, React gets duplicate keys, and the
    lists never refresh while the ticker keeps climbing.
    **Fix:** de-duplicate by id when flattening pages, refetch the first page on a timer while
    live, and move to `(time, id)` cursors.

### Safety of the tool itself

16. **CLI commands write to a session that is still capturing.** `winad check` and `winad report`
    run a write-heavy analysis when a session has no parsed rows, which is always true mid-capture
    (`cli/main.py:680-684`, `:803-829`). `winad analyse` has no guard at all, and
    `sessions delete` and `prune` (`:454-488`) can delete the running session's rows, after
    which every insert from that capture fails. The Admin route already refuses this
    (`admin.py:744-749`).
    **Fix:** refuse when `sessions.ended_at IS NULL`, and check that the ids exist.

17. **Other local pages can start and stop captures.** The state-changing POST routes check
    neither Origin nor Content-Type, and `json_body` accepts `text/plain`, so they are CORS
    "simple" requests. Any page on another localhost port can POST `/api/capture/start`, which
    closes and relaunches Medal, with the cookie attached because `SameSite=Strict` does not
    separate ports. The Vite dev proxy adds the token to every request from any origin.
    See `api/body.py:13-24`, `ui/vite.config.ts:26-31`.
    **Fix:** reject mutating requests unless `Sec-Fetch-Site` is `same-origin` or `none`, and
    require `application/json`.

18. **Admin actions destroy settings in one click or by accident.**
    - Clear on an API key (`ui/src/screens/admin/KeysTab.tsx:72`), Remove on an enrichment
      source (`EnrichmentTab.tsx:318`) and Stop capture (`live/CaptureControl.tsx:43-53`, which
      closes Medal) have no confirmation. Start capture does.
    - The enrichment Edit form turns every option into a string (`EnrichmentTab.tsx:32-49`), so
      saving `enabled: false` writes `'false'`, which the CLI reads as enabled. Lists become
      comma strings that `enrich/cli.py:333` then iterates character by character.
    - `PUT /api/admin/ignore-hosts` and `/buyers` with no `local` key wipe every local entry
      with a 200 (`api/routes/admin.py:335-362`).
    - `RulesTab.tsx:52` splits `query_contains` and test URLs on commas, so
      `sizes=300x250,728x90` becomes two OR'd rules.
    - Adding an enrichment source with an existing name silently replaces it.

    **Fix:** confirm the destructive actions, keep option types through the form, return 400
    when `local` is missing, and split on commas only for `host_suffix`.

19. **The capture shortcut opens the results after a failed capture.** `tools/winad_capture.py:62`
    calls `app(..., standalone_mode=False)`, which returns the exit code for `typer.Exit` rather
    than raising, and the return value is dropped. A launch error or an early Ctrl+C opens the
    UI on the previous session as if it were this one.
    **Fix:** `code = app(...) or 0`.

### What the user sees

20. **The JSON viewer rewrites the data it shows.** `ui/src/drawer/body.ts:32` pretty-prints via
    `JSON.parse`, so large integer IDs are rounded, `1.50` shows as `1.5`, numeric keys are
    reordered, and a duplicated key, which is a real wrapper bug, disappears. That breaks
    "observe, never modify" at the last step.
    **Fix:** re-indent the original text without parsing values, or show raw by default with a
    pretty toggle.

21. **The run selector is ignored on Brief, Creatives and Live.** The header's Run choice reaches
    only Auctions and Console. The findings, creatives and live routes take no `run`, and nothing
    says so (`ui/src/app/Header.tsx:115`).
    **Fix:** add `run` to those routes, or show "all runs" on the screens that ignore it.

22. **Two definitions of "failed".** `analysis/auctions.py:164` and `tools/dashboard_export.py:120`
    use `outcome in ("failed", "incomplete")`, not `core/outcome.py`'s `row_failed`. Cancelled
    requests (Medal reloads its ad page often) count as failed, and 4xx/5xx responses do not.
    The dashboard CSVs disagree with `winad check`.
    **Fix:** select `status` and `canceled` and use `row_failed`.

23. **Hook events over 64 KB are dropped.** `capture/adevents.py:54-65` counts and discards
    oversized or malformed payloads. `auctionEnd` with `enableSendAllBids`, about 25 bidders and
    nine or more ad units can pass the cap, so that auction's end event vanishes.
    **Fix:** truncate targeting to a summary and keep the event, and store a stub for rejected
    payloads.

24. **`/api/sessions` returns 500 on a bad profile file.** `api/routes/sessions.py:33-38` does
    not catch `yaml.YAMLError`, so one broken `profiles/*.yaml` takes down the session picker and
    the 5 s Live poll. Reproduced.
    **Fix:** catch it and memoise display names per request.

25. **Internal errors in findings come back as 404 or 400.** `api/routes/findings.py:74-79`
    wraps all of `brief()` in `except ValueError` and `except LookupError`, which also catch
    `KeyError`, `IndexError` and `JSONDecodeError`. Bugs show as "not found" with no traceback.
    Reproduced.
    **Fix:** validate `baseline` in the route and let everything else reach `_server_error`.

26. **`/live/bidders` races the event loop.** `api/routes/live.py:436-461` is a sync handler, so
    it runs in a worker thread while the loop mutates the board, giving an intermittent
    "dictionary changed size during iteration" 500 on a live session.
    **Fix:** make it `async def`, or snapshot the board on the loop.

## P3: smaller issues

**Capture.** Shutdown drains body fetches for only 2 s, then stores held requests with no body
and no error (`capture/pipeline.py:119-122`). XHR and JSON responses on unclassified hosts are
not stored, so a new bidder's bids cannot be recovered after a rule is added
(`bodies.py:79-80`). The recorder appends to `run-N-cdp.jsonl`, so a new DB reuses an old
session's file (`cdp/connection.py:57`). The launched app inherits API keys from the environment
(`launcher.py:238-247`). The data folder uses the default umask on macOS, not 0700
(`paths.py:27`). The writer queue is bounded by item count, not bytes (`db.py:754`).

**Analysis.** A late bid is "higher than the winner" when there is no winner
(`findings.py:751`). A missing `cur` stays `None`, not USD, so adjustments read as "unclear"
(`bids.py:301`). GAM video on `pubads` is loaded only as `ad_server`, so its hb_adid join fails
(`auctions.py:240`). `device.w/h` and coordinate pairs are read as ad sizes (`bids.py:164`). A set
is rebuilt inside a generator, O(n×m) (`checks.py:631`). "Never bid" ignores PBS seatbids
(`checks.py:391-395`). `clear_parsed` and `replace_parsed` are not one transaction, and the body
join loads every body (`run.py:114-145`). Bid pairing falls back to closest price because
`impid` is dropped (`auctions.py:475-489`). Rule nits: `Unknown (VAST)` matches `/vastly/`,
`cookie_sync|setuid` matches any host, `/pcs/view` is classed as `ad_library`, and auctions
without `auctionInit` or `auctionEnd` are dropped by `_collect`.

**API and CLI.** The cookie name is not per port, so a second `winad ui` logs the first out
(`auth.py:60-62`). The 409 message says `winad analyse --session N`, but the argument is
positional (`admin.py:748`). `winad tail` can skip rows committed between two queries
(`cli/tail.py:50-62`). `run=²` passes `isdigit()` and returns 500 (`routes/requests.py:91-94`).
Rich parses `[...]` in labels as markup, and `--label "oops [/x]"` crashes `winad sessions`
(`cli/main.py:439-443`). An enrichment `mapping` path can point anywhere (`admin.py:468-613`).

**Enrichment and tools.** One odd declared domain aborts `winad enrich` with a traceback
(`enrich/session.py:41`, `http.py:33-45`). `nan` in a wrapper CSV crashes the save
(`sources/file.py:55-58`). `urlopen` resends auth headers on cross-host redirects, which matters
once keyed sources exist (`http.py:35-37`). `expires_at` and `ttl_hours` are written and never
read (`enrich/db.py:107-116`). `bidder_weights` drops bidders with no impression rows
(`cli.py:148-161`). `dashboard_export` builds an unencoded `file:` URI, so `#` in a path creates a
stray empty DB (`:60`). netlog and slowcheck count `::ffff:` and LAN addresses as remote
(`netlog.py:33`, `slowcheck.py:87-88`).

**UI.** Enter on "Load more" is swallowed by the table's key handler (`components/Table.tsx:91-112`).
Nothing shows when the server goes away mid-capture; the header still says LIVE (`app/Ticker.tsx:16`).
With no sessions the UI has no way to start the first capture (`app/App.tsx:44-50`). There is no
error boundary, and a bad `%` in the URL blanks the page (`app/route.ts:36`). Switching session
leaves the old session's request in the drawer (`app/store.ts:66`). New terminal captures do not
appear in the picker until reload (`api/core.ts:~228`). Repeated headers show on one line
(`drawer/tabs.tsx:40`). `CreativeDetail.markup` lacks `source` (`api/creatives.ts:120`). Rules
Check clears the draft before the save succeeds and invalidates every query on a dry run
(`RulesTab.tsx:204-208`). Console footer line numbers are off by one (`consoleView.ts:60-65`).
Switching console group briefly shows the old group's rows (`api/console.ts:179`). The Live
stream can repeat a few lines at reconnect (`routes/live.py:487-497`), offers to follow an older
stale session (`Live.tsx:69`), and retries a permanent failure forever (`useLiveStream.ts:32-40`).
Empty GPT slots are tagged green RND (`tags.ts:75`). Creatives arrow keys use a guessed column
count (`Creatives.tsx:330-346`). A console group's "failed" count is summed over the first 8
slots only (`consoleView.ts:80-92`).

## Checked and sound

- No SQL injection. All f-string SQL uses constants or placeholders, and the filter language
  binds every value.
- Token auth uses `compare_digest`, the token leaves the URL by redirect, `Referrer-Policy` is
  `no-referrer`, access logs are off, and the default bind is 127.0.0.1.
- Static file serving checks `is_relative_to`. No path traversal.
- Captured content never runs in the UI. Creatives, VAST, console text and URLs render as text,
  blobs are served with a CSP sandbox and `nosniff`, SVG only to `<img>`, and the video player
  loads only `https://` after a click. No `dangerouslySetInnerHTML` or iframe sinks.
- The injected hooks only listen and read.
- The ads.txt source sends no keys, has a timeout and a size cap, and is the only network source
  built so far.
- The committed fixture has no cookies, public IPs, emails, coordinates or user paths.
- Classifier matching, `rules_overlay` merging, image dimension parsing, GAM field parsing, the
  dashboard percentiles and slowcheck medians are correct.
- The capture area's 205 tests pass.

## Not verified

No real capture was run, so the performance numbers come from synthetic sessions. Windows-only
behaviour (netlog, slowcheck, the `.cmd`) was read, not run. The APS response shape and GAM
`pubads` usage come from ad-tech knowledge, not recorded data. Whether Chromium actually emits
lone surrogates over CDP (P1 item 1) is inferred from its JSON writer, not observed.

`--listen` binds 0.0.0.0 over plain HTTP with only the token as protection. Treat the token as a
password on any shared network.
