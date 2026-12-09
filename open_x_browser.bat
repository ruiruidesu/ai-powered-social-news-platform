@echo off
rem Opens Edge normally with a dedicated profile for publishing to X.
rem Sign in to X here once; keep this window open while Post Creator runs.
rem The debugging port listens on this computer only (127.0.0.1).
cd /d "%~dp0"
start "" msedge --remote-debugging-port=9333 --user-data-dir="%~dp0state\x_browser_profile" https://x.com/home
