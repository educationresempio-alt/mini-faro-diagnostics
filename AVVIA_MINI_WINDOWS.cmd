@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -m mini_diag serve %*
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo Python non trovato. Occorre Python 3.10 o successivo, disponibile con py o python.
    echo Nessun software e stato installato automaticamente.
    pause
    exit /b 1
  )
  python -m mini_diag serve %*
)
set "miniResult=%errorlevel%"
if not "%miniResult%"=="0" (
  echo Avvio non completato. Leggere il messaggio precedente.
  pause
)
exit /b %miniResult%
