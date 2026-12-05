# Sincera API (reference)

Written from one live call on 2026-11-29, not from vendor docs (none in the repo yet). Only
the publisher endpoint has been tried; check Sincera's docs before using any other endpoint.

- **Auth:** `Authorization: Bearer <key>`. Key is `SINCERA_API_KEY` in `.env.local`
  (git-ignored), never in code or config.
- **User-Agent:** send a plain client UA (`winad/0.1` worked), as with Aditude.
- **Rate limits:** no rate-limit headers seen. Each response carries an `x-request-id`.

## GET `https://open.sincera.io/api/publishers?domain=<domain>`

Returns one JSON object describing a publisher as Sincera's crawler sees its **web** site
(not a desktop app such as Medal's client). Content type `application/json`.

| Field | Type | Notes |
| --- | --- | --- |
| `publisher_id`, `parent_entity_id` | int | Sincera IDs |
| `name`, `domain`, `owner_domain`, `slug` | string | |
| `image` | string | Logo URL |
| `pub_description` | string | |
| `status`, `visit_enabled` | string, bool | e.g. `available`, `true` |
| `primary_supply_type` | string | e.g. `web` |
| `categories` | string[] | Content categories; can include brand-safety flags such as `Sensitive Topics` |
| `traffic_rank` | int | |
| `avg_ads_to_content_ratio` | float | 0–1 |
| `avg_ads_in_view` | float | |
| `avg_ad_refresh` | float | Seconds |
| `device_level_metrics` | object | `mobile` / `desktop`, see below |
| `total_unique_gpids` | float | Distinct GPIDs (ad slots) seen |
| `avg_page_weight` | float | MB |
| `avg_cpu` | float | Unit not stated |
| `total_supply_paths`, `reseller_count` | int | From sellers.json / ads.txt paths |
| `tech_stack` | object | Lists: `ad_servers`, `analytics`, `audience`, `auth`, `identity_providers`, `technical_sales_houses`, `survey`, `video_players`, `affiliate`, `wrappers` (e.g. `pbjs`, `amz_aps`), `encrypted_signals` |
| `similar_publishers.content` | int[] | `publisher_id`s |
| `updated_at` | string | ISO 8601 UTC |

`device_level_metrics.<device>` holds `average_refresh_rate`, `min_refresh_rate`,
`max_refresh_rate`, `avg_ad_units_in_view`, `max_ad_units_in_view`,
`avg_ads_to_content_ratio`, `min_ads_to_content_ratio`, `max_ads_to_content_ratio`,
`percentage_of_ad_slots_with_refresh`, and `percentile` (`avg_ads_to_content_ratio_percentile`,
`average_refresh_rate_percentile`, `avg_ad_units_in_view_percentile`). A device Sincera has no
data for has `null` values and `percentage_of_ad_slots_with_refresh: 0`.

## Observed live (2026-11-29)

- `medal.tv` returned 200 with desktop metrics only; mobile was all `null`.
- Sincera's top-level averages equal the desktop values when only desktop has data.
- Sincera's average refresh for medal.tv (~33 s) is close to the ~30 s refresh gap
  `find_auctions` measured in the desktop app, so it can serve as an outside comparison point
  for refresh, ads in view, wrappers and identity providers. The two describe different
  surfaces (web site vs desktop app), so differences are expected and are findings, not errors.

## Not tried

- Any endpoint other than publisher lookup (e.g. ad-system or supply-path lookups).
- Unknown domains, error responses and rate-limit behaviour.
