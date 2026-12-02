@echo off
rem Measure Medal with and without WinAd. Double-click, then leave Medal alone.
uv run --project "%~dp0.." python "%~dp0slowcheck.py" --all %*
pause
