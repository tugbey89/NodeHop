@echo off
REM NodeHop Local Test SFTP Server Launcher for Windows
setlocal
cd /d "%~dp0..\.."

if exist ".venv\Scripts\python.exe" (
    .venv\Scripts\python.exe test_server.py 2222
) else (
    python test_server.py 2222
)
pause
