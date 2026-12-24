@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "NOPAUSE=0"
if /I "%~1"=="--nopause" set "NOPAUSE=1"

rem ถ้า DISABLE-ALL-VPN.bat เพิ่งล้างทั้ง VPN + Proxy แบบขนานให้เมื่อครู่นี้ ข้ามซ้ำทันที (0.01s)
if "!NOPAUSE!"=="1" if exist "%TEMP%\_lgr_vpn_proxy_cleaned.stamp" (
    del /q "%TEMP%\_lgr_vpn_proxy_cleaned.stamp" >nul 2>&1
    echo [CLEAR-PROXY] Already cleared in parallel by DISABLE-ALL-VPN - OK.
    endlocal
    exit /b 0
)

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
where python >nul 2>&1
if !errorlevel! EQU 0 (
    set "_PY_CLEAN=%TEMP%\_lgr_clear_proxy_clean.py"
    (
        echo import os, subprocess, concurrent.futures
        echo adb = os.environ.get('ADB', 'adb'^)
        echo kw = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        echo out = subprocess.run([adb, 'devices'], capture_output=True, text=True, timeout=10, **kw^).stdout or ''
        echo devs = [l.split(^)[0] for l in out.splitlines(^)[1:] if len(l.split(^)^) ^>= 2 and l.split(^)[1] == 'device']
        echo sh = (
        echo     "settings put global http_proxy :0 ^>/dev/null 2^>^&1; "
        echo     "settings delete global http_proxy ^>/dev/null 2^>^&1; "
        echo     "settings delete global https_proxy ^>/dev/null 2^>^&1; "
        echo     "settings delete global global_http_proxy_host ^>/dev/null 2^>^&1; "
        echo     "settings delete global global_http_proxy_port ^>/dev/null 2^>^&1; "
        echo     "settings delete global global_http_proxy_exclusion_list ^>/dev/null 2^>^&1; "
        echo     "su -c 'pkill -9 -f gost 2^>/dev/null; iptables -t nat -F OUTPUT 2^>/dev/null; "
        echo     "iptables -t nat -F POSTROUTING 2^>/dev/null; iptables -t nat -F LGR_TPROXY 2^>/dev/null; "
        echo     "iptables -D OUTPUT -j LGR_TPROXY_UDP 2^>/dev/null; iptables -F LGR_TPROXY_UDP 2^>/dev/null' ^>/dev/null 2^>^&1"
        echo ^)
        echo def clean(d^):
        echo     subprocess.run([adb, '-s', d, 'shell', sh], capture_output=True, timeout=15, **kw^)
        echo     subprocess.run([adb, '-s', d, 'reverse', '--remove-all'], capture_output=True, timeout=6, **kw^)
        echo with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(24, len(devs^) or 1^)^)^) as ex:
        echo     list(ex.map(clean, devs^)^)
        echo print(len(devs^)^)
    ) > "!_PY_CLEAN!"
    for /f "tokens=*" %%n in ('python "!_PY_CLEAN!" 2^>nul') do set "CLEARED=%%n"
    del /q "!_PY_CLEAN!" >nul 2>&1
) else (
    for /f "skip=1 tokens=1,2" %%d in ('"%ADB%" devices 2^>nul') do (
        if "%%e"=="device" (
            set /a CLEARED+=1
            "%ADB%" -s %%d shell "settings put global http_proxy :0 >/dev/null 2>&1; settings delete global http_proxy >/dev/null 2>&1; settings delete global https_proxy >/dev/null 2>&1; settings delete global global_http_proxy_host >/dev/null 2>&1; settings delete global global_http_proxy_port >/dev/null 2>&1; settings delete global global_http_proxy_exclusion_list >/dev/null 2>&1; su -c 'pkill -9 -f gost 2>/dev/null; iptables -t nat -F OUTPUT 2>/dev/null; iptables -t nat -F POSTROUTING 2>/dev/null; iptables -t nat -F LGR_TPROXY 2>/dev/null; iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null; iptables -F LGR_TPROXY_UDP 2>/dev/null' >/dev/null 2>&1" >nul 2>&1
            "%ADB%" -s %%d reverse --remove-all >nul 2>&1
        )
    )
)
echo [CLEAR-PROXY] Done ^(!CLEARED! device^(s^) in parallel^).
if "!NOPAUSE!"=="0" pause
endlocal
exit /b 0
