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

## Modules

| Module | Responsibility |
| --- | --- |
| `winad/cdp/sessions.py` | Session manager, extracted from `probe.py`: browser-level auto-attach, recursive child auto-attach, pause-on-start, de-duplicated attaches, late-attach fallback, target registry with type/URL updates. Emits target lifecycle events. |
| `winad/capture/network.py` | Request tracker: correlates `requestWillBeSent`, `requestWillBeSentExtraInfo`, `responseReceived`, `responseReceivedExtraInfo`, `dataReceived`, `loadingFinished`, `loadingFailed` per (session, requestId). Each redirect hop becomes its own record linked to the next. ExtraInfo can arrive before or after its main event; handle both orders. Tracks WebSockets (created, frames, closed) for classified hosts. |
| `winad/capture/bodies.py` | Body policy: fetch `Network.getResponseBody` immediately on `loadingFinished` for ad-classified requests; request bodies from `postData`, or `Network.getRequestPostData` when `hasPostData` is set without data. Cap 2 MB; images, video and fonts get size, MIME and SHA-256 only. |
| `winad/capture/console.py` | Console API calls, exceptions and `Log.entryAdded` as records (level, text, source, stack, target). |
| `winad/storage/db.py` | SQLite in WAL mode; one writer task fed by a bounded `asyncio.Queue`; batched inserts; schema migrations by version number. |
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

## Out of scope for Phase 1

Ad protocol parsing, auction/video stitching, injected hooks beyond Phase 0's detection, the
HTTP API, HAR export, the proxy tap.
