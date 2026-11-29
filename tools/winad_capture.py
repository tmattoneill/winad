"""Start a WinAd capture of Medal in a visible window, for the "Medal - WebAds" desktop shortcut.

    uv run --project C:\\dev\\winad python tools\\winad_capture.py

Asks for an optional session label, runs `winad capture medal` in this process, and waits for
Enter at the end so the summary stays readable. Ctrl+C stops the capture: the session is saved
and analysed and Medal is closed. Written in Python rather than as a .cmd file so Ctrl+C never
triggers cmd's "Terminate batch job (Y/N)?" prompt.
"""

from __future__ import annotations

import contextlib
import sys

INTRO = """WinAd capture for Medal

 - Medal will close and relaunch with the debug port.
 - Use Medal as normal. Press Ctrl+C in THIS window to stop: the session is saved
   and analysed, and Medal is closed.
 - Clicking X in Medal only sends it to the tray, and quitting it from the tray makes
   WinAd relaunch it (that's for auto-updates). Use Ctrl+C here instead.
"""


def main() -> int:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW("WinAd capture: Medal (press Ctrl+C here to stop)")
    print(INTRO)
    try:
        label = input(
            "Session label (Enter for none; unlabelled sessions are pruned after 14 days): "
        ).strip()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; nothing was captured.")
        return 1
    print()

    from winad.cli.main import app

    args = ["capture", "medal", *(["--label", label] if label else [])]
    code = 0
    try:
        app(args, standalone_mode=False)
    except KeyboardInterrupt:
        code = 130  # a second Ctrl+C while the session was being saved
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    except Exception as e:  # click/typer errors: show them, keep the window open
        print(f"\n{type(e).__name__}: {e}")
        code = 1

    print("\nCapture ended. Next: uv run winad check   or   uv run winad report")
    with contextlib.suppress(KeyboardInterrupt, EOFError):
        input("Press Enter to close this window.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
