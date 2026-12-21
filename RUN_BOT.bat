@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo =========================================================
echo   ICE-EDGE TELEGRAM BOT v1.5 (Engine v4.5 + Odds API)
echo =========================================================
echo.

if not exist ".env" (
    echo [!] Fayl .env ne nayden! Skopiruy .env.example v .env.
    pause
    exit /b 1
)

python -c "import aiogram, requests, aiohttp_socks" 2>nul
if errorlevel 1 (
    echo Ustanavlivayu zavisimosti iz requirements.txt...
    python -m pip install -r requirements.txt
)

python bot.py
echo.
pause
