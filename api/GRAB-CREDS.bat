@echo off
setlocal

set "REPO=C:\Users\Administrator\Downloads\LGR"
set "SER=127.0.0.1:7555"
set "PKG=com.linecorp.LGRGS"
set "HOOK=%REPO%\api\frida_scan_all.js"

echo ============================================================
echo   GRAB-CREDS - attach mode, native SSL hook
echo ============================================================
echo.
echo   à¸‚à¸±à¹‰à¸™à¸•à¸­à¸™:
echo     1) à¹€à¸›à¸´à¸” LGR à¹ƒà¸™ MuMu à¹ƒà¸«à¹‰à¸–à¸¶à¸‡à¸«à¸™à¹‰à¸² title à¸à¹ˆà¸­à¸™ (à¸­à¸¢à¹ˆà¸²à¸›à¸´à¸”!)
echo     2) à¸à¸” Enter à¸—à¸µà¹ˆà¸™à¸µà¹ˆ
echo     3) frida à¸ˆà¸° attach + hook SSL_write/SSL_read
echo     4) à¹€à¸¥à¹ˆà¸™à¹€à¸à¸¡à¸«à¸£à¸·à¸­à¸à¸” login â€” à¸ˆà¸°à¹€à¸«à¹‡à¸™ POST /login à¹‚à¸œà¸¥à¹ˆ
echo.
pause

echo [1] reconnect adb ...
adb connect %SER% >nul

echo [2] ensure frida-server running ...
adb -s %SER% shell "su -c 'pgrep frida-server >/dev/null || /data/local/tmp/frida-server &'"
timeout /t 2 /nobreak >nul

echo [3] spawn %PKG% with hook ...
echo.
cd /d "%REPO%"
frida -D %SER% -f %PKG% -l "%HOOK%"

pause
