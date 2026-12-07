"""`file` source: a baseline exported from any wrapper's UI as CSV or JSON. No code, no key.

Columns: window_start, window_end, metric, value, and any of bidder, ad_unit, size,
media_type, country. JSON is a list of objects with the same keys. Rows with a metric no
comparison uses (revenue included) are rejected, not stored.

    sources:
      wrapper:
        type: file
        path: baselines/wrapper-7d.csv     # relative to the WinAd data folder
"""

from __future__ import annotations

import csv
import io
import json
import math
from typing import TYPE_CHECKING, Any

from winad.enrich.config import SourceConfig
from winad.enrich.reference import BASELINE_METRICS, DIMENSIONS, BaselineRow, Snapshot

if TYPE_CHECKING:
    from winad.enrich.sources import Context

REQUIRED = ("window_start", "window_end", "metric", "value")


def parse_baseline(raw: bytes, suffix: str) -> tuple[list[BaselineRow], list[str]]:
    """Rows and problems. A row that can't be used is reported, never silently dropped."""
    text = raw.decode("utf-8-sig")
    records: list[Any]
    if suffix == ".json":
        loaded = json.loads(text)
        records = loaded if isinstance(loaded, list) else []
        if not isinstance(loaded, list):
            return [], ["JSON baseline must be a list of objects"]
    else:
        records = list(csv.DictReader(io.StringIO(text)))
    rows: list[BaselineRow] = []
    problems: list[str] = []
    for n, rec in enumerate(records, 1):
        if not isinstance(rec, dict):
            problems.append(f"row {n}: not an object")
            continue
        rec = {
            str(k).strip().lower(): v.strip() if isinstance(v, str) else v
            for k, v in rec.items()
            if k is not None
        }
        missing = [k for k in REQUIRED if rec.get(k) in (None, "")]
        if missing:
            problems.append(f"row {n}: missing {', '.join(missing)}")
            continue
        metric = str(rec["metric"]).strip().lower()
        if metric not in BASELINE_METRICS:
            problems.append(f"row {n}: metric {metric!r} is not used by any comparison")
            continue
        try:
            value = float(rec["value"])
        except (TypeError, ValueError):
            problems.append(f"row {n}: value {rec['value']!r} is not a number")
            continue
        if not math.isfinite(value):
            # "nan" and "inf" parse as floats, but a baseline has no such figure (SQLite
            # stores NaN as NULL, which the NOT NULL value column then refuses).
            problems.append(f"row {n}: missing value ({rec['value']!r} is not a finite number)")
            continue
        dims = {d: str(rec.get(d) or "").strip() for d in DIMENSIONS}
        rows.append(
            BaselineRow(
                str(rec["window_start"]).strip(),
                str(rec["window_end"]).strip(),
                metric,
                value,
                **dims,
            )  # fmt: skip
        )
    return rows, problems


def fetch(cfg: SourceConfig, ctx: Context) -> list[Snapshot]:
    path = cfg.path("path")
    snap = Snapshot(cfg.name, cfg.type, {"path": str(path) if path else None}, ctx.now)
    if path is None:
        snap.error = "no 'path' set"
        return [snap]
    if not path.is_file():
        snap.error = f"file not found: {path}"
        return [snap]
    snap.raw = path.read_bytes()
    snap.url = path.as_uri()
    try:
        snap.rows, snap.notes = parse_baseline(snap.raw, path.suffix.lower())
    except (ValueError, UnicodeDecodeError) as e:
        snap.error = f"cannot read {path.name}: {e}"
    return [snap]
