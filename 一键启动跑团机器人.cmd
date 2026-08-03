@echo off
setlocal
cd /d "%~dp0"

powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/health -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 (
  start "CoC7 Keeper Console" http://127.0.0.1:8765
  exit /b 0
)

if exist ".venv\Scripts\python.exe" (
  set "PYTHON=.venv\Scripts\python.exe"
) else (
  where py >nul 2>nul
  if not errorlevel 1 (
    set "PYTHON=py -3.11"
  ) else (
    set "PYTHON=python"
  )
)

%PYTHON% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 or later is required.
  pause
  exit /b 1
)

start "CoC7 Keeper Console" http://127.0.0.1:8765
%PYTHON% -m coc7_kp_bot.webui_server
pause
