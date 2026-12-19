@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ==========================================
echo   后台入库 worker（上传资料需要它）
echo ==========================================
"%PY%" -u scripts\worker.py
pause
