@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\tools\install_v4.ps1"
if errorlevel 1 (echo 安裝沒有完成，請看上面的訊息。) else (echo 安裝完成，接著執行「2_開啟工作台_模擬」。)
pause
