"""`winad ask`: one question about one stored session (milestone A0).

The model gets the question and an aggregate summary of the session: counts, vendor names,
Prebid versions and event counts. No URLs, hosts, cookies, IDs or bodies leave the machine;
the read-only tools and the redactor that let it look further come in A1.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from winad.advisor.providers import Message, Provider, Reply
from winad.core.outcome import FAILED_SQL

SYSTEM = """You are the WinAd Advisor. WinAd observes the advertising traffic of a desktop app \
(Prebid.js, Prebid Server, Google Ad Manager, SSPs, video, identity and consent signals) and \
stores it in sessions. You help ad operations people understand what a session shows.

You are given a JSON summary of one session: counts and names only. Answer from it. When the \
summary can't answer the question, say so plainly and name what would (a WinAd screen such as \
Auctions, Requests or Creatives, a `winad check` command, or a new capture). Never invent \
numbers. Be brief and concrete."""

TOP_VENDORS = 30
PREBID_EVENTS = (
    "auctionInit",
    "bidRequested",
    "bidResponse",
    "noBid",
    "bidTimeout",
    "bidWon",
    "adRenderSucceeded",
    "adRenderFailed",
)


class SessionNotFound(LookupError):
    pass


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


def connect_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise SessionNotFound("No sessions yet.")
    db = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def resolve_session(db: sqlite3.Connection, session: int | None) -> int:
    if session is None:
        row = db.execute("SELECT MAX(id) FROM sessions").fetchone()
        if row[0] is None:
            raise SessionNotFound("No sessions yet.")
        return int(row[0])
    if db.execute("SELECT 1 FROM sessions WHERE id = ?", (session,)).fetchone() is None:
        raise SessionNotFound(f"No session {session}. `winad sessions` lists them.")
    return session


def session_context(db: sqlite3.Connection, session_id: int) -> dict[str, Any]:
    """An aggregate, private-data-free summary of a session for the model."""
    s = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    runs = db.execute(
        "SELECT COUNT(*) AS n, GROUP_CONCAT(DISTINCT app_version) AS versions FROM runs"
        " WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    req = db.execute(
        f"""SELECT COUNT(*) AS requests, SUM(q.category IS NOT NULL) AS ad_requests,
                   SUM({FAILED_SQL}) AS failed
            FROM requests q JOIN runs u ON u.id = q.run_id WHERE u.session_id = ?""",
        (session_id,),
    ).fetchone()
    vendors = [
        {
            "vendor": r["vendor"],
            "category": r["category"],
            "requests": r["n"],
            "failed": r["failed"] or 0,
        }
        for r in db.execute(
            f"""SELECT q.vendor, q.category, COUNT(*) AS n, SUM({FAILED_SQL}) AS failed
                FROM requests q JOIN runs u ON u.id = q.run_id
                WHERE u.session_id = ? AND q.vendor IS NOT NULL
                GROUP BY q.vendor, q.category ORDER BY n DESC, q.vendor LIMIT ?""",
            (session_id, TOP_VENDORS),
        )
    ]
    events = {
        r["type"]: r["n"]
        for r in db.execute(
            f"""SELECT e.type, COUNT(*) AS n FROM ad_events e JOIN runs u ON u.id = e.run_id
                WHERE u.session_id = ? AND e.library = 'prebid'
                AND e.type IN ({",".join("?" * len(PREBID_EVENTS))}) GROUP BY e.type""",
            (session_id, *PREBID_EVENTS),
        )
    }
    versions = [
        r[0]
        for r in db.execute(
            """SELECT DISTINCT e.library || ' ' || e.library_version FROM ad_events e
               JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? AND e.library_version IS NOT NULL ORDER BY 1""",
            (session_id,),
        )
    ]
    bidders = [
        {"bidder": r["bidder"], "bids": r["bids"], "wins": r["wins"]}
        for r in db.execute(
            """SELECT e.bidder, SUM(e.type = 'bidResponse') AS bids, SUM(e.type = 'bidWon') AS wins
               FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? AND e.library = 'prebid' AND e.bidder IS NOT NULL
               GROUP BY e.bidder ORDER BY bids DESC, e.bidder LIMIT ?""",
            (session_id, TOP_VENDORS),
        )
    ]
    return {
        "session": session_id,
        "profile": s["profile"],
        "started_at": _iso(s["started_at"]),
        "ended_at": _iso(s["ended_at"]),
        "still_open": s["ended_at"] is None,
        "minutes": round((s["ended_at"] - s["started_at"]) / 60, 1) if s["ended_at"] else None,
        "runs": runs["n"],
        "app_versions": sorted(filter(None, (runs["versions"] or "").split(","))),
        "requests": req["requests"] or 0,
        "ad_requests": req["ad_requests"] or 0,
        "failed_requests": req["failed"] or 0,
        "ad_libraries": versions,
        "prebid_events": events,
        "prebid_bidders": bidders,
        "vendors_by_requests": vendors,
    }


@dataclass(frozen=True)
class Prompt:
    system: str
    messages: list[Message]

    def as_dict(self) -> dict[str, Any]:
        return {"system": self.system, "messages": [m.__dict__ for m in self.messages]}


def build_prompt(question: str, context: dict[str, Any]) -> Prompt:
    question = question.strip()
    if not question:
        raise ValueError("Ask a question.")
    body = (
        "Session summary (JSON):\n"
        + json.dumps(context, indent=1, sort_keys=True)
        + "\n\nQuestion: "
        + question
    )
    return Prompt(SYSTEM, [Message("user", body)])


def ask(provider: Provider, prompt: Prompt, max_tokens: int) -> Reply:
    return provider.chat(prompt.system, prompt.messages, max_tokens)
