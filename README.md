# WinAd

Observe, store and report the advertising traffic of an Electron desktop app on Windows:
Prebid.js and Prebid Server, Google Ad Manager, SSPs, instream and outstream video, identity
signals (ID5, RampID, UID2 and others) and consent. WinAd watches; it never changes traffic or
the app.

It works by launching the app with Chromium's `--remote-debugging-port` and listening over the
Chrome DevTools Protocol, the same channel Chrome's DevTools uses. No changes to the app itself.

**Status:** Phase 0 (the probe) is done: WinAd sees Medal's full ad stack, including Prebid's
internals ([results](project/phase-0-probe.md)). Phase 1, full capture into SQLite, is in
progress ([spec](project/phase-1-capture-core.md)). Today the `probe` command is what you can run.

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
  cli/main.py          winad command (probe)
  probe.py             Phase 0 probe: attach, print, detect libraries, summarise
  cdp/connection.py    small CDP client over one websocket (flattened sessions), recorder
  launcher.py          find / close / launch the app, wait for DevTools
  profiles.py          app profiles (YAML)
  core/classifier.py   URL -> vendor + category, from rules.yaml
  config/              rules.yaml, profiles/medal.yaml
tests/                 pytest suite
```

## Project docs

- [`CLAUDE.md`](CLAUDE.md): north-star instructions for anyone (or any Claude session) working on WinAd
- [`project/`](project/README.md): plan, decisions log, and one doc per phase
- [`TODO.md`](TODO.md): current tasks and backlog
