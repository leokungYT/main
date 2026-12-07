@echo off
chcp 65001 >nul
title NoelAPI_Web Dependency Installer
cd /d "%~dp0"

echo.
echo ====================================================
echo  NoelAPI_Web - Install Python Packages (pip)
echo ====================================================
echo.

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

"%PY%" --version >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Python is not installed or not in PATH!
    echo [INFO] Download Python 3.11+ from: https://www.python.org/downloads/
    pause
    exit /b 1
)

echo Using Python:
"%PY%" --version
echo.

echo [1/4] Upgrading pip...
"%PY%" -m pip install --upgrade pip

echo.
echo [2/4] Installing requests...
"%PY%" -m pip install requests

echo.
echo [3/4] Installing msgpack...
"%PY%" -m pip install msgpack

echo.
echo [4/4] Installing pycryptodome...
"%PY%" -m pip install pycryptodome

echo.
echo [Verify] Checking imports...
"%PY%" -c "import requests, msgpack, Crypto; print('[OK] requests, msgpack, pycryptodome ready!')"
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Package verification failed!
    pause
    exit /b 1
)

echo.
echo ====================================================
echo  Installation Complete! Run WEB.bat to start.
echo ====================================================
echo.
pause
