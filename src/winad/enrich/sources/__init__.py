"""Static source registry. Every source type is listed here by hand: no dynamic imports, so
a packaged .exe finds them all.

A source is one function: given its config and a context, return snapshots in the reference
format. It must not raise for a missing key or an unreachable host; it returns a snapshot
with `error` set, or no snapshots, and the caller reports that quietly.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from winad.enrich.config import SourceConfig
from winad.enrich.http import Fetcher, default_fetcher
from winad.enrich.reference import Snapshot
from winad.enrich.sources import ads_txt as ads_txt_source
from winad.enrich.sources import file as file_source


@dataclass
class Context:
    home: Path
    fetcher: Fetcher = default_fetcher
    now: float = 0.0
    # Domains the app declared in its own bid requests (from a session), most used first.
    site_domains: list[str] = field(default_factory=list)
    app_domains: list[str] = field(default_factory=list)


SourceFn = Callable[[SourceConfig, Context], list[Snapshot]]

SOURCES: dict[str, SourceFn] = {
    "ads_txt": ads_txt_source.fetch,
    "file": file_source.fetch,
}

# Sources that run without enrichment.yaml (keyless, public). Still only under `winad enrich`.
ALWAYS_ON = ("ads_txt",)


def source_types() -> list[str]:
    return sorted(SOURCES)
