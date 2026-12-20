@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title LGR Bot (Rust Full) Launcher
cd /d "%~dp0"

set "FOUND_PROXY="
for /L %%I in (1,1,99) do (
    if "!FOUND_PROXY!"=="" if exist "%~dp0pc_proxy%%I.txt" set "FOUND_PROXY=pc_proxy%%I.txt"
    if "!FOUND_PROXY!"=="" if exist "%~dp0pc_proxy%%I" set "FOUND_PROXY=pc_proxy%%I"
)
if "!FOUND_PROXY!"=="" if exist "%~dp0proxy.txt" set "FOUND_PROXY=proxy.txt"

if not "!FOUND_PROXY!"=="" (
    echo =========================================================
    echo   Found !FOUND_PROXY! -^> Running DISABLE-ALL-VPN + clear-proxy
    echo =========================================================
    if exist "%~dp0DISABLE-ALL-VPN.bat" call "%~dp0DISABLE-ALL-VPN.bat" --nopause
    if exist "%~dp0clear-proxy.bat" call "%~dp0clear-proxy.bat" --nopause
)

echo [*] Launching lgr_login.exe ...
start "" "%~dp0lgr_login.exe"
endlocal
exit /b 0
