@echo off
setlocal

set "SER=127.0.0.1:7555"

echo ============================================================
echo   CLEAR-PROXY â€” à¸¥à¸š proxy à¹ƒà¸™ MuMu à¹ƒà¸«à¹‰à¹€à¸™à¹‡à¸•à¸à¸¥à¸±à¸šà¸¡à¸²à¹ƒà¸Šà¹‰à¹„à¸”à¹‰
echo ============================================================
echo.

echo [1] reconnect adb ...
adb connect %SER% >nul

echo [2] à¸¥à¸š proxy à¸—à¸¸à¸à¸Šà¸±à¹‰à¸™ ...
adb -s %SER% shell settings delete global http_proxy
adb -s %SER% shell settings delete global https_proxy
adb -s %SER% shell settings put global http_proxy :0
adb -s %SER% shell settings put global global_http_proxy_host ""
adb -s %SER% shell settings put global global_http_proxy_port 0
adb -s %SER% shell settings put global global_http_proxy_exclusion_list ""

echo [3] à¸•à¸£à¸§à¸ˆ:
adb -s %SER% shell settings get global http_proxy
adb -s %SER% shell settings get global https_proxy

echo.
echo [4] restart network à¸‚à¸­à¸‡ MuMu ...
adb -s %SER% shell svc wifi disable
timeout /t 1 /nobreak >nul
adb -s %SER% shell svc wifi enable
timeout /t 2 /nobreak >nul

echo.
echo ============================================================
echo   DONE
echo.
echo   à¸–à¹‰à¸²à¹€à¸™à¹‡à¸•à¸¢à¸±à¸‡à¹„à¸¡à¹ˆà¸à¸¥à¸±à¸šà¸¡à¸²:
echo     1) à¹€à¸›à¸´à¸” MuMu
echo     2) Settings (à¹€à¸Ÿà¸·à¸­à¸‡) ^> Network ^& Internet ^> Wi-Fi
echo     3) à¹à¸•à¸°à¸„à¹‰à¸²à¸‡à¸—à¸µà¹ˆà¸Šà¸·à¹ˆà¸­ Wi-Fi
echo     4) Modify ^> Advanced ^> Proxy = None
echo     5) Save
echo.
echo   à¸«à¸£à¸·à¸­ reboot MuMu à¸à¹‡à¹„à¸”à¹‰:
echo     adb -s %SER% reboot
echo ============================================================
pause
