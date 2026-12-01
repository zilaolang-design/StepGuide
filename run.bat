@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [StepGuide] Creating venv...
    python -m venv .venv || goto :err
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
)

rem ---- Python version guard ------------------------------------------------
rem Python 3.14 (alpha/preview) crashes with an access violation on
rem "import PySide6.QtWidgets" (verified 2026-11-14). The window never shows
rem and nothing is printed. Check it here and say so, instead of failing
rem silently on double-click.
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info[:2] < (3,14)" >nul 2>&1
if errorlevel 1 (
    echo [StepGuide] The .venv uses Python 3.14+, where PySide6 crashes on start.
    echo [StepGuide] Install Python 3.13 and rebuild the venv, e.g.:
    echo     rmdir /s /q .venv
    echo     "C://Path//To//Python313//python.exe" -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -c "import PySide6.QtWidgets" >nul 2>&1
if errorlevel 1 (
    echo [StepGuide] PySide6 import failed. Delete the .venv folder and retry.
    pause
    exit /b 1
)

echo [StepGuide] Checking dependencies...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [StepGuide] Retry with domestic mirror...
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com || goto :err
)

rem Optional: offline Chinese speech engine used by voice-to-text. Failure is non-fatal.
".venv\Scripts\python.exe" -c "import vosk" >nul 2>&1
if errorlevel 1 (
    echo [StepGuide] Installing optional speech engine ^(vosk^)...
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check vosk -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com
)

start "" ".venv\Scripts\pythonw.exe" "main.py"
exit /b 0

:err
echo.
echo Setup failed. Install Python 3.9+ with "Add Python to PATH", or run:
echo     .venv\Scripts\pip install -r requirements.txt
pause
exit /b 1
