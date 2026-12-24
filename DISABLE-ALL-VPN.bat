@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "NOPAUSE=0"
if /I "%~1"=="--nopause" set "NOPAUSE=1"

echo ============================================================
echo   DISABLE-ALL-VPN - ปิด VPN + ล้าง Proxy ค้าง (Fast Parallel)
echo ============================================================

rem --- STEP 1: patch configmain.json (kill switch) ---
if exist configmain.json (
    python -c "import json; p='configmain.json'; d=json.load(open(p,encoding='utf-8-sig')); changed=any(d.get(k)!=v for k,v in (('no_proxy_mode',1),('wg_enabled',0),('use_host_vpn',0),('wg_auto_gen',0),('wg_regen_blocked',0),('wg_fixnet1_switch',0),('wg_hard_reset_on_start',0),('windscribe_autostart',0),('warp_autostart',0))); [d.__setitem__(k,v) for k,v in (('no_proxy_mode',1),('wg_enabled',0),('use_host_vpn',0),('wg_auto_gen',0),('wg_regen_blocked',0),('wg_fixnet1_switch',0),('wg_hard_reset_on_start',0),('windscribe_autostart',0),('warp_autostart',0))] if changed else None; open(p,'w',encoding='utf-8').write(json.dumps(d,ensure_ascii=False,indent=4)) if changed else None" >nul 2>&1
    echo [1/4] configmain.json kill-switch OK
)

rem --- STEP 2: non-blocking host VPN / rotator stop ---
taskkill /F /IM wireproxy.exe >nul 2>&1
taskkill /F /IM swap_bot.exe >nul 2>&1
for %%E in (
    "C:\Program Files (x86)\ExpressVPN\services\ExpressVPN.Cli.exe"
    "C:\Program Files\ExpressVPN\services\ExpressVPN.Cli.exe"
) do (
    if exist "%%~E" start "" /B "%%~E" disconnect >nul 2>&1
)
for %%W in ("C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe") do (
    if exist "%%~W" start "" /B "%%~W" disconnect >nul 2>&1
)
rem เช็ค WireGuardTunnel ด้วย sc query (0.01s ไม่ต้องเปิด PowerShell ถ้าไม่มี service)
sc query state= all 2>nul | findstr /I "WireGuardTunnel" >nul 2>&1
if !errorlevel! EQU 0 (
    powershell -NoProfile -Command "& { $svcs = Get-Service -Name 'WireGuardTunnel$*' -ErrorAction SilentlyContinue; $wg = 'C:\Program Files\WireGuard\wireguard.exe'; if (-not (Test-Path $wg)) { $wg = 'C:\Program Files (x86)\WireGuard\wireguard.exe' }; if (Test-Path $wg) { foreach ($s in $svcs) { $name = $s.Name -replace '^WireGuardTunnel\$',''; & $wg /uninstalltunnelservice $name } } }" >nul 2>&1
)
echo [2/4] Host VPNs disconnected / swap_bot stopped

rem --- STEP 3: Parallel cleanup across ALL connected emulators at once (~2s total) ---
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

set "DEV_FOUND=0"
where python >nul 2>&1
if !errorlevel! EQU 0 (
    set "_PY_CLEAN=%TEMP%\_lgr_disable_vpn_clean.py"
    (
        echo import os, subprocess, concurrent.futures
        echo adb = os.environ.get('ADB', 'adb'^)
        echo kw = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        echo out = subprocess.run([adb, 'devices'], capture_output=True, text=True, timeout=10, **kw^).stdout or ''
        echo devs = [l.split(^)[0] for l in out.splitlines(^)[1:] if len(l.split(^)^) ^>= 2 and l.split(^)[1] == 'device']
        echo sh = (
        echo     "am force-stop com.wireguard.android ^>/dev/null 2^>^&1; "
        echo     "am force-stop ch.protonvpn.android ^>/dev/null 2^>^&1; "
        echo     "am force-stop net.mullvad.mullvadvpn ^>/dev/null 2^>^&1; "
        echo     "settings put global http_proxy :0 ^>/dev/null 2^>^&1; "
        echo     "settings delete global http_proxy ^>/dev/null 2^>^&1; "
        echo     "settings delete global https_proxy ^>/dev/null 2^>^&1; "
        echo     "settings delete global global_http_proxy_host ^>/dev/null 2^>^&1; "
        echo     "settings delete global global_http_proxy_port ^>/dev/null 2^>^&1; "
        echo     "settings delete global always_on_vpn_app ^>/dev/null 2^>^&1; "
        echo     "settings delete global always_on_vpn_lockdown ^>/dev/null 2^>^&1; "
        echo     "su -c 'pkill -9 -f gost 2^>/dev/null; ip link set tun0 down 2^>/dev/null; "
        echo     "iptables -t mangle -F 2^>/dev/null; iptables -t nat -F OUTPUT 2^>/dev/null; "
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
    for /f "tokens=*" %%n in ('python "!_PY_CLEAN!" 2^>nul') do set "DEV_FOUND=%%n"
    del /q "!_PY_CLEAN!" >nul 2>&1
) else (
    for /f "skip=1 tokens=1,2" %%d in ('"%ADB%" devices 2^>nul') do (
        if "%%e"=="device" (
            set /a DEV_FOUND+=1
            "%ADB%" -s %%d shell "am force-stop com.wireguard.android >/dev/null 2>&1; am force-stop ch.protonvpn.android >/dev/null 2>&1; am force-stop net.mullvad.mullvadvpn >/dev/null 2>&1; settings put global http_proxy :0 >/dev/null 2>&1; settings delete global http_proxy >/dev/null 2>&1; settings delete global https_proxy >/dev/null 2>&1; settings delete global global_http_proxy_host >/dev/null 2>&1; settings delete global global_http_proxy_port >/dev/null 2>&1; settings delete global always_on_vpn_app >/dev/null 2>&1; settings delete global always_on_vpn_lockdown >/dev/null 2>&1; su -c 'pkill -9 -f gost 2>/dev/null; ip link set tun0 down 2>/dev/null; iptables -t mangle -F 2>/dev/null; iptables -t nat -F OUTPUT 2>/dev/null; iptables -t nat -F POSTROUTING 2>/dev/null; iptables -t nat -F LGR_TPROXY 2>/dev/null; iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null; iptables -F LGR_TPROXY_UDP 2>/dev/null' >/dev/null 2>&1" >nul 2>&1
            "%ADB%" -s %%d reverse --remove-all >nul 2>&1
        )
    )
)
if !DEV_FOUND! GTR 0 (
    echo ok > "%TEMP%\_lgr_vpn_proxy_cleaned.stamp"
)
echo [3/4] Cleared VPN + stale proxy on !DEV_FOUND! emulator^(s^) in parallel

ipconfig /flushdns >nul 2>&1
echo [4/4] Windows DNS flushed - DONE!
if "!NOPAUSE!"=="0" pause
endlocal
exit /b 0
