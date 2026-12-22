@echo off
chcp 65001 >nul
title LGR Proxy Injector ^& Rotator
cd /d "%~dp0"
python proxy_injector.py
if errorlevel 1 (
    echo.
    echo [ERROR] proxy_injector.py exited with error.
    pause
)
