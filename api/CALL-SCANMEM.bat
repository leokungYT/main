@echo off
setlocal

echo ============================================================
echo   CALL-SCANMEM - frida attach + scan RAM (à¹„à¸¡à¹ˆ hook, à¹„à¸¡à¹ˆà¸„à¸£à¸±à¸Š)
echo ============================================================
echo.
echo   1) à¹€à¸›à¸´à¸” LGR à¹ƒà¸«à¹‰à¸–à¸¶à¸‡ Main Stage à¸à¹ˆà¸­à¸™ (session active)
echo   2) à¸­à¸¢à¹ˆà¸²à¸›à¸´à¸”à¹€à¸à¸¡
echo   3) à¸à¸” Enter â†’ script attach + scan memory
echo.
pause

echo [1] à¸¥à¹‰à¸²à¸‡ iptables noise à¸ˆà¸²à¸à¸£à¸­à¸šà¸à¹ˆà¸­à¸™ ...
adb -s 127.0.0.1:7555 shell "su -c 'iptables -t nat -F OUTPUT 2>/dev/null'" >nul 2>&1

echo [2] run scanner + dumper (save to api\dumps\) ...
python C:\Users\Administrator\Downloads\LGR\api\run_frida_dump.py C:\Users\Administrator\Downloads\LGR\api\frida_scan_mem.js

pause
