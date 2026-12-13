@echo off
chcp 65001 >nul
setlocal
set "SCRIPT=%~dp0scripts\update_plus.ps1"
if not exist "%SCRIPT%" (
    echo [ERROR] 找不到更新脚本: "%SCRIPT%"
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
echo.
if "%RC%"=="0" (
    echo [完成] 按任意键关闭窗口...
) else (
    echo [失败] 更新过程中出现错误（退出码: %RC%），请查看上方日志。
)
pause >nul
exit /b %RC%
