"""winad command line."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from winad import __version__
from winad.cdp.connection import Recorder, connect
from winad.core.classifier import Classifier
from winad.launcher import (
    LaunchError,
    check_port_owner,
    close_processes,
    ensure_port_free,
    find_processes,
    launch,
    resolve_exe,
    wait_for_devtools,
)
from winad.paths import data_dir
from winad.probe import Probe, new_run_dir, print_verdict, write_summary
from winad.profiles import load_profile

if TYPE_CHECKING:
    from winad.storage.db import Store

app = typer.Typer(no_args_is_help=True, add_completion=False, help="WinAd ad-traffic monitor.")


class RichOutput:
    """Timestamped, colour-coded lines. Uses Text objects so URLs with [brackets] print safely."""

    def __init__(self, console: Console, t0: float):
        self.console = console
        self.t0 = t0

    def line(self, tag: str, label: str, message: str, style: str = "") -> None:
        elapsed = time.monotonic() - self.t0
        text = Text(f"{elapsed:7.1f}s {tag:<4} {label} {message}", style=style)
        self.console.print(text, no_wrap=True, overflow="ellipsis")

    def text(self, message: str, style: str = "") -> None:
        self.console.print(Text(message, style=style))


@app.command()
def version() -> None:
    """Print the WinAd version."""
    typer.echo(__version__)


@app.command()
def probe(
    profile: Annotated[
        str, typer.Argument(help="Profile name (e.g. medal) or path to a .yaml")
    ] = "medal",
    port: Annotated[int, typer.Option(help="Remote debugging port to open")] = 9222,
    duration: Annotated[float, typer.Option(help="Seconds to run; 0 = until Ctrl+C")] = 0,
    no_launch: Annotated[
        bool, typer.Option("--no-launch", help="Attach to an app already running with the port")
    ] = False,
    exe: Annotated[Path | None, typer.Option(help="Override the app executable path")] = None,
    detect_every: Annotated[float, typer.Option(help="Seconds between library checks")] = 20,
    all_console: Annotated[
        bool, typer.Option("--all-console", help="Print every console message")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print responses and navigations")
    ] = False,
    close_after: Annotated[
        bool, typer.Option("--close-after", help="Close the app when the probe ends")
    ] = False,
    debug: Annotated[bool, typer.Option(help="Debug logging to stderr")] = False,
) -> None:
    """Phase 0: launch the app with DevTools on, attach everywhere, and report what ad traffic is visible."""
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    console = Console(highlight=False)
    out = RichOutput(console, time.monotonic())
    try:
        asyncio.run(
            _run_probe(
                out=out,
                profile_name=profile,
                port=port,
                duration=duration,
                launch_app=not no_launch,
                exe_override=exe,
                detect_every=detect_every,
                all_console=all_console,
                verbose=verbose,
                close_after=close_after,
            )
        )
    except LaunchError as exc:
        out.text(f"\n{exc}", "bold red")
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        # A second Ctrl+C while the summary was being written.
        raise typer.Exit(code=130) from None


async def _run_probe(
    *,
    out: RichOutput,
    profile_name: str,
    port: int,
    duration: float,
    launch_app: bool,
    exe_override: Path | None,
    detect_every: float,
    all_console: bool,
    verbose: bool,
    close_after: bool,
) -> None:
    prof = load_profile(profile_name)
    classifier = Classifier.load_default()
    proc = None
    exe: Path | None = None
    launched_at = time.time()

    if launch_app:
        exe = exe_override or resolve_exe(prof)
        out.text(f"{prof.display_name} executable: {exe}", "bold")
        running = find_processes(prof.close_first)
        if running:
            names = ", ".join(sorted({f"{p.info['name']} ({p.info['pid']})" for p in running}))
            out.text(f"Closing running processes: {names}")
            await asyncio.to_thread(close_processes, prof.close_first)
        await ensure_port_free(port)
        out.text(f"Launching with --remote-debugging-port={port} ...")
        launched_at = time.time()
        proc = launch(exe, port, prof.launch_args)

    out.text(f"Waiting for DevTools on 127.0.0.1:{port} ...")
    info = await wait_for_devtools(port, 60.0, proc)
    if exe is not None:
        await asyncio.to_thread(check_port_owner, port, exe, launched_at)
    out.text(f"Connected: {info.get('Browser')}", "bold green")

    run_dir = new_run_dir(data_dir())
    recorder = Recorder(run_dir / "cdp.jsonl")
    conn = await connect(info["webSocketDebuggerUrl"], recorder)
    prober = Probe(conn, classifier, out, verbose=verbose, all_console=all_console)
    prober.register()
    detector: asyncio.Task[Any] | None = None

    with write_summary(run_dir) as summary:
        try:
            await prober.start()
            if detect_every > 0:
                detector = asyncio.create_task(prober.detect_periodically(detect_every))
            out.text("Watching. Use the app normally; press Ctrl+C to stop.\n", "bold")
            waits: list[asyncio.Task[Any]] = [asyncio.create_task(conn.closed.wait())]
            if duration > 0:
                waits.append(asyncio.create_task(asyncio.sleep(duration)))
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in waits:
                    task.cancel()
        except asyncio.CancelledError:
            # Ctrl+C: asyncio cancels us. Clear the cancellation so we can still write the summary.
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
            out.text("\nStopping ...", "bold")
        finally:
            if detector is not None:
                detector.cancel()
            if conn.closed.is_set():
                out.text("The app closed the DevTools connection.", "yellow")
            else:
                await prober.detect_all(print_changes=True)
            summary.update(prober.summary(info))
            await conn.close()
            recorder.close()

    print_verdict(out, summary, run_dir)
    if close_after:
        await asyncio.to_thread(close_processes, prof.close_first)
        out.text(f"Closed {prof.display_name}.")
    else:
        out.text(
            f"\n{prof.display_name} is still running with the debug port open. "
            "Restart it normally when you're done testing."
        )


# -- Phase 1: capture into the store ------------------------------------------------------

DbOption = Annotated[
    Path | None, typer.Option("--db", help="Database file (default: WinAd data folder)")
]


def _db_path(db: Path | None) -> Path:
    return db or data_dir() / "winad.db"


def _setup_logging(debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


@app.command()
def capture(
    profile: Annotated[
        str, typer.Argument(help="Profile name (e.g. medal) or path to a .yaml")
    ] = "medal",
    label: Annotated[
        str | None, typer.Option(help="A name for this session, e.g. 'bidder-test'")
    ] = None,
    duration: Annotated[float, typer.Option(help="Seconds to capture; 0 = until Ctrl+C")] = 0,
    record: Annotated[
        bool,
        typer.Option("--record", help="Also save raw CDP messages (~7 MB/min) for `winad verify`"),
    ] = False,
    full: Annotated[
        bool,
        typer.Option(
            "--full",
            help="Also save bodies outside ad traffic, as DevTools shows them. Holds private"
            " content (chats, account data) and makes sessions much larger",
        ),
    ] = False,
    on_exit: Annotated[
        str | None,
        typer.Option(help="When the app exits mid-capture: relaunch or stop (default: profile's)"),
    ] = None,
    port: Annotated[int, typer.Option(help="Remote debugging port to open")] = 9222,
    no_launch: Annotated[
        bool, typer.Option("--no-launch", help="Attach to an app already running with the port")
    ] = False,
    exe: Annotated[Path | None, typer.Option(help="Override the app executable path")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Print every request")] = False,
    db: DbOption = None,
    keep_days: Annotated[
        int, typer.Option(help="First delete unlabelled sessions older than this (0: keep all)")
    ] = 14,
    leave_app_running: Annotated[
        bool,
        typer.Option(
            "--leave-app-running",
            help="Don't quit the app when you stop with Ctrl+C or the duration ends",
        ),
    ] = False,
    debug: Annotated[bool, typer.Option(help="Debug logging to stderr")] = False,
    review: Annotated[
        str,
        typer.Option(
            help="Open the results in `winad ui` when done: ask (only in a terminal), yes, or no"
        ),
    ] = "ask",
) -> None:
    """Capture the app's traffic, console and bodies into the database until stopped.

    Press Ctrl+C to stop: the session is saved and analysed, and the app is closed (if WinAd
    launched it). Closing the app's window doesn't stop a capture; Medal keeps running in the tray.
    Then WinAd asks whether to open the results in your browser (see --review).
    """
    from winad.capture.session import CaptureSession, LiveApp
    from winad.storage.db import Store

    if on_exit is not None and on_exit not in ("relaunch", "stop"):
        raise typer.BadParameter("--on-exit must be 'relaunch' or 'stop'")
    if review not in ("ask", "yes", "no"):
        raise typer.BadParameter("--review must be 'ask', 'yes' or 'no'")
    _setup_logging(debug)
    console = Console(highlight=False)
    out = RichOutput(console, time.monotonic())
    if keep_days > 0:
        store = Store(_db_path(db))
        old = store.prunable(keep_days * 86400)
        store.close()
        if old:
            n, files = _delete_sessions(_db_path(db), old, keep_recordings=False)
            out.text(
                f"Pruned {n} unlabelled session(s) older than {keep_days} days ({files} recordings).",
                "dim",
            )
    prof = load_profile(profile)
    session = CaptureSession(
        prof,
        LiveApp(prof, port, launch_app=not no_launch, exe_override=exe, out=out),
        _db_path(db),
        connect=connect,
        label=label,
        duration=duration,
        on_exit=on_exit or prof.on_exit,
        record_dir=data_dir() / "captures" if record else None,
        close_app=not leave_app_running,
        out=out,
        verbose=verbose,
        full=full,
    )
    if full:
        out.text(
            "Full capture: bodies outside ad traffic are saved too. Keep it private.", "yellow"
        )
    try:
        result = asyncio.run(session.run())
    except LaunchError as exc:
        out.text(f"\n{exc}", "bold red")
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        # Ctrl+C: the session task saved the session before asyncio re-raised the interrupt.
        if session.result is None:
            raise typer.Exit(code=130) from None
        result = session.result
    out.text("")
    out.text(f"=== Session {result.session_id} ended: {result.reason} ===", "bold")
    for run in result.runs:
        pauses = run["pauses"]
        out.text(
            f"Run {run['run_id']}: {run['records']} requests, {run['console']} console entries, "
            f"{run['targets']} targets ({run['late_attaches']} attached late), "
            f"pause p95 {pauses.get('p95_ms', '-')} ms; ended: {run['reason']}"
        )
    w = result.writer
    style = "bold red" if w.get("dropped") or w.get("failed") else "bold green"
    out.text(
        f"Stored {w.get('written', 0)} records ({w.get('dropped', 0)} dropped, "
        f"{w.get('failed', 0)} failed) in {_db_path(db)}",
        style,
    )
    counts = _analyse(_db_path(db), result.session_id)
    out.text(f"Analysed: {_describe_counts(counts)}")
    if _wants_review(review):
        out.text("Opening the results in your browser ... (Ctrl+C here when done)")
        ui(session=result.session_id, db=db)
    else:
        out.text(f"Next: winad ui --session {result.session_id}  (or winad check)")


def _wants_review(review: str, interactive: bool | None = None) -> bool:
    """Whether to open `winad ui` after a capture. 'ask' asks only when a person is at a
    terminal; a script, pipe or scheduled run never blocks on the question."""
    if review != "ask":
        return review == "yes"
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        return False
    try:
        return typer.confirm("\nOpen the results in your browser?", default=True)
    except (typer.Abort, KeyboardInterrupt, EOFError):  # Ctrl+C or Ctrl+D at the question
        return False


def _analyse(db_path: Path, session_id: int) -> dict[str, int]:
    from winad.analysis.run import analyse_session
    from winad.profiles import load_profile
    from winad.storage.db import Store

    store = Store(db_path)
    try:
        row = store.db.execute(
            "SELECT profile FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        try:
            ad_pages = load_profile(row["profile"]).ad_pages if row else ()
        except FileNotFoundError:
            ad_pages = ()
        return analyse_session(store, session_id, ad_pages=ad_pages)
    finally:
        store.close()


def _session_status(store: Store, session: int | None) -> tuple[int, bool]:
    """(id, still_open) of the session asked for, or of the newest. Exits 1 with a message when
    there is no such session. "Still open" means no end time: a capture is writing to it, or it
    crashed before it could write one."""
    session_id = store.resolve_session(session)
    if session_id is None:
        typer.echo("No sessions yet.")
        raise typer.Exit(code=1)
    row = store.db.execute("SELECT ended_at FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        typer.echo(f"No session {session_id}. `winad sessions` lists them.", err=True)
        raise typer.Exit(code=1)
    return session_id, row["ended_at"] is None


def _refuse_open_sessions(session_ids: list[int], action: str) -> NoReturn:
    """Stop a command that would write to a session no one has ended. Every insert from a live
    capture fails once its rows are gone, and analysis competes with the capture for the
    database. A capture that crashed leaves the same mark, so say how to go on."""
    many = len(session_ids) > 1
    names = ", ".join(map(str, session_ids))
    typer.echo(
        f"Session{'s' if many else ''} {names} {'have' if many else 'has'} no end time: "
        f"a capture is still writing {'to them' if many else 'to it'}, or it crashed. "
        f"Refusing to {action}. If nothing is capturing, run it again with --force.",
        err=True,
    )
    raise typer.Exit(code=1)


def _open_analysed(db_path: Path, session: int | None) -> tuple[Store, int]:
    """Open the store on a session that has been analysed, running the analysis first for one
    captured before analysis existed. A session that is still capturing is never analysed:
    the analysis writes to it, and it would miss the bids that have not arrived yet."""
    from winad.storage.db import Store

    store = Store(db_path)
    try:
        session_id, still_open = _session_status(store, session)
        analysed = bool(store.parsed(session_id))
    except BaseException:
        store.close()
        raise
    if analysed:
        return store, session_id
    store.close()
    if still_open:
        typer.echo(
            f"Session {session_id} is still capturing and has not been analysed. "
            "Stop the capture and run this again. If the capture crashed, "
            f"run `winad analyse {session_id} --force` first.",
            err=True,
        )
        raise typer.Exit(code=1)
    _analyse(db_path, session_id)
    return Store(db_path), session_id


def _describe_counts(counts: dict[str, int]) -> str:
    labels = {
        "bid_request": "bid requests",
        "bid_response": "bid responses",
        "bid_unparsed": "bid responses not read (no body, or not JSON)",
        "gam_request": "GAM requests",
        "vast": "VAST responses",
        "reclassified": "re-labelled by current rules",
        "ad_event_vendors": "hook events re-mapped to a vendor",
        "ad_context_marked": "marked as ad page traffic",
    }
    parts = [f"{counts[k]} {label}" for k, label in labels.items() if counts.get(k)]
    return ", ".join(parts) or "nothing to parse"


def _since(value: str | None) -> float | None:
    if not value:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd]?)", value.strip())
    if not match:
        raise typer.BadParameter("use a duration like 30s, 10m, 2h or 1d")
    amount, unit = float(match.group(1)), match.group(2) or "s"
    return time.time() - amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def _when(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%d %b %H:%M:%S") if ts else "-"


sessions_app = typer.Typer(help="List capture sessions (default) or delete them.")
app.add_typer(sessions_app, name="sessions")


@sessions_app.callback(invoke_without_command=True)
def sessions(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option(help="How many to list")] = 20,
    db: DbOption = None,
) -> None:
    """List capture sessions, newest first."""
    from winad.storage.db import Store

    if ctx.invoked_subcommand is not None:
        return

    from winad.analysis.sites import sites_by_session

    store = Store(_db_path(db))
    sites = sites_by_session(store.db)
    table = Table(
        "id", "started", "minutes", "profile", "label", "sites", "runs", "requests", "ad",
        "errors", "ended",
    )  # fmt: skip
    for row in store.sessions(limit):
        minutes = (
            f"{(row['ended_at'] - row['started_at']) / 60:.1f}" if row["ended_at"] else "running"
        )
        # Table cells given as str are Rich markup, and a label may hold "[...]": escape it.
        table.add_row(
            str(row["id"]), _when(row["started_at"]), minutes, escape(row["profile"]),
            escape(row["label"] or ""),
            escape(_sites_cell([v["host"] for v in sites.get(row["id"], [])])), str(row["runs"]),
            str(row["requests"]), str(row["ad_requests"]), str(row["console_errors"]),
            escape(row["end_reason"] or ""),
        )  # fmt: skip
    Console().print(table)
    store.close()


def _sites_cell(hosts: list[str], limit: int = 3) -> str:
    """ "medal.tv, x.com +2": the first sites visited, in order."""
    more = len(hosts) - limit
    return ", ".join(hosts[:limit]) + (f" +{more}" if more > 0 else "")


def _delete_sessions(db_path: Path, ids: list[int], keep_recordings: bool) -> tuple[int, int]:
    """Delete sessions; their raw recordings too (only files under WinAd's captures folder).
    Returns (sessions deleted, recording files deleted)."""
    from winad.storage.db import Store

    captures = (data_dir() / "captures").resolve()
    store = Store(db_path)
    files = 0
    try:
        for session_id in ids:
            for path in store.delete_session(session_id):
                target = Path(path).resolve()
                if keep_recordings or not target.is_relative_to(captures) or not target.exists():
                    continue
                target.unlink()
                files += 1
    finally:
        store.close()
    return len(ids), files


@sessions_app.command("delete")
def sessions_delete(
    ids: Annotated[list[int], typer.Argument(help="Session ids to delete")],
    keep_recordings: Annotated[
        bool, typer.Option(help="Keep the raw cdp.jsonl recordings on disk")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation")] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Also delete sessions with no end time (a capture that crashed). Never use it"
            " on a session that is still capturing",
        ),
    ] = False,
    db: DbOption = None,
) -> None:
    """Delete sessions and everything captured in them (and their raw recordings)."""
    from winad.storage.db import Store

    store = Store(_db_path(db))
    try:
        states = {
            i: store.db.execute("SELECT ended_at FROM sessions WHERE id = ?", (i,)).fetchone()
            for i in ids
        }
    finally:
        store.close()
    missing = [i for i, row in states.items() if row is None]
    if missing:
        typer.echo(
            f"No session {', '.join(map(str, missing))}. `winad sessions` lists them.", err=True
        )
        raise typer.Exit(code=1)
    still_open = [i for i, row in states.items() if row["ended_at"] is None]
    if still_open and not force:
        _refuse_open_sessions(still_open, "delete")
    if not yes and not typer.confirm(f"Delete session(s) {', '.join(map(str, ids))} permanently?"):
        raise typer.Exit(code=1)
    n, files = _delete_sessions(_db_path(db), ids, keep_recordings)
    typer.echo(f"Deleted {n} session(s) and {files} recording file(s).")


@app.command()
def prune(
    older_than: Annotated[
        str, typer.Option(help="Delete sessions that started longer ago than this")
    ] = "14d",
    include_labelled: Annotated[
        bool, typer.Option(help="Also delete sessions that have a label")
    ] = False,
    vacuum: Annotated[bool, typer.Option(help="Then shrink the database file")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation")] = False,
    db: DbOption = None,
) -> None:
    """Delete old sessions (labelled ones are kept unless --include-labelled)."""
    from winad.storage.db import Store

    cutoff = _since(older_than)
    assert cutoff is not None
    store = Store(_db_path(db))
    ids = store.prunable(time.time() - cutoff, keep_labelled=not include_labelled)
    store.close()
    if not ids:
        typer.echo("Nothing to prune.")
    else:
        if not yes and not typer.confirm(
            f"Delete {len(ids)} session(s): {', '.join(map(str, ids))}?"
        ):
            raise typer.Exit(code=1)
        n, files = _delete_sessions(_db_path(db), ids, keep_recordings=False)
        typer.echo(f"Deleted {n} session(s) and {files} recording file(s).")
    if vacuum:
        store = Store(_db_path(db))
        store.vacuum()
        store.close()
        typer.echo("Database compacted.")


@app.command()
def har(
    output: Annotated[Path, typer.Option("--output", "-o", help="HAR file to write")],
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    vendor: Annotated[str | None, typer.Option(help="Only this vendor (part of the name)")] = None,
    category: Annotated[str | None, typer.Option(help="Only this category")] = None,
    since: Annotated[str | None, typer.Option(help="Only the last 30s, 10m, 2h ...")] = None,
    include_all: Annotated[
        bool, typer.Option("--all", help="Every request, not just ad traffic")
    ] = False,
    db: DbOption = None,
) -> None:
    """Export a session as HAR 1.2 (opens in Chrome/Edge DevTools, Charles, Fiddler)."""
    import json

    from winad.export.har import build_har
    from winad.storage.db import Store

    store = Store(_db_path(db))
    session_id = store.resolve_session(session)
    if session_id is None:
        typer.echo("No sessions yet.")
        raise typer.Exit(code=1)
    data = build_har(
        store, session_id, vendor=vendor, category=category, since=_since(since),
        include_all=include_all,
    )  # fmt: skip
    store.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    typer.echo(f"Wrote {len(data['log']['entries'])} entries from session {session_id} to {output}")


@app.command()
def tail(
    vendor: Annotated[str | None, typer.Option(help="Only this vendor (part of the name)")] = None,
    category: Annotated[str | None, typer.Option(help="Only this category")] = None,
    include_all: Annotated[
        bool, typer.Option("--all", help="Every request, not just ad traffic")
    ] = False,
    db: DbOption = None,
) -> None:
    """Follow a running capture from another terminal: ad requests and Prebid/GPT events."""
    from winad.cli.tail import follow
    from winad.storage.db import Store

    store = Store(_db_path(db))
    try:
        follow(
            store,
            Console(highlight=False),
            vendor=vendor,
            category=category,
            ads_only=not include_all,
        )
    except KeyboardInterrupt:
        pass
    finally:
        store.close()


@app.command()
def requests(
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    vendor: Annotated[str | None, typer.Option(help="Vendor name contains this")] = None,
    category: Annotated[
        str | None, typer.Option(help="ad_server, ssp, prebid_server, video, identity, ...")
    ] = None,
    host: Annotated[str | None, typer.Option(help="Host contains this")] = None,
    status: Annotated[int | None, typer.Option(help="HTTP status")] = None,
    since: Annotated[str | None, typer.Option(help="Only the last 30s / 10m / 2h / 1d")] = None,
    ads: Annotated[bool, typer.Option("--ads", help="Ad traffic only")] = False,
    limit: Annotated[int, typer.Option(help="Rows to show")] = 50,
    db: DbOption = None,
) -> None:
    """List stored requests, newest first."""
    from winad.storage.db import Store

    store = Store(_db_path(db))
    session = session if session is not None else store.latest_session_id()
    rows = store.requests(
        session_id=session, vendor=vendor, category=category, host=host, status=status,
        since=_since(since), ads_only=ads, limit=limit,
    )  # fmt: skip
    table = Table(
        "time", "status", "method", "vendor", "KB", "ms", "body", "url", title=f"Session {session}"
    )
    for row in rows:
        status_text = str(row["status"] or row["outcome"] or "")
        kb = f"{row['encoded_data_length'] / 1024:.1f}" if row["encoded_data_length"] else ""
        ms = f"{row['duration_ms']:.0f}" if row["duration_ms"] is not None else ""
        table.add_row(
            _when(row["wall_time"]), escape(status_text), escape(row["method"] or ""),
            escape(row["vendor"] or ""), kb, ms, "yes" if row["bodies"] else "",
            Text(row["url"][:120]),
        )  # fmt: skip
    Console().print(table)
    store.close()


@app.command()
def replay(
    recording: Annotated[Path, typer.Argument(help="A cdp.jsonl (or .jsonl.gz) recording")],
    label: Annotated[str | None, typer.Option(help="Session label (default: file name)")] = None,
    profile: Annotated[
        str, typer.Option(help="App profile the recording came from (for its ad pages)")
    ] = "medal",
    db: DbOption = None,
) -> None:
    """Run a recording through the capture pipeline into the database, then verify it."""
    from winad.capture.offline import replay_recording, verify_run
    from winad.profiles import load_profile
    from winad.storage.db import Store

    ad_pages = load_profile(profile).ad_pages
    session_id, run_id, stats = asyncio.run(
        replay_recording(recording, _db_path(db), label=label, ad_pages=ad_pages, profile=profile)
    )
    typer.echo(
        f"Replayed into session {session_id} (run {run_id}): "
        f"{stats['records']} requests, {stats['console']} console entries"
    )
    store = Store(_db_path(db))
    ok = _print_checks(verify_run(store, run_id, recording))
    store.close()
    typer.echo(f"Analysed: {_describe_counts(_analyse(_db_path(db), session_id))}")
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def check(
    target: Annotated[
        str | None,
        typer.Argument(
            help="A vendor or bidder code (ttd, magnite, ...), 'video' or 'ids'; empty for the overview"
        ),
    ] = None,
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON")] = False,
    db: DbOption = None,
) -> None:
    """Is it working? Vendor activity, flags, the video funnel and user IDs for a session."""
    import json

    from winad.analysis import checks
    from winad.cli import checks_view

    store, session_id = _open_analysed(_db_path(db), session)
    data = checks.SessionData.load(store, session_id)
    store.close()
    console = Console(highlight=False)

    if target is None:
        result: Any = checks.overview(data)
        render = checks_view.render_overview
    elif target.lower() == "video":
        result, render = checks.video(data), checks_view.render_video
    elif target.lower() == "ids":
        result, render = checks.ids(data), checks_view.render_ids
    else:
        names = data.classifier.resolve(target)
        if not names:
            typer.echo(
                f"No vendor matches {target!r}. Try part of a name, or a Prebid bidder code."
            )
            raise typer.Exit(code=1)
        if len(names) > 1 and as_json:
            result = [checks.vendor(data, n) for n in names]
        elif len(names) > 1:
            for n in names:
                checks_view.render_vendor(console, checks.vendor(data, n))
                console.print()
            return
        else:
            result = checks.vendor(data, names[0])
        render = checks_view.render_vendor
    if as_json:
        typer.echo(json.dumps(result, indent=2, default=str))
    else:
        render(console, result)


@app.command()
def creatives(
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the creatives to this folder")
    ] = None,
    all_images: Annotated[
        bool, typer.Option("--all", help="Include icons and logos under 50 px")
    ] = False,
    db: DbOption = None,
) -> None:
    """The ads a session served: image creatives, bid markup (HTML/VAST) and video media."""
    from winad.analysis import creatives as cr
    from winad.storage.db import Store

    store = Store(_db_path(db))
    session_id = store.resolve_session(session)
    if session_id is None:
        typer.echo("No sessions yet.")
        raise typer.Exit(code=1)
    console = Console(highlight=False)
    imgs = cr.images(store, session_id, include_icons=all_images)
    table = Table(title=f"Image creatives, session {session_id}", title_justify="left")
    for col in ("sha", "type", "size", "KB", "seen", "host", "vendor"):
        table.add_column(col, no_wrap=col in ("sha", "host"), overflow="ellipsis", max_width=30)
    for img in imgs[:60]:
        dims = f"{img['width']}x{img['height']}" if img["width"] else "?"
        table.add_row(
            img["sha256"][:8], escape((img["mime_type"] or "?").replace("image/", "")), dims,
            f"{img['size'] / 1024:.1f}", str(img["seen"]),
            escape(img["hosts"][0]) if img["hosts"] else "", escape(", ".join(img["vendors"])) or "-",
        )  # fmt: skip
    console.print(table)
    if len(imgs) > 60:
        console.print(Text(f"... and {len(imgs) - 60} more (use --out to export all)", style="dim"))
    marks = cr.markup(store, session_id)
    if marks:
        mt = Table(title="Creatives inside bids (HTML / VAST markup)", title_justify="left")
        for col in ("kind", "vendor", "bidder's bid", "size", "advertiser", "buyer", "seen"):
            mt.add_column(col, overflow="ellipsis", max_width=28)
        for m in marks[:40]:
            mt.add_row(
                escape(m["kind"]), escape(m["vendor"] or "-"),
                f"{m['price']:g}" if m["price"] is not None else "-", escape(m["size"] or "-"),
                escape(", ".join(m["adomain"][:2])) or "-", escape(", ".join(m["buyers"])) or "-",
                str(m["seen"]),
            )  # fmt: skip
        console.print(mt)
    media = cr.video_media(store, session_id)
    if media:
        played = sum(1 for m in media if m["requested"])
        console.print(Text(f"Video media files in VAST: {len(media)} ({played} requested)"))
    videos = cr.ad_videos(store, session_id)
    if videos:
        console.print(Text(f"Ad videos loaded: {len(videos)} (open a link to watch)"))
        for v in videos:
            name = v["title"] or v["advertiser"] or v["vendor"] or v["host"]
            console.print(Text(f"  {name} {v['duration'] or ''}".rstrip()))
            console.print(Text(f"    {v['url']}", style="dim"), soft_wrap=True)
    if out is not None:
        counts = cr.export(store, session_id, out, include_icons=all_images)
        console.print(Text(
            f"Wrote {counts['images']} images and {counts['markup']} markup files to {out} "
            "(markup as .txt: opening ad HTML would fire its tracking)", style="green",
        ))  # fmt: skip
    store.close()


@app.command()
def report(
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="HTML file (default: WinAd's reports folder)"),
    ] = None,
    db: DbOption = None,
) -> None:
    """Write a self-contained HTML report of a session (checks, video, IDs, creatives)."""
    from winad.export.report import build_report

    store, session_id = _open_analysed(_db_path(db), session)
    html = build_report(store, session_id)
    store.close()
    path = output or data_dir() / "reports" / f"session-{session_id}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    typer.echo(f"Wrote {path} (contains captured data; keep it local)")


@app.command()
def analyse(
    session: Annotated[int | None, typer.Argument(help="Session id (default: the latest)")] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Analyse a session with no end time (a capture that crashed). Never use it on"
            " a session that is still capturing",
        ),
    ] = False,
    db: DbOption = None,
) -> None:
    """Re-run the parsers (and current vendor rules) over a stored session."""
    from winad.storage.db import Store

    store = Store(_db_path(db))
    try:
        session_id, still_open = _session_status(store, session)
    finally:
        store.close()
    if still_open and not force:
        _refuse_open_sessions([session_id], "analyse")
    typer.echo(f"Session {session_id}: {_describe_counts(_analyse(_db_path(db), session_id))}")


@app.command()
def verify(
    session: Annotated[int | None, typer.Argument(help="Session id (default: the latest)")] = None,
    db: DbOption = None,
) -> None:
    """Check a session's stored counts against its raw recordings (captured with --record)."""
    from winad.capture.offline import verify_run
    from winad.storage.db import Store

    store = Store(_db_path(db))
    session = session if session is not None else store.latest_session_id()
    ok = True
    checked = 0
    for run in store.runs(session or 0):
        path = Path(run["record_path"]) if run["record_path"] else None
        if path is None or not path.exists():
            typer.echo(f"Run {run['id']}: no recording (capture with --record to verify)")
            continue
        typer.echo(f"Run {run['id']}: {path}")
        ok = _print_checks(verify_run(store, run["id"], path)) and ok
        checked += 1
    store.close()
    if not checked or not ok:
        raise typer.Exit(code=1)


enrich_app = typer.Typer(
    help="Optional: fetch outside reference data to compare with sessions (never during capture)."
)
app.add_typer(enrich_app, name="enrich")


@enrich_app.callback(invoke_without_command=True)
def enrich(
    ctx: typer.Context,
    source: Annotated[
        list[str] | None, typer.Option("--source", "-s", help="Only this source")
    ] = None,
    session: Annotated[
        int | None, typer.Option(help="Session whose declared domains to use (default: latest)")
    ] = None,
    db: DbOption = None,
) -> None:
    """Fetch reference snapshots into enrichment.db: the publisher's ads.txt (for the domains
    the session's bid requests declare) and any sources in enrichment.yaml."""
    if ctx.invoked_subcommand is not None:
        return
    # The only import of winad.enrich outside that package, and lazy: no other command loads it.
    from winad.enrich.cli import run_fetch

    raise typer.Exit(
        code=run_fetch(Console(), only=source, session=session, store_path=_db_path(db))
    )


@enrich_app.command("compare")
def enrich_compare(
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    db: DbOption = None,
) -> None:
    """Reference values beside what a session observed (ads.txt: sellers called but not
    authorised, DIRECT sellers never seen, likely SSPs among unclassified hosts)."""
    from winad.enrich.cli import run_compare

    raise typer.Exit(code=run_compare(Console(), session=session, store_path=_db_path(db)))


@enrich_app.command("map")
def enrich_map(
    source: Annotated[str, typer.Argument(help="Configured source name, e.g. aditude")],
    stub: Annotated[
        bool, typer.Option(help="Add unmapped values to the mapping file as empty entries")
    ] = False,
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    db: DbOption = None,
) -> None:
    """How a source's names resolve to WinAd vendors, with mapping coverage."""
    from winad.enrich.cli import run_map

    raise typer.Exit(
        code=run_map(Console(), source, stub=stub, session=session, store_path=_db_path(db))
    )


# -- Advisor (A0): ask questions in plain language ---------------------------------------


ProviderOption = Annotated[
    str | None,
    typer.Option(
        "--provider", help="local, anthropic or openai (default: advisor.yaml, else local)"
    ),
]
ModelOption = Annotated[
    str | None, typer.Option("--model", help="Model id (default: advisor.yaml)")
]


def _advisor_config(provider: str | None, model: str | None) -> Any:
    from winad.advisor.config import AdvisorConfigError, load_config

    try:
        return load_config().with_overrides(provider, model)
    except AdvisorConfigError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=2) from e


@app.command()
def ask(
    question: Annotated[str, typer.Argument(help="Your question, in quotes")],
    session: Annotated[int | None, typer.Option(help="Session id (default: the latest)")] = None,
    provider: ProviderOption = None,
    model: ModelOption = None,
    tools: Annotated[
        bool, typer.Option("--tools/--no-tools", help="Let the model look things up (default on)")
    ] = True,
    max_steps: Annotated[
        int, typer.Option(help="Most model calls for one question", min=1, max=20)
    ] = 8,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show what would be sent, and send nothing"),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option(
            "--json",
            help="With --dry-run: print the full first request (instructions, message, tools)",
        ),
    ] = False,
    db: DbOption = None,
) -> None:
    """Ask the Advisor a question about a stored session. Tool results are redacted first."""
    import json

    from winad.advisor import ask as advisor_ask
    from winad.advisor import loop
    from winad.advisor.config import LOCAL
    from winad.advisor.providers import ProviderError, build, is_loopback_url
    from winad.advisor.redact import ResultRedactor
    from winad.advisor.tools import ToolContext, schemas

    if as_json and not dry_run:
        typer.echo("--json only works with --dry-run.", err=True)
        raise typer.Exit(code=2)
    cfg = _advisor_config(provider, model)
    try:
        conn = advisor_ask.connect_ro(_db_path(db))
    except advisor_ask.SessionNotFound as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    with contextlib.closing(conn):
        try:
            session_id = advisor_ask.resolve_session(conn, session)
        except advisor_ask.SessionNotFound as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
        if not question.strip():
            typer.echo("Ask a question.", err=True)
            raise typer.Exit(code=2)
        target = (
            f"{cfg.provider} ({cfg.effective_base_url}, model {cfg.effective_model or 'not set'})"
        )
        on_lan = cfg.provider == LOCAL and not is_loopback_url(cfg.effective_base_url)
        if dry_run:
            context = ResultRedactor()(advisor_ask.session_context(conn, session_id))
            prompt = advisor_ask.build_prompt(question, context)
            system = loop.SYSTEM_TOOLS if tools else prompt.system
            tool_schemas = schemas() if tools else []
            if as_json:
                first = {
                    "provider": cfg.provider,
                    "base_url": cfg.effective_base_url,
                    "model": cfg.effective_model,
                    "system": system,
                    "messages": prompt.as_dict()["messages"],
                    "tools": tool_schemas,
                }
                typer.echo(json.dumps(first, indent=2, ensure_ascii=False))
            else:
                typer.echo(
                    advisor_ask.describe_dry_run(
                        target=target,
                        local=cfg.provider == LOCAL and not on_lan,
                        lan=on_lan,
                        question=question,
                        context=context,
                        system=system,
                        tool_names=[t["name"] for t in tool_schemas],
                    )  # fmt: skip
                )
            return
        try:
            p = build(cfg)
        except ProviderError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
        if cfg.provider != LOCAL or on_lan:
            typer.echo(
                f"Sending the question, a summary of session {session_id} and redacted tool "
                f"results to {target}.",
                err=True,
            )
        ctx = ToolContext(conn, session_id)

        def show(step: loop.Step) -> None:
            args = json.dumps(step.arguments, ensure_ascii=False) if step.arguments else ""
            mark = "" if step.ok else "  (error)"
            typer.echo(f"  > {step.tool} {args}{mark}", err=True)

        try:
            answer = loop.run(
                p, question, ctx, max_tokens=cfg.max_tokens, max_steps=max_steps,
                use_tools=tools, on_step=show,
            )  # fmt: skip
        except ProviderError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
    try:
        loop.save_history(answer, question, cfg.provider)
    except OSError as e:
        typer.echo(f"(Couldn't save the Advisor history: {e})", err=True)
    if answer.stop == "refused":
        typer.echo(f"{answer.model} declined to answer.", err=True)
        raise typer.Exit(code=1)
    typer.echo(answer.text)
    if answer.stop == "cut_off":
        typer.echo("(The answer was cut off at max_tokens; raise it in advisor.yaml.)", err=True)
    elif answer.stop == "step_limit":
        typer.echo(f"(Stopped after {max_steps} steps.)", err=True)


advisor_app = typer.Typer(help="Set up and test the Advisor's model provider.")
app.add_typer(advisor_app, name="advisor")


@advisor_app.command("check")
def advisor_check(provider: ProviderOption = None, model: ModelOption = None) -> None:
    """Check the provider is reachable and its key works, and list its models (no tokens used)."""
    from winad.advisor.providers import ProviderError, build

    cfg = _advisor_config(provider, model)
    try:
        result = build(cfg).check()
    except ProviderError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    typer.echo(f"Provider: {result.provider} ({result.base_url})")
    typer.echo(f"Model: {cfg.effective_model or 'not set'}")
    if result.models:
        typer.echo(f"Models available ({len(result.models)}): {', '.join(result.models)}")
    if not result.ok:
        typer.echo(f"Not working: {result.error}", err=True)
        raise typer.Exit(code=1)
    typer.echo("OK")


history_app = typer.Typer(
    help="Past Advisor questions: list them, rate the answers, export the good ones.",
    invoke_without_command=True,
)
advisor_app.add_typer(history_app, name="history")


def _history_record(ref: str) -> tuple[Any, dict]:
    from winad.advisor import history

    try:
        return history, history.find(history.load(), ref)
    except history.HistoryError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e


@history_app.callback()
def advisor_history(
    ctx: typer.Context,
    last: Annotated[int, typer.Option(help="How many to list, newest last", min=1)] = 20,
    rating: Annotated[str | None, typer.Option(help="Only good, bad or unrated exchanges")] = None,
) -> None:
    """List past questions with their ids, ratings and the tools each answer used."""
    import time

    from winad.advisor import history

    if ctx.invoked_subcommand is not None:
        return
    if rating not in (None, "unrated", *history.RATINGS):
        typer.echo("--rating takes good, bad or unrated.", err=True)
        raise typer.Exit(code=2)
    try:
        records, ratings = history.load(), history.load_ratings()
    except history.HistoryError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    if not records:
        typer.echo("No Advisor history yet. `winad ask` writes it.")
        return
    table = Table("#", "id", "when", "rating", "model", "session", "tools", "question")
    rows = []
    for n, r in enumerate(records, 1):
        rated = (ratings.get(r["id"]) or {}).get("rating")
        if rating is not None and (rated or "unrated") != rating:
            continue
        rows.append((n, r, rated))
    for n, r, rated in rows[-last:]:
        steps = r.get("steps") or []
        question = " ".join(str(r.get("question") or "").split())
        table.add_row(
            str(n),
            r["id"],
            time.strftime("%d %b %H:%M", time.localtime(r.get("time") or 0)),
            Text(rated or "-", "green" if rated == "good" else "red" if rated == "bad" else ""),
            str(r.get("model") or r.get("provider") or "-"),
            str(r.get("session") or "-"),
            str(len(steps)),
            question[:70] + ("..." if len(question) > 70 else ""),
        )
    Console().print(table)
    good = sum(1 for v in ratings.values() if v.get("rating") == "good")
    typer.echo(f"{len(records)} exchanges, {good} rated good.")


@history_app.command("show")
def advisor_history_show(
    ref: Annotated[
        str, typer.Argument(help="An id or number from the list, or last for the newest")
    ],
) -> None:
    """One exchange in full: the question, each tool call and the answer."""
    import json

    history, r = _history_record(ref)
    rated = history.load_ratings().get(r["id"]) or {}
    typer.echo(f"{r['id']}  session {r.get('session')}  {r.get('provider')} {r.get('model')}")
    typer.echo(f"Rating: {rated.get('rating') or 'none'}" + (f" ({rated['note']})" if rated.get("note") else ""))  # fmt: skip
    typer.echo(f"\nQuestion: {r.get('question')}\n")
    for step in r.get("steps") or []:
        args = (
            json.dumps(step.get("arguments"), ensure_ascii=False) if step.get("arguments") else ""
        )
        typer.echo(f"  > {step.get('tool')} {args}" + ("" if step.get("ok") else "  (error)"))
    typer.echo(f"\n{r.get('text') or '(no answer)'}")
    if r.get("stop") != "answered":
        typer.echo(f"\n(Ended: {r.get('stop')})")


@history_app.command("rate")
def advisor_history_rate(
    ref: Annotated[
        str, typer.Argument(help="An id or number from the list, or last for the newest")
    ],
    rating: Annotated[str, typer.Argument(help="good, bad, or none to clear it")],
    note: Annotated[str | None, typer.Option(help="Why, in a few words")] = None,
) -> None:
    """Rate an answer. Good ones can be exported as training examples."""
    history, r = _history_record(ref)
    try:
        history.rate(r, None if rating == "none" else rating, note)
    except history.HistoryError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=2) from e
    question = " ".join(str(r.get("question") or "").split())[:60]
    typer.echo(f"{r['id']} rated {rating}: {question}")


@history_app.command("export")
def advisor_history_export(
    out: Annotated[Path, typer.Option("--out", "-o", help="File to write (JSON lines)")],
    rating: Annotated[str, typer.Option(help="Which rating to export")] = "good",
) -> None:
    """Write rated exchanges as training examples (OpenAI chat format with tool calls).

    The file holds what a model was already sent: questions, session summaries and redacted
    tool results. Check it before it leaves this machine.
    """
    from winad.advisor import history

    try:
        written, skipped = history.export(out, rating=rating)
    except history.HistoryError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=2) from e
    typer.echo(f"Wrote {written} examples to {out}.")
    if skipped:
        typer.echo(f"Left out {skipped} with no usable answer (refused, cut off or no payload).")


reference_app = typer.Typer(help="The Advisor's reference pack: Prebid and IAB sources.")
advisor_app.add_typer(reference_app, name="reference")


@reference_app.command("build")
def advisor_reference_build(
    source: Annotated[
        list[str] | None,
        typer.Option("--source", help="Only this source (repeat for more; default: all)"),
    ] = None,
    ref: Annotated[
        list[str] | None,
        typer.Option("--ref", help="A branch or tag for a source, e.g. prebid.js=9.53.0"),
    ] = None,
    for_session: Annotated[
        int | None,
        typer.Option(
            "--for-session",
            help="Index the Prebid.js release this session ran (0 for the latest session)",
        ),
    ] = None,
    db: DbOption = None,
) -> None:
    """Download the Prebid and IAB sources and index them for reference_search.

    Public repositories only; nothing captured is read or sent. Run it again to update.
    """
    from winad.advisor import reference

    refs: dict[str, str] = {}
    for item in ref or []:
        name, sep, value = item.partition("=")
        if not sep or not name or not value:
            typer.echo(f"--ref takes source=ref, e.g. prebid.js=9.53.0 (got {item!r}).", err=True)
            raise typer.Exit(code=2)
        refs[name] = value
    if for_session is not None and "prebid.js" not in refs:
        from winad.advisor import ask as advisor_ask

        try:
            conn = advisor_ask.connect_ro(_db_path(db))
            with contextlib.closing(conn):
                sid = advisor_ask.resolve_session(conn, for_session or None)
                version = reference.session_prebid_version(conn, sid)
        except advisor_ask.SessionNotFound as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
        tag = reference.prebid_ref(version)
        if tag is None:
            typer.echo(
                f"Session {sid} ran Prebid.js {version or '(no version seen)'}, which isn't a "
                "release tag; indexing the default branch instead.",
                err=True,
            )
        else:
            typer.echo(f"Session {sid} ran Prebid.js {version}: indexing tag {tag}.", err=True)
            refs["prebid.js"] = tag
    names = list(source or reference.SOURCE_NAMES)
    for name in refs:
        if name not in names:
            names.append(name)
    try:
        built = reference.build(names, refs, on_source=lambda n: typer.echo(f"  {n} ...", err=True))
    except reference.ReferenceError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    for b in built:
        at = f" at {b.ref} ({b.commit[:10]})" if b.commit else ""
        typer.echo(f"{b.source}: {b.files:,} files, {b.chunks:,} passages{at}")
    typer.echo(f"Index: {reference.index_path()}")
    typer.echo(f"Your own notes go in {reference.notes_dir()} (Markdown or text).")


@reference_app.command("status")
def advisor_reference_status() -> None:
    """What the reference pack holds: each source, its ref and commit, and when it was built."""
    import time

    from winad.advisor import reference

    try:
        rows = reference.status()
    except reference.ReferenceError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    if not rows:
        typer.echo("No reference pack yet. Build it with `winad advisor reference build`.")
        raise typer.Exit(code=1)
    table = Table("source", "ref", "commit", "built", "files", "passages")
    for r in rows:
        table.add_row(
            r["name"],
            r["ref"] or "-",
            (r["commit_sha"] or "")[:10] or "-",
            time.strftime("%Y-%m-%d %H:%M", time.localtime(r["built_at"])),
            f"{r['files']:,}",
            f"{r['chunks']:,}",
        )
    Console().print(table)
    missing = [n for n in reference.SOURCE_NAMES if n not in {r["name"] for r in rows}]
    if missing:
        typer.echo(f"Not built: {', '.join(missing)}")


@reference_app.command("search")
def advisor_reference_search(
    query: Annotated[str, typer.Argument(help="Words to search for, in quotes")],
    source: Annotated[str | None, typer.Option(help="Only this source")] = None,
    limit: Annotated[int, typer.Option(help="Passages to show", min=1, max=10)] = 5,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """Search the reference pack the way the Advisor's reference_search tool does."""
    import json

    from winad.advisor import reference

    try:
        found = reference.search(query, source=source, limit=limit)
    except reference.ReferenceError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1) from e
    if as_json:
        typer.echo(json.dumps(found, indent=2, ensure_ascii=False))
        return
    if not found["results"]:
        typer.echo("Nothing found.")
        return
    for r in found["results"]:
        ref_note = f" @ {r['ref']}" if r["ref"] else ""
        typer.echo(f"[{r['source']}{ref_note}] {r['title']} (line {r['line']})")
        if r["link"]:
            typer.echo(f"  {r['link']}")
        for line in r["passage"].splitlines()[:12]:
            typer.echo(f"    {line}")
        typer.echo("")


def _print_checks(checks: list) -> bool:
    table = Table("check", "recording", "stored", "")
    for c in checks:
        verdict = Text("OK", "green") if c.ok else Text("MISMATCH", "bold red")
        table.add_row(c.name, str(c.expected), str(c.actual), verdict)
    Console().print(table)
    return all(c.ok for c in checks)


def _free_port(host: str, preferred: int) -> int:
    """`preferred` if it can be bound, else the next free one (up to 20 on), else any."""
    import socket

    for port in [*range(preferred, preferred + 20), 0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            # Probe the way uvicorn binds. Without SO_REUSEADDR a port whose last server just
            # stopped still looks taken (its connections sit in TIME_WAIT), and a restarted
            # `winad ui` would move to the next port, out of reach of every open tab. On
            # Windows the flag would let us share a port in use, so it stays off there.
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return int(sock.getsockname()[1])
    raise RuntimeError("no free port")


@app.command()
def ui(
    session: Annotated[
        int | None, typer.Option(help="Session to open (default: the latest)")
    ] = None,
    port: Annotated[int, typer.Option(help="Port (the next free one if taken)")] = 8765,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Print the URL, do not open a browser")
    ] = False,
    listen: Annotated[
        bool,
        typer.Option(
            "--listen", help="Also listen on the LAN (for the Parallels host); token still needed"
        ),
    ] = False,
    db: DbOption = None,
) -> None:
    """Open the WinAd UI: a local web server over the session store, in your browser."""
    import threading
    import webbrowser

    import uvicorn

    from winad.api.app import create_app
    from winad.api.auth import new_token
    from winad.paths import ui_dist_dir
    from winad.storage.db import Store

    db_path = _db_path(db)
    if not db_path.exists():
        typer.echo(f"No WinAd database at {db_path} yet. Run `winad capture` first.")
        raise typer.Exit(code=1)
    store = Store(db_path)  # like every command: brings an older store up to the current schema
    session_id = store.resolve_session(session)
    store.close()
    dist = ui_dist_dir()
    if not (dist / "index.html").is_file():
        typer.echo(
            f"The front end is not built ({dist} is missing). Build it once with:\n"
            "  cd ui && npm ci && npm run build\n"
            "The API still runs."
        )
    host = "0.0.0.0" if listen else "127.0.0.1"
    port = _free_port(host, port)
    token = new_token()
    url = f"http://127.0.0.1:{port}/?token={token}#/s/{session_id or 'latest'}/brief"
    typer.echo(f"WinAd UI: {url}")
    if listen:
        typer.echo(
            f"Listening on all interfaces, port {port}: use this machine's IP with the same token."
        )
    typer.echo("Ctrl+C to stop.")
    if not no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    # The Live screen's SSE stream never ends on its own while a session is live: without a
    # grace timeout, Ctrl+C would wait for the browser tab to close.
    uvicorn.run(
        create_app(db_path, token, ui_dist=dist),
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    app()
