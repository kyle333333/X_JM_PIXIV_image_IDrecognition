@echo off
rem Shared bootstrap: only creates the venv on first use. ASCII only on purpose.
chcp 65001 >nul
set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" exit /b 0

echo [first run] creating venv and installing OCR deps, about 200MB, one time only...
python -m venv "%~dp0.venv"
if errorlevel 1 exit /b 1
"%PY%" -m pip install --upgrade pip -q
"%PY%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
