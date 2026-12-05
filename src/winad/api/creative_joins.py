"""Which bid drew a stored image. Evidence only, strongest first; ambiguous means no join.

    markup   the image's own URL is in the bid's markup
    frame    another request of the image's frame is in the bid's markup. Strongest are one-off
             values (random-looking, 40+ characters, seen in no other frame) that only this
             markup holds: they name the very ad the frame drew, whatever its size and whether
             or not its win was matched
    nested   the image's frame holds none, but its page is named in a response another frame
             of the same page received, and that frame's one-off values name the ad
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
from itertools import pairwise
from typing import Any
from urllib.parse import unquote, urlsplit

from winad.analysis.google_fill import unescape
from winad.storage.codec import decompress

MIN_KEY = 16  # shortest URL (host + path) looked for in markup
WIN_LEAD = 3.0  # s: bidWon can be reported slightly after the creative starts loading
NEST_WAIT = 10.0  # s between a response that names a nested page and that page's request
LIKELY_BEFORE, LIKELY_AFTER = 1.0, 6.0  # s around a win for a "likely" join
AD_SIZES = {
    (300, 250), (728, 90), (160, 600), (300, 600), (320, 50), (320, 100), (970, 250),
    (970, 90), (336, 280), (468, 60), (120, 600), (250, 250),
}  # fmt: skip
_BASE64 = re.compile(r"[A-Za-z0-9+/]{80,}={0,2}")
_LONG = re.compile(r"[A-Za-z0-9_-]{40,}")  # longer than a UUID, which auctions share
MIN_ONE_OFF = 64  # characters of one-off values that name an ad: one user id is not enough
_URL = re.compile(r"//[\w.-]+\.[a-z]{2,}(?::\d+)?/[^\s\"'<>\\)]*", re.I)
_GOOGLE_FILLED = "tpc.googlesyndication.com"  # AdX and Google Ads creatives: never a Prebid bid

Frame = tuple[int, str]  # run id, frame id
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


def _random(value: str) -> bool:
    """Upper case, lower case and digits alternate, as they don't in a campaign or file name."""
    kinds = [c.isdigit() + 2 * c.isupper() + 4 * c.islower() for c in value[:200]]
    return sum(a != b for a, b in pairwise(kinds)) >= 0.4 * len(kinds)


def one_off_frames(
    db: sqlite3.Connection, session_id: int, ads: list[dict[str, Any]]
) -> dict[Frame, str]:
    """(run id, frame id) -> the one ad (markup sha256) that the frame's one-off values name."""
    holders: dict[str, set[str]] = {}
    for m in ads:
        for value in set(_LONG.findall(unescape(readable(m["markup"])))):
            holders.setdefault(value, set()).add(m["sha256"])
    frames: dict[str, set[Frame]] = {}
    for run_id, frame_id, url in db.execute(
        """SELECT q.run_id, q.frame_id, q.url FROM requests q JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ? AND q.frame_id IS NOT NULL AND length(q.url) > 60""",
        (session_id,),
    ):
        for value in {*_LONG.findall(url), *_LONG.findall(unquote(url))}:
            if value in holders:
                frames.setdefault(value, set()).add((run_id, frame_id))
    named: dict[Frame, dict[str, int]] = {}
    for value, where in frames.items():
        # Consent strings and user ids turn up in many frames, or in many ads.
        if len(where) == 1 and len(holders[value]) == 1 and _random(value):
            sizes = named.setdefault(next(iter(where)), {})
            sha = next(iter(holders[value]))
            sizes[sha] = sizes.get(sha, 0) + len(value)
    return {
        frame: next(iter(sizes))
        for frame, sizes in named.items()
        if len(sizes) == 1 and sum(sizes.values()) >= MIN_ONE_OFF
    }


class Joiner:
    def __init__(
        self,
        db: sqlite3.Connection,
        session_id: int,
        marks: list[dict[str, Any]],
        wins: dict[str, list[float]],
        named: dict[Frame, str] | None = None,
    ):
        """`named` is `one_off_frames` over every ad of the session. A frame that names an ad not
        in `marks` is left alone."""
        self.db = db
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
        self._exact = one_off_frames(db, session_id, marks) if named is None else named
        self._nested: dict[Frame, list[str]] = {}
        self._pages: dict[Frame, tuple[str, str | None, float]] = {}  # each frame's first page
        for run_id, frame_id, url, target, t in db.execute(
            """SELECT q.run_id, q.frame_id, q.url, q.cdp_session_id, q.wall_time
               FROM requests q JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND q.resource_type = 'Document' ORDER BY q.wall_time""",
            (session_id,),
        ):
            self._pages.setdefault((run_id, frame_id), (url, target, t or 0.0))

    def free(self, sightings: list[Sighting]) -> list[Sighting]:
        """The sightings whose frame doesn't name an ad outside this joiner."""
        return [
            s for s in sightings if not s[1] or self._exact.get((s[0], s[1])) in (None, *self.marks)
        ]

    def nested(self, run_id: int, frame_id: str) -> list[str]:
        """Markups of the frames whose responses name this frame's page: all one advertiser's,
        else none."""
        key = (run_id, frame_id)
        if key in self._nested:
            return self._nested[key]
        found: dict[str, None] = {}
        page = self._pages.get(key)
        name = url_key(page[0]) if page else None
        if page and name and len(name) >= MIN_KEY:
            for row, frame in self.db.execute(
                """SELECT q.id, q.frame_id FROM requests q
                   WHERE q.run_id = ? AND q.cdp_session_id = ? AND q.frame_id != ?
                     AND q.wall_time BETWEEN ? AND ?
                     AND q.resource_type IN ('Script', 'Document', 'XHR', 'Fetch')
                   ORDER BY q.wall_time""",
                (run_id, page[1], frame_id, page[2] - NEST_WAIT, page[2]),
            ):
                sha = self._exact.get((run_id, frame))
                if sha is None or sha not in self.marks or sha in found:
                    continue
                for data, codec in self.db.execute(
                    """SELECT data, codec FROM bodies WHERE request_row = ?
                       AND direction = 'response' AND data IS NOT NULL""",
                    (row,),
                ):
                    if name in unescape(decompress(data, codec).decode("utf-8", "replace")):
                        found[sha] = None
        one = len({self._advertiser(s) for s in found}) == 1
        self._nested[key] = list(found) if one else []
        return self._nested[key]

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
            exact = self._exact.get((run_id, frame_id)) if frame_id else None
            sha = exact or self._pick(direct, size, t, won_only=False)
            if sha and (not exact or exact in direct):
                kind = "markup"
            elif exact:
                kind = kind or "frame"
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
                elif nested := self.nested(run_id, frame_id):
                    kind = kind or "nested"
                    found += [s for s in nested if s not in found]
            if sha and sha not in found:
                found.append(sha)
        found.sort(key=lambda s: s not in self.wins)
        return kind, found

    def keeps(self, sha: str, sightings: list[Sighting]) -> bool:
        """Whether an ad-size image joined by frame keeps this markup (call after every join)."""
        frames = self._claims.get(sha)
        if not frames:
            return True
        if any(f and self._exact.get((run_id, f)) == sha for run_id, f, _ in sightings):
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
