# UI / UX design spec: the WinAd terminal

See the [YieldScope browser design](yieldscope.md) for current visual conventions and theme controls.

Status: **UI Phase I built** (29 Nov 2026; Brief, Live, Auctions, Console, Creatives; see
[ui-phase-1.md](ui-phase-1.md)). Phase II is not started. It is written against the store as
it stands at schema v2 (`requests`, `headers`, `bodies`, `blobs`, `ad_events`, `parsed`,
`console`, `targets`, `websocket_frames`) and the checks in `analysis/checks.py`.

## 1. What this is

A dense, keyboard-first desktop view over a WinAd capture: a Bloomberg terminal for one app's
ad stack and its network traffic. It has two jobs, in this order:

1. **Tell me what is wrong and what it costs.** Issues, red flags and insights first, each with
   evidence, an impact estimate and a next action.
2. **Let me find anything.** Every stored signal is reachable, searchable, sortable and
   filterable, live or after the fact.

### Design principles

| # | Principle | What it means in practice |
| --- | --- | --- |
| 1 | Findings before data | Every session opens on a ranked list of issues, not a chart wall. A chart earns its place by supporting a finding or a decision. |
| 2 | Every number is a door | Any count, bar or cell clicks through to the rows behind it, with the filter already applied. No dead-end aggregates. |
| 3 | One filter language everywhere | The same query bar and syntax scope the live feed, the tables and the charts (section 6). |
| 4 | Say what was observed, not more | A bid CPM is a bid, a Prebid win is a win, and neither is revenue. Labels and units make the difference visible (section 3). |
| 5 | Dense, calm, keyboard-first | Monospace numerics, 24 px rows, colour only for state. Everything reachable without a mouse. |
| 6 | Observe, never modify | The UI reads the store and the capture stream. It never renders ad HTML, never fires a pixel, never calls into the page. |
| 7 | Not Medal-specific | Screens are built from vendors, ad units and profiles in the data. Nothing is hard-coded to Medal or Aditude. |

### Who uses it, and for what

| Person | Job | Where they start |
| --- | --- | --- |
| Matt (ad ops, revenue) | "Is this working, what is it costing, who do I chase?" | Brief, Bidders, Money |
| Matt, during a test | "What is the app doing right now?" | Live |
| Medal team member checking a build | "Did my change break ads? Is Prebid 11 behaving like 9?" | Brief, Compare |
| Anyone debugging one request | "Show me the exact request, body and console error" | Network, Console |

## 2. Screens at a glance

```
+--------------------------------------------------------------------------------------------+
| WINAD  medal > #14 prebid11-test > run 2      [ / filter or command ...............]  ● REC |
+------+-------------------------------------------------------------------------------------+
| 1 BRF|                                                                                     |
| 2 LIV|                                                                                     |
| 3 AUC|                                                                                     |
| 4 BID|                              active screen                                          |
| 5 $$$|                                                                                     |
| 6 VID|                                                                              +------+
| 7 IDS|                                                                              |detail|
| 8 NET|                                                                              |drawer|
| 9 CRE|                                                                              |      |
| 0 CON|                                                                              |      |
+------+-------------------------------------------------------------------------------------+
| 00:07:42  req 6,214  ad 71%  auctions 38  bids 412  won 31  obs. value $0.094  ! 3  ▲ 7    |
+--------------------------------------------------------------------------------------------+
```

| Key | Screen | Question it answers |
| --- | --- | --- |
| 1 | **Brief** | What is wrong, what changed, what should I do? |
| 2 | **Live** | What is happening right now, along the supply and demand path? |
| 3 | **Auctions** | What happened in each auction, bidder by bidder, start to render? |
| 4 | **Bidders** | Who is asked, who answers, who wins, who is slow, who is silent? |
| 5 | **Money** | What were the bids worth, where did value leak, who pays most? |
| 6 | **Video** | Where does the video funnel break? |
| 7 | **Identity** | Which IDs and consent signals reach which bidders? |
| 8 | **Network** | Every request, DevTools-grade, across all targets |
| 9 | **Creatives** | What ads were actually served, by whom, for which advertiser? |
| 0 | **Console** | What did the page log, and which requests does it relate to? |
| `g s` | **Sessions** | List, label, delete, pick, compare |
| `g c` | **Compare** | Session A vs session B (Prebid 9 vs 11, build vs build) |
| `g h` | **Capture health** | Can I trust this capture? Late attaches, partial rows, hook status |
| `g r` | **Rules** | Unknown hosts and bidder codes to classify; ads.txt gaps (now in Admin) |
| — | **Admin** | API keys, bidder codes, vendor rules, buyers, enrichment mappings (`#/admin/<tab>`) |

The top bar is the session scope (profile, session, run) plus the query bar. The bottom bar is
a ticker of session totals that updates live. The right drawer shows the selected row in full
and can be pinned.

## 3. What the UI can truthfully say

WinAd sees one app on one machine. The UI must be loud about value and honest about its limits.

### Prices: one name per number

A bid passes through four prices on its way to an impression, and WinAd can see three of them.
Each has one name, used on every screen, in every tooltip, in the CLI and in "Copy as note".
None of them is what was paid.

| Name on screen | Source | What it is | What it is not |
| --- | --- | --- | --- |
| **Bidder's bid** | the bidder's own HTTP response (`parsed.bid_response.bids[].price`); for a Prebid Server bidder, its seat in the PBS response ("Prebid Server's bid"); else Prebid's `originalCpm` where that Prebid version still sets it | What the SSP returned, in its own currency | Not converted, not adjusted, not paid |
| **Prebid CPM** | `bidResponse` / `bidWon` hook events (`ad_events.cpm`) | The CPM Prebid ran the auction on: converted to the ad server currency, then passed through the publisher's `bidCpmAdjustment` | Not the bidder's bid when an adjustment or conversion applies; not paid |
| **GAM price bucket** | `hb_pb` on the `/gampad/ads` request (or Prebid's targeting) | The Prebid CPM rounded down to the price granularity; what GAM line items match on | Not paid |
| **Paid** | not visible to WinAd | The clearing price for this impression | Only the ad server's or wrapper's reports have it |
| **Aditude CPM (all traffic)** | Aditude Insights API (enrichment E5/E6), same bidder and ad unit, the 10-minute windows the session covers | What production traffic earned for that bidder | Not this session's impressions; a reference, shown grey beside an observed value |

Prebid's order (checked against Prebid.js master, 30 Nov 2026): currency conversion, then the
floors check, then `bidCpmAdjustment`, then the price buckets, then the `bidResponse` event. So
the Prebid CPM is always after conversion and adjustment, and current Prebid no longer keeps
the pre-adjustment value on the bid.

Where the bidder's bid and the Prebid CPM differ, the screen says why:

| Same currency? | Difference | Shown as |
| --- | --- | --- |
| yes | within 0.5% | nothing extra (tooltip: "Prebid used the bidder's bid as is") |
| yes | larger | "−15% in Prebid": a bid adjustment |
| no | any | "converted from EUR" |
| a currency is missing | larger | ≠, with both values in the tooltip: unexplained |

A bidder whose bids are adjusted by a steady percentage across a session gets a finding
(`bid.adjusted`); differences that follow no pattern get `bid.price_mismatch`.

### Other observed values

| Term on screen | Source | What it is not |
| --- | --- | --- |
| **Prebid win** | `bidWon` hook event | Not a GAM impression: Prebid won the line item, nothing more |
| **Rendered** | `adRenderSucceeded`, GPT `slotRenderEnded` (not empty) | Not viewable |
| **Viewable** | GPT `impressionViewable` | |
| **Observed Prebid value** | Sum of Prebid-CPM / 1000 for wins that rendered, in the bid's currency | Not revenue. No AdX, direct or Open Bidding prices; before any revenue share or discrepancy |
| **Unpriced impression** | GPT slot rendered with no Prebid win | Value unknown, not zero |
| **Value at risk** | Best bid in an auction that ended without a render; bids lost to timeouts, rejections and render failures | An upper bound, labelled as such |

Rules that follow:

- Money cells carry a unit and a source badge: `$1.84 Prebid CPM (hook)`, `$0.094 obs.` A
  column header names which of the prices above it holds; never a bare "Price" or "$".
- A missing currency is shown as a bare number, never as `$`.
- Session money totals always show the denominator beside them (auctions, rendered
  impressions, minutes) so a 10-minute spot check is never read as a rate card.
- The headline rate is **observed value per hour of use** and **observed eCPM per rendered
  impression**: the two numbers that connect a test session to the business.
- Production revenue stays in the wrapper's own tools (see `enrichment.md`, rules 2 and 3).
  Where enrichment is configured, reference values appear only in a grey "reference" column
  beside an observed one, never as their own chart.
- Mixed currencies are shown per currency until a conversion table exists; they are never
  silently summed.

## 4. The findings engine (the north star)

The Brief screen is driven by findings. A finding is a stored, re-computable record, not
free text.

| Field | Example |
| --- | --- |
| `rule` | `bidder.silent` |
| `severity` | `critical`, `warn`, `info`, `insight` |
| `subject` | vendor, ad unit, ID provider, host or session |
| `title` | "OpenX was asked 723 times and never bid" |
| `evidence` | Counts plus a saved query that returns the rows |
| `impact` | Wasted requests, latency added, value at risk, share of auctions affected |
| `confidence` | `hook`, `network`, `inferred` |
| `next_action` | "Ask the SSP: are seller IDs live for this placement?" |
| `first_seen` / `seen_in` | Which sessions have shown it (new, recurring, resolved) |

Ranking: severity, then impact, then breadth (share of auctions). Each card has three
actions: **Open evidence** (jumps to the filtered table), **Copy as note** (plain text
summary with the numbers, ready to paste into a message to the wrapper or SSP), and **Mute**
(per rule and subject, stored locally with a reason).

### Rule catalogue

Built today in `checks.flags` and promoted to findings as is:

- Bidder asked 5+ times, never bid (with "bought N via others" when it bought as a DSP)
- Bidder timing out on 10%+ of requests
- Vendor with 10%+ failed requests
- Unknown Prebid bidder receiving bid requests; unclassified host receiving POSTs in ad context
- Video offered but no GAM video request
- Ad render failed
- Bidder missing an ID that 80%+ of bid requests carry

New rules the stored data already supports:

| Area | Rule | Why it matters |
| --- | --- | --- |
| Money | Bid arrived after the auction closed (late bid, with its CPM) | Direct lost value; argues for timeout or s2s changes |
| Money | Best bid lost to GAM or never rendered | Sizes the gap between header bidding and what served |
| Money | Winning CPM well below its `hb_pb` bucket ceiling or above the top bucket | Price granularity is clipping bids |
| Money | Bids rejected (`bidRejected`) by reason: floor, size, currency | Floors or config discarding paying demand |
| Money | Bidder's bids adjusted by a steady percentage (`bid.adjusted`, built); Prebid CPM and bidder's bid differ with no pattern (`bid.price_mismatch`, built) | An adjustment changes who wins and what GAM sees; a raise lets a bidder win at prices it did not bid |
| Money | One bidder supplies most of the observed value | Concentration risk |
| Money | Deal ID present in bids but never winning | PMP set up but not delivering |
| Demand | Bidder called both client-side and via Prebid Server | Duplicate requests, wasted latency |
| Demand | Bidder in Prebid config but never requested, or requested only on some ad units | Setup gap |
| Demand | Bid rate, win rate or response time far from the session median | Outlier worth a conversation |
| Supply | Ad unit requested from GAM with no Prebid auction (or the reverse) | Unit left out of header bidding |
| Supply | Slot rendered empty; slot never viewable | Fill and layout problems |
| Supply | Refresh gap shorter or longer than the configured interval | Refresh logic misfiring |
| Video | Funnel break (first empty step); VAST loaded but `start` never fired; wrapper chain with no inline | About half of loaded video ads never played in the 2-hour soak |
| Identity | ID provider failing at source (for example CORS blocks on the envelope call) | 309 of 329 LiveRamp requests failed in the soak |
| Identity | ID present in storage or config but absent from bid requests | Paying for an ID nobody receives |
| Consent | Consent or GPP string missing or differing between GAM and bid requests | Compliance and demand suppression |
| Hygiene | Console errors from ad vendors, grouped by message | Often the first sign of a broken adapter |
| Hygiene | Creative over a size threshold, or pulling from many hosts | Heavy ads hurt the app |
| Hygiene | Seller not authorised in ads.txt (when the enrichment source is present) | Unauthorised or misdeclared seller |
| Capture | Late attach on an ad page, partial rows, hooks not attached | Tells the reader how far to trust everything above |

**Insights** use the same card but are not problems: top advertiser domains, the DSP buying
most through each SSP, highest bid seen, sizes that attract the best CPMs.

## 5. Screen specs

### 5.1 Brief

```
+ VERDICT ------------------------------------------------------------------------------------+
| Ads are serving. 3 critical, 7 warnings. Capture trusted (hooks attached, 0 late attaches).  |
+----------+----------+----------+----------+----------+----------+----------+---------------+
| AUCTIONS | BID RATE | WIN RATE | TIMEOUTS | RENDERED | VIEWABLE | OBS eCPM | OBS VALUE / H |
|    38    |  14.2%   |   7.5%   |   6.1%   | 31 / 38  |   74%    |  $3.03   |    $0.73      |
| vs #12 ▲4|   ▼ 3.1  |   ▲ 0.4  |   ▲ 2.0  |          |          |  ▼ 0.41  |    ▼ 0.12     |
+----------+----------+----------+----------+----------+----------+----------+---------------+
| FINDINGS                                    sort: impact |  TOP BIDDERS (obs. value)       |
| ● CRIT  LiveRamp envelope blocked by CORS   309/329 fail |  PubMatic     ████████░ 31%     |
| ● CRIT  13 bidders asked, never bid         4,812 reqs   |  Magnite      █████░░░░ 22%     |
| ● CRIT  Video ads load but do not start     10 of 21     |  Index        ████░░░░░ 17%     |
| ▲ WARN  TTD direct: 278 requests, 0 bids    floor $0.02  |  TOP ADVERTISERS                |
| ▲ WARN  OneTag timeouts 18%                 +410 ms p95  |  ticketmaster.com     11 wins   |
| ...                                                      |  CHANGES SINCE #12              |
| [Enter] evidence  [c] copy as note  [m] mute             |  + new: smaato   - gone: kargo  |
+----------------------------------------------------------+---------------------------------+
```

- The verdict line is generated from findings and capture health, in plain words.
- KPI tiles show a delta against a chosen baseline session (default: previous session with the
  same profile). Tiles click through.
- "Changes since" lists bidders, ad units, hosts, IDs and Prebid config keys that appeared or
  disappeared, which is the fastest read on a new build.

### 5.2 Live (the htop view)

Three modes over the same stream, switched with `Tab`:

- **Bidders** (default, htop-like): one row per bidder, updating in place, sorted by any
  column. Columns: bidder, path (client, s2s, both), requests, in flight, bids, bid rate, wins,
  timeouts, errors, median and p95 response, last CPM, max CPM, observed value, a 60-second
  sparkline. Header meters above the table: auctions per minute, bid rate, in-flight requests,
  timeout rate, observed value per hour.
- **Auctions**: one row per auction, newest first, filling in as events arrive:
  `time | ad units | bidders asked > answered | top bid | winner | GAM | render | viewable | ms`.
  A running auction shows a progress bar against the Prebid timeout.
- **Events**: the raw tail. One line per request completion, hook event or console error, in
  path order tags: `REQ`, `BID`, `NOBID`, `TMO`, `WIN`, `GAM`, `RND`, `VIEW`, `VAST`, `SYNC`,
  `ERR`.

Controls (htop conventions where they exist):

| Key | Action |
| --- | --- |
| `/` | Filter with the query language; the feed narrows as you type |
| `s` / `S` | Sort column, reverse |
| `Space` | Pause the display (capture continues; a counter shows what is queued) |
| `f` | Follow the selected bidder or auction (pin it, highlight its events) |
| `t` | Tree: group requests under auction, then bidder |
| `e` | Errors only |
| `Enter` | Open the detail drawer |
| `m` | Drop a marker with a note ("clicked Clips tab"), stored with the session |

Markers matter: they tie what the tester did in the app to what the ad stack did, and they
show on every timeline afterwards.

### 5.3 Auctions

A sortable table of auctions, and for the selected one a waterfall:

```
Auction 7c1e… | ad unit /…/sidebar_300x250 | refresh #4 | timeout 1500 ms | 14 asked, 3 bid
0 ms                500                 1000                1500      GAM      render
|-- pubmatic   ████████ 212 ms  $1.84  300x250  ticketmaster.com  via DV360        WON
|-- rubicon    ██████████████ 388 ms  $1.20  300x250
|-- ix         █████ 140 ms  no bid
|-- onetag     ████████████████████████████████████████████▌ TIMEOUT (bid $2.10 at 1,720 ms)
|-- pbs        ███████████ 301 ms  seats: ttd $0.90, openx no bid
                                                             |-- GAM /gampad/ads 96 ms
                                                             |-- hb_pb=1.80 hb_bidder=pubmatic
                                                                        |-- rendered 300x250, viewable
```

Each bar is a link to its request in Network. The path is read left to right: ad unit,
bidder, path, SSP, buyer (DSP), advertiser domain, win, GAM, render, viewable. The drawer shows
the targeting snapshot sent to GAM and the Prebid config in force.

### 5.4 Bidders

The leaderboard, then a full page per vendor that replaces `winad check <vendor>`.

- Table columns: vendor, codes, path, requested, bid, bid rate, no bid, timeout, rejected,
  won, win rate, CPM min / median / max, response median / p95, errors, IDs received, as buyer
  via others, syncs, observed value, and a verdict chip (`healthy`, `silent`, `slow`,
  `failing`, `buyer only`).
- Vendor page: the verdict in a sentence; direct, hook and Prebid Server sections side by side
  (they should agree, and a mismatch is flagged); bid price histogram; sizes, floors and
  media; which DSPs bought through this SSP and which SSPs this DSP bought through; sync
  status; findings for this vendor; example requests.
- A **demand graph**: SSPs on the left, DSPs in the middle, advertiser domains on the right,
  link width by bids or observed value. This is the supply and demand path for the session.

### 5.5 Money

- Observed value by bidder, ad unit, size, media type, buyer and advertiser domain, each with
  bid count, win count and eCPM, sortable and exportable.
- **Bid landscape**: CPM distribution per bidder against floors and price buckets.
- **Leakage**: one table of value at risk by cause (late bids, timeouts, rejections, render
  failures, lost to GAM, not viewable), each row a saved query.
- **Deals**: every `dealid` seen, with bidder, buyer, bids, wins and CPM.
- **Cadence**: auctions and rendered impressions per minute, refresh gaps per ad unit, and
  the two headline rates from section 3.

### 5.6 Video

The funnel from `checks.video`, drawn as steps with counts and the break highlighted: slots
offered, bids returned, Prebid cache, GAM video request, VAST responses, player loaded, media
requested, tracking fired (impression, start, quartiles, complete). Below it, one row per
video ad: bidder, ad system, wrapper depth, media file, duration, and a quartile strip showing
which tracking events fired.

### 5.7 Identity and consent

- **Matrix**: bidders down, ID providers across, cell is the share of that bidder's bid
  requests carrying the ID. Gaps against the session norm are outlined.
- **ID health**: per provider: script loaded, fetch calls and failures, console errors, first
  time seen in a bid request.
- **Sync map**: which vendors synced with which, statuses, counts.
- **Consent**: the signals GAM and each bidder received (`gdpr`, `gpp`, `us_privacy`, PPID
  present), with differences flagged.
- **First-party data**: ad page targeting parameters and GAM key-values, as a searchable
  key and value table.

ID values are masked by default (first 6 characters) with a per-cell reveal.

### 5.8 Network

DevTools Network across every target at once, with ad context. Virtualised table; columns
chosen from everything on `requests` (default: time, method, status, vendor, category, host,
path, type, size, duration, outcome, target, ad context). Row detail tabs: Headers (main and
raw), Payload, Response (pretty JSON, XML, escaped HTML), Parsed (bid, GAM, VAST output),
Timing, Initiator stack, Cookies, WebSocket frames, Related (same auction, same redirect
chain, console lines for this request). Actions: copy as cURL, copy URL, export selection as
HAR, "add host to rules".

### 5.9 Creatives

A gallery of stored images (from `blobs`) with size, bidder, buyer, advertiser domain, CPM and
times served; grouping by advertiser, bidder or size. Ad HTML is shown as escaped text only
and VAST as a parsed tree; the UI never renders markup or plays media from the network.
Stored media files may be played from the blob store, since that fires nothing. Ad videos the
app loaded are cards too (kind `video`), linked to the winning VAST that led to the file; they
play in the detail panel from their CDN file, requested only on a click on Play. Under Served a
VAST with such a card is not listed again
(`media-src https:` is the CSP's one remote exception). Ads Google filled itself (GPT
`isBackfill`, no Prebid rendering code) are HTML creatives under Served, taken from the GAM
response, with the click destination in place of an advertiser domain and labelled as such.

### 5.10 Console, Sessions, Compare, Capture health, Rules

- **Console**: level, source, target, text, grouped by message with counts; ad-vendor errors
  first; linked to requests by `network_request_id`.
- **Sessions**: table with label, duration, size, Prebid version, verdict, finding counts;
  start a capture; label, export, delete.
- **Compare**: pick A and B. Side-by-side KPIs, then diffs: bidders, ad units, hosts, IDs,
  Prebid config, findings (new, resolved, unchanged), per-bidder rate and CPM deltas. Built for
  the Prebid 9 baseline against Prebid 11.
- **Capture health**: runs, relaunches, targets tree with attach latency, late attaches,
  partial rows, write failures, hook status per target, verify result.
- **Rules**: unknown hosts and bidder codes ranked by traffic, each with example requests and
  an "add a rule" / "map" action. Since 30 Nov 2026 this lives in the Admin panel (5.11): the
  UI may write the user's config files, never the packaged ones.

### 5.11 Admin (`#/admin/<tab>`, built 30 Nov 2026)

WinAd's config files behind a UI, reachable with no session (it is routed before the "no
sessions" gate and keeps the session scope meanwhile). Nav footer links: Admin, Rules.

- **API keys**: masked status (set, where from: env / secrets.env / dev .env.local, last four
  characters); set, replace, clear. Writes refused (403) unless the client is loopback.
- **Bidder codes**: merged table (code, vendor, origin shipped / local / removed); edit,
  remove, revert; "unmapped codes seen" in the current or newest session with a vendor picker.
  Linked from the Live table's `unmapped` marker as `#/admin/bidders?code=<code>`.
- **Rules & hosts**: local rule form with a server-side dry run over test URLs; local rule
  order; disable a vendor's shipped rules; ignored hosts; hosts without a rule from the
  session (unknown bidder, unclassified ad-page POST).
- **Buyers**, **Enrichment & mappings** (sources, mapping entries, coverage).

Rules: edits go to `rules.local.yaml` (overlay); every write is validated, atomic, with a
`.bak`; the server reloads its classifier after a rules save, a running capture keeps its
rules ("restart the capture"), and stored sessions change only on "Re-analyse session".

## 6. Search and filter

One query bar, opened with `/`, also the command palette (`>` prefix for commands, `#` for
sessions, `@` for vendors).

```
bidder:ttd                    vendor or bidder code (ttd, "The Trade Desk")
cat:ssp,prebid_server         category
is:bid is:nobid is:timeout is:won is:failed is:declined is:late is:video is:adctx
cpm>0.50  ms>800  size:300x250  status:4xx  method:POST
unit:*sidebar*  host:*.rlcdn.com  path:/openrtb2/auction
buyer:"Google DV360"  adomain:ticketmaster.com  deal:*
id:rampid  -id:id5            carries RampID, does not carry ID5
auction:7c1e  target:ads  run:2
body:"nbr"  header:set-cookie  console:CORS
t:00:02:10..00:03:00          time range (or drag on any timeline)
```

- Terms AND together; commas OR within a field; `-` negates.
- Filters show as chips, are stored in the URL (shareable, back and forward work) and can be
  saved as named views. Findings store their evidence as queries in this language.
- Free text with no field searches URL, vendor, host and advertiser domain. `body:` and
  `console:` use a full-text index.
- Right-click any cell: "filter to this", "exclude this", "open in Network".
- Every table: multi-column sort, column picker, pinned columns, group-by with subtotals,
  CSV and JSON export of the current view, HAR export where rows are requests.

## 7. Visual language

- **Dark by default**, light available. Near-black background, one accent, colour reserved
  for state: red critical, amber warn, green healthy or won, blue informational, grey
  reference or unknown. State is never colour alone: each has a glyph (●, ▲, ✓, i).
- **Type**: a monospace face with tabular figures for every number and identifier
  (JetBrains Mono or Cascadia Code, both free to ship); a plain sans for prose. 12 to 13 px
  body, 24 px rows, a compact toggle at 20 px.
- **Numbers**: right-aligned, fixed decimals per column, units in the header, thousands
  separators, durations in ms below 10 s.
- **Charts**: small, embedded, no legends where a label will do: sparklines in rows, bars in
  cells, one timeline per screen sharing the same time axis and brush. Markers and app
  relaunches are drawn on every timeline.
- **Layout**: resizable panes, a right drawer for detail, pop-out of any pane to its own
  window for a second monitor.
- **Privacy on screen**: IDs, cookies and PPIDs masked by default; a "screenshot safe" toggle
  masks them everywhere and stamps the window, for sharing screens with partners.

## 8. Front-end stack and shell

### Recommendation

A **local web app**: React and TypeScript, built to static files, served by WinAd's own
Python process on `127.0.0.1`. `winad ui` starts the server and opens the default browser.

| Option | For | Against | Verdict |
| --- | --- | --- | --- |
| Local web app in the browser | No new runtime; ships as package data inside the `.exe`; reachable from the Mac host when the VM runs the capture; shareable URLs | A tab, not a window | **Start here** |
| Same app in a WebView2 window (`pywebview`) | Real window, tray icon, stays Python | A thin extra layer to package and test on ARM64 | Add at `.exe` time |
| Tauri | Small native shell | Rust toolchain; Python becomes a sidecar process | Only if pywebview falls short |
| Electron | Familiar | 150 MB+ and a second Chromium beside the app under test; Node in the packaging path; WinAd would be the kind of app it inspects | No |
| Textual (terminal UI) | Pure Python, real htop feel | Weak for images, waterfalls, wide tables, pop-outs | No, though `winad tail` stays |

The web app loses nothing a native app offers here, and the shell can change later without
touching the UI.

### Libraries (chosen for dense, live tables)

- Vite, React, TypeScript; TanStack Table and TanStack Virtual for the grids; TanStack Query
  for REST caching.
- uPlot for timelines and sparklines (fast with live data); plain SVG for waterfalls and the
  demand graph.
- Zustand for the session scope and filter state; `cmdk` for the palette.
- No component kit with a house look: a small in-repo set (table, drawer, chip, tile, meter)
  keeps the density.

### How it fits the conventions

- This is the front end that ends "Python only". The TypeScript lives in `ui/`; its build
  output is committed to `src/winad/ui_dist/` or built in CI, and ships as package data
  resolved through `winad.paths`. No Node at runtime.
- Server: Starlette plus uvicorn (two small dependencies), in `src/winad/api/`. It binds to
  loopback, requires a per-launch token, and offers `--listen` for the Parallels host only.
- Front-end checks join the pre-commit list: `tsc --noEmit`, `eslint`, `vitest`.

## 9. What the back end needs

The UI is the "live UI" that the deferred REST and SSE API was waiting for.

| Need | Why | Shape |
| --- | --- | --- |
| **Live event bus** | The store is insert-only and a request is written only when complete, so in-flight requests and running auctions exist only in the capture process | `winad ui` hosts both the API and the capture task; collectors publish to an in-memory bus that feeds SSE. A UI attached to a capture started elsewhere falls back to polling the store, as `tail` does, about one second behind |
| **Stitched auctions** (Phase 3) | Auctions, waterfalls and Money all need one row per auction and per bid, joined across hooks, Prebid Server and GAM | Tables `auctions`, `auction_bids`, `impressions`, written by analysis and re-runnable |
| **Flat bids table** | Sorting and filtering by CPM, advertiser, deal and buyer over JSON in `parsed` is too slow at tens of thousands of rows | Derived table with price, currency, size, media, seat, `adomain`, `crid`, `dealid`, buyers, source (hook or network) |
| **Findings table** | Ranking, muting, "new since last session" and Compare need stable identities | `findings(session_id, rule, subject, severity, impact, evidence_query, ...)`, written by analysis |
| **Full-text index** | `body:` and `console:` search over compressed bodies | SQLite FTS5 over URLs, console text and decompressed ad-category bodies, built at analyse time |
| **Query compiler** | One filter language for REST, SSE and findings | Parser in Python that compiles to SQL (and to a predicate for the live bus); the browser only sends the string |
| **Markers** | Notes dropped during a live capture | `markers(session_id, wall_time, text)` |
| **Consent and FPD parsing** (Phase 3) | Identity screen | TCF and GPP decoding, ad page URL targeting parameters |

### API sketch

```
GET  /api/sessions                     GET  /api/sessions/{id}/summary
GET  /api/sessions/{id}/findings       GET  /api/sessions/{id}/bidders[/{vendor}]
GET  /api/sessions/{id}/auctions[/{auction_id}]
GET  /api/sessions/{id}/requests?q=…&sort=…&cursor=…      GET /api/requests/{row}
GET  /api/sessions/{id}/bids | video | ids | creatives | console | health
GET  /api/blobs/{sha256}               GET  /api/sessions/{id}/har?q=…
GET  /api/compare?a=…&b=…
GET  /api/live/stream?q=…              (SSE: request, ad_event, console, auction, tick)
POST /api/capture/start | stop         POST /api/sessions/{id}/markers
```

Every list endpoint takes the same `q`, returns cursors, and filters and sorts in SQL.

## 10. Build order

Scope decision (29 Nov 2026): **UI Phase I is five screens: Brief, Live, Auctions (waterfall),
Console and Creatives.** Everything else is UI Phase II. Mockups of the five (sample data) are
on the "WinAd Terminal: Brief and Live" design canvas in Matt's claude.ai account
(<https://claude.ai/artifact/MifJypzhnX1AEYx2XDNsN4>, private until shared). A snapshot, PNGs
and a standalone HTML export are in [`ui/canvases/`](ui/canvases/README.md).

### UI Phase I

| Step | Scope | Done when |
| --- | --- | --- |
| U0 | API over existing checks and requests; app shell, session picker, query bar; a request detail drawer (headers, payload, response, parsed, timing) | A request can be opened from any screen on the soak database |
| U1 | Findings table and the Brief screen, with evidence links and "copy as note" | Every flag from `winad check` is a card that opens its rows |
| U2 | Live bus, SSE and the Live screen (Bidders mode and the event tail) | A capture started from the UI shows bids within a second |
| U3 | Console (grouped, linked to requests and findings) and Creatives (gallery, detail, markup as text) | The LiveRamp CORS errors open their requests; `winad creatives` is answerable in the UI |
| U4 | Auctions list and waterfall | An auction in the UI matches DevTools for the same page load |

Notes on Phase I:

- With no Network screen yet, the request detail drawer in U0 is where "open evidence" and
  "open in Network" land. The Live bidder table stands in for the Bidders screen.
- The waterfall does not have to wait for all of Phase 3 stitching. Prebid hook events already
  carry `auction_id`, so client-side bidders can be drawn from `ad_events` alone; Prebid Server
  seats come from the parsed response of the same auction's `/openrtb2/auction` call; the GAM
  request and render are joined by ad unit and time. Sessions captured without hooks fall back
  to the 3-second grouping in `find_auctions`, marked as inferred.
- U0 to U3 need no new capture work.

### UI Phase II

| Step | Scope | Done when |
| --- | --- | --- |
| U5 | Bidders and vendor pages, Money, Video funnel, Identity and consent | `winad check <vendor>`, `check video` and `check ids` are answerable in the UI |
| U6 | Network (full table), Sessions, Capture health, Rules | DevTools-grade browsing of any request; unknown hosts become rule proposals |
| U7 | Compare, saved views, markers, screenshot-safe mode | Prebid 9 baseline compared with a Prebid 11 session |
| U8 | WebView2 shell, tray, packaging into the `.exe` | Double-click to run on a clean Windows box |

## 11. Open questions

1. **Money wording.** Is "observed Prebid value" acceptable as the headline, or should the UI
   show bid and win CPMs only and leave totals out?
2. **Who else opens it.** If Medal team members run it on their own machines, U6 moves up; if
   they only read Matt's sessions, a session export and import matters more.
3. **Remote use.** Should the UI be reachable from the Mac host by default, or only with
   `--listen`?
4. **Baseline for deltas.** Previous session with the same profile, or an explicitly pinned
   baseline session?
5. **The HTML report.** Keep `winad report` as a static, shareable snapshot generated from the
   same API, or retire it once the UI exists?
6. **Run Review dashboard.** The claude.ai dashboard overlaps with Brief and Bidders; keep it
   as the shareable, counts-only view or fold it in.
