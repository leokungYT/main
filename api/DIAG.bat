@echo off
setlocal

set "SER=127.0.0.1:7555"
set "PKG=com.linecorp.LGRGS"

echo ============================================================
echo   DIAG - à¹€à¸—à¸ªà¸—à¸µà¸¥à¸°à¸‚à¸±à¹‰à¸™ à¸«à¸²à¸ˆà¸¸à¸”à¸—à¸µà¹ˆà¸„à¹‰à¸²à¸‡
echo ============================================================
echo.

echo [TEST 1] adb connect
adb connect %SER%
echo.

echo [TEST 2] adb devices
adb devices
echo.

echo [TEST 3] adb shell echo hello
adb -s %SER% shell echo "hello from emu"
echo.

echo [TEST 4] check root
adb -s %SER% shell "id"
adb -s %SER% shell "su -c id"
echo.

echo [TEST 5] frida command version
frida --version
echo.

echo [TEST 6] check frida-server à¹„à¸Ÿà¸¥à¹Œ
adb -s %SER% shell ls -la /data/local/tmp/frida-server
echo.

echo [TEST 7] check frida-server à¸à¸³à¸¥à¸±à¸‡à¸£à¸±à¸™à¸­à¸¢à¸¹à¹ˆà¸«à¸£à¸·à¸­à¹„à¸¡à¹ˆ
adb -s %SER% shell "ps -A | grep frida"
echo.

echo [TEST 8] frida à¹€à¸«à¹‡à¸™ device à¹„à¸«à¸¡
frida-ls-devices
echo.

echo [TEST 9] frida ping emu
frida-ps -U
echo (à¸•à¹‰à¸­à¸‡à¹€à¸«à¹‡à¸™ process list â€” à¸–à¹‰à¸²à¸§à¹ˆà¸²à¸‡à¸„à¸·à¸­ frida-server à¹„à¸¡à¹ˆà¸£à¸±à¸™)
echo.

echo [TEST 10] check LGR à¸à¸³à¸¥à¸±à¸‡à¸£à¸±à¸™à¸­à¸¢à¸¹à¹ˆà¹ƒà¸™ MuMu à¹„à¸«à¸¡
adb -s %SER% shell "pidof %PKG%"
echo (à¸–à¹‰à¸²à¸•à¸­à¸šà¸§à¹ˆà¸²à¸‡ = à¹€à¸à¸¡à¹„à¸¡à¹ˆà¹„à¸”à¹‰à¹€à¸›à¸´à¸”à¹ƒà¸™ MuMu)
echo.

echo ============================================================
echo   à¸­à¹ˆà¸²à¸™ output à¸”à¹‰à¸²à¸™à¸šà¸™ à¹à¸¥à¹‰à¸§à¸šà¸­à¸à¸§à¹ˆà¸²à¸•à¸à¸„à¹‰à¸²à¸‡à¸—à¸µà¹ˆ TEST à¹„à¸«à¸™
echo ============================================================
pause
