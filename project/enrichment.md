# Enrichment (optional): outside context for what WinAd observed

Status: **E1-E3 built and merged to `main`** (29 Nov 2026); E4 to E6 not started.

## Why, and where it stops

WinAd's value is the view nobody else has: what one Electron app on one machine actually sent
and received, where there is no DevTools, console or network panel. Wrapper dashboards and
Sincera already report production aggregates and Matt already has them. Enrichment does **not**
rebuild them inside WinAd.

Enrichment exists to answer one kind of question: **is what I saw on this machine normal?**
It brings in a small amount of outside data so an observation can sit next to a reference
value. That is all.

### Rules that keep it from drifting

1. **Capture is the product.** Capture, analysis, checks, HAR and the report work with no
   enrichment configured. No module outside `winad/enrich/` imports from it. The one
   exception is `cli/main.py`, which imports it lazily inside the `enrich` command only, so
   no other command loads it; a test enforces both halves.
2. **Every enriched row has an observed column.** Enrichment data is only ever shown beside
   something WinAd saw in a session. A table of outside numbers on their own (revenue by
   bidder, trends, alerts) is out of scope; the wrapper's own tools do that.
3. **No metric without a check.** A source pulls only the fields a named comparison uses. New
   fields arrive with the comparison that needs them, not ahead of it.
4. **Off by default, explicit when on.** WinAd makes no outside call during capture, and none
   at all unless the user runs `winad enrich`. No key or no config means the source is skipped
   quietly. The one source that needs neither is the publisher's own ads.txt (see below).
5. **Deployment config, not product config.** Which wrapper, which keys, which domain and all
   name mappings live in the user's data folder. The package ships no Medal or Aditude values.
6. **Deleting it changes nothing else.** Enrichment data lives in its own file. Remove it and
   every existing command gives the same output as before.

## What it adds

Each row is a comparison. "Observed" is always from a WinAd session on this machine.

| Question | Observed (WinAd) | Reference | Source |
| --- | --- | --- | --- |
| Which bidders should have shown up here and didn't? | Bidders that bid or were called | Bidders with impressions for this country and media type | Wrapper |
| Is a bidder's server path firing on this machine? | Client call vs Prebid Server seat per bidder | `x` vs `x_s2s` both active in production | Wrapper |
| Were all ad units requested? | GAM ad unit paths requested | Ad unit paths with requests in production | Wrapper |
| Are the sizes and media types what production serves? | Sizes and media types in bids and renders | Sizes and media types with impressions | Wrapper |
| Do a bidder's winning Prebid CPMs here look like what it earns in production? | Prebid CPM of each rendered Prebid win, per bidder (and ad unit) | Aditude `CPM` per `BIDDER` (and `AD_UNIT_PATH`), the 10-minute windows the session covers, labelled "Aditude CPM (all traffic)" ([spec section 3](ui-ux-spec.md)) | Wrapper |
| Is every seller that got a bid request authorised? | SSPs called, and the seller IDs in their bid requests | Ad systems and account IDs listed | ads.txt |
| Which authorised direct sellers never appeared? | SSPs called | `DIRECT` lines | ads.txt |
| Which unknown hosts are probably SSPs? | Unclassified hosts in ad context | Ad system domains WinAd has no rule for | ads.txt |
| Is the refresh interval what buyers see? | Refresh gap from `find_auctions` | `avg_ad_refresh`, device refresh rates | Sincera |
| Do the wrapper, ID and ad server stacks match? | Libraries and identity vendors detected | `tech_stack` lists | Sincera |
| Is ad density in line with the web site? | Ad slots seen, ads in view where known | `avg_ads_in_view`, `total_unique_gpids` | Sincera |

Reference values describe a different population (all production traffic, or Sincera's crawl of
the **web** site). The report labels them as reference, and a difference is a finding to look
at, not an error.

Not in scope: revenue reporting, period comparisons, anomaly alerts, pacing, anything that does
not need a WinAd session to make sense.

## Design

### Sources

A source is one small module with one function: given the deployment config, return rows in
the reference format below. Sources are listed in a static registry in `winad/enrich/` (no
dynamic imports, so packaging still works).

| Source type | Built in | For another deployment |
| --- | --- | --- |
| `ads_txt` | Fetch and parse the publisher's ads.txt | Works as is; no key, no config |
| `publisher_reference` | Sincera publisher lookup | Same source, their own key and domain |
| `wrapper_baseline` | Aditude Insights v2 | Either write a source module for their wrapper's API, or use `file` |
| `wrapper_baseline` via `file` | CSV/JSON reader | Export from any wrapper UI, no code needed |

The `file` reader is what keeps this generic: WinAd's comparisons depend only on the reference
format, never on a vendor's API. Aditude is one way to fill it.

### Reference format

Two shapes cover everything above.

- **Baseline rows** (wrapper): `source`, `window_start`, `window_end`, dimension values
  (`bidder`, `ad_unit`, `size`, `media_type`, `country`, any may be empty), `metric`, `value`.
  Metrics are limited to what comparisons use: `requests`, `impressions`, `cpm`, `fill_rate`,
  `win_rate`. Revenue is not pulled.
- **Facts** (publisher reference): `source`, `subject` (a domain), `key`, `value`,
  `fetched_at`. For example `sincera / medal.tv / avg_ad_refresh / 33.1`.

Raw responses are kept beside the normalised rows so a mapping or parsing fix can be re-applied
without calling the API again.

### Storage

A separate SQLite file, `%LOCALAPPDATA%\WinAd\enrichment.db`, never the session store. Each
fetch is a snapshot with source, parameters, fetch time and expiry. Comparisons join at report
time and store nothing back into sessions.

### Deployment config

`%LOCALAPPDATA%\WinAd\enrichment.yaml`. Absent file means enrichment is off.

```yaml
sources:
  sincera:
    type: publisher_reference
    domain: medal.tv
    key_env: SINCERA_API_KEY
  aditude:
    type: wrapper_baseline
    key_env: ADITUDE_API_KEY      # name to confirm against .env.local
    window: 7d
    country: session               # use the session's country, or a fixed code
    mapping: mappings/aditude.yaml
```

Keys are looked up by `winad.secrets` under the `key_env` name: the environment first, then
`<data dir>/secrets.env` (set from the Admin panel's API keys tab), then the repo's
`.env.local` only in a source checkout (git-ignored). They never go in this file, in code or in
the store; the Admin panel refuses a source setting that looks like a key. Rule 1 has one more
lazy importer: `api/routes/admin.py`, inside its enrichment handlers only (30 Nov 2026).

## ads.txt (table stakes)

The publisher's ads.txt is the one reference every deployment has: public, keyless and the
publisher's own statement of who may sell its inventory. It is the first source built, and it
runs without `enrichment.yaml`. It is still fetched only by `winad enrich`, never during
capture.

- **Which file:** the domains the app declares in its own bid requests (`site.domain`, `page`),
  so the choice comes from what WinAd observed. An app profile can add `ads_txt_domains` as a
  fallback. `app-ads.txt` is fetched too when bid requests carry an `app` object.
- **Fetch:** follow redirects (medal.tv/ads.txt is a 302 to a file Aditude hosts) and record
  the final URL. Keep the raw text with each snapshot.
- **Parse:** data lines (`domain, account id, DIRECT|RESELLER, cert authority id`), variables
  (`ownerdomain`, `managerdomain`, `contact`, `subdomain`) and section comments. A line that
  does not parse is kept and reported as a finding, not skipped.
- **Join key:** ads.txt names a seller by its corporate domain, which is often not the host
  its traffic uses (`iion.io` vs `iionads.com`, `kueez.com` vs `kueezrtb.com`,
  `indexexchange.com` vs `casalemedia.com`, `amxrtb.com` vs `a-mo.net`). Each vendor rule in
  `rules.yaml` gains an optional `ads_txt` list of seller domains. This is general knowledge,
  not deployment data, so it ships in the package.
- **Seller IDs:** where a bid request carries a publisher or seller ID (`site.publisher.id`,
  `schain` nodes, bidder params), compare it with the account IDs listed for that seller.
  *Not built in E3* (not one of its three comparisons). Medal's requests carry no `schain`,
  and `site.publisher.id` only from Prebid Server, PubMatic and Smaato.

### As built (E3)

- `winad enrich` always includes ads.txt unless `enrichment.yaml` has
  `ads_txt: {type: ads_txt, enabled: false}`. With no session to take a domain from, it
  fetches nothing and creates no file. `domains:` on that source overrides the declared ones.
- `winad enrich compare [--session N]` prints the three lists, the work list and unparseable
  lines; `winad enrich map ads_txt` lists every ad system with its vendor and what the session
  did with it. Surfacing in `winad check` and the report is E6.
- **Called** means bid requests (Fetch/XHR to an SSP, or a Prebid hook event), not sync pixels.
  A seller whose only traffic was syncs counts as never seen, labelled "sync only".
- **Not listed** is reported only for a vendor with explicit `ads_txt` domains in `rules.yaml`.
  A vendor with none is checked against its traffic hosts and labelled "traffic host only
  (seller domain unknown)"; a vendor with no rule at all is "can't check". So every SSP rule
  that has a known seller domain now lists it, even when it equals the host.
- Likely SSPs match an ads.txt domain by subdomain, or by the same registrable name
  (`yahoo.co.jp` vs `yahoo.com`), and show the WinAd vendor behind that domain. Matching needs
  ad-context marks: on an old session run `winad analyse` first, or the list says it can't tell.
- The session store is opened read-only; enrichment never migrates or writes it.
- A declared domain that cannot be fetched (internationalised, a URL or port, bad characters,
  too long, an IP address) gets an error snapshot with the reason and the run goes on.
- `ttl_hours` (default 24) sets each snapshot's expiry. `compare` and `map` flag a snapshot
  past it as stale and still use it; `winad enrich` always refetches.

### What ads.txt teaches the classifier

`winad enrich map ads_txt` lists every ad system domain with the WinAd vendor it resolved to,
or none. Unresolved `DIRECT` domains are a ready work list for new vendor rules, and an
unclassified host in ad context whose domain matches one is flagged as a likely SSP.

First read of medal.tv's file (29 Nov 2026): about 240 lines, about 75 ad systems, about 50
`DIRECT` lines, `ownerdomain=medal.tv`, no `managerdomain`. Direct sellers WinAd has no rule
for yet include Contxtful, Goldbach (`gb-next.ch`), Hivestack, Infolinks, Insticator, LeagueM,
Motorik, PGAM, Rich Audience, Rise (`risecodes.com`), Teal, Videoheroes, Vistars, WP
(`wpartner.pl`) and Yahoo. Sparteo is listed under `flashb.id`. One line was malformed
(`motorik.io 5001589, DIRECT`, missing the comma after the domain; fixed the same day), which
is the kind of thing the parser should report.

**First E3 run** (29 Nov 2026, live file via the 302 to
`cloud.aditude.io/adstxt/.../medal.tv/ads.txt`, 320 lines, 73 ad systems, no unparseable lines;
compared with the 2-hour soak, session 2):

- All 15 work-list sellers above are confirmed `DIRECT` in the live file. Two more have no
  rule: `snack-media.com` and `oko.uk` (both `DIRECT`). `medal.tv, 1, DIRECT` sits under "The
  Trade Desk (OpenPath)" and is treated as the publisher's own line. 33 of 73 ad system domains
  resolve to a WinAd vendor.
- Called but not in ads.txt, by seller domain: Nexx360 (`nexx360.io`, 610 bid requests),
  Criteo (23), Bidswitch (3). By traffic host only (seller domain unknown): Cootlogix (860),
  Yellowblue (305), The Trade Desk (281, OpenPath has no separate seller domain).
- DIRECT sellers never bid to: Adform, Sharethrough and Pubx.ai (sync traffic only).
- Likely SSPs among unclassified ad-context hosts: `a.amxrtb.com` (AMX's seller domain; AMX's
  rule only knows `a-mo.net`), `hb.trustedstack.com`, `router.infolinks.com`,
  `sync.richaudience.com`, `sync.connectad.io`, `hb.yahoo.net`, `csync.loopme.me` and others.
  These are the evidence to write the missing rules from; WinAd does not guess traffic hosts.

## Name mapping

The wrapper names things its own way and WinAd detects them another way. Aditude's `BIDDER`
values are Prebid codes with variants (`ix`, `ix_s2s`) plus channel labels that are not bidders
(`direct`, `openbidding`, `adx`, `prebid`, `other`, `unmapped`). WinAd's classifier uses company
names (Index Exchange, Magnite). Ad unit paths, sizes and media types need the same care.

Mapping is its own layer with its own file per source, owned by the deployment:
`%LOCALAPPDATA%\WinAd\mappings\<source>.yaml`. A source's `mapping:` setting may name another
file, but the Admin panel reads and writes mapping files only inside the data folder (it
refuses a path that resolves outside it); `winad enrich map` has no such limit.

```yaml
bidder:
  suffixes:                  # stripped before lookup, kept as the path
    _s2s: server
  map:                       # external value -> WinAd vendor
    ix: Index Exchange
    rubicon: Magnite
    msft: Microsoft (Xandr)
    amazon: Amazon Publisher Services
    aps: Amazon Publisher Services
  channels:                  # real values that are not Prebid bidders
    adx: Google AdX
    openbidding: Google Open Bidding
    direct: Direct
  ignore: [other, unmapped, prebid]
ad_unit:
  map:                       # external path or glob -> path WinAd observes
    "/1234/medal_desktop_*": "/1234/medal_desktop_*"
media_type:
  map: { banner: display, video: video }
```

How a bidder value resolves, first hit wins:

1. `ignore` or `channels` in the mapping file.
2. Strip a listed suffix and record the path (`client` or `server`).
3. `map` in the mapping file.
4. WinAd's own `bidder_codes` in `config/rules.yaml` (already maps about 35 codes).
5. Name match against classifier vendors.
6. **Unmapped:** kept, counted and flagged. Never dropped, never guessed.

Managing it:

- `winad enrich map <source>` lists every external value with how it resolved (file, built-in,
  name match, unmapped) and its share of production impressions, so the gaps that matter come
  first. It also lists WinAd vendors seen in sessions that have no external counterpart.
- `winad enrich map <source> --stub` appends unmapped values to the mapping file as empty
  entries to fill in.
- Mapping is applied at comparison time, not stored. Fixing the file fixes old sessions too,
  the same way analysis re-applies current vendor rules.
- Every comparison prints its **mapping coverage** (share of production impressions that
  resolved to a WinAd vendor). Low coverage means the comparison is not yet trustworthy, and the
  report says so instead of showing confident gaps.
- A code that turns out to be general (not Medal-specific) gets promoted into `bidder_codes` in
  `rules.yaml`. The deployment file is for names only this account uses.

## Privacy

- Outbound calls carry a domain and aggregate query parameters only. Nothing from a capture
  (IDs, cookies, URLs, targeting) is ever sent.
- Wrapper responses are commercially sensitive. `enrichment.db` and mapping files are never
  committed. Test fixtures use invented numbers.
- Send a plain `User-Agent` (`winad/<version>`); both APIs reject Python's default.
- A redirect to another origin (host, port or scheme) keeps only `User-Agent` and `Accept`,
  so a key sent to one host never follows a redirect to another.

## Milestones

| | Scope | Done when |
| --- | --- | --- |
| E1 | `winad/enrich/` skeleton: config loader, registry, `enrichment.db`, reference format, `file` source, `winad enrich` (no-op without config) | With no config, every existing command's output is byte-identical and the test suite makes no network call. **Built 29 Nov:** `tests/test_enrich_isolation.py` proves `sessions`, `check` (overview, JSON, video, ids) and `requests` are byte-identical with an `enrichment.yaml` and `enrichment.db` present, and that loading the CLI never loads `winad.enrich`; enrichment tests run under a `no_network` fixture |
| E2 | Mapping layer and `winad enrich map`, tested against a synthetic wrapper file | Resolution order and coverage figure proven by tests; unmapped values are listed, not lost. **Built 29 Nov:** `winad/enrich/mapping.py`, `tests/test_enrich_mapping.py`. Coverage is the impression-weighted share of *bidder* values resolved to a WinAd vendor; channels and ignored values are counted beside it, not in it. An empty `--stub` entry counts as unmapped. `--stub` rewrites the file (comments are not kept) after saving `<name>.yaml.bak` |
| E3 | ads.txt source, `ads_txt` domains on vendor rules, the three ads.txt comparisons | A Medal session lists sellers called but not authorised, direct sellers never seen, and a test fixture with a malformed line reports it. **Built 29 Nov:** `winad/enrich/adstxt.py`, `compare_adstxt.py`, `session.py`, `sources/ads_txt.py`, `winad enrich compare`; `tests/test_enrich_adstxt.py` replays the redacted Medal fixture end to end with a fake fetcher. First live run is under "What ads.txt teaches the classifier" |
| E4 | Sincera source and the three Sincera comparisons | A Medal session shows observed refresh beside Sincera's (expect about 30 s vs 33 s) |
| E5 | Aditude source (v2 metrics endpoint) filling baseline rows; first mapping file for this deployment | Mapping coverage above 95% of impressions; "expected but not seen" bidder list matches a manual check; whether Aditude's `CPM` is net or gross, and how far behind real time it runs, confirmed against GAM and written here before any CPM comparison ships |
| E6 | Surfacing: `winad check` rows, a "Reference" section in the HTML report, optional dashboard columns; "Aditude CPM (all traffic)" in grey beside a bidder's observed Prebid CPM on the Brief | Report renders identically without enrichment, and with it adds only the Reference section; the CPM reference never appears without the observed value beside it |

E1 to E3 need no keys and no vendor. E4 and E5 are independent of each other.

Later, only if a comparison calls for it: sellers.json for the hops beyond ads.txt, the IAB
vendor list for consent strings, Prebid's bidder registry to seed `bidder_codes`.

## Source notes

**Aditude** ([reference](reference/aditude-insights-api.md)): buckets are in the account
timezone (America/New_York), so map the session date before choosing a window. One table per
metric, joined client-side on dimensions and `_TIME`. Sort client-side. Always set `limit`.
Rate limits are unknown: fetch once per window and cache.

**Sincera** ([reference](reference/sincera-api.md)): one call per domain. Data describes the
web site and changes slowly; cache for days. Only the publisher lookup has been tried.

## Open questions

- Aditude rate limits and cache rules (docs tabs not captured).
- Whether `COUNTRY` in Aditude can be matched to a session reliably, or should be set by hand
  per session.
- How Aditude's `AD_UNIT_PATH` values compare with the paths WinAd sees in GAM requests (needs
  one call to the filters endpoint).

Answered:

- **Env var name for the Aditude key:** `ADITUDE_API_KEY` in `.env.local` (the placeholder
  was right). The same file has `SINCERA_API_KEY`, and the endpoint under a misspelt name,
  `ADUTIDE_API_ENDPOINT`; the Aditude source should not depend on that variable.
- **`site` or `app`, and which domain** (from the local store, 29 Nov 2026, 9,926 bid request
  bodies): Medal's desktop bid requests declare **`site`**, never `app`. Every OpenRTB request
  (5,529, from Prebid Server, Smaato, CPMStar, OpenX, Nexx360, Xandr, Media.net, Index
  Exchange, Sparteo, PubMatic) has `site.domain = medal.tv` and a `site.page` on `medal.tv`
  (the ad page, `medal.tv/ads/...`). Custom-format bidders (Kueez, Cootlogix, OneTag) send
  `medal.tv` as `referrer` or `url`. So ads.txt, not app-ads.txt, for `medal.tv`. No request
  carried an `schain`; `site.publisher.id` is set only by Prebid Server (some), PubMatic and
  Smaato.
