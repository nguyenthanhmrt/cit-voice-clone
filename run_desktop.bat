@echo off
setlocal
title CIT Voice Clone - Desktop App
cd /d "%~dp0"

where uv >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Khong tim thay uv. Cai dat uv truoc: https://docs.astral.sh/uv/
    pause
    exit /b 1
)

echo [+] Dang dong bo thu vien Desktop (uv sync --group desktop)...
uv sync --group desktop
if %errorlevel% neq 0 (
    echo [ERROR] uv sync that bai.
    pause
    exit /b 1
)

echo [+] Dang mo CIT Voice Clone...
".venv\Scripts\python.exe" -m app.desktop

if %errorlevel% neq 0 (
    echo [ERROR] Co loi xay ra khi chay ung dung!
    pause
    exit /b 1
)
