# Phase 0: probe (done)

**Result: the observer tap works on Medal.** WinAd attached to every target from the start,
nothing attached late, and it saw the full ad stack including Prebid's internals.

First run: 28 Nov 2026, Medal on Windows 11 ARM64 (Parallels), Chromium 152, ~2 minutes,
1,502 requests of which 961 classified as ad traffic after rule tuning.

## How Medal is put together

- **UI:** a `file://` page loaded from `app.asar` (`renderer.min.html`). Labelled `[page app]`.
- **Ads:** a separate `page` target (an embedded Electron view, not a `<webview>` tag). It
  loads `https://medal.tv/ads/billboard_multi_large?...` about 8–9 s after launch and reloads
  when app focus changes (`appState=focused` / `blurred`). *Corrected 28 Nov:* the probe first
  reported ~65 s; that delay was the probe itself holding the page paused for 30 s (see
  below).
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

## Correction: the probe froze the ad page (fixed in Phase 1, M0)

The Phase 0 probe awaited each `*.enable` reply before resuming a paused target. Chromium
answers those replies for a new page only after it resumes, so the ad page sat paused for the
full 30 s command timeout in every run, and in the first run ~35 creative iframes were held for
3–12 s each. WinAd now posts the setup commands and `Runtime.runIfWaitingForDebugger` back to
back (`winad/cdp/sessions.py`). Re-run on 28 Nov: ad page loading 0.5 s after attach, first ad
request at +7 s after launch, WinAd's own attach-to-resume latency 0.2 ms p95.

Chromium still takes time to acknowledge setup under load: during Prebid's user-sync burst
(~21 iframes/s under x64 emulation) the resume is acknowledged in 147 ms median, 1.4 s p95.
That is the browser's queue, not WinAd waiting. Each session summary reports the ack times
(`pauses`, per-target `paused_ms`); WinAd's own latency is checked from recordings.

## Still open from Phase 0

- Library detection runs only in each target's main frame; video players inside creative
  iframes may be missed. Extend to all frames (Phase 3).
- Unidentified hosts to check: `ad-score.com`, `omni-dex.io`, `clean.gg`, `cootlogix.com` (who
  runs it).
- Confirm the outstream renderer and whether Aditude's player is JW Player-based.
