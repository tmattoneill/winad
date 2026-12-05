# Aditude Insights API v2 (reference)

Transcribed from `aditude_api_docs.pdf` (a screenshot of the Documentation page in the Aditude
Platform, captured 2026-04-23, account Medal.tv). The PDF has no text layer; this file is the
searchable version. Only the **V2** tab was captured: the "Authorization & Rate Limits" and
"Cache" tabs, the V1 tab and the example response bodies were not.

- **Auth:** `Authorization: Bearer <API key>`, `Content-Type: application/json`. The Insights
  API must be enabled for the account and a key created in the platform. Same key and rate
  limits for v1 and v2. Key goes in `.env.local` (git-ignored), never in code or config.
- **v1 is being deprecated;** use v2 only.
- **Timezone:** metric time values use the account timezone (UI header shows
  America/New_York), also returned in the `aditude-account-default-timezone` response header.
- **Time:** `startTime` / `endTime` are epoch **milliseconds**, both inclusive.

## POST `https://cloud.aditude.io/api/public/insights/metrics/v2`

Returns one table per requested metric (rows only; current time range, no previous-period
comparison). Filter and/or aggregate by dimensions.

| Param | Type | Req. | Notes |
| --- | --- | --- | --- |
| `metrics` | string[] | yes | See Metrics |
| `range` | string | yes | See Ranges; `custom` requires `startTime` + `endTime` |
| `startTime` | number | no | Epoch ms, inclusive; required for `custom` |
| `endTime` | number | no | Epoch ms, inclusive; required for `custom` |
| `interval` | string | yes | `10m` `1h` `6h` `1d` `7d` `1mo` `1y` |
| `filters` | object[] | no | `{"dimension": D, "values": [...], "condition": "include"\|"exclude"}`; `condition` defaults to `include`. Values come from the filters endpoint |
| `dimension` | string | no | Single dimension to aggregate by |
| `dimensions` | string[] | no | Use instead of `dimension` for several |
| `limit` | number | no | Max rows. Without it the API tries to return everything; large sets can fail with a maximum-payload error |
| `offset` | number | no | Rows to skip |
| `sortBy` | string | no | `_time asc` (default), `_time desc`, `metric asc`, `metric desc` |
| `sessionId` | string | no | Pins `startTime`/`endTime` across paginated requests on a named range (e.g. `1h`). Returned in the `aditude-request-session-id` header |

Example:

```json
{"dimensions": ["BIDDER"],
 "filters": [{"dimension": "COUNTRY", "values": ["US"]}],
 "interval": "1h", "metrics": ["REVENUE"], "range": "6h"}
```

## POST `https://cloud.aditude.io/api/public/insights/filters/v2`

Returns the available values of a dimension for a metric, to use as `filters` values in a
metrics request. With a named range, `startTime`/`endTime` are optional.

| Param | Type | Req. | Notes |
| --- | --- | --- | --- |
| `dimensions` | string[] | yes | See Dimensions |
| `metrics` | string[] | yes | See Metrics |
| `range` | string | yes | See Ranges |
| `startTime` | number | no | Epoch ms, inclusive; required for `custom` |
| `endTime` | number | no | Epoch ms, inclusive; required for `custom` |
| `interval` | string | no | `10m` `1h` `6h` `1d` `7d` `1mo` `1y` |

Example: `{"dimensions": ["BIDDER"], "metrics": ["IMPRESSIONS"], "range": "6h"}`

## Enumerations

**Metrics:** `AD_CLICKS`, `ADSPERSESSION`, `CLICK_THROUGH_RATE`, `CPM`, `FILLRATE`,
`IMPRESSIONS`, `PAGEVIEWS`, `PAGEVIEWSPERSESSION`, `PREBID_WINRATE`, `REQUESTS`, `REVENUE`,
`SESSION_CPM`, `SESSIONS`, `VIEWABILITY`

**Ranges:** `1h`, `6h`, `12h`, `24h`, `48h`, `72h`, `Today`, `Yesterday`, `3d`, `7d`, `14d`,
`30d`, `60d`, `Last Month`, `MTD`, `QTD`, `YTD`, `custom`

**Dimensions** (same list for `filters`, `dimension` and `dimensions`): `AB_TEST_1`..`AB_TEST_5`,
`AD_SERVER`, `AD_UNIT_PATH`, `ADVERTISER_DOMAINS`, `ADVERTISER_NAME`, `BIDDER`, `BROWSER`,
`COUNTRY`, `CREATIVE_SIZE`, `CUSTOM_PARAM_1`..`CUSTOM_PARAM_15`, `DEVICE`, `DOMAIN`,
`MEDIATYPE`, `OPERATING_SYSTEM`, `PUBLISHER`, `SOURCE`, `UTM_CAMPAIGN`, `UTM_MEDIUM`,
`UTM_SOURCE`

## Observed live (2026-11-29)

From one metrics call (`dimensions: [BIDDER]`, metrics `REVENUE`, `IMPRESSIONS`, `CPM`,
`range: Yesterday`, `interval: 1d`) made directly against the REST API, not the connector.

- **Send a User-Agent.** Cloudflare in front of the API rejects Python's default
  `Python-urllib/x.y` with `403` and body `error code: 1010`. Any plain client UA works
  (`winad/0.1` did).
- **Response shape:** `{"responses": [{"rows": [...]}, ...]}`, one entry per requested metric,
  in request order, with no other keys. Each row holds the dimension(s), that one metric and
  `_TIME`, e.g. `{"BIDDER": "ix", "REVENUE": 6776.23, "_TIME": 1795842000000}`. Joining
  metrics means matching rows on dimensions + `_TIME` client-side.
- **`_TIME`** is epoch ms at the start of the interval bucket, in the account timezone
  (`1d` bucket = midnight America/New_York, i.e. 05:00 UTC in winter).
- **Response headers:** `aditude-account-default-timezone`, `aditude-request-timezone-used`,
  `aditude-request-session-id` (pass back as `sessionId` to page). `Cache-Control: public,
  max-age=0, must-revalidate`. No rate-limit headers.
- **`sortBy: "metric desc"` returned rows ascending.** Sort client-side; don't rely on it.
- **Values are unrounded floats** (e.g. `0.00043757999999999997`); round for display only.
- **`BIDDER` values are Prebid bidder codes**, not company names: `ix`, `rubicon`, `msft`,
  `unruly`, `adf`, `amazon`/`aps`, `adx`, with server-side variants suffixed `_s2s`
  (`ix_s2s`, `vidazoo_s2s`). Also seen: `direct`, `openbidding`, `prebid`, `other`,
  `unmapped`. Comparing with WinAd needs a code-to-vendor map (WinAd's classifier uses company
  names such as Index Exchange, Magnite, Microsoft (Xandr)).

## Not captured

- Rate limits and cache behaviour (separate tabs in the docs; no headers seen live).
- The filters endpoint response shape (not yet called).
