@echo off
setlocal enabledelayedexpansion

:: =========================================================
:: Auto Update Script for Ranger Bot (Install to 'main' folder)
:: =========================================================
:: URL: https://github.com/leokungYT/main
:: =========================================================

echo.
echo ============================================
echo      Auto Update: Ranger Bot System
echo ============================================
echo.

:: Kill ADB and Python processes to prevent file locks
echo [PRE] Stopping ADB and Bot processes...
if exist "main\adb\adb.exe" ("main\adb\adb.exe" kill-server >nul 2>&1)
adb kill-server >nul 2>&1
taskkill /f /im adb.exe >nul 2>&1
:: adb ของโปรแกรมจำลองใช้ชื่ออื่น - ไม่ฆ่าด้วยจะล็อกไฟล์ในโฟลเดอร์ adb\ ไว้
taskkill /f /im HD-Adb.exe >nul 2>&1
taskkill /f /im nox_adb.exe >nul 2>&1
taskkill /f /im ld_adb.exe >nul 2>&1
taskkill /f /im adb_server.exe >nul 2>&1
taskkill /f /im lgr_login.exe >nul 2>&1
taskkill /f /im ws_proxy_bridge.exe >nul 2>&1
taskkill /f /im ws_proxy_bridge_v3.exe >nul 2>&1
taskkill /f /im python.exe >nul 2>&1
taskkill /f /im pythonw.exe >nul 2>&1
timeout /t 3 /nobreak >nul

set "TARGET_FOLDER=main"
set "REPO_URL=https://github.com/leokungYT/main/archive/refs/heads/main.zip"
set "ZIP_NAME=main_update.zip"
set "EXTRACT_DIR=update_temp"

:: 1. Create target folder if it doesn't exist (Always exists here)
if not exist "%TARGET_FOLDER%" (
    echo [INFO] Creating directory: %TARGET_FOLDER%
    mkdir "%TARGET_FOLDER%"
)

:: 2. Download the latest version (retry up to 3 times with curl, then fallback to PowerShell)
echo [1/5] Downloading latest version from GitHub...

set "DOWNLOAD_OK=0"

:: Pre-check DNS: codeload.github.com resolution often breaks after
:: ExpressVPN/WARP/Surfshark has been running. Flush + test first.
echo [DNS] Checking resolution of codeload.github.com...
nslookup codeload.github.com >nul 2>&1
if !ERRORLEVEL! NEQ 0 (
    echo [DNS] resolution failed - flushing + resetting DNS to DHCP...
    ipconfig /flushdns >nul 2>&1
    powershell -NoProfile -Command "Get-NetAdapter | Where-Object Status -eq 'Up' | ForEach-Object { Set-DnsClientServerAddress -InterfaceIndex $_.ifIndex -ResetServerAddresses -ErrorAction SilentlyContinue }" >nul 2>&1
    timeout /t 2 /nobreak >nul
    nslookup codeload.github.com >nul 2>&1
    if !ERRORLEVEL! NEQ 0 (
        echo [DNS] still failed - trying Cloudflare+Google DNS...
        powershell -NoProfile -Command "Get-NetAdapter | Where-Object Status -eq 'Up' | ForEach-Object { Set-DnsClientServerAddress -InterfaceIndex $_.ifIndex -ServerAddresses '1.1.1.1','8.8.8.8' -ErrorAction SilentlyContinue }" >nul 2>&1
        ipconfig /flushdns >nul 2>&1
        timeout /t 2 /nobreak >nul
    )
)

:: Try curl with retries
for /L %%i in (1,1,3) do (
    if !DOWNLOAD_OK! EQU 0 (
        echo [CURL] Attempt %%i/3...
        curl -k -L --retry 2 --retry-delay 3 --connect-timeout 15 "%REPO_URL%" -o "%ZIP_NAME%" >nul 2>&1
        if !ERRORLEVEL! EQU 0 (
            if exist "%ZIP_NAME%" (
                set "DOWNLOAD_OK=1"
                echo [CURL] Download successful!
            )
        ) else (
            echo [CURL] Attempt %%i failed, retrying...
            timeout /t 3 /nobreak >nul
        )
    )
)

:: Fallback to PowerShell if curl failed
if !DOWNLOAD_OK! EQU 0 (
    echo [CURL] All attempts failed. Trying PowerShell fallback...
    powershell -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -Uri '%REPO_URL%' -OutFile '%ZIP_NAME%' -UseBasicParsing -TimeoutSec 60; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
    if !ERRORLEVEL! EQU 0 (
        if exist "%ZIP_NAME%" (
            set "DOWNLOAD_OK=1"
            echo [PS] Download successful via PowerShell!
        )
    )
)

:: Last resort: stop ExpressVPN temporarily, retry PowerShell, then restart
if !DOWNLOAD_OK! EQU 0 (
    echo [FALLBACK] Stopping ExpressVPN temporarily and retrying...
    taskkill /F /IM ExpressVPN.exe >nul 2>&1
    taskkill /F /IM swap_bot.exe >nul 2>&1
    timeout /t 3 /nobreak >nul
    ipconfig /flushdns >nul 2>&1
    powershell -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -Uri '%REPO_URL%' -OutFile '%ZIP_NAME%' -UseBasicParsing -TimeoutSec 60; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
    if !ERRORLEVEL! EQU 0 (
        if exist "%ZIP_NAME%" (
            set "DOWNLOAD_OK=1"
            echo [FALLBACK] Download OK after stopping ExpressVPN
        )
    )
)

if !DOWNLOAD_OK! EQU 0 (
    echo.
    echo [ERROR] Download failed! Please check your internet connection.
    echo [TIP 1] Manual: ipconfig /flushdns  ^&^&  run this script again
    echo [TIP 2] Disconnect ExpressVPN manually then run this script
    echo [TIP 3] Check firewall allows curl.exe + powershell.exe to github.com
    pause
    exit /b 1
)

:: 3. Extract files (prefer fast native tar.exe on Win10/11, fallback to .NET ZipFile / Expand-Archive)
echo [2/5] Extracting files...
if exist "%EXTRACT_DIR%" rd /s /q "%EXTRACT_DIR%"
mkdir "%EXTRACT_DIR%" >nul 2>&1
if exist "%SystemRoot%\System32\tar.exe" (
    "%SystemRoot%\System32\tar.exe" -xf "%ZIP_NAME%" -C "%EXTRACT_DIR%" >nul 2>&1
)
for /d %%f in ("%EXTRACT_DIR%\*") do set "SOURCE_FOLDER=%%f"
if not defined SOURCE_FOLDER (
    powershell -NoProfile -Command "Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory('%ZIP_NAME%', '%EXTRACT_DIR%')" >nul 2>&1
    for /d %%f in ("%EXTRACT_DIR%\*") do set "SOURCE_FOLDER=%%f"
)
if not defined SOURCE_FOLDER (
    powershell -NoProfile -Command "Expand-Archive -Path '%ZIP_NAME%' -DestinationPath '%EXTRACT_DIR%' -Force"
    for /d %%f in ("%EXTRACT_DIR%\*") do set "SOURCE_FOLDER=%%f"
)

if not defined SOURCE_FOLDER (
    echo.
    echo [ERROR] Extraction failed! ZIP might be corrupt.
    pause
    exit /b 1
)

if not exist "%SOURCE_FOLDER%\img\event.png" (
    echo.
    echo [ERROR] Extracted archive is incomplete ^(missing img\event.png^)! Aborting so existing img\ is preserved.
    pause
    exit /b 1
)

:: 4. Preserve existing custom images in img\ while overwriting updated repo images via robocopy
echo [3/5] Verified extracted img\ assets OK...

:: 5. Secure local backups + Copy new files from extracted zip 
echo [4/5] Copying new files to %TARGET_FOLDER%\...
echo ============================================
:: ลบโฟลเดอร์ backup และ proxy-selected จากไฟล์ที่โหลดมาก่อน เพื่อป้องกันไม่ให้เขียนทับของเก่า
if exist "%SOURCE_FOLDER%\backup" rd /s /q "%SOURCE_FOLDER%\backup"
if exist "%SOURCE_FOLDER%\backup-id" rd /s /q "%SOURCE_FOLDER%\backup-id"
if exist "%SOURCE_FOLDER%\proxy-selected" rd /s /q "%SOURCE_FOLDER%\proxy-selected"

:: adb\adb.exe มักโดนโปรแกรมจำลองล็อกไว้ (Sharing violation) - ถ้าเครื่องมี adb อยู่แล้ว
:: ข้ามไปเลย ไม่งั้นการก๊อปจะพังกลางทางแล้วไฟล์ที่เหลือ (เช่น img\) ไม่ถูกอัปเดต
if exist "%TARGET_FOLDER%\adb\adb.exe" (
    if exist "%SOURCE_FOLDER%\adb" (
        echo [SKIP] adb\ - มีอยู่แล้วในเครื่อง ข้ามการเขียนทับ
        rd /s /q "%SOURCE_FOLDER%\adb"
    )
)

:: robocopy แทน xcopy - เจอไฟล์ถูกล็อกจะ "ข้ามแล้วไปต่อ" ไม่หยุดทั้งก้อนแบบ xcopy
robocopy "%SOURCE_FOLDER%" "%TARGET_FOLDER%" /E /IS /NJH /NJS /NP /R:2 /W:1
set "RC=%ERRORLEVEL%"
echo ============================================

:: ── CRITICAL: GitHub zip กู้ไฟล์มาเป็น LF - cmd.exe parse ไม่ได้ bat จะเด้งปิด ──
:: Convert .bat/.cmd ทุกไฟล์ใน target เป็น CRLF (byte-safe, รักษา UTF-8 Thai)
echo [4b/5] convert .bat to CRLF line endings...
powershell -NoProfile -Command "Get-ChildItem '%TARGET_FOLDER%' -Recurse -Include *.bat,*.cmd -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch '\\\.git\\' } | ForEach-Object { try { $b = [System.IO.File]::ReadAllBytes($_.FullName); $needs = $false; for ($i=0; $i -lt [Math]::Min(500,$b.Length); $i++) { if ($b[$i] -eq 0x0A -and ($i -eq 0 -or $b[$i-1] -ne 0x0D)) { $needs = $true; break } }; if ($needs) { $out = New-Object System.Collections.Generic.List[byte]; for ($i=0; $i -lt $b.Length; $i++) { if ($b[$i] -eq 0x0A -and ($i -eq 0 -or $b[$i-1] -ne 0x0D)) { $out.Add(0x0D); $out.Add(0x0A) } else { $out.Add($b[$i]) } }; [System.IO.File]::WriteAllBytes($_.FullName, $out.ToArray()); Write-Host ('  CRLF: ' + $_.Name) } } catch {} }" 2>&1 | findstr /B /C:"  CRLF"
echo ============================================

:: 6. Cleanup
echo [5/5] Cleaning up temporary files...
del /q "%ZIP_NAME%"
rd /s /q "%EXTRACT_DIR%"

echo.
if %RC% GEQ 8 (
    echo ============================================
    echo      [ERROR] Update INCOMPLETE ^(robocopy code %RC%^)
    echo ============================================
    echo  มีไฟล์ที่ก๊อปไม่ได้ ส่วนใหญ่เพราะโปรแกรมจำลอง/บอทยังเปิดอยู่
    echo  วิธีแก้: ปิดโปรแกรมจำลองทุกตัว + ปิดหน้าต่างบอท แล้วรันไฟล์นี้ใหม่
) else (
    echo ============================================
    echo      Update Successful ^(Saved in %TARGET_FOLDER%^)
    echo ============================================
)

:: ── Auto-sync ไปยัง Desktop\pes\ และ Desktop\main\ ด้วย (ถ้ามี) ──
:: หลายเครื่องรันบอทจากโฟลเดอร์นอก main ที่ไม่ใช่ git repo (เช่น Desktop\pes)
:: ก๊อปไฟล์หลัก (.py / .bat / swap_bot/) ไปทับให้ได้ของใหม่ทุกครั้ง
for %%D in ("%USERPROFILE%\Desktop\pes" "%USERPROFILE%\Desktop\main") do (
    if exist "%%~D" if /I not "%%~fD"=="%cd%\%TARGET_FOLDER%" (
        echo.
        echo ============================================
        echo   Auto-sync %TARGET_FOLDER% -^> %%~D
        echo ============================================
        robocopy "%TARGET_FOLDER%" "%%~D" *.py *.bat /E ^
            /XD backup backup-id proxy-selected input-id logs login-success login-failed wg api .git __pycache__ old Tesseract-OCR ^
            /XF evpn_creds.txt creds.json ranger-gear_config.json ^
            /NJH /NJS /NP /R:2 /W:1 >nul
        :: configmain.json + proxy.txt + proxy-split + Rust exe sync แยก (robocopy แรก filter *.py *.bat เลยไม่ shipped โดยตัวเอง)
        if exist "%TARGET_FOLDER%\configmain.json" copy /Y "%TARGET_FOLDER%\configmain.json" "%%~D\configmain.json" >nul
        if exist "%TARGET_FOLDER%\proxy.txt" copy /Y "%TARGET_FOLDER%\proxy.txt" "%%~D\proxy.txt" >nul
        if exist "%TARGET_FOLDER%\proxy-split" (
            robocopy "%TARGET_FOLDER%\proxy-split" "%%~D\proxy-split" /E /IS /NJH /NJS /NP /R:2 /W:1 >nul
        )
        if exist "%TARGET_FOLDER%\lgr_login.exe" copy /Y "%TARGET_FOLDER%\lgr_login.exe" "%%~D\lgr_login.exe" >nul
        if exist "%TARGET_FOLDER%\bin\ws_proxy_bridge.exe" (
            if not exist "%%~D\bin" mkdir "%%~D\bin"
            copy /Y "%TARGET_FOLDER%\bin\ws_proxy_bridge.exe" "%%~D\bin\ws_proxy_bridge.exe" >nul
        )
        if exist "%TARGET_FOLDER%\img" (
            robocopy "%TARGET_FOLDER%\img" "%%~D\img" /E /IS /NJH /NJS /NP /R:2 /W:1 >nul
        )
        if exist "%TARGET_FOLDER%\swap_bot" (
            if not exist "%%~D\swap_bot" mkdir "%%~D\swap_bot"
            robocopy "%TARGET_FOLDER%\swap_bot" "%%~D\swap_bot" *.py /NJH /NJS /NP /R:2 /W:1 >nul
        )
        echo [OK] sync %%~D เสร็จ
    )
)
:: อัปเดตไฟล์ autoupdate*.bat ตัวเก่าบน Desktop ให้เป็นเวอร์ชันใหม่ที่ไม่ลบโฟลเดอร์ img\ ทิ้ง
if exist "%TARGET_FOLDER%\autoupdate-lg.bat" (
    for %%A in ("%USERPROFILE%\Desktop\autoupdate*.bat") do (
        if exist "%%~fA" if /I not "%%~fA"=="%~f0" (
            copy /Y "%TARGET_FOLDER%\autoupdate-lg.bat" "%%~fA" >nul 2>&1
        )
    )
)
echo.
pause