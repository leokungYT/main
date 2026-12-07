@echo off
setlocal

echo ============================================================
echo   CALL-SCANDUMP - scan + dump raw bytes à¹€à¸›à¹‡à¸™à¹„à¸Ÿà¸¥à¹Œ
echo ============================================================
echo.
echo   1) LGR à¸—à¸µà¹ˆ Main Stage à¸„à¹‰à¸²à¸‡à¹„à¸§à¹‰
echo   2) à¸à¹ˆà¸­à¸™à¸£à¸±à¸™ à¸„à¸¥à¸´à¸ Shop à¸«à¸£à¸·à¸­ Gacha à¹ƒà¸«à¹‰à¸¡à¸µ HTTP traffic à¸ªà¸”
echo   3) à¸à¸” Enter
echo.
pause

echo [1] run dumper ...
python C:\Users\Administrator\Downloads\LGR\api\run_frida_dump.py C:\Users\Administrator\Downloads\LGR\api\frida_scan_mem.js

pause
