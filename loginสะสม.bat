@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title Auto Update Checker
cd /d "%~dp0"

echo =========================================
echo       Checking for updates...
echo =========================================

if not exist ".git" (
    echo [SKIP] Not a Git repo - skipping update check
    goto start_program
)

git fetch origin main >nul 2>&1

for /f "tokens=*" %%g in ('git rev-list HEAD...origin/main --count') do set "UPDATE_COUNT=%%g"
if "!UPDATE_COUNT!"=="" set "UPDATE_COUNT=0"

if !UPDATE_COUNT! GTR 0 (
    echo [!] New update found on Github!
    if exist _check_update.py (
        python _check_update.py
        if not errorlevel 1 (
            echo [UPDATE] Downloading latest files...
            taskkill /F /IM ws_proxy_bridge.exe >nul 2>&1
            git reset --hard origin/main
            git clean -f
            echo [DONE] Update complete!
        ) else (
            echo [SKIP] Update skipped by user
        )
    ) else (
        echo [UPDATE] auto-pulling latest ^(no _check_update.py^)
        taskkill /F /IM ws_proxy_bridge.exe >nul 2>&1
        git reset --hard origin/main
        git clean -f
        echo [DONE] Update complete!
    )
) else (
    echo [OK] Already up to date!
)

:start_program
set "FOUND_PROXY="
for /L %%I in (1,1,99) do (
    if "!FOUND_PROXY!"=="" (
        if exist "%~dp0pc_proxy%%I.txt" set "FOUND_PROXY=pc_proxy%%I.txt"
    )
    if "!FOUND_PROXY!"=="" (
        if exist "%~dp0pc_proxy%%I" set "FOUND_PROXY=pc_proxy%%I"
    )
)
if "!FOUND_PROXY!"=="" if exist "%~dp0proxy.txt" set "FOUND_PROXY=proxy.txt"

if not "!FOUND_PROXY!"=="" (
    echo.
    echo =========================================
    echo       Found !FOUND_PROXY! -^> Proxy Webshare Mode
    echo =========================================
    echo.
    taskkill /F /IM swap_bot.exe >nul 2>&1
    taskkill /F /IM ws_proxy_bridge.exe >nul 2>&1
    for /f "tokens=1" %%P in ('wmic process where "name='python.exe' or name='pythonw.exe'" get ProcessId^,CommandLine 2^>nul ^| findstr /I "swap_bot.py"') do taskkill /F /PID %%P >nul 2>&1
    set "LGR_NET_MODE=2"
    python login.py --net-mode 2
) else (
    echo.
    echo =========================================
    echo       No proxy.txt / pc_proxy1..99 -^> Launching ExpressVPN + swap_bot.py
    echo =========================================
    echo.
    set "EVPN_EXE="
    set "P1=C:\Program Files (x86)\ExpressVPN\expressvpn-ui\ExpressVPN.exe"
    set "P2=C:\Program Files\ExpressVPN\expressvpn-ui\ExpressVPN.exe"
    set "P3=C:\Program Files (x86)\ExpressVPN\ExpressVPN.exe"
    set "P4=C:\Program Files\ExpressVPN\ExpressVPN.exe"
    if exist "!P1!" set "EVPN_EXE=!P1!"
    if "!EVPN_EXE!"=="" if exist "!P2!" set "EVPN_EXE=!P2!"
    if "!EVPN_EXE!"=="" if exist "!P3!" set "EVPN_EXE=!P3!"
    if "!EVPN_EXE!"=="" if exist "!P4!" set "EVPN_EXE=!P4!"
    if not "!EVPN_EXE!"=="" (
        tasklist /FI "IMAGENAME eq ExpressVPN.exe" 2>nul | find /I "ExpressVPN.exe" >nul
        if !errorlevel! equ 1 (
            echo [*] starting ExpressVPN
            start "" "!EVPN_EXE!"
            echo [*] waiting 8s for ExpressVPN to boot...
            timeout /t 8 /nobreak >nul
        ) else (
            echo [OK] ExpressVPN already running
        )
    )
    set "SWAP_PY=%~dp0swap_bot\swap_bot.py"
    if exist "!SWAP_PY!" (
        wmic process where "name='python.exe' or name='pythonw.exe'" get CommandLine 2>nul | find /I "swap_bot.py" >nul
        if !errorlevel! equ 1 (
            echo [*] starting swap_bot.py
            start "" /D "%~dp0swap_bot" pythonw "!SWAP_PY!"
        ) else (
            echo [OK] swap_bot already running
        )
    )
    set "LGR_NET_MODE=1"
    python login.py --net-mode 1
)
echo.
echo =========================================
echo       python login.py ended / error
echo =========================================
pause
endlocal
