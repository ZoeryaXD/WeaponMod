@echo off
cd /d "%~dp0"
py "%~dp0weaponmod_gui.py"
if errorlevel 1 pause
