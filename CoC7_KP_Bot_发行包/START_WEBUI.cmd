@echo off
setlocal
cd /d "%~dp0"
call :load_env "config\ai_kp.env"

if not exist ".venv\Scripts\python.exe" (
  echo [INFO] First-time setup required. Starting installer...
  call INSTALL.cmd
)

if not exist ".venv\Scripts\python.exe" exit /b 1
start "CoC7 Keeper Console" http://127.0.0.1:8765
".venv\Scripts\python.exe" -m coc7_kp_bot.webui_server
goto :eof

:load_env
if not exist "%~1" goto :eof
for /f "usebackq tokens=1,* delims==" %%A in ("%~1") do (
  if not "%%A"=="" if not "%%B"=="" set "%%A=%%B"
)
goto :eof
