@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在检查依赖...
python -m pip install -r requirements.txt --quiet --disable-pip-version-check
if errorlevel 1 (
  echo 依赖安装失败，请确认已安装 Python 3.9+ 并联网后重试。
  pause
  exit /b 1
)
python phonepad.py %*
pause