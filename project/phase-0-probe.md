# Phase 0: probe (done)

**Result: the observer tap works on Medal.** WinAd attached to every target from the start,
nothing attached late, and it saw the full ad stack including Prebid's internals.

First run: 28 Nov 2026, Medal on Windows 11 ARM64 (Parallels), Chromium 152, ~2 minutes,
1,502 requests of which 961 classified as ad traffic after rule tuning.

## How Medal is put together

- **UI:** a `file://` page loaded from `app.asar` (`renderer.min.html`). Labelled `[page app]`.
- **Ads:** a separate `page` target (an embedded Electron view, not a `<webview>` tag). It sits
  blank until about 65 s after launch, then loads `https://medal.tv/ads/billboard_multi_large?...`
  and reloads when app focus changes (`appState=focused` / `blurred`).
- **Creatives:** 100+ short-lived cross-site iframes (OOPIFs) and a few workers per session.
- **Ad page URL parameters** carry Medal's first-party targeting: placement (`ap`), `ppid`,
  `uid`, `appState`, `locale`, consent flag, and `at` (base64 JSON with game and genre interests,
  age range and ad key-values such as `has_steam`). Parse these as a data signal in Phase 3.

## Ad stack observed

- **Prebid.js 9.19.0** (global `pbjs`): 4 ad units, `bidderTimeout` 1800 ms, s2s enabled.
  34 bidder codes; 11 also run as `_s2s` twins (msft, ix, medianet, openx, pubxai, rise,
  rubicon, triplelift, unruly, vidazoo, pubmatic).
- **Prebid Server endpoints:** `prebid-server.rubiconproject.com` (Magnite), `amspbs.com`,
  `a.bids.ws`, `prebidsrvr.cootlogix.com`.
- **GPT:** 3 slots. **Consent:** TCF and GPP APIs present. **ID globals:** ATS and ID5.
- **eids reaching Prebid:** id5-sync.com, liveramp.com, euid.eu, pubcid.org, criteo.com,
  google.com, medal.tv. EUID rather than UID2 (EU user).
- **Video:** JW Player 8.51 VAST plugin (`vast.js`), DV360 VAST, 2mdn media, FreeWheel, VAST
  calls. Google IMA was not detected.

## Changes made from the run

- Verdict reports where ads run instead of counting webviews.
- Iframes and workers attach quietly unless `--verbose`.
- ~30 vendors added to `rules.yaml`; `ignore_hosts` keeps Medal's own traffic out of reports.
- JW Player detection added.

## Still open from Phase 0

- Library detection runs only in each target's main frame; video players inside creative
  iframes may be missed. Extend to all frames (Phase 3).
- Unidentified hosts to check: `ad-score.com`, `omni-dex.io`, `clean.gg`, `cootlogix.com` (who
  runs it).
- Confirm the outstream renderer and whether Aditude's player is JW Player-based.
