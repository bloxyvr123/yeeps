@echo off
rem TrassEngine: double-click to set up your Yeeps server and build your APK.
setlocal
cd /d "%~dp0"
title TrassEngine
call :findpy || (pause & exit /b 1)
if not exist server\.venv\Scripts\python.exe (
  echo Setting up Python packages ^(first run, a few minutes^)...
  %PY% -m venv server\.venv || (pause & exit /b 1)
)
server\.venv\Scripts\python -c "import fastapi, motor, UnityPy, keystone, capstone" >nul 2>nul || (
  server\.venv\Scripts\python -m pip install --upgrade pip >nul
  server\.venv\Scripts\python -m pip install -r server\requirements.txt -r tools\requirements-buddy-apk.txt || (pause & exit /b 1)
)
server\.venv\Scripts\python tools\wizard.py
exit /b

:findpy
for %%P in ("py -3" python python3) do (
  %%~P -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && (set "PY=%%~P" & exit /b 0)
)
echo TrassEngine needs Python 3.11 or newer.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
echo then double-click TrassEngine.bat again.
start https://www.python.org/downloads/
exit /b 1
