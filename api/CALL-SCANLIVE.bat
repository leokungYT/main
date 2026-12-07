@echo off
setlocal

echo ============================================================
echo   CALL-SCANLIVE - scan RAM à¸—à¸¸à¸ 0.5 à¸§à¸´à¸™à¸²à¸—à¸µ à¸™à¸²à¸™ 2 à¸™à¸²à¸—à¸µ
echo              à¸„à¸¥à¸´à¸ Shop/Gacha/Mission à¸‚à¸“à¸° scan
echo ============================================================
echo.
echo   1) LGR à¸­à¸¢à¸¹à¹ˆà¸—à¸µà¹ˆ Main Stage
echo   2) à¸à¸” Enter à¹ƒà¸™ cmd à¸™à¸µà¹‰
echo   3) à¹„à¸›à¸—à¸µà¹ˆ MuMu â†’ à¸„à¸¥à¸´à¸ SHOP (à¸›à¸¸à¹ˆà¸¡ shop à¸¥à¹ˆà¸²à¸‡) à¸«à¸£à¸·à¸­ GIFTBOX
echo      â†’ à¹€à¸à¸¡à¸ˆà¸°à¸¢à¸´à¸‡ /shop /gift à¸—à¸±à¸™à¸—à¸µ
echo   4) Script scan à¸‹à¹‰à¸³à¹† à¸ˆà¸°à¸ˆà¸±à¸š request à¸—à¸µà¹ˆà¸¢à¸±à¸‡ fresh à¸­à¸¢à¸¹à¹ˆà¹ƒà¸™ heap
echo.
pause

echo [1] start live scanner + dumper ...
python C:\Users\Administrator\Downloads\LGR\api\run_frida_dump.py C:\Users\Administrator\Downloads\LGR\api\frida_scan_live.js

pause
