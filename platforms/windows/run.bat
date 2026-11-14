@echo off
REM NodeHop launcher for Windows (not tested yet)
setlocal
REM The shared code (main.py, filecan\) lives two levels up, at the repo root
cd /d "%~dp0..\.."

if exist ".venv\Scripts\python.exe" goto :start

echo Initializing virtual environment (.venv)...
where uv >nul 2>nul
if errorlevel 1 goto :pip_setup
uv venv .venv || goto :fail
uv pip install --python .venv\Scripts\python.exe -r requirements.txt || goto :fail
goto :start

:pip_setup
py -3 -m venv .venv 2>nul || python -m venv .venv || goto :fail
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :fail

:start
echo Starting NodeHop...
REM python (not pythonw) keeps the console open so errors stay visible while testing
.venv\Scripts\python.exe main.py %*
if errorlevel 1 pause
goto :eof

:fail
echo Setup failed. Is Python 3 installed and on PATH?
pause
exit /b 1
