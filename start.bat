@echo off
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python not found. Please install Python 3.9+ from https://www.python.org/downloads/
  pause
  exit /b 1
)
%PY% -c "import aiohttp, pynput, qrcode, pyperclip" >nul 2>nul
if errorlevel 1 (
  echo Installing dependencies...
  %PY% -m pip install -r requirements.txt --disable-pip-version-check
  if errorlevel 1 (
    echo Retry with Tsinghua mirror...
    %PY% -m pip install -r requirements.txt --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple
  )
  if errorlevel 1 (
    echo Dependency installation failed. Check network and retry.
    pause
    exit /b 1
  )
)
%PY% phonepad.py %*
pause
