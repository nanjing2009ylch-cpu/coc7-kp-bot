@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [INFO] First-time setup required. Starting installer...
  call INSTALL.cmd
)

if not exist ".venv\Scripts\python.exe" exit /b 1
".venv\Scripts\python.exe" -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" coc7_kp_bot\scripts_smoke_test.py
if errorlevel 1 goto failed
echo.
echo [OK] All checks passed.
pause
exit /b 0

:failed
echo.
echo [ERROR] Check failed. Open the debug configuration page after starting WebUI.
pause
exit /b 1
