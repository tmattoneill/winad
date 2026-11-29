@echo off
rem Start a WinAd capture of Medal in a visible window. Used by the "Medal - WebAds" desktop
rem shortcut. WinAd closes Medal, relaunches it with --remote-debugging-port and captures until
rem Ctrl+C; the session is analysed when the capture ends.
setlocal
title WinAd capture: Medal (press Ctrl+C here to stop)
cd /d "%~dp0.."

echo WinAd capture for Medal
echo.
echo  - Medal will close and relaunch with the debug port.
echo  - Use Medal as normal. Press Ctrl+C in THIS window to stop: the session is
echo    saved and analysed, and Medal is closed.
echo  - Clicking X in Medal only sends it to the tray, and quitting it from the tray
echo    makes WinAd relaunch it (that's for auto-updates). Use Ctrl+C here instead.
echo  - After Ctrl+C, Windows may ask "Terminate batch job (Y/N)?": answer N to read
echo    the summary.
echo.
set "LABEL="
set /p "LABEL=Session label (Enter for none; unlabelled sessions are pruned after 14 days): "
echo.

if defined LABEL (
    uv run winad capture medal --label "%LABEL%"
) else (
    uv run winad capture medal
)

echo.
echo Capture ended. Next:  uv run winad check    or    uv run winad report
echo (run them from %CD%)
pause
