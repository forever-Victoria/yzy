@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动动态平衡评估系统...
start "" http://127.0.0.1:8765/
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --app-dir backend
