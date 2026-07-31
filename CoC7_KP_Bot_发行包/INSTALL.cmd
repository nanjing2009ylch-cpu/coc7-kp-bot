@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  echo [OK] Virtual environment already exists.
  goto install
)

where py >nul 2>nul
if %errorlevel%==0 (
  py -3.11 -m venv .venv
  if errorlevel 1 py -3 -m venv .venv
) else (
  python -m venv .venv
)

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Python 3.11+ was not found. Install Python and enable Add Python to PATH.
  pause
  exit /b 1
)

".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
  echo [ERROR] Python 3.11 or later is required.
  pause
  exit /b 1
)

:install
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r "coc7_kp_bot\requirements.txt"
if errorlevel 1 (
  echo [ERROR] Dependency installation failed.
  pause
  exit /b 1
)

echo.
echo [OK] Installation complete. Run START_WEBUI.cmd to open the control console.
pause
