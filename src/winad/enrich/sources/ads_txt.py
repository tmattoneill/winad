"""`ads_txt` source: the publisher's own ads.txt (and app-ads.txt), public and keyless.

Which file comes from what WinAd observed: the domains the app declared in its own bid
requests (site.domain / site.page; app.domain for app-ads.txt). An app profile's
`ads_txt_domains`, or `domains` in enrichment.yaml, can stand in when requests declare none.
Redirects are followed (a wrapper often hosts the file) and the final URL is recorded. The raw
text is kept; lines that don't parse become findings.

Runs without enrichment.yaml, but only when the user runs `winad enrich`. To turn it off:

    sources:
      ads_txt: { type: ads_txt, enabled: false }
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from winad.enrich.adstxt import parse
from winad.enrich.config import SourceConfig
from winad.enrich.reference import Snapshot

if TYPE_CHECKING:
    from winad.enrich.sources import Context

TTL_SECONDS = 24 * 3600


def _as_list(value: object) -> list[str]:
    if not value:
        return []
    return [str(v).lower() for v in (value if isinstance(value, list) else [value])]


def targets(cfg: SourceConfig, ctx: Context) -> list[tuple[str, str]]:
    """(domain, file name) pairs to fetch."""
    sites = _as_list(cfg.options.get("domains")) or ctx.site_domains
    apps = _as_list(cfg.options.get("app_domains")) or [
        d for d in ctx.app_domains if not d.startswith("(")
    ]
    pairs = [(d, "ads.txt") for d in sites] + [(d, "app-ads.txt") for d in apps]
    return list(dict.fromkeys(pairs))


def fetch(cfg: SourceConfig, ctx: Context) -> list[Snapshot]:
    ttl = float(cfg.options.get("ttl_hours", TTL_SECONDS / 3600)) * 3600
    snaps = []
    for domain, name in targets(cfg, ctx):
        url = f"https://{domain}/{name}"
        resp = ctx.fetcher(url, {})
        snap = Snapshot(
            cfg.name, cfg.type, {"domain": domain, "file": name}, ctx.now,
            raw=resp.body or None, url=url, final_url=resp.final_url, status=resp.status,
            expires_at=ctx.now + ttl,
        )  # fmt: skip
        if resp.error:
            snap.error = resp.error
        else:
            text = resp.body.decode("utf-8", "replace")
            parsed = parse(text)
            if text.lstrip().startswith("<") or not (parsed.records or parsed.variables):
                snap.error = "the response is not an ads.txt file (empty or HTML)"
            else:
                snap.notes = [p.describe() for p in parsed.problems]
        snaps.append(snap)
    return snaps
