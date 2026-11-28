@echo off
setlocal
title CIT Voice Clone - Web UI
cd /d "%~dp0"

where uv >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Khong tim thay uv. Cai dat uv truoc: https://docs.astral.sh/uv/
    pause
    exit /b 1
)

echo [+] Dang dong bo thu vien (uv sync)...
uv sync
if %errorlevel% neq 0 (
    echo [ERROR] uv sync that bai.
    pause
    exit /b 1
)

echo [+] Dang khoi dong CIT Voice Clone tai http://127.0.0.1:8002 ...
start http://127.0.0.1:8002
".venv\Scripts\python.exe" -m app.server

if %errorlevel% neq 0 (
    echo [ERROR] Co loi xay ra khi chay may chu!
    pause
    exit /b 1
)
