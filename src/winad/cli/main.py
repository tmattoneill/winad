"""winad command line."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.text import Text

from winad import __version__
from winad.cdp.connection import Recorder, connect
from winad.core.classifier import Classifier
from winad.launcher import (
    LaunchError,
    close_processes,
    find_processes,
    launch,
    resolve_exe,
    wait_for_devtools,
)
from winad.paths import data_dir
from winad.probe import Probe, new_run_dir, print_verdict, write_summary
from winad.profiles import load_profile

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

    if launch_app:
        exe = exe_override or resolve_exe(prof)
        out.text(f"{prof.display_name} executable: {exe}", "bold")
        running = find_processes(prof.close_first)
        if running:
            names = ", ".join(sorted({f"{p.info['name']} ({p.info['pid']})" for p in running}))
            out.text(f"Closing running processes: {names}")
            await asyncio.to_thread(close_processes, prof.close_first)
        out.text(f"Launching with --remote-debugging-port={port} ...")
        proc = launch(exe, port, prof.launch_args)

    out.text(f"Waiting for DevTools on 127.0.0.1:{port} ...")
    info = await wait_for_devtools(port, 60.0, proc)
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


if __name__ == "__main__":
    app()
