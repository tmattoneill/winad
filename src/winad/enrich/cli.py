"""`winad enrich` commands: fetch snapshots, show mappings, compare with a session.

Imported lazily by `winad.cli.main` inside the enrich commands only.
"""

from __future__ import annotations

import contextlib
import math
import re
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from winad.core.classifier import Classifier
from winad.enrich.adstxt import parse as parse_ads_txt
from winad.enrich.compare_adstxt import (
    AUTHORISED,
    NO_DOMAIN,
    NOT_LISTED,
    AdsTxtComparison,
    compare,
)
from winad.enrich.config import CONFIG_NAME, ConfigError, EnrichConfig, SourceConfig, load_config
from winad.enrich.db import EnrichmentDB
from winad.enrich.http import Fetcher, default_fetcher
from winad.enrich.mapping import (
    UNMAPPED,
    MappingError,
    Resolution,
    add_stubs,
    coverage,
    load_mapping,
)
from winad.enrich.reference import BaselineRow, Snapshot
from winad.enrich.session import SessionView, load_session
from winad.enrich.sources import ALWAYS_ON, SOURCES, Context, source_types


def _store_path(cfg: EnrichConfig, store_path: Path | None) -> Path:
    return store_path or cfg.home / "winad.db"


# -- option types -------------------------------------------------------------------------
#
# enrichment.yaml is edited by hand and by the Admin form, and an older form saved every
# option as a string. A string "false" must still switch a source off, and a string of domains
# must not be walked one letter at a time, so every option is read through these helpers.

_TRUE_WORDS = frozenset({"true", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "no", "off"})

# Options whose type the sources rely on; the Admin route checks the same set on save.
FLAG_OPTIONS = ("enabled",)
NUMBER_OPTIONS = ("ttl_hours",)
LIST_OPTIONS = ("domains", "app_domains")
TEXT_OPTIONS = ("path", "mapping", "key_env")


def parse_bool(value: Any) -> bool | None:
    """True or False for a bool, 0, 1 or the usual yes/no words; None for anything else."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS or word == "1":
            return True
        if word in _FALSE_WORDS or word == "0":
            return False
    return None


def parse_number(value: Any) -> int | float | None:
    """A finite number of zero or more from a number or a numeric string; None otherwise."""
    number: int | float
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = value
    elif isinstance(value, str):
        try:
            number = int(value)
        except ValueError:
            try:
                number = float(value)
            except ValueError:
                return None
    else:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def parse_list(value: Any) -> list[str] | None:
    """Whole values from a list of strings, or from a string split on commas and white space.
    None for anything else (a number, a mapping, a list holding non-strings)."""
    if value is None:
        return []
    if isinstance(value, str):
        items = re.split(r"[\s,]+", value)
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = value
    else:
        return None
    return [item for item in (i.strip() for i in items) if item]


def option_enabled(value: Any) -> bool:
    """Whether an `enabled` option leaves the source on. Unset or unreadable means on, so a
    typo cannot silently drop a source; the Admin route refuses such values on save."""
    flag = parse_bool(value)
    return True if flag is None else flag


def option_list(value: Any) -> list[str]:
    """A list option as a list of whole values, never a string to iterate."""
    return parse_list(value) or []


def normalise_options(options: dict[str, Any]) -> dict[str, Any]:
    """Options with the types the sources expect. An unreadable `enabled` means on and an
    unreadable list means empty (so the source's default applies); an unreadable number stays
    as written."""
    out = dict(options)
    for key in FLAG_OPTIONS:
        if key in out:
            out[key] = option_enabled(out[key])
    for key in LIST_OPTIONS:
        if key in out:
            out[key] = option_list(out[key])
    for key in NUMBER_OPTIONS:
        number = parse_number(out[key]) if key in out else None
        if number is not None:
            out[key] = number
    return out


def effective_sources(cfg: EnrichConfig, *, include_disabled: bool = False) -> list[SourceConfig]:
    """Configured sources plus the always-on ones (ads.txt) unless configured. Disabled
    sources are left out unless `include_disabled` (the Admin panel lists them so they can be
    switched back on). Every source comes with typed options."""
    configured = [replace(s, options=normalise_options(s.options)) for s in cfg.sources]
    sources = [
        s for s in configured if include_disabled or option_enabled(s.options.get("enabled"))
    ]
    configured_types = {s.type for s in configured}
    for kind in ALWAYS_ON:
        if kind not in configured_types:
            sources.append(SourceConfig(kind, kind, {}, cfg.home))
    return sources


def declared_domains(view: SessionView | None) -> tuple[list[str], list[str]]:
    """Site and app domains for ads.txt: what the session's bid requests declared, else the
    app profile's ads_txt_domains."""
    if view is None:
        return [], []
    sites = [d for d, _ in view.site_domains.most_common()]
    apps = [d for d, _ in view.app_domains.most_common()]
    if not sites and not apps:
        from winad.profiles import load_profile

        with contextlib.suppress(FileNotFoundError):
            sites = list(load_profile(view.profile).ads_txt_domains)
    return sites, apps


def _describe(snap: Snapshot) -> Text:
    label = snap.source
    if snap.source_type == "ads_txt":
        label = f"{snap.source} {snap.params.get('domain')}/{snap.params.get('file')}"
    if snap.error:
        return Text(f"  {label}: skipped ({snap.error})", "yellow")
    parts = []
    if snap.rows:
        parts.append(f"{len(snap.rows)} baseline rows")
    if snap.facts:
        parts.append(f"{len(snap.facts)} facts")
    if snap.raw is not None and not parts:
        parts.append(f"{len(snap.raw):,} bytes")
    line = Text(f"  {label}: " + (", ".join(parts) or "nothing"), "green")
    if snap.final_url and snap.final_url != snap.url:
        line.append(f"  (from {snap.final_url})", "dim")
    for note in snap.notes:
        line.append(f"\n    finding: {note}", "yellow")
    return line


def run_fetch(
    console: Console,
    *,
    home: Path | None = None,
    only: list[str] | None = None,
    session: int | None = None,
    store_path: Path | None = None,
    fetcher: Fetcher | None = None,
) -> int:
    """Fetch every source (or the ones named in `only`). Returns an exit code."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        console.print(Text(str(e), "red"))
        return 2
    view = load_session(_store_path(cfg, store_path), session, Classifier.load_default())
    sites, apps = declared_domains(view)
    ctx = Context(
        home=cfg.home, fetcher=fetcher or default_fetcher, now=time.time(),
        site_domains=sites, app_domains=apps,
    )  # fmt: skip
    planned: list[tuple[SourceConfig, list[Snapshot]]] = []
    for src in effective_sources(cfg):
        if only and src.name not in only:
            continue
        fn = SOURCES.get(src.type)
        if fn is None:
            known = ", ".join(source_types())
            console.print(Text(f"  {src.name}: unknown type {src.type!r} ({known})", "red"))
            continue
        planned.append((src, fn(src, ctx)))
    snaps = [s for _, ss in planned for s in ss]
    if not snaps:
        where = cfg.path or cfg.home / CONFIG_NAME
        why = "no session to take a domain from" if view is None else "no declared domain"
        console.print(f"Nothing fetched: no sources configured ({where}) and {why} for ads.txt.")
        return 0
    db = EnrichmentDB(cfg.db_path)
    try:
        for snap in snaps:
            db.add(snap)
            console.print(_describe(snap))
    finally:
        db.close()
    console.print(f"Saved to {cfg.db_path}")
    return 0


# -- winad enrich map ---------------------------------------------------------------------


def mapping_path(cfg: EnrichConfig, src: SourceConfig) -> Path:
    return src.path("mapping") or cfg.home / "mappings" / f"{src.name}.yaml"


def bidder_weights(rows: list[BaselineRow]) -> dict[str, float]:
    """Weight per bidder value: production impressions, else requests, else row count."""
    for metric in ("impressions", "requests"):
        weights: dict[str, float] = defaultdict(float)
        for r in rows:
            if r.bidder and r.metric == metric:
                weights[r.bidder] += r.value
        if weights:
            return dict(weights)
    counts: dict[str, float] = defaultdict(float)
    for r in rows:
        if r.bidder:
            counts[r.bidder] += 1
    return dict(counts)


def _latest(cfg: EnrichConfig, source: str, **params: Any) -> Snapshot | None:
    if not cfg.db_path.exists():
        return None
    db = EnrichmentDB(cfg.db_path)
    try:
        return db.latest(source, **params)
    finally:
        db.close()


def _find_source(console: Console, cfg: EnrichConfig, name: str) -> SourceConfig | None:
    src = next((s for s in effective_sources(cfg) if s.name == name), None)
    if src is None:
        names = ", ".join(s.name for s in effective_sources(cfg))
        console.print(Text(f"No source named {name!r} ({names}).", "red"))
    return src


class MapError(Exception):
    """`map_report` could not run: bad config or mapping, unknown source (exit code 2), or
    no snapshot yet (exit code 1)."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def map_report(
    source: str,
    *,
    session: int | None = None,
    store_path: Path | None = None,
    home: Path | None = None,
    classifier: Classifier | None = None,
) -> dict[str, Any]:
    """How a wrapper source's bidder values resolve to WinAd vendors, as data (used by
    `winad enrich map` and the Admin panel). ads.txt sources have their own report."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        raise MapError(str(e)) from None
    src = next((s for s in effective_sources(cfg) if s.name == source), None)
    if src is None:
        names = ", ".join(s.name for s in effective_sources(cfg))
        raise MapError(f"No source named {source!r} ({names}).")
    classifier = classifier or Classifier.load_default()
    if src.type == "ads_txt":
        raise MapError(f"{source!r} is an ads.txt source; `winad enrich map {source}` shows it.")
    view = load_session(_store_path(cfg, store_path), session, classifier)
    path = mapping_path(cfg, src)
    try:
        mapping = load_mapping(path)
    except MappingError as e:
        raise MapError(str(e)) from None
    snap = _latest(cfg, src.name)
    if snap is None:
        raise MapError(
            f"No snapshot for {src.name!r} yet. Run `winad enrich -s {src.name}` first.", 1
        )
    weights = bidder_weights(snap.rows)
    total = sum(weights.values()) or 1.0
    resolved: list[tuple[Resolution, float]] = sorted(
        ((mapping.resolve_bidder(v, classifier), w) for v, w in weights.items()),
        key=lambda rw: (-rw[1], rw[0].value),
    )
    cov = coverage(resolved)
    missing: list[str] | None = None
    if view is not None:
        counterparts = {r.vendor for r, _ in resolved if r.resolved}
        missing = sorted(set(view.bidders) - counterparts)
    return {
        "source": src.name,
        "mapping_path": str(path),
        "mapping_exists": path.is_file(),
        "rows": [
            {"value": r.value, "how": r.how, "vendor": r.vendor, "path": r.path, "share": w / total}
            for r, w in resolved
        ],  # fmt: skip
        "coverage": {
            "share": cov.share,
            "resolved": cov.resolved,
            "unmapped": cov.unmapped,
            "channel": cov.channel,
            "ignored": cov.ignored,
            "text": cov.describe(),
        },
        "session_id": view.id if view is not None else None,
        "session_vendors_missing": missing,
        "unmapped": [r.value for r, _ in resolved if r.how == UNMAPPED],
    }


def run_map(
    console: Console,
    source: str,
    *,
    stub: bool = False,
    session: int | None = None,
    store_path: Path | None = None,
    home: Path | None = None,
) -> int:
    """How a source's names resolve to WinAd vendors, with mapping coverage."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        console.print(Text(str(e), "red"))
        return 2
    src = _find_source(console, cfg, source)
    if src is None:
        return 2
    classifier = Classifier.load_default()
    if src.type == "ads_txt":
        view = load_session(_store_path(cfg, store_path), session, classifier)
        return _map_ads_txt(console, cfg, src, view, classifier)
    try:
        report = map_report(
            source, session=session, store_path=store_path, home=home, classifier=classifier
        )
    except MapError as e:
        if e.code == 1:
            console.print(str(e))
        else:
            console.print(Text(str(e), "red"))
        return e.code

    table = Table("external value", "resolved via", "WinAd vendor", "path", "share")
    for row in report["rows"]:
        style = "yellow" if row["how"] == UNMAPPED else ""
        table.add_row(
            Text(row["value"], style), Text(row["how"], style), row["vendor"] or "",
            row["path"] or "", f"{row['share']:.1%}",
        )  # fmt: skip
    console.print(table)
    console.print(report["coverage"]["text"])
    path = Path(report["mapping_path"])
    exists = "" if report["mapping_exists"] else " (not created yet)"
    console.print(Text(f"mapping file: {path}{exists}", "dim"))

    missing = report["session_vendors_missing"]
    if missing is not None:
        console.print(
            f"WinAd vendors seen in session {report['session_id']} with no counterpart in "
            f"{src.name}: " + (", ".join(missing) if missing else "none")
        )

    unmapped = report["unmapped"]
    if stub:
        added = add_stubs(path, unmapped)
        console.print(
            f"Added {len(added)} empty entries to {path}" if added else "No new unmapped values."
        )
    elif unmapped:
        console.print(
            Text(f"{len(unmapped)} unmapped; `--stub` adds them to the mapping file.", "yellow")
        )
    return 0


def _ads_txt_comparisons(
    console: Console,
    cfg: EnrichConfig,
    src: SourceConfig,
    view: SessionView | None,
    classifier: Classifier,
) -> list[AdsTxtComparison] | None:
    if view is None:
        console.print("No session to compare with.")
        return None
    sites, _ = declared_domains(view)
    sites = option_list(src.options.get("domains")) or sites
    if not sites:
        console.print(f"Session {view.id} declares no site domain; nothing to compare.")
        return None
    out = []
    for domain in sites:
        snap = _latest(cfg, src.name, domain=domain, file="ads.txt")
        if snap is None or snap.raw is None:
            console.print(f"No ads.txt snapshot for {domain}. Run `winad enrich` first.")
            continue
        comparison = compare(
            domain, parse_ads_txt(snap.raw.decode("utf-8", "replace")), view, classifier
        )
        when = time.strftime("%d %b %H:%M", time.localtime(snap.fetched_at))
        console.print(Text(f"ads.txt for {domain}, fetched {when} from {snap.final_url}", "bold"))
        out.append(comparison)
    return out


def _map_ads_txt(
    console: Console,
    cfg: EnrichConfig,
    src: SourceConfig,
    view: SessionView | None,
    classifier: Classifier,
) -> int:
    comparisons = _ads_txt_comparisons(console, cfg, src, view, classifier)
    if not comparisons:
        return 1
    for c in comparisons:
        table = Table("ad system domain", "WinAd vendor", "DIRECT", "RESELLER", "seen")
        order = sorted(
            c.systems,
            key=lambda s: (s.first_party, s.vendor is not None, not s.direct, s.domain),
        )
        for s in order:
            vendor = "(publisher)" if s.first_party else (s.vendor or "no rule")
            style = "yellow" if not s.vendor and not s.first_party and s.direct else ""
            table.add_row(
                Text(s.domain, style), Text(vendor, style), str(s.direct or ""),
                str(s.reseller or ""), s.seen,
            )  # fmt: skip
        console.print(table)
        resolved, total = c.coverage()
        console.print(
            f"ads.txt coverage: {resolved} of {total} ad system domains resolve to a WinAd vendor"
        )
    return 0


# -- winad enrich compare -----------------------------------------------------------------


def run_compare(
    console: Console,
    *,
    session: int | None = None,
    store_path: Path | None = None,
    home: Path | None = None,
) -> int:
    """Reference values beside what a session observed. ads.txt for now."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        console.print(Text(str(e), "red"))
        return 2
    src = next((s for s in effective_sources(cfg) if s.type == "ads_txt"), None)
    if src is None:
        console.print("ads.txt is disabled in enrichment.yaml; nothing to compare.")
        return 0
    classifier = Classifier.load_default()
    view = load_session(_store_path(cfg, store_path), session, classifier)
    comparisons = _ads_txt_comparisons(console, cfg, src, view, classifier)
    if not comparisons:
        return 1
    for c in comparisons:
        _print_adstxt(console, c)
    return 0


def _print_adstxt(console: Console, c: AdsTxtComparison) -> None:
    resolved, total = c.coverage()
    console.print(
        Text(
            f"coverage: {resolved} of {total} ad system domains resolve to a WinAd vendor; "
            "unresolved ones can't be checked",
            "dim",
        )
    )

    console.print(Text(f"\nSellers called in session {c.session_id} but not in ads.txt", "bold"))
    bad = c.not_authorised
    if bad:
        t = Table("vendor", "bid requests", "ads.txt domains looked for", "evidence")
        for s in bad:
            strong = s.status == NOT_LISTED
            t.add_row(
                Text(s.vendor, "yellow" if strong else ""), str(s.requests), ", ".join(s.domains),
                "seller domain" if strong else "traffic host only (seller domain unknown)",
            )  # fmt: skip
        console.print(t)
    else:
        console.print("  none")
    unknown = [s.vendor for s in c.called if s.status == NO_DOMAIN]
    ok = len([s for s in c.called if s.status == AUTHORISED])
    console.print(f"  {ok} called sellers are listed.")
    if unknown:
        console.print(
            Text(f"  Can't check (no ads.txt domain in rules.yaml): {', '.join(unknown)}", "dim")
        )

    console.print(Text(f"\nAuthorised DIRECT sellers never seen in session {c.session_id}", "bold"))
    unseen = c.direct_unseen
    if unseen:
        t = Table("ad system domain", "WinAd vendor", "DIRECT lines", "traffic in session")
        for s in unseen:
            t.add_row(s.domain, s.vendor or "", str(s.direct), s.seen or "none")
        console.print(t)
    else:
        console.print("  none")

    console.print(
        Text("\nUnclassified ad-context hosts matching an ads.txt domain (likely SSPs)", "bold")
    )
    view_note = (
        "  none"
        if c.has_ad_context
        else "  can't tell: no request in this session is marked as ad context "
        "(run `winad analyse` on it first)"
    )
    if c.likely_ssps:
        t = Table("host", "requests", "ads.txt domain", "match", "WinAd vendor of that domain")
        for h in c.likely_ssps:
            t.add_row(
                Text(h.host, "yellow"), str(h.requests), h.ads_txt_domain, h.how,
                h.vendor or "no rule",
            )  # fmt: skip
        console.print(t)
    else:
        console.print(view_note)

    work = c.work_list
    console.print(Text("\nDIRECT sellers with no WinAd rule (classifier work list)", "bold"))
    console.print("  " + (", ".join(s.domain for s in work) if work else "none"))

    if c.problems:
        console.print(Text("\nads.txt lines that don't parse", "bold"))
        for p in c.problems:
            console.print(Text(f"  {p.describe()}", "yellow"))
