"""Start a WinAd capture of Medal in a visible window, for the "Medal - WebAds" desktop shortcut.

    uv run --project C:\\dev\\winad python tools\\winad_capture.py

Asks for an optional session label and runs `winad capture medal` in this process. Ctrl+C stops
the capture: the session is saved and analysed, Medal is closed, and `winad ui` opens the
session in the browser (the server runs in this window until it is closed or Ctrl+C is pressed
again). Written in Python rather than as a .cmd file so Ctrl+C never
triggers cmd's "Terminate batch job (Y/N)?" prompt.
"""

from __future__ import annotations

import contextlib
import sys

INTRO = """WinAd capture for Medal

 - Medal will close and relaunch with the debug port.
 - Use Medal as normal. Press Ctrl+C in THIS window to stop: the session is saved
   and analysed, Medal is closed, and the results open in your browser.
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

    if code == 0:
        # Review the results: open the WinAd UI on the session just captured (the latest).
        # The server runs in this window until it is closed or Ctrl+C is pressed again.
        print("\nOpening the results in your browser ... (Ctrl+C or close this window when done)")
        try:
            app(["ui"], standalone_mode=False)
        except KeyboardInterrupt:
            pass
        except SystemExit as e:
            if e.code not in (0, None):
                print("Couldn't start the WinAd UI; the session is saved.")
        except Exception as e:
            print(f"\nCouldn't start the WinAd UI ({type(e).__name__}: {e}); the session is saved.")

    print("\nDone. Later: uv run winad ui   (or winad check / winad report)")
    with contextlib.suppress(KeyboardInterrupt, EOFError):
        input("Press Enter to close this window.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
