@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "GUI=%~dp0workbench_gui.py"
if exist "D:\Users\32213\miniconda3\pythonw.exe" (
  start "" "D:\Users\32213\miniconda3\pythonw.exe" "%GUI%"
  exit /b 0
)
if exist "D:\Users\32213\miniconda3\python.exe" (
  start "" "D:\Users\32213\miniconda3\python.exe" "%GUI%"
  exit /b 0
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%GUI%"
  exit /b 0
)
where python >nul 2>nul
if %errorlevel%==0 (
  start "" python "%GUI%"
  exit /b 0
)
echo Python not found. Please install Python 3.11+ with PySide6.
pause
