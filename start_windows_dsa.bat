@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Virtual environment not found. Running first-time setup...
    powershell -ExecutionPolicy Bypass -File "%~dp0scripts\setup_windows_antigravity.ps1" -RegisterMcp
    if errorlevel 1 (
        echo [ERROR] Setup failed. Please check the output above.
        pause
        exit /b 1
    )
)

echo ============================================================
echo   Starting daily_stock_analysis x Core 1.2 WebUI
echo   URL: http://127.0.0.1:8000
echo   Press Ctrl+C in this window to stop the server.
echo ============================================================

start "" cmd /c "timeout /t 4 /nobreak >nul && start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn server:app --host 127.0.0.1 --port 8000
pause
