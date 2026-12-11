@echo off
setlocal
title Agent 2 - Website Intelligence Dashboard
color 0B

echo =====================================================================
echo        Agent 2: Website Intelligence Agent - Web Dashboard
echo =====================================================================
echo.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    color 0E
    echo [NOTICE] Virtual environment was not found.
    echo Running automated setup first...
    echo.
    call "%~dp0setup.bat"
    exit /b
)

set "PYTHONPATH=%~dp0"

echo Launching Agent 2 dashboard at http://127.0.0.1:8000 ...
echo Press Ctrl+C to stop the server.
echo.

start /b "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8000"
call ".venv\Scripts\python.exe" -m app.main dashboard --host 127.0.0.1 --port 8000

if errorlevel 1 (
    color 0C
    echo.
    echo [ERROR] The server exited with an error code.
    pause
)
