"""Which bid drew a stored image. Evidence only, strongest first; ambiguous means no join.

    markup   the image's own URL is in the bid's markup
    frame    another request of the image's frame is in the bid's markup
    likely   nothing shared, but exactly one unjoined full-size image of the winning bid's size
             loaded just after that win, and it fits no other advertiser's win

Files that several advertisers' markup shares (AdChoices CSS, Google's gen_204) prove nothing
and are ignored. An image that is itself a standard ad size must match the bid's size. Only a
winning bid's markup is rendered, so where the session has Prebid wins a frame joins to winners
only, and only to wins that came before the image. One win fills one frame: when more frames
claim a bid than it won, those with the best evidence, then nearest its win, keep it.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
import sqlite3
from typing import Any
from urllib.parse import urlsplit

MIN_KEY = 16  # shortest URL (host + path) looked for in markup
WIN_LEAD = 3.0  # s: bidWon can be reported slightly after the creative starts loading
LIKELY_BEFORE, LIKELY_AFTER = 1.0, 6.0  # s around a win for a "likely" join
AD_SIZES = {
    (300, 250), (728, 90), (160, 600), (300, 600), (320, 50), (320, 100), (970, 250),
    (970, 90), (336, 280), (468, 60), (120, 600), (250, 250),
}  # fmt: skip
_BASE64 = re.compile(r"[A-Za-z0-9+/]{80,}={0,2}")
_URL = re.compile(r"//[\w.-]+\.[a-z]{2,}(?::\d+)?/[^\s\"'<>\\)]*", re.I)
_GOOGLE_FILLED = "tpc.googlesyndication.com"  # AdX and Google Ads creatives: never a Prebid bid

Sighting = tuple[int, str | None, float]  # run id, frame id, wall time


def url_key(url: str | None) -> str | None:
    """host + path of a URL, the part that survives cache busters."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return f"{parts.hostname.lower()}{parts.path}"


def readable(markup: str) -> str:
    """Markup with its long base64 runs decoded and URLs unescaped, for searching only."""
    parts = [markup]
    for run in _BASE64.findall(markup):
        try:
            raw = base64.b64decode(run.rstrip("=") + "=" * (-len(run.rstrip("=")) % 4))
        except (binascii.Error, ValueError):
            continue
        parts.append(raw.decode("utf-8", "replace"))
    return html.unescape("\n".join(parts)).replace("\\/", "/")


class Joiner:
    def __init__(
        self,
        db: sqlite3.Connection,
        session_id: int,
        marks: list[dict[str, Any]],
        wins: dict[str, list[float]],
    ):
        self.marks = {m["sha256"]: m for m in marks}
        self.wins = wins
        self._claims: dict[str, dict[tuple[int, str | None], tuple[float, float]]] = {}
        self._found: dict[str, set[str]] = {}  # URL key -> markups whose text holds that URL
        for sha, m in self.marks.items():
            for url in set(_URL.findall(readable(m["markup"]))):
                for key in self._keys(url):
                    self._found.setdefault(key, set()).add(sha)
        self._frames: dict[tuple[int, str], set[str]] = {}
        for run_id, frame_id, url in db.execute(
            """SELECT q.run_id, q.frame_id, q.url FROM requests q JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND q.frame_id IN (
                 SELECT i.frame_id FROM bodies b JOIN requests i ON i.id = b.request_row
                 WHERE b.blob_sha256 IS NOT NULL)""",
            (session_id,),
        ):
            self._frames.setdefault((run_id, frame_id), set()).update(self._keys(url))

    @staticmethod
    def _keys(url: str) -> set[str]:
        key = url_key(url)
        if not key or len(key) < MIN_KEY:
            return set()
        return {key, url.partition("//")[2]} if "?" in url else {key}

    def _advertiser(self, sha: str) -> str:
        adomain = self.marks[sha]["adomain"]
        return str(adomain[0]).lower() if adomain else sha

    def _evidence(self, keys: set[str]) -> dict[str, float]:
        """Markups holding any of these URLs, scored: a URL few bids carry counts for more."""
        scores: dict[str, float] = {}
        for key in keys:
            found = self._found.get(key)
            if found and len({self._advertiser(s) for s in found}) == 1:
                for sha in found:
                    scores[sha] = scores.get(sha, 0.0) + 1 / len(found)
        return scores

    def _fits(self, sha: str, size: tuple[int, int] | None) -> bool:
        return size not in AD_SIZES or self.marks[sha]["size"] in (None, f"{size[0]}x{size[1]}")

    def _last_win(self, sha: str, t: float) -> float | None:
        return max((w for w in self.wins.get(sha, []) if w <= t + WIN_LEAD), default=None)

    def _pick(
        self, scores: dict[str, float], size: tuple[int, int] | None, t: float, *, won_only: bool
    ) -> str | None:
        ranked: list[tuple[tuple[bool, float, float], str]] = []
        for sha, score in scores.items():
            if not self._fits(sha, size):
                continue
            win = self._last_win(sha, t)
            if win is None and won_only:
                continue
            seen = self.marks[sha]["first_seen"] or 0.0
            near = win if win is not None else (seen if seen <= t else -seen)
            ranked.append(((win is not None, round(score, 6), near), sha))
        if not ranked:
            return None
        ranked.sort(reverse=True)
        best = ranked[0]
        for rank, sha in ranked[1:]:
            if rank[:2] == best[0][:2] and self._advertiser(sha) != self._advertiser(best[1]):
                return None  # equal evidence for two advertisers: don't guess
        return best[1]

    def join(
        self, urls: set[str], sightings: list[Sighting], size: tuple[int, int] | None
    ) -> tuple[str | None, list[str]]:
        """(join kind, markups that drew this image, winners first)."""
        own: set[str] = set()
        for url in urls:
            own |= self._keys(url)
        direct = self._evidence(own)
        kind: str | None = None
        found: list[str] = []
        for run_id, frame_id, t in sightings:
            sha = self._pick(direct, size, t, won_only=False)
            if sha:
                kind = "markup"
            elif frame_id and kind != "markup":
                scores = self._evidence(self._frames.get((run_id, frame_id), set()))
                sha = self._pick(scores, size, t, won_only=bool(self.wins))
                if sha:
                    kind = "frame"
                    win = self._last_win(sha, t)
                    if size in AD_SIZES and win is not None:
                        claim = (scores[sha], -abs(t - win))
                        frames = self._claims.setdefault(sha, {})
                        old = frames.get((run_id, frame_id))
                        frames[run_id, frame_id] = max(claim, old) if old else claim
            if sha and sha not in found:
                found.append(sha)
        found.sort(key=lambda s: s not in self.wins)
        return kind, found

    def keeps(self, sha: str, sightings: list[Sighting]) -> bool:
        """Whether an ad-size image joined by frame keeps this markup (call after every join)."""
        frames = self._claims.get(sha)
        if not frames:
            return True
        best = sorted(frames, key=lambda f: frames[f], reverse=True)[: len(self.wins[sha])]
        return any((run_id, frame_id) in best for run_id, frame_id, _ in sightings)

    def likely(
        self,
        unjoined: dict[str, tuple[tuple[int, int] | None, list[Sighting], set[str]]],
        drawn: set[str],
    ) -> dict[str, list[str]]:
        """Image sha -> winning markups, for wins that nothing else explains. `unjoined` maps an
        image to its size, sightings and hosts; `drawn` are markups that already have an image."""
        per_win: list[tuple[str, str]] = []
        for sha, times in self.wins.items():
            mark = self.marks.get(sha)
            if mark is None or sha in drawn or mark["kind"] != "html":
                continue
            for w in times:
                near = {
                    img
                    for img, (size, sightings, hosts) in unjoined.items()
                    if size in AD_SIZES
                    and mark["size"] == f"{size[0]}x{size[1]}"
                    and _GOOGLE_FILLED not in hosts
                    and any(w - LIKELY_BEFORE <= t <= w + LIKELY_AFTER for _, _, t in sightings)
                }
                if len(near) == 1:
                    per_win.append((near.pop(), sha))
        out: dict[str, list[str]] = {}
        for img, sha in per_win:
            if sha not in out.setdefault(img, []):
                out[img].append(sha)
        return {
            img: shas for img, shas in out.items() if len({self._advertiser(s) for s in shas}) == 1
        }
