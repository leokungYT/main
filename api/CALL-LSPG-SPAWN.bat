@echo off
setlocal

echo ============================================================
echo   CALL-LSPG-SPAWN - kill à¹€à¸à¸¡ + spawn à¹ƒà¸«à¸¡à¹ˆ + hook à¸à¹ˆà¸­à¸™ resume
echo ============================================================
echo.
echo   1) à¸­à¸¢à¹ˆà¸²à¹€à¸›à¸´à¸” LGR à¹€à¸­à¸‡ â€” script spawn à¹ƒà¸«à¹‰
echo   2) à¸–à¹‰à¸² LGR à¹€à¸›à¸´à¸”à¸­à¸¢à¸¹à¹ˆ à¸ˆà¸°à¹‚à¸”à¸™ kill à¹à¸¥à¹‰à¸§ spawn à¹ƒà¸«à¸¡à¹ˆ
echo   3) hook à¸•à¸´à¸”à¸•à¸±à¹‰à¸‡ + resume â†’ à¹€à¸«à¹‡à¸™ decrypt à¸•à¸±à¹‰à¸‡à¹à¸•à¹ˆ splash
echo.
pause

echo [1] python runner SPAWN ...
python C:\Users\Administrator\Downloads\LGR\api\run_frida_spawn.py C:\Users\Administrator\Downloads\LGR\api\frida_call_lspg.js

pause
