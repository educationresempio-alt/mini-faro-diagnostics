@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 tools\run_validation.py
) else (
  python tools\run_validation.py
)
set "miniResult=%errorlevel%"
pause
exit /b %miniResult%
