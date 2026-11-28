@echo off
echo Dang dung CIT Voice Clone (cong 8002)...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8002 ^| findstr LISTENING 2^>nul') do (
    taskkill /f /pid %%a >nul 2>&1
)
echo Da dung.
