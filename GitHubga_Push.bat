@echo off
chcp 65001 >nul
title TelePoster Pro - GitHubga Yuklash
color 0b

echo ==============================================================
echo        TelePoster Pro - GitHubga Yuklash Tizimi
echo ==============================================================
echo.
echo Repozitoriya: https://github.com/xojiaxmaraimjanov-afk/TelePoster-Pro.git
echo Tarmoq: main
echo.

set GIT_EXE="C:\Users\xojia\AppData\Local\GitHubDesktop\app-3.7.1\resources\app\git\cmd\git.exe"

if not exist %GIT_EXE% (
    set GIT_EXE=git
)

echo [1/3] Fayllar tekshirilmoqda...
%GIT_EXE% add .

echo [2/3] O'zgarishlar saqlanmoqda (commit)...
%GIT_EXE% commit -m "TelePoster Pro yangilanishi" >nul 2>&1

echo [3/3] GitHubga yuklanmoqda (Push)...
%GIT_EXE% push -u origin main

echo.
if %errorlevel% equ 0 (
    echo ==============================================================
    echo [MUVAFFAQIYATLI] Loyiha GitHubga muvaffaqiyatli yuklandi!
    echo Havola: https://github.com/xojiaxmaraimjanov-afk/TelePoster-Pro
    echo ==============================================================
) else (
    echo ==============================================================
    echo [ESLATMA] Agar login so'ralsa, brauzer orqali ruxsat bering
    echo yoki GitHub Desktop dasturidan foydalaning.
    echo ==============================================================
)
echo.
pause
