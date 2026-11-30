@echo off
chcp 65001 >nul
title GitHub Desktopda Ochish

set GITHUB_DESKTOP="C:\Users\xojia\AppData\Local\GitHubDesktop\GitHubDesktop.exe"
set REPO_DIR=%~dp0

if exist %GITHUB_DESKTOP% (
    start "" %GITHUB_DESKTOP% "%REPO_DIR%"
) else (
    echo GitHub Desktop dasturi topilmadi.
    pause
)
