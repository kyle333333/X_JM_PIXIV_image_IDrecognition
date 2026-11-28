@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
call "%~dp0install.bat"
if errorlevel 1 (
    echo Setup failed. Install Python 3.10+ and retry.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" main.py --mode pixiv %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %RC%
