@echo off
rem ------------------------------------------------------------
rem  StepGuide Setup launcher (ASCII only, CRLF)
rem  Runs install.ps1 which contains the localized text.
rem ------------------------------------------------------------
setlocal
set "PS1=%~dp0install.ps1"
if not exist "%PS1%" (
    echo [ERROR] install.ps1 not found next to this script.
    pause
    exit /b 1
)
if not exist "%~dp0StepGuide\StepGuide.exe" (
    echo [ERROR] StepGuide folder not found next to this script.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
if errorlevel 1 (
    echo.
    echo [ERROR] Setup failed. See messages above.
    pause
    exit /b 1
)
exit /b 0
