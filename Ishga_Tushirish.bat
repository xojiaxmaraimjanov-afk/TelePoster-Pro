@echo off
chcp 65001 > nul
color 0A
title TelePoster Pro - Avtomatik Boshqaruv
cd /d "%~dp0"

echo ======================================================================
echo           🚀 TelePoster Pro - Telegram Avto-Post Tizimi
echo ======================================================================
echo.
echo  [+] Loyiha manzili: %~dp0
echo  [+] Kanal:          @kino_goldiz
echo  [+] Bot:            @TelePoster_Pro_bot
echo.

if not exist ".env" (
    echo [OGOHLANTIRISH] .env fayli topilmadi! .env.example dan nusxa olinmoqda...
    copy .env.example .env > nul
)

if not exist "venv\Scripts\python.exe" (
    echo [INFO] Virtual muhit (venv) topilmadi. Avtomatik yaratilmoqda...
    python -m venv venv
    if errorlevel 1 (
        echo [XATO] Python o'rnatilmagan yoki PATH ga qo'shilmagan!
        pause
        exit /b
    )
    echo [INFO] Kutubxonalar o'rnatilmoqda (iltimos kuting)...
    venv\Scripts\pip install -r requirements.txt
)

echo  ----------------------------------------------------------------------
echo  Bot ishga tushirilmoqda... Barcha jarayonlar shu oynada ko'rinadi!
echo  (Dasturni to'xtatish uchun oynani yopishingiz kifoya)
echo  ----------------------------------------------------------------------
echo.

set FAILS=0
:loop
venv\Scripts\python.exe main.py
if %errorlevel%==0 goto end
set /a FAILS+=1
if %FAILS% GEQ 5 (
    echo.
    echo ======================================================================
    echo  [XATO] Bot ketma-ket 5 marta to'xtadi. Cheksiz takrorlanish to'xtatildi.
    echo  Iltimos, logs\bot.log faylini tekshiring.
    echo ======================================================================
    goto end
)
echo.
echo [OGOHLANTIRISH] Bot to'xtadi (%FAILS%/5). 10 soniyadan so'ng qayta uriniladi...
timeout /t 10
goto loop

:end
pause
