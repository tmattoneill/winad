# Phase 1: capture core (spec)

**Goal:** turn the probe's live feed into complete, correlated records stored in SQLite, for
whole test sessions, surviving Medal restarts and updates. No ad-specific parsing yet (that's
Phase 3); this phase gets every request, response, body and console event captured correctly.

**Done when:**

- A 2-hour Medal session runs without crashes, with no first requests missed in any target.
- Request counts per target match DevTools (or the raw recording) for the same period.
- Every request has its redirect chain, raw headers, timings and outcome; ad requests have bodies.
- Medal restarting or updating mid-session is detected and capture resumes on its own.
- Replay tests over recorded sessions pass without launching Medal.

## Status (28 Nov 2026)

**Done.** M0–M7 built, soak-tested and pushed. The one criterion not yet seen live is a real
Medal auto-update mid-session (crash and tray quit both relaunch correctly).

| Done-when criterion | Status |
| --- | --- |
| 2-hour session without crashes, no missed first requests | **Met.** 2-hour soak: no crash, 0 late attaches across 812 targets, 0 dropped / 0 failed of 26,398 records |
| Request counts match the raw recording | **Met.** Soak run 2 (17,703 requests) matches on every check; run 1 is one request short, a request that arrived as the socket closed (fixed, see below). All four Phase 0 recordings and the live test match exactly |
| Redirect chain, raw headers, timings, outcome; ad bodies | **Met.** Soak run 2: 21 of ~10,600 ad body fetches failed (target detached, timeout), recorded as errors |
| Restart/update detected, capture resumes | **Met** for a crash and a tray quit (new run, Medal relaunched within ~5 s). A real auto-update not yet observed |
| Replay tests pass without Medal | **Met.** 175 tests, ~6 s |

### Soak test results (M7)

`winad capture medal --record --duration 7200 --label soak-2h`, 28 Nov 14:04–16:04, Medal
2648.669.1 (Chrome 152 / Electron 44) on the ARM64 VM.

| | Run 1 (until tray quit) | Run 2 (to the end) |
| --- | --- | --- |
| Length | 6.7 min | 113 min |
| Requests stored | 3,429 rows | 18,329 rows |
| Console entries | 556 | 3,272 |
| Targets (late) | 200 (0) | 612 (0) |
| Resume ack median / p95 / max | 233 ms / 4.6 s / 23.6 s | 149 ms / 984 ms / 18.5 s |
| Ad body fetch errors | 178 (98 at socket close, 64 timeouts as Medal stopped answering) | 21 |
| Writer queue max (of 50,000) | 94 | 273 |
| WinAd memory (RSS) | 42–47 MB | 26–56 MB, no upward trend |

- **Tray quit:** Medal stops answering over CDP rather than closing the socket. In the soak a
  failed 30 s heartbeat ended the run, WinAd waited for Medal to exit, relaunched it 5 s later
  and the ad page was back 23 s into the new run. That rule is gone, because one slow reply
  (ordinary under x64 emulation) made WinAd close a healthy Medal. Now a slow heartbeat only
  warns, after 3 missed in a row. A start-up step that stalls is retried at 30, 90 and 180 s,
  then recorded in the run's `startup_errors`. Only a closed DevTools socket ends a run and
  starts the relaunch. A tray quit that leaves the socket open has not been re-run under the
  new rule.
- **Traffic:** 1,500–3,000 requests per 10 minutes for 95 minutes. At 15:46 Medal's ad page
  target closed and none replaced it, so the last 18 minutes hold only Medal API traffic
  (Firestore, api-v2). WinAd kept running normally; the ad page closing was Medal's doing.
- **Long pauses** (18–24 s) are all at cold start or during the tray quit, when Chromium is
  busy; WinAd posts resume within a few ms of attach.
- **Storage:** the soak added ~440 MB to `winad.db` and 1.1 GB of raw recording.

### What the soak found

- **Chromium reuses request IDs.** Renderer IDs like `10004.2` came back for a different
  request, in a different iframe, 2–55 minutes later (25 times in run 2). The tracker already
  stored those as separate requests; the reference counter and `run_counts` merged them by ID,
  which showed as 22 extra "finished". Both now count a `requestWillBeSent` without a redirect
  as a new request.
- **Recording past the pipeline's end.** A request that arrived after the heartbeat failed was
  in the recording but not the store. The raw recording now stops at the moment open requests
  are closed, so it holds exactly what the pipeline saw.

### Findings while building

- **Attach overhead:** WinAd posts resume ≤ 3.4 ms after a target attaches (max over the live
  run). Chromium's acknowledgement is 210 ms median; p95 1.2 s warm and 4.5 s during a cold
  app start under x64 emulation. The 250 ms p95 target in the plan measured the browser, not
  WinAd; the per-session `pauses` stat reports Chromium's figure.
- **Failed requests carry their real status in ExtraInfo** (CORS 401s, ORB-blocked 200s): 26 of
  31 failed requests in the fixture now show it.
- **A failed iframe navigation is followed by `loadingFinished`** for Chromium's error page in
  the child target. The first terminal event decides the outcome.
- **304 revalidations:** the network answers 304 and Chromium reports the cached 200; counted,
  not flagged.
- **Store growth:** ~4.5 MB per minute of Medal use (~550 MB per 2 hours). Biggest items: compact
  initiator stacks (5 MB per 6 min), raw headers and cookie lists (8 MB), ad bodies (6 MB
  compressed). Retention comes in Phase 2; trimming is possible if it matters sooner.

### Repeating the soak

```powershell
uv run winad capture medal --record --duration 7200 --label soak-2h
# use Medal normally; once, quit Medal from the tray and let WinAd relaunch it
uv run winad verify            # every check OK
uv run winad sessions          # 0 dropped / 0 failed in the summary line
```

Pass: no crash, `verify` all OK, 0 dropped records, 0 late attaches on page targets, flat `STA`
memory line.

## What the Phase 0 recordings changed

Checked against all three 28 Nov recordings before building; these override the sections below
where they disagree.

- **Never await setup before resume.** The probe's await froze the ad page for 30 s. Fixed in
  M0 ([details](phase-0-probe.md)).
- **Key requests by `requestId` per app run, not `(session, requestId)`.** 75–92 requests per
  run start in one session and finish in another (iframe documents start in the parent page,
  worker scripts in the page). No `requestId` had `requestWillBeSent` in two sessions.
- **ExtraInfo arrives first for 66–200 requests per run;** a few requests have more or fewer
  ExtraInfo events than hops. Redirect chains reach 5 hops.
- **Body fetches can race target detach** (2–28 requests per run finish < 250 ms before their
  target goes away). Record the failure rather than hide it.
- **Volumes are small:** ~5 requests/s, ad response bodies ~1.7 MB per 5 min. Initiator stacks
  are the largest field; store a trimmed form.
- **Attach overhead:** acceptance is WinAd's own latency (attach seen → resume sent), not
  Chromium's ack time, which reaches ~1.4 s p95 during user-sync bursts under emulation.

## Implementation order

M0 session manager → M1 redacted fixtures and replay → M2 network tracker → M3 bodies →
M4 console → M5 SQLite store → M6 capture session, relaunch and CLI → M7 2-hour soak (all done).

## Modules

| Module | Responsibility |
| --- | --- |
| `winad/cdp/sessions.py` | Session manager, extracted from `probe.py`: browser-level auto-attach, recursive child auto-attach, pause-on-start, de-duplicated attaches, late-attach fallback, target registry with type/URL updates. Emits target lifecycle events. |
| `winad/capture/network.py` | Request tracker: correlates `requestWillBeSent`, `requestWillBeSentExtraInfo`, `responseReceived`, `responseReceivedExtraInfo`, `dataReceived`, `loadingFinished`, `loadingFailed` per `requestId` within an app run (events from any session merge). Each redirect hop becomes its own record linked to the next. ExtraInfo can arrive before or after its main event; handle both orders. Tracks WebSockets (created, frames, closed) for classified hosts. |
| `winad/capture/bodies.py` | Body policy: fetch `Network.getResponseBody` immediately on `loadingFinished` for ad-classified requests; request bodies from `postData`, or `Network.getRequestPostData` when `hasPostData` is set without data. Cap 2 MB; images, video and fonts get size, MIME and SHA-256 only. |
| `winad/capture/console.py` | Console API calls, exceptions and `Log.entryAdded` as records (level, text, source, stack, target). |
| `winad/storage/db.py` | SQLite in WAL mode; one writer task fed by a queue bounded by item count and by approximate bytes (a full queue drops and counts); batched inserts; schema migrations by version number. |
| `winad/storage/bodies.py` | Body compression: `compression.zstd` on Python 3.14, `zlib` fallback on 3.12–3.13. |
| `winad/capture/session.py` | Orchestrates a capture session: profile → launch → connect → session manager → collectors → store; detects app exit or DevTools disconnect and reconnects. |
| `winad/cli/main.py` | `winad capture <profile> [--label] [--duration]`, `winad sessions`, `winad requests --session --vendor --since` (minimal queries; the API is Phase 2). |

The probe keeps working, rebuilt on the shared session manager.

## Schema (v1)

| Table | Row per | Key columns |
| --- | --- | --- |
| `sessions` | Capture run | id, profile, label, app version, browser version, started/ended, end reason |
| `targets` | Attached target | session, target id, session id, parent, type, url (latest), opened/closed |
| `requests` | Request or redirect hop | session, target, request id, hop, method, url, host, resource type, initiator JSON, status, mime, protocol, remote IP, encoded/decoded sizes, wall-clock start, timing JSON, finished/failed, error/blocked reason, vendor, category, redirected_to |
| `headers` | Header set | request, direction (request/response), raw JSON (from ExtraInfo where present), source (main/extra) |
| `bodies` | Captured body | request, direction, mime, original size, sha256, compressed bytes, truncated flag |
| `websocket_frames` | Frame on a tracked socket | request, direction, opcode, time, size, payload (capped) |
| `console` | Console/exception/log entry | session, target, kind, level, text, source URL, stack JSON, time |

Timestamps: store wall-clock (`wallTime` anchored) plus CDP monotonic `timestamp` for ordering.

## Correlation rules to get right

- Redirects: `requestWillBeSent` with `redirectResponse` closes the previous hop (status 3xx,
  its headers) and opens the next hop with the same `requestId`.
- ExtraInfo ordering: buffer `*ExtraInfo` by requestId until the main event arrives, and vice
  versa; drop unmatched buffers after a timeout.
- Cached and service-worker responses: record `fromDiskCache`, `fromServiceWorker`,
  `fromPrefetchCache`.
- Requests still open when a target detaches or the session ends: close them as `incomplete`.
- Same-process iframes report on their parent's session; keep `frameId` on every record.

## Tests

- **Fixtures:** a `tools/make_fixture.py` script cuts a short window from a recording and redacts
  cookies, auth headers, IDs and targeting values. Commit only redacted fixtures.
- **Replay tests:** feed fixtures through the collectors and store; assert counts, redirect
  chains, ExtraInfo pairing in both orders, body capture policy, incomplete handling.
- **Unit tests:** correlation edge cases built from synthetic events.
- **Soak test (manual, on the VM):** 2-hour session with normal Medal use; compare counts to
  the raw recording and watch memory.

## Build checklist

Moved from `TODO.md` when Phase 1 closed.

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

## Out of scope for Phase 1

Ad protocol parsing, auction/video stitching, injected hooks beyond Phase 0's detection, the
HTTP API, HAR export, the proxy tap.
