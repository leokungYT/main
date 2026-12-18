@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title LGR Bot (Rust Full) Launcher
cd /d "%~dp0"

if exist "%~dp0proxy.txt" (
    echo =========================================================
    echo   Found proxy.txt -^> Running DISABLE-ALL-VPN + clear-proxy
    echo =========================================================
    if exist "%~dp0DISABLE-ALL-VPN.bat" call "%~dp0DISABLE-ALL-VPN.bat" --nopause
    if exist "%~dp0clear-proxy.bat" call "%~dp0clear-proxy.bat" --nopause
)

echo [*] Launching lgr_login.exe ...
start "" "%~dp0lgr_login.exe"
endlocal
exit /b 0
