"""The reference format every source fills: baseline rows and facts.

Comparisons depend only on these shapes, never on a vendor's API, so any wrapper (or a file
exported from its UI) can supply a baseline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Dimensions a baseline row may carry; any may be empty.
DIMENSIONS = ("bidder", "ad_unit", "size", "media_type", "country")

# Metrics a comparison uses. Revenue is deliberately absent: enrichment never pulls it.
BASELINE_METRICS = ("requests", "impressions", "cpm", "fill_rate", "win_rate")


@dataclass(frozen=True)
class BaselineRow:
    """One production aggregate from a wrapper, for one window and set of dimensions."""

    window_start: str
    window_end: str
    metric: str
    value: float
    bidder: str = ""
    ad_unit: str = ""
    size: str = ""
    media_type: str = ""
    country: str = ""


@dataclass(frozen=True)
class Fact:
    """One value about a subject (a domain), e.g. medal.tv / avg_ad_refresh / 33.1."""

    subject: str
    key: str
    value: Any


@dataclass
class Snapshot:
    """The result of one fetch: what was asked, what came back raw, and the normalised rows.

    The raw response is always kept so a mapping or parsing fix can be re-applied without
    calling the source again.
    """

    source: str
    source_type: str
    params: dict[str, Any]
    fetched_at: float
    raw: bytes | None = None
    url: str | None = None
    final_url: str | None = None
    status: int | None = None
    error: str | None = None
    expires_at: float | None = None
    rows: list[BaselineRow] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    # Problems found while normalising (a row or line that could not be used). Reported to the
    # user as findings; the raw response still holds the original.
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None

    def is_stale(self, now: float) -> bool:
        """Past its expiry. A snapshot with no expiry never goes stale."""
        return self.expires_at is not None and self.expires_at <= now
