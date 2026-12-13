@echo off
chcp 65001 >nul
setlocal
set "SCRIPT=%~dp0scripts\update_plus.ps1"
if not exist "%SCRIPT%" (
    echo [ERROR] Missing script: "%SCRIPT%"
    pause
    exit /b 1
)
where pwsh >nul 2>nul
if %errorlevel%==0 (
    pwsh -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
)
set "RC=%errorlevel%"
if not "%RC%"=="0" (
    echo.
    echo [FAILED] Update exited with code %RC%.
)
pause >nul
exit /b %RC%
