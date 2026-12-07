@echo off
setlocal

echo ============================================================
echo   HTTPCANARY install - VPN-based HTTPS interceptor à¹ƒà¸™ MuMu
echo   à¸ˆà¸±à¸š LGR POST /login + guestCookie plaintext à¹„à¸”à¹‰à¹‚à¸”à¸¢à¹„à¸¡à¹ˆà¸•à¹‰à¸­à¸‡ frida
echo ============================================================
echo.

set "SER=127.0.0.1:7555"
set "APK=C:\Users\Administrator\Downloads\LGR\api\HttpCanary.apk"

echo [1] check APK à¸—à¸µà¹ˆà¸•à¹‰à¸­à¸‡ download à¸à¹ˆà¸­à¸™:
echo.
echo    à¸§à¸´à¸˜à¸µ download HttpCanary:
echo      1) Chrome â†’ https://httpcanary.com/
echo      2) à¸«à¸£à¸·à¸­ APKMirror: search "HttpCanary 3.3.6"
echo      3) save à¹€à¸›à¹‡à¸™: %APK%
echo.
echo    (à¸«à¸£à¸·à¸­à¹ƒà¸Šà¹‰à¸•à¸±à¸§à¸­à¸·à¹ˆà¸™: PCAPdroid, Reqable, Charles Proxy Android)
echo.
if not exist "%APK%" (
    echo [X] à¸¢à¸±à¸‡à¹„à¸¡à¹ˆà¸¡à¸µ APK â†’ download à¸à¹ˆà¸­à¸™ à¹à¸¥à¹‰à¸§à¸£à¸±à¸™ script à¸™à¸µà¹‰à¸­à¸µà¸à¸„à¸£à¸±à¹‰à¸‡
    echo.
    echo    à¸—à¸²à¸‡à¹€à¸¥à¸·à¸­à¸: à¸•à¸´à¸”à¸•à¸±à¹‰à¸‡à¸ˆà¸²à¸ Google Play Store à¹ƒà¸™ MuMu à¸•à¸£à¸‡ à¹†
    echo       1) à¹ƒà¸™ MuMu â†’ Play Store â†’ search "HttpCanary"
    echo       2) install â†’ à¹€à¸›à¸´à¸” â†’ à¸‚à¹‰à¸²à¸¡
    echo       à¸‚à¹‰à¸²à¸¡ step [2]-[3] à¹„à¸›à¹€à¸¥à¸¢
    pause
    exit /b 1
)

echo [2] install HttpCanary à¹ƒà¸™ MuMu ...
adb -s %SER% install -r "%APK%"

echo.
echo [3] grant permissions ...
adb -s %SER% shell "pm grant com.guoshi.httpcanary android.permission.WRITE_EXTERNAL_STORAGE" 2>nul
adb -s %SER% shell "pm grant com.guoshi.httpcanary android.permission.READ_EXTERNAL_STORAGE" 2>nul

echo.
echo ============================================================
echo   NEXT STEPS (à¹ƒà¸™ MuMu)
echo ============================================================
echo.
echo   1) à¹€à¸›à¸´à¸” HttpCanary (icon à¹ƒà¸«à¸¡à¹ˆà¹ƒà¸™ home)
echo.
echo   2) à¸«à¸™à¹‰à¸²à¹à¸£à¸ â†’ More ^(icon à¸‚à¸§à¸²à¸šà¸™^) â†’ Target Apps
echo        à¹€à¸¥à¸·à¸­à¸ "LINE Rangers" à¹€à¸›à¹‡à¸™ target à¹€à¸”à¸µà¸¢à¸§
echo        (à¹„à¸¡à¹ˆà¸­à¸¢à¹ˆà¸²à¸‡à¸™à¸±à¹‰à¸™à¸ˆà¸°à¸ˆà¸±à¸š app à¸­à¸·à¹ˆà¸™à¸›à¸™à¹€à¸‚à¹‰à¸²à¸¡à¸²)
echo.
echo   3) Settings â†’ SSL Proxying â†’ à¸•à¸´à¹Šà¸ Enable
echo        â†’ Install Root Certificate â†’ Install to system
echo          (needs root â†’ MuMu à¸£à¸­à¸‡à¸£à¸±à¸šà¸­à¸¢à¸¹à¹ˆà¹à¸¥à¹‰à¸§)
echo.
echo   4) à¸à¸”à¸›à¸¸à¹ˆà¸¡ â–¶ (play) à¸«à¸™à¹‰à¸²à¹à¸£à¸ â†’ à¹€à¸£à¸´à¹ˆà¸¡à¸ˆà¸±à¸š
echo        VPN prompt à¸‚à¸¶à¹‰à¸™ â†’ Allow
echo.
echo   5) à¹€à¸›à¸´à¸” LGR â†’ à¹€à¸¥à¹ˆà¸™à¸­à¸°à¹„à¸£à¸à¹‡à¹„à¸”à¹‰ 10 à¸§à¸´
echo.
echo   6) à¸à¸”à¸›à¸¸à¹ˆà¸¡ â–  (stop) â†’ à¸à¸¥à¸±à¸šà¹„à¸›à¸«à¸™à¹‰à¸² Sessions
echo        à¸ˆà¸°à¹€à¸«à¹‡à¸™ list requests
echo        filter: Host = rangers-api.line-apps.com
echo.
echo   7) tap /login â†’ tab Request â†’ tab Body
echo        à¹€à¸«à¹‡à¸™ JSON: udid + guestCookie plaintext
echo.
echo   8) copy udid + guestCookie â†’ à¸¢à¸´à¸‡:
echo        python api\xml_fire.py --udid U --guest G --gift
echo.
echo ============================================================
pause
