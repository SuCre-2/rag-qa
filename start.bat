@echo off
chcp 936 >nul
cd /d "%~dp0"

echo ==========================================
echo   网络知识问答系统
echo ==========================================

curl -s -m 2 http://127.0.0.1:8000/api/health >nul 2>nul
if not errorlevel 1 (
  echo [提示] 服务已经在运行，正在打开浏览器...
  start "" http://127.0.0.1:8000
  pause
  exit /b 0
)

netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>nul
if not errorlevel 1 (
  echo [错误] 8000 端口被其他程序占用，请先关闭占用进程：
  echo        netstat -ano ^| findstr :8000
  echo        taskkill /PID 进程号 /F
  pause
  exit /b 1
)

set "PY=python"
if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  echo [环境] 未找到 .venv，使用系统 python
)

"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo [错误] 找不到可用的 Python，请安装 3.10+ 或创建虚拟环境
  pause
  exit /b 1
)

if not exist ".env" (
  if exist ".env.example" copy ".env.example" ".env" >nul
)

echo 启动中... 就绪后会自动打开浏览器 http://127.0.0.1:8000
echo （首次启动需加载嵌入模型与索引，约 1-2 分钟）
echo.
start "" powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 120;$i++){ try { Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 2 -UseBasicParsing | Out-Null; Start-Process 'http://127.0.0.1:8000'; break } catch { Start-Sleep -Seconds 2 } }"
"%PY%" -m uvicorn app.api:app --host 127.0.0.1 --port 8000
pause
