"""What a session observed, read for comparisons. Read-only: opens the session store with
SQLite's read-only mode, so enrichment never writes to (or migrates) it.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from winad.core.classifier import Classifier
from winad.storage.codec import decompress

MAX_BODIES = 500  # bid request bodies scanned for the declared site/app
MAX_DECLARED = 300  # longest declared domain kept (a real one is at most 253)


@dataclass
class SessionView:
    id: int
    profile: str
    # vendor -> {category: requests}
    vendors: dict[str, Counter[str]] = field(default_factory=dict)
    # Bidder vendors: classified SSP traffic plus Prebid hook events.
    bidders: Counter[str] = field(default_factory=Counter)
    site_domains: Counter[str] = field(default_factory=Counter)
    app_domains: Counter[str] = field(default_factory=Counter)
    unclassified_ad_hosts: Counter[str] = field(default_factory=Counter)
    has_ad_context: bool = False


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _host(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        host = urlsplit(value if "//" in value else f"//{value}").hostname or ""
    except ValueError:
        # Something urlsplit refuses (a stray "["). Keep what was declared: the ads.txt source
        # reports why it cannot fetch it, where a crash here would stop the whole run.
        host = value.strip()
    host = host.lower().removeprefix("www.")[:MAX_DECLARED]
    return host or None


def declared(body: object) -> tuple[str | None, str | None]:
    """(site domain, app domain) an OpenRTB bid request declares, if any."""
    if not isinstance(body, dict):
        return None, None
    site, app = body.get("site"), body.get("app")
    site_domain = None
    if isinstance(site, dict):
        site_domain = _host(site.get("domain")) or _host(site.get("page"))
    app_domain = _host(app.get("domain")) if isinstance(app, dict) else None
    if isinstance(app, dict) and not app_domain:
        app_domain = "(app without a domain)"
    return site_domain, app_domain


def load_session(db_path: Path, session: int | None, classifier: Classifier) -> SessionView | None:
    if not db_path.exists():
        return None
    db = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        if session is None:
            row = db.execute("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()
            if row is None:
                return None
            session = int(row["id"])
        srow = db.execute("SELECT id, profile FROM sessions WHERE id = ?", (session,)).fetchone()
        if srow is None:
            return None
        view = SessionView(id=int(srow["id"]), profile=str(srow["profile"]))
        req_cols = _columns(db, "requests")
        view.has_ad_context = "ad_context" in req_cols

        for r in db.execute(
            """SELECT q.vendor, q.category, COUNT(*) AS n,
                      SUM(q.resource_type IN ('Fetch', 'XHR')) AS bids
               FROM requests q JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND q.vendor IS NOT NULL GROUP BY q.vendor, q.category""",
            (session,),
        ):
            view.vendors.setdefault(r["vendor"], Counter())[r["category"]] += r["n"]
            # A bid request is a Fetch/XHR to an SSP; its Image/Script requests are syncs.
            if r["category"] == "ssp" and r["bids"] and not r["vendor"].startswith("Unknown"):
                view.bidders[r["vendor"]] += r["bids"]
        if _columns(db, "ad_events"):
            for r in db.execute(
                """SELECT e.vendor, COUNT(*) AS n FROM ad_events e JOIN runs u ON u.id = e.run_id
                   WHERE u.session_id = ? AND e.vendor IS NOT NULL GROUP BY e.vendor""",
                (session,),
            ):
                view.bidders[r["vendor"]] += 0  # seen via hooks; request counts stay network-only
                view.vendors.setdefault(r["vendor"], Counter())

        if view.has_ad_context:
            marked = db.execute(
                """SELECT COUNT(*) FROM requests q JOIN runs u ON u.id = q.run_id
                   WHERE u.session_id = ? AND q.ad_context = 1""",
                (session,),
            ).fetchone()[0]
            view.has_ad_context = bool(marked)
            for r in db.execute(
                """SELECT q.host, COUNT(*) AS n FROM requests q JOIN runs u ON u.id = q.run_id
                   WHERE u.session_id = ? AND q.ad_context = 1 AND q.vendor IS NULL
                   AND q.host IS NOT NULL AND q.host != '' GROUP BY q.host""",
                (session,),
            ):
                if not classifier.is_ignored(r["host"]):
                    view.unclassified_ad_hosts[r["host"].lower()] += r["n"]

        for r in db.execute(
            """SELECT b.data, b.codec FROM requests q JOIN runs u ON u.id = q.run_id
               JOIN bodies b ON b.request_row = q.id AND b.direction = 'request'
               WHERE u.session_id = ? AND q.category IN ('ssp', 'prebid_server')
               AND q.method = 'POST' AND b.data IS NOT NULL LIMIT ?""",
            (session, MAX_BODIES),
        ):
            try:
                body = json.loads(decompress(r["data"], r["codec"]))
            except (ValueError, RuntimeError, UnicodeDecodeError):
                continue
            site, app = declared(body)
            if site:
                view.site_domains[site] += 1
            if app:
                view.app_domains[app] += 1
        return view
    finally:
        db.close()
