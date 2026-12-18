@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "NOPAUSE=0"
if /I "%~1"=="--nopause" set "NOPAUSE=1"

echo ============================================================
echo   DISABLE-ALL-VPN - ปิด VPN ทุกรูปแบบ (one-click)
echo ============================================================

rem --- STEP 1: patch configmain.json (kill switch) ---
if not exist configmain.json (
    echo [!] ไม่พบ configmain.json - skip step 1
) else (
    echo [1/6] patch configmain.json ^(kill switch no_proxy_mode^)...
    python -c "import json; p='configmain.json'; d=json.load(open(p,encoding='utf-8-sig')); d['no_proxy_mode']=1; d['wg_enabled']=0; d['use_host_vpn']=0; d['wg_auto_gen']=0; d['wg_regen_blocked']=0; d['wg_fixnet1_switch']=0; d['wg_hard_reset_on_start']=0; d['windscribe_autostart']=0; d['warp_autostart']=0; open(p,'w',encoding='utf-8').write(json.dumps(d, ensure_ascii=False, indent=4)); print('    [OK] no_proxy_mode=1 + wg_enabled=0 + use_host_vpn=0 + autostart=0')"
    if errorlevel 1 (
        echo     [!] patch config ล้มเหลว
    )
)

echo [2/6] ปิด swap_bot / wireproxy / disconnect ExpressVPN ^(ถ้าเปิดค้าง^)...
taskkill /F /IM wireproxy.exe >nul 2>&1
taskkill /F /IM swap_bot.exe >nul 2>&1
for %%E in (
    "C:\Program Files (x86)\ExpressVPN\services\ExpressVPN.Cli.exe"
    "C:\Program Files\ExpressVPN\services\ExpressVPN.Cli.exe"
) do (
    if exist "%%~E" (
        "%%~E" disconnect >nul 2>&1
    )
)
for %%W in ("warp-cli" "C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe") do (
    if exist "%%~W" "%%~W" disconnect >nul 2>&1
)
echo     [OK] disconnected host VPNs / killed wireproxy + swap_bot

echo [3/6] ตรวจสอบ WireGuardTunnel services บน Windows...
powershell -NoProfile -Command "$svcs = Get-Service -Name 'WireGuardTunnel$*' -ErrorAction SilentlyContinue; if (-not $svcs) { exit 0 } else { exit 2 }" >nul 2>&1
if !errorlevel! EQU 2 (
    net session >nul 2>&1
    if errorlevel 1 (
        echo     [!] พบ WireGuardTunnel ค้าง - กำลังสั่งถอนผ่าน UAC...
        powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath 'powershell.exe' -ArgumentList '-NoProfile','-Command','& { $svcs = Get-Service -Name ''WireGuardTunnel$*'' -ErrorAction SilentlyContinue; $wg = ''C:\Program Files\WireGuard\wireguard.exe''; if (-not (Test-Path $wg)) { $wg = ''C:\Program Files (x86)\WireGuard\wireguard.exe'' }; if (Test-Path $wg) { foreach ($s in $svcs) { $name = $s.Name -replace ''^WireGuardTunnel\$'',''''; & $wg /uninstalltunnelservice $name; Start-Sleep -Seconds 1 } } }'" >nul 2>&1
        timeout /t 4 /nobreak >nul
    ) else (
        powershell -NoProfile -Command "& { $svcs = Get-Service -Name 'WireGuardTunnel$*' -ErrorAction SilentlyContinue; $wg = 'C:\Program Files\WireGuard\wireguard.exe'; if (-not (Test-Path $wg)) { $wg = 'C:\Program Files (x86)\WireGuard\wireguard.exe' }; if (Test-Path $wg) { foreach ($s in $svcs) { $name = $s.Name -replace '^WireGuardTunnel\$',''; Write-Host ('    uninstalling: ' + $name); & $wg /uninstalltunnelservice $name; Start-Sleep -Seconds 1 } } }"
    )
    echo     [OK] ถอน WireGuardTunnel แล้ว
) else (
    echo     ไม่มี WireGuardTunnel ค้าง - OK
)

echo [4/6] ปิด rotator python processes ^(host_wg_rotator / swap_bot^)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'host_wg_rotator\.py|swap_bot\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
echo     [OK] ล้าง rotator processes ที่ค้าง

echo [5/6] เคลียร์ VPN / tun0 / iptables บนทุก emulator...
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
for /f "skip=1 tokens=1,2" %%d in ('"%ADB%" devices 2^>nul') do (
    if "%%e"=="device" (
        set /a DEV_FOUND+=1
        echo     [!DEV_FOUND!] %%d: clearing VPN apps + tun0 + iptables...
        "%ADB%" -s %%d shell "am force-stop com.wireguard.android >/dev/null 2>&1; am force-stop ch.protonvpn.android >/dev/null 2>&1; am force-stop net.mullvad.mullvadvpn >/dev/null 2>&1; am force-stop net.openvpn.openvpn >/dev/null 2>&1; am force-stop de.blinkt.openvpn >/dev/null 2>&1; settings delete global always_on_vpn_app >/dev/null 2>&1; settings delete global always_on_vpn_lockdown >/dev/null 2>&1; su -c 'settings delete global always_on_vpn_app; settings delete global always_on_vpn_lockdown; ip link set tun0 down 2>/dev/null; ip tuntap del tun0 mode tun 2>/dev/null; iptables -t mangle -F 2>/dev/null; iptables -t nat -F OUTPUT 2>/dev/null; iptables -t nat -F POSTROUTING 2>/dev/null; while iptables -D OUTPUT -p udp --dport 443 -j REJECT 2>/dev/null; do :; done' >/dev/null 2>&1" >nul 2>&1
        "%ADB%" -s %%d reverse --remove-all >nul 2>&1
    )
)

if !DEV_FOUND! EQU 0 (
    echo     ไม่มี emulator ต่ออยู่ - skip
) else (
    echo     [OK] เคลียร์ VPN บน !DEV_FOUND! จอเรียบร้อย
)

echo [6/6] flush DNS บน Windows...
ipconfig /flushdns >nul 2>&1
echo     [OK] DNS flushed

echo ============================================================
echo [DONE] DISABLE-ALL-VPN เสร็จสมบูรณ์
echo ============================================================
if "!NOPAUSE!"=="0" pause
endlocal
exit /b 0
