@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==========================================
echo   首次环境安装（换电脑时运行一次）
echo ==========================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Python。请先安装 Python 3.10-3.12 并勾选 "Add to PATH"
  pause
  exit /b 1
)

echo [1/5] 创建虚拟环境 .venv
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
)

echo [2/5] 升级 pip
".venv\Scripts\python.exe" -m pip install --upgrade pip

echo [3/5] 安装依赖（约 5-10 分钟）
".venv\Scripts\python.exe" -m pip install -r requirements.txt

echo [4/5] 安装 CUDA 版 PyTorch（无 N 卡可跳过，安装 CPU 版）
".venv\Scripts\python.exe" -m pip install torch --index-url https://download.pytorch.org/whl/cu126

echo [5/5] 生成 .env
if not exist ".env" (
  if exist ".env.example" copy ".env.example" ".env" >nul
  echo     已生成 .env，请填入 DEEPSEEK_API_KEY
)

echo.
echo ==========================================
echo   安装完成，接下来手动做两件事：
echo   1) 拷入 models\bge-m3（2.2G），或运行：
echo        .venv\Scripts\python.exe scripts\download_model.py
echo   2) 建库：
echo        .venv\Scripts\python.exe scripts\ingest.py --rebuild
echo   然后双击 start.bat 启动
echo ==========================================
pause
