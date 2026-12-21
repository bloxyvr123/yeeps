@echo off
rem TrassEngine: start the Yeeps server on this PC (Windows).
rem   start.bat            run the server (keep this window open)
rem   start.bat --tunnel   also get a free https address for players anywhere
rem The first run sets up Python packages and server\.env. For everything else
rem (building the APK, the database, checks) double-click TrassEngine.bat.
setlocal
cd /d "%~dp0server"
call :findpy || (pause & exit /b 1)
if not exist .venv\Scripts\python.exe (
  echo Setting up Python packages ^(first run, a few minutes^)...
  %PY% -m venv .venv || (pause & exit /b 1)
)
.venv\Scripts\python -c "import fastapi, motor, uvicorn" >nul 2>nul || (
  .venv\Scripts\python -m pip install --upgrade pip >nul
  .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
.venv\Scripts\python run.py %*
pause
exit /b

:findpy
rem Python 3.11+ from python.org. The "python" that opens the Microsoft Store does not work.
for %%P in ("py -3" python python3) do (
  %%~P -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && (set "PY=%%~P" & exit /b 0)
)
echo Install Python 3.11 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in the installer, then run this again.
exit /b 1
