"""`winad enrich`: fetch reference snapshots for the configured sources.

Imported lazily by `winad.cli.main` inside the enrich command only.
"""

from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from winad.core.classifier import Classifier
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
from winad.enrich.sources import SOURCES, Context, source_types


def _describe(snap: Snapshot) -> Text:
    if snap.error:
        return Text(f"  {snap.source}: skipped ({snap.error})", "yellow")
    parts = []
    if snap.rows:
        parts.append(f"{len(snap.rows)} baseline rows")
    if snap.facts:
        parts.append(f"{len(snap.facts)} facts")
    if snap.raw is not None and not parts:
        parts.append(f"{len(snap.raw):,} bytes")
    line = Text(f"  {snap.source}: " + (", ".join(parts) or "nothing"), "green")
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
    fetcher: Fetcher | None = None,
) -> int:
    """Fetch every configured source (or the ones named in `only`). Returns an exit code."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        console.print(Text(str(e), "red"))
        return 2
    selected = [s for s in cfg.sources if not only or s.name in only]
    if not selected:
        where = cfg.path or cfg.home / CONFIG_NAME
        console.print(f"No enrichment sources configured ({where}). Nothing fetched.")
        return 0
    ctx = Context(home=cfg.home, fetcher=fetcher or default_fetcher, now=time.time())
    db = EnrichmentDB(cfg.db_path)
    try:
        for src in selected:
            fn = SOURCES.get(src.type)
            if fn is None:
                known = ", ".join(source_types())
                console.print(Text(f"  {src.name}: unknown type {src.type!r} ({known})", "red"))
                continue
            for snap in fn(src, ctx):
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


def session_bidder_vendors(db_path: Path, session: int | None) -> tuple[int | None, set[str]]:
    """Bidder vendors WinAd saw in a session: classified SSP traffic and Prebid hook events."""
    from winad.storage.db import Store

    if not db_path.exists():
        return None, set()
    store = Store(db_path)
    try:
        sid = store.resolve_session(session)
        if sid is None:
            return None, set()
        rows = store.db.execute(
            """SELECT DISTINCT q.vendor FROM requests q JOIN runs r ON r.id = q.run_id
               WHERE r.session_id = ? AND q.category = 'ssp' AND q.vendor IS NOT NULL
               UNION SELECT DISTINCT e.vendor FROM ad_events e JOIN runs r ON r.id = e.run_id
               WHERE r.session_id = ? AND e.vendor IS NOT NULL""",
            (sid, sid),
        ).fetchall()
        return sid, {row[0] for row in rows if not row[0].startswith("Unknown")}
    finally:
        store.close()


def run_map(
    console: Console,
    source: str,
    *,
    stub: bool = False,
    session: int | None = None,
    store_path: Path | None = None,
    home: Path | None = None,
) -> int:
    """List every external bidder value with how it resolved, weighted by impressions."""
    try:
        cfg = load_config(home)
    except ConfigError as e:
        console.print(Text(str(e), "red"))
        return 2
    src = next((s for s in cfg.sources if s.name == source), None)
    if src is None:
        names = ", ".join(s.name for s in cfg.sources) or "none configured"
        console.print(Text(f"No source named {source!r} in enrichment.yaml ({names}).", "red"))
        return 2
    path = mapping_path(cfg, src)
    try:
        mapping = load_mapping(path)
    except MappingError as e:
        console.print(Text(str(e), "red"))
        return 2
    snap = None
    if cfg.db_path.exists():
        db = EnrichmentDB(cfg.db_path)
        snap = db.latest(src.name)
        db.close()
    if snap is None:
        console.print(f"No snapshot for {src.name!r} yet. Run `winad enrich -s {src.name}` first.")
        return 1

    classifier = Classifier.load_default()
    weights = bidder_weights(snap.rows)
    total = sum(weights.values()) or 1.0
    resolved: list[tuple[Resolution, float]] = sorted(
        ((mapping.resolve_bidder(v, classifier), w) for v, w in weights.items()),
        key=lambda rw: (-rw[1], rw[0].value),
    )
    table = Table("external value", "resolved via", "WinAd vendor", "path", "share")
    for res, w in resolved:
        style = "yellow" if res.how == UNMAPPED else ""
        table.add_row(
            Text(res.value, style), Text(res.how, style), res.vendor or "", res.path or "",
            f"{w / total:.1%}",
        )  # fmt: skip
    console.print(table)
    console.print(coverage(resolved).describe())
    console.print(
        Text(f"mapping file: {path}" + ("" if path.is_file() else " (not created yet)"), "dim")
    )

    sid, seen = session_bidder_vendors(store_path or cfg.home / "winad.db", session)
    if sid is not None:
        counterparts = {r.vendor for r, _ in resolved if r.resolved}
        missing = sorted(seen - counterparts)
        console.print(
            f"WinAd vendors seen in session {sid} with no counterpart in {src.name}: "
            + (", ".join(missing) if missing else "none")
        )

    unmapped = [r.value for r, _ in resolved if r.how == UNMAPPED]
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
