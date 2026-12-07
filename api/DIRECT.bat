@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo   DIRECT - xml -^> decrypt -^> login -^> gift -^> print
echo            à¹„à¸¡à¹ˆà¹à¸•à¸° MuMu, à¹„à¸¡à¹ˆà¹€à¸à¹‡à¸š creds.json, à¸ˆà¸šà¹ƒà¸™à¸£à¸±à¸™à¹€à¸”à¸µà¸¢à¸§
echo ============================================================
echo.

if "%LGR_AES_KEY%"=="" (
    echo [!] env LGR_AES_KEY not set
    echo     set LGR_AES_KEY=^<hex 32 or 64^>
    pause
    endlocal
    exit /b 1
)
echo [*] key = %LGR_AES_KEY:~0,8%...%LGR_AES_KEY:~-8%

if "%1"=="" (
    echo.
    echo usage:
    echo   DIRECT.bat ^<file.xml^>                     à¹„à¸Ÿà¸¥à¹Œà¹€à¸”à¸µà¸¢à¸§, à¹à¸„à¹ˆ login+home
    echo   DIRECT.bat ^<file.xml^> --gift              à¹€à¸à¹‡à¸š gift à¸”à¹‰à¸§à¸¢
    echo   DIRECT.bat ^<folder^>                       à¸—à¸±à¹‰à¸‡ folder
    echo   DIRECT.bat ^<folder^> --gift --limit 20     20 à¹„à¸Ÿà¸¥à¹Œà¹à¸£à¸, à¹€à¸à¹‡à¸š gift
    echo   DIRECT.bat ^<file.xml^> --dump              à¸žà¸´à¸¡à¸žà¹Œ req/res à¸”à¸´à¸š
    echo.
    pause
    endlocal
    exit /b 1
)

if exist "%~1\*" (
    python -X utf8 xml_fire.py --xml-dir "%~1" %2 %3 %4 %5 %6 %7 %8 %9
) else (
    python -X utf8 xml_fire.py --xml "%~1" %2 %3 %4 %5 %6 %7 %8 %9
)

pause
endlocal
