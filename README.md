# WinAd

Observe, store and report the advertising traffic of an Electron desktop app on Windows:
Prebid.js and Prebid Server, Google Ad Manager, SSPs, instream and outstream video, identity
signals (ID5, RampID, UID2 and others) and consent. WinAd watches; it never changes traffic or
the app.

It works by launching the app with Chromium's `--remote-debugging-port` and listening over the
Chrome DevTools Protocol, the same channel Chrome's DevTools uses. No changes to the app itself.

**Status:** Phase 0 (the probe) is done: WinAd sees Medal's full ad stack, including Prebid's
internals ([results](project/phase-0-probe.md)). Phase 1, full capture into SQLite, is done
and passed a 2-hour soak ([results](project/phase-1-capture-core.md)): `capture` is the main command;
`probe` is the quick "can WinAd see the ads?" check.

## Setup (Windows 11)

You need Git and [uv](https://docs.astral.sh/uv/). In PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
# open a NEW terminal tab so PATH picks them up, then:
uv python install 3.14
git clone https://github.com/tmattoneill/winad C:\dev\winad
cd C:\dev\winad
uv sync
```

## Capture a session

`winad capture` records everything into a local SQLite database
(`%LOCALAPPDATA%\WinAd\winad.db`): every request with its redirect chain, raw headers and
cookies, timings and outcome; request and response bodies for ad traffic; console messages,
JS errors and browser log entries. If Medal quits, crashes or restarts to update mid-session,
WinAd waits for the update to finish, relaunches Medal with the debug port and carries on.

```powershell
uv run winad capture medal --label "bidder-test"   # until Ctrl+C
uv run winad capture medal --duration 600          # 10 minutes
uv run winad capture medal --record                # also keep raw CDP messages, for `winad verify`
uv run winad capture medal --on-exit stop          # end the session if Medal exits
```

While it runs you'll see pages attaching, ad requests as they complete (status, size, time,
`+body` when the body was kept), failures and console errors. Then query what was stored:

```powershell
uv run winad sessions                                   # sessions, newest first
uv run winad requests --ads                             # latest session's ad traffic
uv run winad requests --category prebid_server --since 10m
uv run winad requests --vendor xandr --status 204 --session 3
uv run winad verify 3                                   # stored counts vs the raw recording
uv run winad replay path\to\cdp.jsonl                   # run a recording through the pipeline
```

Bodies kept for ad requests: text (JSON, JavaScript, HTML, VAST/XML, playlists) up to 2 MB;
images, fonts and ad library scripts as size and SHA-256 only; media not at all.

## Run the probe

You don't need to close Medal first: the probe closes it (including the tray icon) and relaunches it.

```powershell
uv run winad probe medal
```

Use Medal normally so ads load (open the screens where ads appear, let a video ad play).
Press **Ctrl+C** to stop. You'll see lines like:

```
   12.4s ATT  [page medal.tv] https://ads.example.com/...
   13.1s REQ  [page medal.tv] GET ad_server/Google Ad Manager  https://securepubads...
   14.0s LIB  [page medal.tv] Prebid v9.41.0 (pbjs); 6 ad units; bidders: ix, rubicon; s2s: yes; eids: id5-sync.com, liveramp.com
```

| Tag | Meaning |
| --- | --- |
| `ATT` / `DET` | A page, webview, iframe or worker attached / went away |
| `REQ` | An ad-related request (vendor and category from `rules.yaml`) |
| `RSP` / `FAIL` | An ad request that errored (`-v` shows every response) |
| `CON` / `EXC` / `LOG` | Console warnings and errors, ad-related console logs, JS exceptions, browser log |
| `LIB` | Ad libraries found on a page: Prebid version, bidders, s2s, IDs, GPT, IMA, consent |

When you stop it, it prints a summary and a verdict, and saves two files to
`%LOCALAPPDATA%\WinAd\probe\<timestamp>\`:

- `summary.json`: the summary, plus per-target detection details
- `cdp.jsonl`: every raw DevTools message. This becomes a test fixture so later code can be
  built against real Medal traffic. It contains cookies and IDs, so don't share it widely.

Useful options:

```powershell
uv run winad probe medal --duration 180     # stop automatically after 3 minutes
uv run winad probe medal -v                 # also print responses and navigations
uv run winad probe medal --all-console      # print every console message
uv run winad probe medal --no-launch        # attach to Medal already running with the port
uv run winad probe medal --exe "C:\path\to\Medal.exe"
uv run winad probe --help
```

After a probe, Medal keeps running with the debug port open. Restart it normally when you're
done (or pass `--close-after`).

## If something goes wrong

- **"Medal folder not found" / "Could not find Medal.exe":** find the real exe and pass it with
  `--exe`, or put its path in a profile override (below).
- **"DevTools did not open on port 9222":** another Medal process may have survived (check the
  tray and Task Manager), or Medal ignores the flag. Paste the full output back.
- **No webview targets / no ad requests:** run longer and open the screens where ads appear.

Whatever happens, paste the terminal output (and `summary.json` if it was written).

## Customising without editing the code

- **App profile:** copy `src/winad/config/profiles/medal.yaml` to
  `%LOCALAPPDATA%\WinAd\profiles\medal.yaml` and edit it (exe path, processes to close).
- **Ad rules:** copy `src/winad/config/rules.yaml` to `%LOCALAPPDATA%\WinAd\rules.yaml` and
  add vendors. The probe summary lists the most common unclassified hosts to help.

## Development

```powershell
uv run pytest           # tests (no Medal needed)
uv run ruff check .     # lint
uv run ruff format .    # format
uv run pyright          # type check
```

Layout:

```
src/winad/
  cli/main.py            winad command: capture, sessions, requests, replay, verify, probe
  probe.py               Phase 0 probe: attach, print, detect libraries, summarise
  cdp/connection.py      CDP client over one websocket (flattened sessions), recorder
  cdp/sessions.py        attach to every target before it runs; target registry
  cdp/replay.py          drive the same code from a recording (tests, `winad replay`)
  cdp/redact.py          turn a recording into a committable test fixture
  capture/network.py     correlate Network events into request records (redirects, ExtraInfo)
  capture/bodies.py      fetch ad request/response bodies as requests finish
  capture/console.py     console, exception and log records
  capture/pipeline.py    everything attached to one connection; live output
  capture/session.py     a capture session: launch, capture, relaunch on exit/update
  storage/db.py          SQLite schema, single writer, queries
  launcher.py            find / close / launch the app, wait for DevTools
  core/classifier.py     URL -> vendor + category, from rules.yaml
  config/                rules.yaml, profiles/medal.yaml
tools/make_fixture.py    cut and redact a test fixture from a recording
tests/                   pytest suite; fixtures/ holds redacted recordings
```

## Project docs

- [`CLAUDE.md`](CLAUDE.md): north-star instructions for anyone (or any Claude session) working on WinAd
- [`project/`](project/README.md): plan, decisions log, and one doc per phase
- [`TODO.md`](TODO.md): current tasks and backlog
