@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo   COLLECT CREDS - XML -^> decrypt -^> login -^> creds.json
echo ============================================================
echo.

if "%LGR_AES_KEY%"=="" (
    echo [!] env LGR_AES_KEY not set
    echo     set LGR_AES_KEY=^<hex 32 or 64^>
    echo     à¹à¸¥à¹‰à¸§à¸£à¸±à¸™à¹ƒà¸«à¸¡à¹ˆ
    pause
    endlocal
    exit /b 1
)
echo [*] key    = %LGR_AES_KEY:~0,8%...%LGR_AES_KEY:~-8%
echo [*] creds  = creds.json

if "%1"=="" (
    echo [*] usage:
    echo     COLLECT-CREDS.bat ^<xml-dir^>            à¸£à¸±à¸™ folder
    echo     COLLECT-CREDS.bat ^<xml-dir^> --gift     à¹€à¸à¹‡à¸š gift à¸”à¹‰à¸§à¸¢
    echo     COLLECT-CREDS.bat ^<xml-dir^> --force    à¹€à¸‚à¸µà¸¢à¸™à¸—à¸±à¸šà¸‚à¸­à¸‡à¹€à¸à¹ˆà¸²
    echo.
    pause
    endlocal
    exit /b 1
)

python -X utf8 collect_creds.py --xml-dir "%1" %2 %3 %4 %5

pause
endlocal
