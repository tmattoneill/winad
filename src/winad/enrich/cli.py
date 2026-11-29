"""`winad enrich`: fetch reference snapshots for the configured sources.

Imported lazily by `winad.cli.main` inside the enrich command only.
"""

from __future__ import annotations

import time
from pathlib import Path

from rich.console import Console
from rich.text import Text

from winad.enrich.config import CONFIG_NAME, ConfigError, load_config
from winad.enrich.db import EnrichmentDB
from winad.enrich.http import Fetcher, default_fetcher
from winad.enrich.reference import Snapshot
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
