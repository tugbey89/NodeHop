@echo off
REM NodeHop launcher for Windows
setlocal
REM The shared code (main.py, nodehop\) lives two levels up, at the repo root
cd /d "%~dp0..\.."

if exist ".venv\Scripts\python.exe" goto :start

echo Initializing virtual environment (.venv)...
where uv >nul 2>nul
if not errorlevel 1 (
    uv venv .venv && uv pip install --python .venv\Scripts\python.exe -r requirements.txt && goto :start
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 (
    python -m venv .venv || goto :fail
    goto :pip_install
)

py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 (
    py -3 -m venv .venv || goto :fail
    goto :pip_install
)

goto :fail

:pip_install
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :fail

:start
if /I "%~1"=="--console" (
    echo Starting NodeHop ^(console mode^)...
    .venv\Scripts\python.exe main.py %2 %3 %4 %5 %6 %7 %8 %9
    if errorlevel 1 pause
    goto :eof
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py %*
    goto :eof
)

.venv\Scripts\python.exe main.py %*
if errorlevel 1 pause
goto :eof

:fail
echo Setup failed. Please install Python 3.10+ from python.org (and tick "Add python.exe to PATH").
pause
exit /b 1
