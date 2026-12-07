"""Start a WinAd capture in a visible window, for the desktop shortcuts.

    uv run --project C:\\dev\\winad python tools\\winad_capture.py          (Medal - WebAds)
    uv run --project C:\\dev\\winad python tools\\winad_capture.py chrome   (Chrome - WebAds)

Asks for an optional session label and runs `winad capture <profile>` in this process. Ctrl+C
stops the capture: the session is saved and analysed, the app is closed, and `winad ui` opens the
session in the browser (the server runs in this window until it is closed or Ctrl+C is pressed
again). Written in Python rather than as a .cmd file so Ctrl+C never
triggers cmd's "Terminate batch job (Y/N)?" prompt.
"""

from __future__ import annotations

import contextlib
import sys

INTROS = {
    "medal": """WinAd capture for Medal

 - Medal will close and relaunch with the debug port.
 - Use Medal as normal. Press Ctrl+C in THIS window to stop: the session is saved
   and analysed, Medal is closed, and the results open in your browser.
 - Clicking X in Medal only sends it to the tray, and quitting it from the tray makes
   WinAd relaunch it (that's for auto-updates). Use Ctrl+C here instead.
""",
    "chrome": """WinAd capture for Chrome

 - WinAd opens its OWN Chrome window (a separate profile kept in the WinAd folder).
   Your normal Chrome windows are not touched or closed.
 - Browse to the sites you want to check in that window (e.g. medal.tv). Cookies,
   logins and consent choices made there are kept for next time.
 - To stop: press Ctrl+C in THIS window, or close that Chrome window. The session
   is saved and analysed, and the results open in your browser.
""",
}


def main() -> int:
    profile = sys.argv[1] if len(sys.argv) > 1 else "medal"
    name = profile.capitalize()
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(f"WinAd capture: {name} (press Ctrl+C to stop)")
    print(INTROS.get(profile, f"WinAd capture for {name}\n\n - Press Ctrl+C here to stop.\n"))
    try:
        label = input(
            "Session label (Enter for none; unlabelled sessions are pruned after 14 days): "
        ).strip()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; nothing was captured.")
        return 1
    print()

    from winad.cli.main import app

    # --review no: this window opens the UI itself below, without asking.
    args = ["capture", profile, "--review", "no", *(["--label", label] if label else [])]
    code = 0
    try:
        # With standalone_mode=False click returns the exit code of a typer.Exit (a launch
        # error, an early Ctrl+C) instead of raising it, so the return value must be read.
        returned = app(args, standalone_mode=False)
        code = returned if isinstance(returned, int) else 0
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
    else:
        print(f"\nThe capture did not finish (exit code {code}), so the results are not opened.")

    print("\nDone. Later: uv run winad ui   (or winad check / winad report)")
    with contextlib.suppress(KeyboardInterrupt, EOFError):
        input("Press Enter to close this window.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
