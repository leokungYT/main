@echo off
title Ranger Gear Bot
cd /d "%~dp0"

echo =========================================
echo    Checking for updates (optional)...
echo =========================================
if not exist ".git" (
    echo [SKIP] Not a Git repo
    goto start_program
)
git fetch origin main >nul 2>&1
for /f "tokens=*" %%g in ('git rev-list HEAD...origin/main --count 2^>nul') do (set UPDATE_COUNT=%%g)
if "%UPDATE_COUNT%"=="" set UPDATE_COUNT=0
if %UPDATE_COUNT% GTR 0 (
    echo [UPDATE] %UPDATE_COUNT% new commits - pulling...
    git reset --hard origin/main >nul 2>&1
    git clean -f >nul 2>&1
    echo [DONE] Update complete
) else (
    echo [OK] Already up to date
)

:start_program
rem swap_bot.py is launched by ranger-gear.py only in net mode 1 (ExpressVPN)

:start_python
echo.
echo =========================================
echo    Starting ranger-gear.py
echo =========================================
echo.

if not exist "logs" mkdir "logs" >nul 2>&1
python ranger-gear.py 2>&1 | powershell -NoProfile -Command "$input | Tee-Object -FilePath logs\ranger-gear-last.log -Append"
set "EXITCODE=%errorlevel%"
echo.
echo =========================================
echo    Python exited with code: %EXITCODE%
echo =========================================
if %EXITCODE% NEQ 0 (
    echo [!] ERROR: python crashed - full log: logs\ranger-gear-last.log
)
pause
exit /b %EXITCODE%
