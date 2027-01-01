@echo off
chcp 65001 >nul
title 工作台（模擬設備，不會動到真的手臂）－關掉這個視窗就關掉
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
set V4_DEVICES=
cd /d "%~dp0app\v4"
"%~dp0app\.venv-web\Scripts\python.exe" server.py --open
if errorlevel 1 pause
