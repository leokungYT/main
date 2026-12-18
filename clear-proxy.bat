@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
REM Clear the proxy left on every connected emulator (fixes Authentication failed / dead proxy)
cd /d "%~dp0"

set "NOPAUSE=0"
if /I "%~1"=="--nopause" set "NOPAUSE=1"

set "ADB="
if defined ADB_OVERRIDE if exist "%ADB_OVERRIDE%" set "ADB=%ADB_OVERRIDE%"
if not defined ADB if exist "%~dp0adb\adb.exe" set "ADB=%~dp0adb\adb.exe"
if not defined ADB (
    for %%A in (
        "C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe"
        "C:\Program Files\Netease\MuMu Player 12\shell\adb.exe"
        "C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe"
        "C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe"
        "D:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe"
        "D:\Program Files\Netease\MuMu Player 12\shell\adb.exe"
    ) do (
        if not defined ADB if exist "%%~A" set "ADB=%%~A"
    )
)
if not defined ADB set "ADB=adb"
"%ADB%" start-server >nul 2>&1

set "CLEARED=0"
for /f "skip=1 tokens=1,2" %%d in ('"%ADB%" devices 2^>nul') do (
    if "%%e"=="device" (
        set /a CLEARED+=1
        echo [CLEAR-PROXY] Clearing proxy on %%d...
        "%ADB%" -s %%d shell "settings put global http_proxy :0 >/dev/null 2>&1; settings delete global http_proxy >/dev/null 2>&1; settings delete global https_proxy >/dev/null 2>&1; settings delete global global_http_proxy_host >/dev/null 2>&1; settings delete global global_http_proxy_port >/dev/null 2>&1; settings delete global global_http_proxy_exclusion_list >/dev/null 2>&1; su -c 'pkill -9 -f gost_ws 2>/dev/null; iptables -t nat -F OUTPUT 2>/dev/null; iptables -t nat -F POSTROUTING 2>/dev/null; while iptables -D OUTPUT -p udp --dport 443 -j REJECT 2>/dev/null; do :; done' >/dev/null 2>&1" >nul 2>&1
        "%ADB%" -s %%d reverse --remove-all >nul 2>&1
    )
)
echo [CLEAR-PROXY] Done ^(!CLEARED! device^(s^)^).
if "!NOPAUSE!"=="0" pause
endlocal
exit /b 0
