"""The Advisor's reference pack (milestone A2): Prebid and IAB sources, searched by keyword.

`winad advisor reference build` clones the canonical public sources (Prebid docs, Prebid.js,
Prebid Server in Go and Java, OpenRTB, TCF, GPP, VAST, Google Publisher Tag and IMA) into `<data dir>/advisor/reference/src/`,
cuts the files that matter into passages and indexes them in one SQLite FTS5 file,
`<data dir>/advisor/reference.db`. `reference_search` (in `winad.advisor.tools`) reads it.

No embeddings and no new dependency: FTS5 ships with Python's sqlite3, and `git` is already
needed to install WinAd. Nothing here is shipped in the package or committed; a rebuild pulls
the newest commit of each source, or the tag you name (`--ref prebid.js=9.53.0`), so the pack
can match the Prebid version a session ran.

Two sources are not cloned: `winad` is the glossary and price-naming notes shipped in the
package (`config/reference/`), and `notes` is your own Markdown or text files in
`<data dir>/advisor/reference/notes/`.

Only public sources and your own notes go in. Captured data never does.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from winad.paths import data_dir, packaged_names, read_packaged_text

INDEX_NAME = "reference.db"
SCHEMA_VERSION = 2
NOTES = "notes"
WINAD = "winad"
MAX_FILE_BYTES = 400_000
CHUNK_CHARS = 1800
MAX_RESULTS = 10
RESULT_BUDGET = 9000  # characters of passage text per search, under the loop's result limit
GIT_TIMEOUT = 900.0

# Files written for coding agents or site plumbing: never reference material.
ALWAYS_EXCLUDE = (
    "**/AGENTS.md",
    "**/CLAUDE.md",
    ".github/**",
    ".claude/**",
    ".agents/**",
    "**/node_modules/**",
)
_TEXT_SUFFIXES = {".md", ".markdown", ".txt"}


class ReferenceError(Exception):
    """The reference pack can't be built or read; the message is safe to show."""


@dataclass(frozen=True)
class Source:
    name: str
    repo: str  # GitHub owner/name
    about: str
    include: tuple[str, ...]
    exclude: tuple[str, ...] = ()

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}"


SOURCES: tuple[Source, ...] = (
    Source(
        "prebid-docs",
        "prebid/prebid.github.io",
        "docs.prebid.org: Prebid.js, Prebid Server and Prebid Mobile guides, bidder params, "
        "modules, ad ops and troubleshooting",
        ("**/*.md",),
        ("_includes/**", "_layouts/**", "README.md", "agents/**"),
    ),
    Source(
        "prebid.js",
        "prebid/Prebid.js",
        "Prebid.js source: bid adapters, ID and RTD modules, analytics adapters and the core",
        (
            "*.md",
            "modules/**/*.md",
            "modules/**/*.js",
            "modules/**/*.ts",
            "src/**/*.js",
            "src/**/*.ts",
            "libraries/**/*.js",
            "libraries/**/*.ts",
        ),
        ("**/*.d.ts",),
    ),  # fmt: skip
    Source(
        "prebid-server",
        "prebid/prebid-server",
        "Prebid Server (Go): docs, bidder info and params, adapters and request extensions",
        (
            "README.md",
            "docs/**/*.md",
            "static/bidder-info/*.yaml",
            "static/bidder-params/*.json",
            "adapters/**/*.go",
            "openrtb_ext/*.go",
        ),
        ("**/*_test.go",),
    ),  # fmt: skip
    Source(
        "prebid-server-java",
        "prebid/prebid-server-java",
        "Prebid Server (Java): docs, bidder config and params",
        (
            "README.md",
            "docs/**/*.md",
            "src/main/resources/bidder-config/*.yaml",
            "src/main/resources/static/bidder-params/*.json",
        ),
    ),  # fmt: skip
    Source(
        "openrtb",
        "InteractiveAdvertisingBureau/openrtb2.x",
        "IAB OpenRTB 2.x specification and implementation guide",
        ("*.md",),
        ("README.md",),
    ),
    Source(
        "tcf",
        "InteractiveAdvertisingBureau/GDPR-Transparency-and-Consent-Framework",
        "IAB Europe Transparency and Consent Framework v2 specifications",
        ("TCFv2/**/*.md",),
    ),
    Source(
        "gpp",
        "InteractiveAdvertisingBureau/Global-Privacy-Platform",
        "IAB Global Privacy Platform: core string and section specifications",
        ("*.md", "Core/**/*.md", "Sections/**/*.md"),
        ("README.md",),
    ),
    Source(
        "gpt",
        "googleads/google-publisher-tag-types",
        "Google Publisher Tag API reference: every googletag method, event and config "
        "setting, from Google's own type definitions",
        ("index.d.ts", "README.md"),
    ),
    Source(
        "gpt-samples",
        "googleads/google-publisher-tag-samples",
        "Google's GPT samples: key-value targeting, lazy loading, refresh, events, sizes, "
        "privacy settings",
        ("samples/**/*.md", "samples/**/*.ts"),
    ),
    Source(
        "ima-samples",
        "googleads/googleads-ima-html5",
        "Google IMA SDK for HTML5 samples: ad requests, playback, events",
        ("**/*.md", "**/*.js", "**/*.html"),
    ),
    Source(
        "vast",
        "InteractiveAdvertisingBureau/vast",
        "IAB VAST 4.x specification, macros and release notes",
        ("*.md",),
        ("README.md",),
    ),
)
BY_NAME = {s.name: s for s in SOURCES}
SOURCE_NAMES = (*BY_NAME, WINAD, NOTES)


# -- paths ------------------------------------------------------------------------------------


def reference_dir() -> Path:
    return data_dir() / "advisor" / "reference"


def index_path() -> Path:
    return data_dir() / "advisor" / INDEX_NAME


def notes_dir() -> Path:
    return reference_dir() / NOTES


# -- which files ------------------------------------------------------------------------------


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A gitignore-style glob as a regex: `**/` is any folders, `*` stays inside one name."""
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def _matcher(patterns: Iterable[str]) -> Callable[[str], bool]:
    regexes = [glob_regex(p) for p in patterns]
    return lambda path: any(r.fullmatch(path) for r in regexes)


def wanted(source: Source) -> Callable[[str], bool]:
    included = _matcher(source.include)
    excluded = _matcher((*source.exclude, *ALWAYS_EXCLUDE))
    return lambda path: included(path) and not excluded(path)


# -- git --------------------------------------------------------------------------------------

Git = Callable[[list[str], Path | None], str]


def run_git(args: list[str], cwd: Path | None = None) -> str:
    if shutil.which("git") is None:
        raise ReferenceError("git isn't on PATH; the reference pack is built from git clones.")
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise ReferenceError(f"git {args[0]} took longer than {GIT_TIMEOUT:.0f} s.") from e
    except OSError as e:
        raise ReferenceError(f"Couldn't run git: {e}") from e
    if done.returncode != 0:
        last = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        raise ReferenceError(f"git {args[0]} failed: {last[0][:300]}")
    return done.stdout


def fetch_source(
    source: Source, ref: str | None, root: Path, git: Git = run_git
) -> tuple[str, str]:
    """Clone or update one source at `ref` (a branch or tag; the default branch without one).
    Only the files the source's patterns name are downloaded. Returns (ref, commit)."""
    dest = root / source.name
    if not (dest / ".git").is_dir():
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        git(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout",
             source.url, str(dest)], None)  # fmt: skip
    # Non-cone sparse patterns: gitignore syntax, anchored at the repo root.
    patterns = [f"/{p}" for p in source.include]
    git(["sparse-checkout", "set", "--no-cone", *patterns], dest)
    git(["fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", ref or "HEAD"], dest)
    git(["checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"], dest)
    commit = git(["rev-parse", "HEAD"], dest).strip()
    return ref or "HEAD", commit


# -- cutting files into passages --------------------------------------------------------------


@dataclass(frozen=True)
class Chunk:
    title: str
    text: str
    line: int


_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FRONT_TITLE = re.compile(r"^title:\s*(.+?)\s*$", re.MULTILINE)
_FENCE = re.compile(r"^\s*(```|~~~)")


def _split_long(text: str, limit: int) -> Iterator[tuple[str, int]]:
    """Pieces of at most `limit` characters cut at line ends, with each piece's line offset."""
    piece: list[str] = []
    size = 0
    start = 0
    for n, line in enumerate(text.splitlines()):
        line = line[:limit]
        if piece and size + len(line) + 1 > limit:
            yield "\n".join(piece), start
            piece, size, start = [], 0, n
        piece.append(line)
        size += len(line) + 1
    if piece:
        yield "\n".join(piece), start


def chunk_markdown(path: str, text: str, limit: int = CHUNK_CHARS) -> list[Chunk]:
    """One passage per heading section, long sections cut further. The title is the page
    title and the heading trail."""
    lines = text.splitlines()
    first = 0
    page = ""
    if lines and lines[0].strip() == "---":  # Jekyll front matter
        for n in range(1, len(lines)):
            if lines[n].strip() == "---":
                m = _FRONT_TITLE.search("\n".join(lines[1:n]))
                page = m.group(1).strip("'\" ") if m else ""
                first = n + 1
                break
    chunks: list[Chunk] = []
    trail: list[tuple[int, str]] = []
    body: list[str] = []
    start = first
    fenced = False

    def flush(end: int) -> None:
        lead = next((i for i, text_line in enumerate(body) if text_line.strip()), len(body))
        section = "\n".join(body[lead:]).rstrip()
        if section:
            heads = [h for _, h in trail]
            title = " > ".join(filter(None, [path, page, *heads]))
            for piece, offset in _split_long(section, limit):
                chunks.append(Chunk(title, piece, start + lead + offset + 1))
        body.clear()

    for n in range(first, len(lines)):
        line = lines[n]
        if _FENCE.match(line):
            fenced = not fenced
        m = None if fenced else _HEADING.match(line)
        if m:
            flush(n)
            level = len(m.group(1))
            trail[:] = [(lv, h) for lv, h in trail if lv < level]
            trail.append((level, m.group(2)))
            start = n + 1
        else:
            body.append(line)
    flush(len(lines))
    return chunks


def chunk_plain(path: str, text: str, limit: int = CHUNK_CHARS) -> list[Chunk]:
    """Code, YAML and JSON: passages of whole lines, titled with the path."""
    return [Chunk(path, piece, offset + 1) for piece, offset in _split_long(text, limit) if piece.strip()]  # fmt: skip


_DECLARATION = re.compile(r"^\s*(?:export\s+|declare\s+)*(interface|namespace|class)\s+(\w+)")


def chunk_declarations(path: str, text: str, limit: int = CHUNK_CHARS) -> list[Chunk]:
    """A TypeScript declaration file whose doc comments are the API reference: passages of
    whole lines, each titled with the interface, class or namespace it starts in."""
    names: list[tuple[int, str]] = []
    for n, line in enumerate(text.splitlines()):
        m = _DECLARATION.match(line)
        if m:
            names.append((n, f"{m.group(1)} {m.group(2)}"))
    out = []
    for piece, offset in _split_long(text, limit):
        if not piece.strip():
            continue
        last = offset + piece.count("\n")
        inside = [name for n, name in names if n <= last]
        out.append(Chunk(f"{path} > {inside[-1]}" if inside else path, piece, offset + 1))
    return out


def chunk_file(path: str, text: str) -> list[Chunk]:
    suffix = Path(path).suffix.lower()
    if suffix in _TEXT_SUFFIXES:
        return chunk_markdown(path, text)
    if path.endswith(".d.ts"):
        return chunk_declarations(path, text)
    return chunk_plain(path, text)


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    return data.decode("utf-8", "replace")


def _files(root: Path, keep: Callable[[str], bool]) -> Iterator[tuple[str, Path]]:
    for p in sorted(root.rglob("*")):
        if ".git" in p.relative_to(root).parts or p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if keep(rel):
            yield rel, p


# -- the index --------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    name TEXT PRIMARY KEY, repo TEXT, about TEXT, ref TEXT, commit_sha TEXT,
    built_at REAL, files INTEGER, chunks INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
    title, keys, text, source UNINDEXED, path UNINDEXED, line UNINDEXED,
    tokenize = "porter unicode61 tokenchars '_'"
);
"""


def _open_rw(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            db.executescript("DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS sources;")
        db.executescript(_SCHEMA)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    except sqlite3.OperationalError as e:
        db.close()
        if "fts5" in str(e).lower():
            raise ReferenceError("This Python's SQLite has no FTS5, which the index needs.") from e
        raise ReferenceError(f"Can't open the reference index {path}: {e}") from e
    return db


_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def path_keys(path: str) -> str:
    """The words inside a path, so `pubmatic adapter` finds modules/pubmaticBidAdapter.js."""
    return " ".join(_CAMEL.findall(path))


@dataclass(frozen=True)
class Built:
    source: str
    ref: str
    commit: str
    files: int
    chunks: int


def _texts(root: Path, keep: Callable[[str], bool]) -> Iterator[tuple[str, str]]:
    for rel, path in _files(root, keep):
        text = _read(path)
        if text is not None:
            yield rel, text


def packaged_texts() -> Iterator[tuple[str, str]]:
    """The WinAd notes shipped in the package (config/reference)."""
    for name in packaged_names("config", "reference"):
        if Path(name).suffix.lower() in _TEXT_SUFFIXES:
            yield name, read_packaged_text("config", "reference", name)


def index_source(
    db: sqlite3.Connection,
    name: str,
    texts: Iterable[tuple[str, str]],
    *,
    repo: str = "",
    about: str = "",
    ref: str = "",
    commit: str = "",
) -> Built:
    """Replace one source's passages with these (path, text) files."""
    files = 0
    rows: list[tuple[str, str, str, str, str, int]] = []
    for rel, text in texts:
        chunks = chunk_file(rel, text)
        if chunks:
            files += 1
            keys = path_keys(rel)
            rows.extend((c.title, keys, c.text, name, rel, c.line) for c in chunks)
    with db:
        db.execute("DELETE FROM chunks WHERE source = ?", (name,))
        db.executemany(
            "INSERT INTO chunks (title, keys, text, source, path, line) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        db.execute(
            "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (name, repo, about, ref, commit, time.time(), files, len(rows)),
        )
    return Built(name, ref, commit, files, len(rows))


def _notes_keep(path: str) -> bool:
    return Path(path).suffix.lower() in _TEXT_SUFFIXES


def build(
    names: Iterable[str] | None = None,
    refs: dict[str, str] | None = None,
    *,
    index: Path | None = None,
    root: Path | None = None,
    git: Git = run_git,
    on_source: Callable[[str], None] | None = None,
) -> list[Built]:
    """Fetch and index the named sources (all of them, and your notes, without names)."""
    names = list(names or SOURCE_NAMES)
    refs = refs or {}
    unknown = [n for n in [*names, *refs] if n not in SOURCE_NAMES]
    if unknown:
        raise ReferenceError(
            f"No reference source {', '.join(sorted(set(unknown)))}. "
            f"Sources: {', '.join(SOURCE_NAMES)}."
        )
    for local in (NOTES, WINAD):
        if local in refs:
            raise ReferenceError(f"{local} isn't a git source; it has no ref.")
    root = root or reference_dir()
    db = _open_rw(index or index_path())
    built = []
    try:
        for name in names:
            if on_source:
                on_source(name)
            if name == NOTES:
                folder = root / NOTES
                folder.mkdir(parents=True, exist_ok=True)
                texts = _texts(folder, _notes_keep)
                built.append(index_source(db, NOTES, texts, about="Your own notes"))
                continue
            if name == WINAD:
                about = "WinAd's glossary and price names"
                built.append(index_source(db, WINAD, packaged_texts(), about=about))
                continue
            source = BY_NAME[name]
            ref, commit = fetch_source(source, refs.get(name), root / "src", git)
            built.append(
                index_source(db, name, _texts(root / "src" / name, wanted(source)),
                             repo=source.repo, about=source.about, ref=ref, commit=commit)
            )  # fmt: skip
        db.execute("INSERT INTO chunks (chunks) VALUES ('optimize')")
        db.commit()
    finally:
        db.close()
    return built


_RELEASE = re.compile(r"v?(\d+\.\d+\.\d+)")


def prebid_ref(version: str | None) -> str | None:
    """The Prebid.js tag for a version the hooks reported (`v9.53.0` -> `9.53.0`). None for
    anything that isn't a plain release, such as a `-pre` build."""
    m = _RELEASE.fullmatch((version or "").strip())
    return m.group(1) if m else None


def session_prebid_version(db: sqlite3.Connection, session_id: int) -> str | None:
    """The Prebid.js version a session ran: the one most of its hook events carry."""
    row = db.execute(
        """SELECT e.library_version, COUNT(*) AS n FROM ad_events e
           JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.library = 'prebid' AND e.library_version IS NOT NULL
           GROUP BY 1 ORDER BY n DESC, 1 LIMIT 1""",
        (session_id,),
    ).fetchone()
    return str(row[0]) if row else None


# -- searching --------------------------------------------------------------------------------

_WORD = re.compile(r"[A-Za-z0-9_]+")
_STOP = frozenset(
    [
        "about",
        "between",
        "difference",
        "does",
        "has",
        "have",
        "mean",
        "means",
        "should",
        "than",
        "their",
        "there",
        "would",
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
    ]
)
MAX_TERMS = 12


def query_terms(query: str) -> list[str]:
    seen: list[str] = []
    for word in _WORD.findall(query.lower()):
        if word not in _STOP and word not in seen and (len(word) > 1 or word.isdigit()):
            seen.append(word)
    return seen[:MAX_TERMS]


def _fts(terms: list[str], joiner: str) -> str:
    # Quoted, so nothing in a question is read as FTS syntax; longer words also match as a
    # prefix, which finds `rubicon` in `rubiconBidAdapter`.
    return joiner.join(f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in terms)


def connect(index: Path | None = None) -> sqlite3.Connection:
    index = index or index_path()
    if not index.is_file():
        raise ReferenceError(
            "No reference pack on this machine yet. Build it with `winad advisor reference build`."
        )
    db = sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def status(index: Path | None = None) -> list[dict[str, Any]]:
    """What the index holds, per source. Empty when there is no index."""
    index = index or index_path()
    if not index.is_file():
        return []
    db = connect(index)
    try:
        return [dict(r) for r in db.execute("SELECT * FROM sources ORDER BY name")]
    except sqlite3.DatabaseError as e:
        raise ReferenceError(f"Can't read the reference index {index}: {e}") from e
    finally:
        db.close()


def _url(repo: str, commit: str, path: str, line: int) -> str | None:
    if not repo or not commit:
        return None
    return f"https://github.com/{repo}/blob/{commit}/{path}#L{line}"


def search(
    query: str,
    *,
    source: str | None = None,
    limit: int = 5,
    index: Path | None = None,
) -> dict[str, Any]:
    """The best passages for a question: all words first, then any word, ranked by BM25 with
    the title (path and headings) counting for more than the text. Of passages that match
    about as well, your notes and WinAd's own terms come first, then written docs, then source
    code."""
    terms = query_terms(query)
    if not terms:
        raise ReferenceError("Give some words to search for.")
    if source is not None and source not in SOURCE_NAMES:
        raise ReferenceError(f"No reference source {source!r}. Sources: {', '.join(SOURCE_NAMES)}.")
    limit = max(1, min(MAX_RESULTS, limit))
    db = connect(index)
    try:
        sources = {r["name"]: dict(r) for r in db.execute("SELECT * FROM sources")}
        if source is not None and source not in sources:
            raise ReferenceError(
                f"The reference pack has no {source} yet. "
                f"Built: {', '.join(sorted(sources)) or 'nothing'}."
            )
        where = "chunks MATCH ?" + (" AND source = ?" if source else "")
        sql = (
            "SELECT rowid, title, text, source, path, line FROM chunks "
            f"WHERE {where} ORDER BY bm25(chunks, 6.0, 4.0, 1.0) * "
            "CASE WHEN source IN ('winad', 'notes') THEN 2.5 "
            "WHEN path LIKE '%.md' THEN 1.5 ELSE 1.0 END LIMIT ?"
        )
        rows: list[sqlite3.Row] = []
        seen: set[int] = set()
        for joiner in (" AND ", " OR "):
            if len(rows) >= limit or (joiner == " OR " and len(terms) == 1):
                break
            args: list[Any] = [_fts(terms, joiner)]
            if source:
                args.append(source)
            for row in db.execute(sql, [*args, limit]):
                if row["rowid"] not in seen and len(rows) < limit:
                    seen.add(row["rowid"])
                    rows.append(row)
    except sqlite3.DatabaseError as e:
        raise ReferenceError(f"Can't search the reference index: {e}") from e
    finally:
        db.close()
    per = max(400, RESULT_BUDGET // max(1, len(rows)))
    results = []
    for row in rows:
        meta = sources.get(row["source"], {})
        text = row["text"]
        results.append(
            {
                "source": row["source"],
                "ref": meta.get("ref") or None,
                "path": row["path"],
                "title": row["title"],
                "line": row["line"],
                "link": _url(meta.get("repo") or "", meta.get("commit_sha") or "", row["path"], row["line"]),
                "passage": text if len(text) <= per else text[:per] + " ...",
            }
        )  # fmt: skip
    return {
        "results": results,
        "pack": {
            name: {
                "ref": m["ref"] or None,
                "commit": (m["commit_sha"] or "")[:10] or None,
                "built": time.strftime("%Y-%m-%d", time.gmtime(m["built_at"])),
            }
            for name, m in sorted(sources.items())
        },  # fmt: skip
    }
