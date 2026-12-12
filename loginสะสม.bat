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
            git reset --hard origin/main
            git clean -f
            echo [DONE] Update complete!
        ) else (
            echo [SKIP] Update skipped by user
        )
    ) else (
        echo [UPDATE] auto-pulling latest ^(no _check_update.py^)
        git reset --hard origin/main
        git clean -f
        echo [DONE] Update complete!
    )
) else (
    echo [OK] Already up to date!
)

:start_program
echo.
echo =========================================
echo       Starting program (Proxy Webshare Mode)...
echo =========================================
echo.

taskkill /F /IM swap_bot.exe >nul 2>&1
for /f "tokens=1" %%P in ('wmic process where "name='python.exe' or name='pythonw.exe'" get ProcessId^,CommandLine 2^>nul ^| findstr /I "swap_bot.py"') do taskkill /F /PID %%P >nul 2>&1

set "LGR_NET_MODE=2"
python login.py --net-mode 2
echo.
echo =========================================
echo       python login.py ended / error
echo =========================================
pause
endlocal
