# WinAd

WinAd captures and helps you investigate advertising traffic from Electron apps on Windows
and macOS, and can also capture websites in Chrome. Configure a profile for the app you want
to inspect, run a capture while using it, then explore which bidders were asked, which bids
came back and won, what video was called and whether it played, which user IDs were sent, and
which ads served. For example, capture Medal on Windows or Google Chrome on macOS.

WinAd launches the app with Chromium's `--remote-debugging-port` and listens over the Chrome
DevTools Protocol, the channel Chrome's own DevTools uses. It sees everything DevTools would
(network, console, JS errors), stores it in a local database and answers questions about it.
**It only watches:** no changes to the app, its files or its traffic, and the page hooks it
adds are read-only listeners.

It covers Prebid.js and Prebid Server, Google Ad Manager, SSP bidder endpoints, instream and
outstream video (VAST, IMA, JW Player), ID and cookie syncs (ID5, RampID, UID2 and others),
measurement pixels and consent. Built-in profiles are provided for Medal and Chrome; custom
profiles let you capture other Electron apps.

**Status:** WinAd includes capture and analysis commands, a browser UI, and built-in profiles
for Medal and Chrome. Add a profile for another Electron app to capture it.

## Quick start

You need Git and [uv](https://docs.astral.sh/uv/). Install them for your platform, then clone
WinAd and install its dependencies:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
# Open a new terminal if the commands aren't available on PATH yet.
uv python install 3.14
git clone https://github.com/tmattoneill/winad "$HOME\winad"
cd "$HOME\winad"
uv sync
```

On macOS, install Git and uv (for example, `brew install git uv`), then run:

```sh
uv python install 3.14
git clone https://github.com/tmattoneill/winad
cd winad
uv sync
```

### Configure the Electron app

WinAd needs to know how to start your app. Create a YAML profile for it; the example below
uses the app's executable on Windows and `.app` bundle on macOS. Replace the sample paths and
process names with the ones for your app:

```yaml
name: myapp
display_name: My Electron App

exe:
  path: 'C:\Program Files\Vendor\My App\MyApp.exe'

close_first:
  - 'MyApp*.exe'

macos:
  exe:
    path: /Applications/MyApp.app
  close_first:
    - 'MyApp*'

on_exit: stop
```

Save it as `myapp.yaml` in the WinAd profile folder: `%LOCALAPPDATA%\WinAd\profiles\` on
Windows or `~/.local/share/winad/profiles/` on macOS (create the folder if needed). Then use
the profile name `myapp` in commands. `close_first` should match the app's process names
(including helper processes, if needed) so WinAd can close an already-running copy before
launch. The macOS `exe.path` can point to the `.app` bundle. You can instead save the profile
anywhere and pass its YAML file path to `winad capture` or `winad probe`.

The app must support Chromium's `--remote-debugging-port` argument. WinAd adds this flag when
it launches the app; some apps may ignore it or require additional launch arguments. Add
those under `launch_args` in the profile. See
[Customising without editing the code](#customising-without-editing-the-code) for profile
options and platform-specific settings.

If you prefer to start the app yourself, launch it with `--remote-debugging-port=9222` and
run `uv run winad capture myapp --no-launch`.

Start a five-minute capture, using the profile name or its YAML path:

```powershell
uv run winad capture myapp --duration 300 --label first-look
# Use the app normally during the capture, then:
uv run winad check
uv run winad report
```

On macOS, the equivalent commands are:

```sh
uv run winad capture myapp --duration 300 --label first-look
uv run winad check
uv run winad report
```

Press Ctrl+C to stop early. The session is saved and analysed; by default, WinAd closes the
app it launched. `on_exit: stop` ends a capture if the app closes during it. Set
`on_exit: relaunch` to have WinAd relaunch apps that exit or restart during a capture (for
example, during an update). Closing a window may not quit an app; behaviour depends on that
app.

### Optional: a `winad` command and desktop icon (Windows)

To type `winad` from any folder instead of `uv run winad` in the repo, save this as `winad.cmd`
in a folder on your PATH, such as `%USERPROFILE%\.local\bin`:

```bat
@echo off
if "%~1"=="" (
  uv run --project "%USERPROFILE%\winad" winad ui
) else (
  uv run --project "%USERPROFILE%\winad" winad %*
)
```

`winad` alone opens the UI; anything after it is passed on (`winad sessions`). For a desktop
icon, make a shortcut to `winad.cmd`. It runs whatever branch is checked out in
`%USERPROFILE%\winad`.
In Git Bash, type `winad.cmd`.

## What can I ask it?

Each recipe works on the latest session; add `--session N` for an older one
(`uv run winad sessions` lists them).

### Is a bidder working? (e.g. The Trade Desk)

```powershell
uv run winad check ttd        # a Prebid bidder code, a vendor name, or part of one
```

```
The Trade Desk (Prebid codes: ttd)
  bid requests: 278, bids: 0 (never bid); bought 11 times through Prebid Server, PubMatic;
  67 sync requests (67 OK)
Bidding direct
|                           | network         | Prebid hooks |
| bid requests              | 278             | -            |
| bids                      | -               | -            |
| no bids                   | 278             | -            |
| latency median / p95 ms   | 90.1 / 165.6    | -            |
| media requested           | banner 278      |              |
| sizes requested           | 300x250, 336x280, 400x300                     |
| floors                    | 0.02            |              |
As a buyer: 11 bids through Prebid Server 10, PubMatic 1; prices 0.032 / 0.1 / 0.2972
Syncs: 67 requests, statuses 200 38, 302 15, 204 14
```

(From the Phase 1 soak, captured before the hooks existed. On new captures the Prebid hooks
column fills in with Prebid's own counts, CPMs, timeouts and wins.)

It covers four ways a vendor shows up: bidding directly (from the network and from Prebid's
own events), being called by Prebid Server, buying impressions through other SSPs (spotted
from the DSP's hosts inside the winning bid), and ID syncs.

### Overview: who bid, who didn't, what's broken

```powershell
uv run winad check
```

This prints a bidders table (asked, bids, no bids, timeouts, wins, Prebid Server calls and
bids, buys through other SSPs, failures, latency), other vendors, then **flags**:

```
Flags
  [warn] no bids: 13 bidders were asked but never bid: CPMStar (846), Smaato (846), OpenX (723), ...
  [warn] LiveRamp: 309 of 329 requests failed (93.9%)
  [warn] prebid.newbidder.example: unknown bidder receiving bid requests (8); add it to rules.yaml
  [info] i.clean.gg: unclassified host receiving POSTs from the ad page (44)
  [info] video: video slots offered in 5127 bid requests, but no GAM video (VAST) request was made
  [info] Vidazoo: bid requests lack ID5, RampID, SharedID (each in 80%+ of all bid requests)
```

### Are my video ads being called, and do they play?

```powershell
uv run winad check video
```

It follows video step by step and says where it stops:

```
| video slots offered   | 5127 | by bidder: Prebid Server 604, Nexx360 602, ...; placement 5 4825 |
| video bids returned   | 11   | Prebid Server 9, Nexxen (Unruly) 1, Index Exchange 1             |
| Prebid cache          | -    |                                                                  |
| GAM video request     | -    |                                                                  |
| VAST responses        | 17   | inline 15, wrapper 2; DBM 12, StackAdapt 3                       |
| video player loaded   | 67   | Google IMA SDK 56, JW Player 11                                  |
| media files requested | 28   | *.c.2mdn.net, video.stackadapt.com                               |
| tracking fired        | 111  | impression 56/56; start 11/21; firstQuartile 11/21; complete 11/21 |
Skipped (later steps still happened): Prebid cache, GAM video request
```

Here every impression pixel fired, but only 11 of the 21 ads with quartile tracking ever
started.

### Which user IDs reach which bidders?

```powershell
uv run winad check ids
```

This shows the share of each bidder's bid requests carrying ID5, RampID, UID2, SharedID, EUID
and the rest. The overview flags any bidder that's missing an ID most others get.

### What ads actually served?

```powershell
uv run winad creatives                    # list them
uv run winad creatives --out ads           # and export them to a folder
```

- **Image creatives** are kept once each, however often they served, with size, hosts and
  vendors.
- **HTML and VAST creatives** carried inside bids are listed with price, size, advertiser
  domain and buying DSP.
- **VAST media files** are listed, with whether the player requested each one.
- **Ad videos** the app loaded are listed once each with a link to the file on its CDN. On the
  Creatives screen each is a card showing the advertiser, bidder and Prebid CPM of the win that
  played it, where WinAd can follow the winning VAST to the file. Select it and press Play:
  nothing loads before that. Ads only, never the app's own clips. WinAd keeps
  the link, not the video, so a link stops working if the CDN removes the file.
- **On the Creatives screen**, images are linked to the bid that drew them. **Served** (the
  default) shows the ad images and videos that loaded, including ads Google filled itself, and the markup
  of winning bids; **Won in Prebid** shows Prebid wins only; **All** adds losing bids. A dashed box is an ad with no image WinAd could link to
  it; links rest on URLs and one-off IDs the ad's HTML shares with the frame that drew the image;
  unclear evidence links nothing, and "likely" marks a match by size and time only.
- **Ads Google filled itself** (GAM backfill) are listed too, one per slot, with the ad unit,
  the ad's HTML as text and any images it drew. They have no bid or price. Google doesn't name
  the advertiser, so the card shows where the ad's click leads, which can be a tracker's host,
  or "unknown". Type `is:google` in the query bar to see only these.

Exported markup is written as `.html.txt` / `.xml.txt` on purpose: opening ad HTML in a
browser would fire its impression and tracking pixels.

### Watch it live from a second terminal

```powershell
uv run winad tail                    # ad requests and Prebid/GPT events as they happen
uv run winad tail --vendor ttd       # just one vendor
```

### Hand it to someone else

```powershell
uv run winad report                              # HTML page in the WinAd data folder
uv run winad har -o ads.har                      # HAR 1.2: Edge/Chrome DevTools > Network > Import
uv run winad har -o kueez.har --vendor kueez --since 10m
uv run winad check ttd --json > ttd.json         # any check as JSON
```

The report is one self-contained file: flags, bidders, the video funnel, IDs, a creative
gallery, creatives inside bids (as text) and console errors. HAR exports hold ad traffic by
default (`--all` for everything), with one entry per redirect hop, raw headers and cookies,
timings and bodies. Both hold captured data such as IDs and cookies, so check before sharing
outside the team.

## Capturing

```powershell
uv run winad capture myapp --label "bidder-test"   # until Ctrl+C
uv run winad capture myapp --duration 600          # 10 minutes
uv run winad capture myapp --leave-app-running     # keep the app open when capture ends
uv run winad capture myapp --record                # also keep raw DevTools messages (for `winad verify`)
uv run winad capture myapp --full                  # also save bodies outside ad traffic (private, large)
uv run winad capture myapp --on-exit stop          # end the session if the app exits
uv run winad capture myapp -v                      # print every request, not just ad traffic
uv run winad capture myapp --keep-days 0           # don't prune old sessions first
```

A capture stores:
- every request, with its redirect chain, raw headers and cookies, timings and outcome;
- request and response bodies for ad traffic;
- the ad images;
- console messages, JS errors and browser log entries;
- every Prebid and GPT event from the page: bids, no-bids, timeouts, wins, GAM renders.

What it doesn't store:
- bodies outside ad traffic (the request itself is stored, with headers and timings), unless
  you add `--full`, which saves every body up to 10 MB except video and audio. A full session is
  much larger and holds private content such as chats and account data;
- the contents of video and audio, fonts, ad libraries such as Prebid.js, and images under 200
  bytes (size and type only, plus a hash for fonts and libraries);
- some ad bodies whose frame closed before WinAd could fetch them (the error is recorded);
- `data:`, `blob:` and `file:` requests, which are only counted.

DevTools doesn't show traffic from an Electron app's main process, so WinAd can't see it either.
On Windows, to list hosts the app reached that WinAd didn't see, start this in a second
terminal before the capture, and press Ctrl+C there after the capture ends:

```powershell
uv run python tools/netlog.py
```

It reads Windows' connection table and DNS cache only (addresses and names, no contents).
This helper is Windows-only; WinAd's CDP capture works on both Windows and macOS.

If the app quits or its DevTools connection drops, `on_exit` controls whether WinAd stops
(`stop`) or tries to reconnect/relaunch (`relaunch`, the default). List updater processes in
the profile's `updaters` setting if WinAd should wait for an updater before relaunching. When
the capture ends, WinAd analyses the session (bids, VAST, GAM requests, IDs) and suggests
`winad check`.

What you see while it runs:

| Tag | Meaning |
| --- | --- |
| `ATT` / `DET` / `NAV` | A page or webview attached, went away, navigated (`-v` adds iframes and workers) |
| `REQ` / `FAIL` | An ad request completed or failed: vendor, status, size, time, `+body` when kept |
| `LIB` | The hooks found an ad library: Prebid version and instance, GPT |
| `BID` / `WIN` / `TMOUT` | Prebid: a bid (bidder, size, CPM, time), a winning bid, a bidder timeout (`-v` adds `NOBID`) |
| `GAM` | GAM rendered a slot: size and line item, or empty |
| `RFAIL` | An ad failed to render |
| `CON` / `EXC` / `LOG` | Console errors and warnings, JS exceptions, browser log entries |
| `STA` | Once a minute: WinAd's memory, queue and record counts |

At the end it prints a summary per run (requests, targets, pause times) and how many records
were stored. "0 dropped" means nothing was lost.

### Example: capturing websites in Chrome

```powershell
uv run winad capture chrome --label "website-test"
```

The built-in Chrome profile is an example of capturing a browser as well as an Electron app.
WinAd opens its **own** Chrome window; browse to the sites you want to check there. The Live
screen also lets you select Chrome when starting a capture. Everything above applies (bids,
IDs, consent, console, creatives).

- **Your normal Chrome is never closed.** Chrome ignores the debug port on your everyday
  profile, so WinAd runs Chrome with a separate profile folder,
  WinAd's data folder (`%LOCALAPPDATA%\WinAd\chrome-profile` on Windows or
  `~/.local/share/winad/chrome-profile` on macOS). At the end it closes only the Chrome it started.
- **It starts clean:** no cookies, logins or consent choices until you make them in that
  window. They are kept for next time, so later captures can reuse that browser profile.
- **Closing that Chrome window ends the capture** (`on_exit: stop` in the Chrome profile).
- **The debug port must be free.** If another app holds it (often a Medal left running by an
  earlier capture), WinAd stops and, where the OS allows, names that app. Quit it, or use
  `--port 9333` on the command line. WinAd also warns if no website is seen within 30 seconds.
- Edge can be captured with a custom profile that points to `msedge.exe` on Windows or its
  `.app` bundle on macOS.
- The same command works on macOS; WinAd launches `/Applications/Google Chrome.app` by
  default and stores data under `~/.local/share/winad`.

Every session records the app captured (shown in the header, with the app version on hover)
and the **sites visited**: the hosts of the pages loaded in a top-level tab or window, in
order, including a landing page reached by clicking an ad. They show next to the session picker in
`winad ui`, in the session summary (`/api/sessions/{id}/summary`, `sites`) and in
`winad sessions`.

## Managing sessions and data

Everything lives in `%LOCALAPPDATA%\WinAd\` on Windows or `~/.local/share/winad/` on macOS
(set `WINAD_HOME` to move it): `winad.db`, raw recordings in `captures/`, reports in
`reports/`. A typical 10-minute session takes about 45 MB.

```powershell
uv run winad sessions                         # sessions, newest first
uv run winad sessions delete 7 8              # delete sessions and their raw recordings
uv run winad prune --older-than 14d           # delete old unlabelled sessions (--vacuum to shrink the file)
uv run winad analyse 3                        # re-run the parsers and current rules on session 3
uv run winad requests --ads                   # raw request list, newest first
uv run winad requests --vendor xandr --status 204 --session 3
uv run winad requests --category prebid_server --since 10m
uv run winad verify 3                         # stored counts vs the raw recording (needs --record)
uv run winad replay path\to\cdp.jsonl         # run a recording through the pipeline again
```

Every capture first deletes unlabelled sessions older than 14 days. Label the ones you want
to keep (`--label`). `winad analyse` re-applies the current `rules.yaml`, so after adding a
vendor, older sessions pick it up too.

`analyse`, `check`, `report` and `sessions delete` leave a session alone while it is still
capturing (it has no end time yet). If a capture crashed and left that mark, `winad analyse 3
--force` and `winad sessions delete 3 --force` go ahead, and `check` and `report` work once it
has been analysed.

**Privacy:** captures may hold cookies, user IDs, account data and first-party targeting from
the app and sites you use. They stay on this machine. Never commit them; only small, redacted
fixtures go in `tests/fixtures/`.

## Review in the browser with YieldScope (`winad ui`)

Click the YieldScope symbol to collapse or expand navigation. Switch themes above Admin. Both choices are saved locally.

`winad ui` opens a local, read-only terminal-style view of a session in your browser: the
Brief (ranked findings with evidence and next steps), Live (bidders and events, including a
capture still running), Auctions (each auction as a waterfall), Creatives and Console. Keys
`1`-`0` switch screens and `/` focuses the filter bar.

```powershell
uv run winad ui                      # newest session; opens the browser
uv run winad ui --session 3          # a given session
uv run winad ui --no-browser         # just print the URL
uv run winad ui --listen             # also reachable from the LAN (e.g. the Mac hosting the VM)
```

The server binds to `127.0.0.1:8765` (the next free port if taken) and makes a new random
token each launch; the printed URL carries it (`?token=...`), so open that exact link (with
`--listen`, the same link with this machine's IP). Ctrl+C stops the server; if a capture was
started from the Live screen, Ctrl+C first stops it the same way as `winad capture` does
(session saved and analysed, and the app WinAd launched is closed). When a `winad capture` in
a terminal ends, it asks
whether to open the UI on that session (Enter means yes); `--review yes` or `--review no` skips
the question, and scripts are never asked. Captures started from the desktop shortcut
(`tools/winad_capture.py`) open the UI on their session automatically after Ctrl+C.

Developing the front end (Vite dev server, hot reload, building `ui_dist`): see
[project/ui-phase-1.md](project/ui-phase-1.md), "Running it".

### Admin panel

The **Admin** link at the bottom of the left-hand list (or `#/admin/keys`) opens WinAd's
settings. It works before any session exists and never changes a capture in progress.

- **API keys:** set, replace or clear `ADITUDE_API_KEY`, `ADITUDE_API_ENDPOINT`,
  `SINCERA_API_KEY` or any other `UPPER_SNAKE` name. Values are never shown again (only the
  last four characters of long ones). Keys can only be changed from this machine, even with
  `--listen`.
- **Bidder codes:** every Prebid code and the vendor it maps to, shipped or local. Codes
  seen in the session that map to nothing are listed with a one-click map; the Live bidder
  table marks them `unmapped` with a link here.
- **Rules & hosts:** add vendor rules (checked before the shipped ones; try them on test URLs
  first), turn off the shipped rules of a vendor, ignore first-party hosts. Hosts the session
  sent bid requests or ad-page POSTs to without a rule are listed with "Add a rule".
- **Buyers:** DSP host lists; replace or hide a shipped buyer.
- **Enrichment & mappings:** sources in `enrichment.yaml` and each wrapper source's mapping
  file, with mapping coverage from the last `winad enrich` snapshot.

Every change is checked before it is written (a bad regex or a missing vendor is refused with
the reason), written atomically, and the previous file is kept as `<name>.bak`. Rules apply to
the UI at once; a running capture keeps the rules it started with (the panel says "restart
the capture"), and a stored session keeps its vendor labels until you press **Re-analyse
session** (or run `winad analyse`).

Where it writes (under the WinAd data folder, `%LOCALAPPDATA%\WinAd\` on Windows or
`~/.local/share/winad/` on macOS):

| File | Holds |
| --- | --- |
| `rules.local.yaml` | Your rule changes, layered over the shipped rules |
| `secrets.env` | API keys: plain `NAME=value` lines, readable by your user only (mode 600 on macOS/Linux) |
| `enrichment.yaml`, `mappings\<source>.yaml` | Enrichment sources and name mappings |

Key lookup order: an environment variable of the same name wins, then `secrets.env`, then,
only when running from a source checkout, the repo's `.env.local` (git-ignored; the old
developer setup keeps working). `secrets.env` is plain text protected by file permissions,
not encrypted: don't copy it off the machine.

## Review sessions in the dashboard

The **WinAd Run Review** dashboard charts
captured sessions: requests over time by category, outcomes, vendor response times, the
vendor list, unclassified hosts to add to `rules.yaml`, and capture health per run. It reads
summary CSVs, not the store, so export them first:

```powershell
uv run python tools/dashboard_export.py            # every session -> WinAd data folder/dashboard/
uv run python tools/dashboard_export.py --last 5   # only the 5 newest
```

The CSVs hold counts, sizes and timings by session, run, vendor, category and host only (no
URLs, headers, cookies, bodies, IDs or console text). Ask Claude to load them into the
dashboard, or replace each file under Sources on the dashboard.

## The probe

`winad probe` is a quick "can WinAd see the app's traffic?" check. It prints the same live
lines plus a library detection report, and stores nothing in the database:

```powershell
uv run winad probe myapp                    # until Ctrl+C
uv run winad probe myapp --duration 180     # 3 minutes
uv run winad probe myapp --all-console      # every console message
```

It saves `summary.json` and the raw `cdp.jsonl` under the WinAd data folder's
`probe/<timestamp>/` directory. The raw file contains cookies and IDs, so don't share it.

## If something goes wrong

- **"App folder not found" / "Could not find <app executable>":** set the correct
  `exe.path` in your profile, or pass `--exe "C:\path\to\App.exe"` on Windows or
  `--exe "/Applications/App.app"` on macOS.
- **"DevTools did not open on port 9222":** check that the app is not already running and
  holding a single-instance lock, that its profile matches the installed app, and that it
  accepts `--remote-debugging-port`. If another process holds the port, use `--port 9223`.
- **No `BID` or `LIB` lines:** ads may load only on specific screens or pages; open an
  ad-supported screen or page and wait. `winad check` flags it if no Prebid
  events arrived.
- **A bidder shows as "unknown":** add its host to `rules.yaml` (below), then
  `winad analyse` the session.

Paste the terminal output when asking for help.

## Customising without editing the code

- **Vendors and bidders:** use the Admin panel in `winad ui` (above), which writes
  `rules.local.yaml` in the WinAd data folder: only your changes, layered over the shipped
  rules so WinAd updates still reach you. You can edit that file by hand too (sections
  `bidder_codes`, `ignore_hosts`, `buyers`, `disable`, `rules`; see
  `src/winad/core/rules_overlay.py`).
  - `rules` map hosts and paths to a vendor and category.
  - `bidder_codes` map Prebid codes to vendors (`ttd: The Trade Desk`; `null` removes one).
  - `buyers` map hosts seen inside bids to a DSP.
  - Escape hatch: a full copy of `src/winad/config/rules.yaml` saved as
    `rules.yaml` in the WinAd data folder replaces the shipped rules entirely (the overlay
    still applies on top). The Admin panel shows when this is in effect.
- **App profile:** create a YAML file in `%LOCALAPPDATA%\WinAd\profiles\` on Windows or
  `~/.local/share/winad/profiles/` on macOS. A profile holds the executable location,
  processes to close, launch
  arguments (`%WINAD_HOME%` is WinAd's data folder), updater processes, `on_exit` (`relaunch`
  or `stop`), and `ad_pages` (the URLs whose requests count as ad traffic even from unknown
  hosts). A new file adds an app to `winad capture <name>` and to the Live screen's app list.
  Use the `windows:` and `macos:` sections to set different executable paths or process
  names for the same app on both platforms. On macOS, `exe.path` may name the `.app` bundle,
  and `close_first` matches process names (for example `MyApp` and `MyApp Helper*`), not
  `.exe` names. See the [example profile](#configure-the-electron-app) above; the built-in
  [Chrome profile](src/winad/config/profiles/chrome.yaml) shows a browser-specific setup.

## Development

```powershell
uv run pytest           # the hook tests use Node if installed
uv run ruff check .     # lint
uv run ruff format .    # format
uv run pyright          # type check
```

When `ui/` changes, run these there too (needs Node), and commit the rebuilt `src/winad/ui_dist/`:

```powershell
npm run typecheck
npm run lint
npm test
npm run build
```

Layout:

```
src/winad/
  cli/main.py            winad commands; cli/checks_view.py and cli/tail.py render them
  probe.py               Phase 0 probe: attach, print, detect libraries, summarise
  cdp/connection.py      CDP client over one websocket (flattened sessions), recorder
  cdp/sessions.py        attach to every target before it runs; hook injection
  cdp/replay.py          drive the same code from a recording (tests, `winad replay`)
  cdp/redact.py          turn a recording into a committable test fixture
  hooks/adhooks.js       read-only Prebid and GPT listeners injected into the app's pages
  capture/network.py     correlate Network events into request records (redirects, ExtraInfo)
  capture/bodies.py      fetch bodies and creatives as requests finish
  capture/adevents.py    Prebid/GPT hook events into records
  capture/console.py     console, exception and log records
  capture/pipeline.py    everything attached to one connection; live output
  capture/session.py     a capture session: launch, capture, relaunch on exit/update
  analysis/              parsers (bids, VAST, GAM, IDs), checks, findings, auctions, creatives
  api/                   `winad ui` server: routes/, auth, Admin panel
  api/creative_joins.py  which bid drew which image
  enrich/                optional reference data (`winad enrich`)
  export/                HAR 1.2 and the HTML report
  storage/db.py          SQLite schema, single writer, queries, retention
  launcher.py            find / close / launch the app, wait for DevTools
  core/classifier.py     URL -> vendor + category; bidder codes; buyers
  core/outcome.py        what counts as a failed request
  config/                rules.yaml, built-in profiles/
  ui_dist/               the built front end (committed)
ui/                      front end source (TypeScript, React)
tools/winad_capture.py   helper used by desktop capture shortcuts
tools/make_fixture.py    cut and redact a test fixture from a recording
tools/netlog.py          hosts the app reached that a capture didn't see
tools/slowcheck.py       the app's CPU, memory and addresses with and without WinAd
tools/dashboard_export.py summary CSVs for the WinAd Run Review dashboard
tests/                   pytest suite; fixtures/ holds redacted recordings
```

## Project docs

- [`CLAUDE.md`](CLAUDE.md): north-star instructions for anyone (or any Claude session)
  working on WinAd
- [`project/`](project/README.md): plan, decisions log, and one doc per phase
- [`TODO.md`](TODO.md): current tasks and backlog
