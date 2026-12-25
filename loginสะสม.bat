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
set "DIRECT_GAME_ONLY=0"
if exist "%~dp0configmain.json" (
    for /f "usebackq delims=" %%D in (`python -c "import json; c=json.load(open('configmain.json',encoding='utf-8')); print(1 if int(c.get('direct_game_only',0) or 0) else 0)" 2^>nul`) do set "DIRECT_GAME_ONLY=%%D"
)
if "!DIRECT_GAME_ONLY!"=="1" (
    echo.
    echo =========================================
    echo   direct_game_only=1 -^> Direct Mode ^(No Proxy / No VPN^)
    echo =========================================
    echo.
    set "LGR_NET_MODE=0"
    python login.py
    goto after_run
)

set "SEL_DIR=%~dp0proxy-selected"
set "SEL_FILE=%SEL_DIR%\selected.txt"
set "SPLIT_DIR=%~dp0proxy-split"
set "FOUND_PROXY="
set "FORCE_VPN=0"

:: 0) ถ้าใส่ webshare_username + webshare_password ไว้ใน configmain.json แล้ว -> ใช้รหัสจาก Config ตรงๆ (ข้าม proxy.txt / proxy-selected)
if exist "%~dp0configmain.json" (
    for /f "usebackq delims=" %%U in (`python -c "import json; c=json.load(open('configmain.json',encoding='utf-8')); u=str(c.get('webshare_username','') or '').strip(); p=str(c.get('webshare_password','') or '').strip(); print(u if (u and p) else '')" 2^>nul`) do (
        if not "%%U"=="" (
            set "FOUND_PROXY=configmain.json (user=%%U)"
            echo [PROXY-CONFIG] พบรหัส Webshare ใน configmain.json ^(user=%%U^) -^> ใช้จาก Config ตรงๆ ข้าม proxy.txt
        )
    )
)

:: 1) ถ้าเคยเลือกไว้ใน proxy-selected\selected.txt แล้ว -> จำตลอด ไม่ถามซ้ำ!
::    (อยากเปลี่ยนเครื่องนี้ไปใช้ไฟล์อื่น -> ลบโฟลเดอร์ proxy-selected ทิ้งแล้วเปิดใหม่)
if "!FOUND_PROXY!"=="" if exist "!SEL_FILE!" (
    set "SAVED_CHOICE="
    set /p SAVED_CHOICE=<"!SEL_FILE!"
    set "SAVED_CHOICE=!SAVED_CHOICE: =!"
    if /I "!SAVED_CHOICE!"=="NONE" (
        set "FORCE_VPN=1"
        echo [PROXY-SELECT] จำค่าเดิม: ไม่ใช้ Proxy ^(ExpressVPN^) — ลบโฟลเดอร์ proxy-selected เพื่อเปลี่ยน
    ) else if exist "!SPLIT_DIR!\!SAVED_CHOICE!" (
        set "FOUND_PROXY=proxy-split\!SAVED_CHOICE!"
        echo [PROXY-SELECT] จำค่าเดิม: !FOUND_PROXY! — ลบโฟลเดอร์ proxy-selected เพื่อเปลี่ยน
    ) else if exist "%~dp0!SAVED_CHOICE!" (
        set "FOUND_PROXY=!SAVED_CHOICE!"
        echo [PROXY-SELECT] จำค่าเดิม: !FOUND_PROXY! — ลบโฟลเดอร์ proxy-selected เพื่อเปลี่ยน
    ) else (
        echo [PROXY-SELECT] ไม่พบไฟล์ที่เคยเลือก ^(!SAVED_CHOICE!^) - ให้เลือกใหม่
    )
)

:: 2) ถ้ายังไม่เคยเลือก และมีไฟล์ใน proxy-split\pc_proxy1..99 -> แสดงเมนู CMD ให้เลือกครั้งแรกครั้งเดียว
if "!FOUND_PROXY!"=="" if "!FORCE_VPN!"=="0" (
    set "SPLIT_COUNT=0"
    for /L %%I in (1,1,99) do (
        if exist "!SPLIT_DIR!\pc_proxy%%I.txt" (
            set /a SPLIT_COUNT+=1
            set "OPT_!SPLIT_COUNT!=pc_proxy%%I.txt"
        ) else if exist "!SPLIT_DIR!\pc_proxy%%I" (
            set /a SPLIT_COUNT+=1
            set "OPT_!SPLIT_COUNT!=pc_proxy%%I"
        )
    )
    if !SPLIT_COUNT! GTR 0 (
        :ask_proxy_menu
        echo.
        echo =========================================================
        echo   เลือกไฟล์ Proxy สำหรับเครื่องนี้ ^(จำถาวรครั้งเดียวพอ^)
        echo   อยากเปลี่ยนทีหลัง: ลบโฟลเดอร์ proxy-selected ทิ้ง
        echo =========================================================
        for /L %%K in (1,1,!SPLIT_COUNT!) do (
            echo   [%%K] !OPT_%%K!
        )
        if exist "%~dp0proxy.txt" echo   [P] ใช้ proxy.txt รวมทั้งหมด
        echo   [0] ไม่ใช้ Proxy ^(ใช้ ExpressVPN + swap_bot^)
        echo =========================================================
        set "USER_PICK="
        set /p USER_PICK=เลือกหมายเลข ^(1-!SPLIT_COUNT!, P, หรือ 0^): 
        if "!USER_PICK!"=="0" (
            if not exist "!SEL_DIR!" mkdir "!SEL_DIR!"
            > "!SEL_FILE!" echo NONE
            set "FORCE_VPN=1"
            echo [PROXY-SELECT] บันทึกแล้ว: ไม่ใช้ Proxy ^(ExpressVPN^)
        ) else if /I "!USER_PICK!"=="P" (
            if exist "%~dp0proxy.txt" (
                if not exist "!SEL_DIR!" mkdir "!SEL_DIR!"
                > "!SEL_FILE!" echo proxy.txt
                set "FOUND_PROXY=proxy.txt"
                echo [PROXY-SELECT] บันทึกแล้ว: proxy.txt
            ) else (
                echo [!] ไม่พบ proxy.txt กรุณาเลือกใหม่
                goto ask_proxy_menu
            )
        ) else (
            set "PICKED_FILE="
            for /L %%K in (1,1,!SPLIT_COUNT!) do (
                if "!USER_PICK!"=="%%K" set "PICKED_FILE=!OPT_%%K!"
            )
            if not "!PICKED_FILE!"=="" (
                if not exist "!SEL_DIR!" mkdir "!SEL_DIR!"
                > "!SEL_FILE!" echo !PICKED_FILE!
                set "FOUND_PROXY=proxy-split\!PICKED_FILE!"
                echo [PROXY-SELECT] บันทึกแล้ว: !FOUND_PROXY! ^(จำถาวรใน proxy-selected\selected.txt^)
            ) else (
                echo [!] เลือกไม่ถูกต้อง กรุณาใส่ตัวเลข 1-!SPLIT_COUNT! หรือ 0
                goto ask_proxy_menu
            )
        )
    )
)

:: 3) Fallback: ถ้าไม่มี proxy-split -> ตรวจ pc_proxy1..99 ในโฟลเดอร์หลัก หรือ proxy.txt เหมือนเดิม
if "!FOUND_PROXY!"=="" if "!FORCE_VPN!"=="0" (
    for /L %%I in (1,1,99) do (
        if "!FOUND_PROXY!"=="" (
            if exist "%~dp0pc_proxy%%I.txt" set "FOUND_PROXY=pc_proxy%%I.txt"
        )
        if "!FOUND_PROXY!"=="" (
            if exist "%~dp0pc_proxy%%I" set "FOUND_PROXY=pc_proxy%%I"
        )
    )
    if "!FOUND_PROXY!"=="" if exist "%~dp0proxy.txt" set "FOUND_PROXY=proxy.txt"
)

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
:after_run
echo.
echo =========================================
echo       python login.py ended / error
echo =========================================
pause
endlocal
