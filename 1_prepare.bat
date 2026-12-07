@echo off
chcp 65001 >nul
cd /d "%~dp0"
python make_subs.py prep
if %errorlevel% equ 0 (
    explorer "%~dp0Work"
)
echo.
pause
