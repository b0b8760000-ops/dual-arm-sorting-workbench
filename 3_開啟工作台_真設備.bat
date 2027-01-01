@echo off
chcp 65001 >nul
title V4 REAL ROBOT ARMS - close this window to stop
color 4F
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
set V4_DEVICES=real
cd /d "%~dp0app\v4"
"%~dp0app\.venv-web\Scripts\python.exe" server.py --real --ask --open
pause
