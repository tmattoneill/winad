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

import ipaddress
import re
from typing import TYPE_CHECKING

from winad.enrich.adstxt import parse
from winad.enrich.config import SourceConfig, option_list, parse_number
from winad.enrich.reference import Snapshot

if TYPE_CHECKING:
    from winad.enrich.sources import Context

TTL_HOURS = 24
MAX_DOMAIN = 253
MAX_LABEL = 63
LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?")


def _domains(value: object) -> list[str]:
    return [d.lower() for d in option_list(value)]


def domain_problem(domain: str) -> str | None:
    """Why a declared domain can't be fetched as `https://<domain>/ads.txt`, or None if it can.
    Bid requests and enrichment.yaml hold whatever someone typed, and one odd value must skip
    its own fetch, not stop the run."""
    if not domain:
        return "empty"
    if len(domain) > MAX_DOMAIN:
        return f"longer than {MAX_DOMAIN} characters"
    if not domain.isascii():
        return "not ASCII (internationalised names are not fetched)"
    if any(c in domain for c in "/?#@:"):
        return "a URL or port, not a bare domain"
    labels = domain.split(".")
    if any(not label for label in labels):
        return "has an empty part between dots"
    if any(len(label) > MAX_LABEL for label in labels):
        return f"has a part longer than {MAX_LABEL} characters"
    if not all(LABEL.fullmatch(label) for label in labels):
        return "has characters a domain cannot hold"
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        return "an IP address, not a domain"
    if len(labels) < 2:
        return "not a registrable domain (no dot)"
    return None


def targets(cfg: SourceConfig, ctx: Context) -> list[tuple[str, str]]:
    """(domain, file name) pairs to fetch."""
    sites = _domains(cfg.options.get("domains")) or ctx.site_domains
    apps = _domains(cfg.options.get("app_domains")) or [
        d for d in ctx.app_domains if not d.startswith("(")
    ]
    pairs = [(d, "ads.txt") for d in sites] + [(d, "app-ads.txt") for d in apps]
    return list(dict.fromkeys(pairs))


def fetch(cfg: SourceConfig, ctx: Context) -> list[Snapshot]:
    hours = parse_number(cfg.options.get("ttl_hours"))
    ttl = (TTL_HOURS if hours is None else hours) * 3600
    snaps = []
    for domain, name in targets(cfg, ctx):
        problem = domain_problem(domain)
        if problem:
            # Recorded like any failed fetch, so `winad enrich` shows it and the run goes on.
            snaps.append(
                Snapshot(
                    cfg.name,
                    cfg.type,
                    {"domain": domain[:100], "file": name},
                    ctx.now,
                    error=f"unusable domain: {problem}",
                )  # fmt: skip
            )
            continue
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
