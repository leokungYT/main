@echo off
chcp 65001 >nul
cd /d "%~dp0"
title LGR Emu ExpressVPN Switcher (fixnet1 Auto-Recover)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" emu_expressvpn_switcher.py %*
) else (
    python emu_expressvpn_switcher.py %*
)
if errorlevel 1 pause
