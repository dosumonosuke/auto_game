@echo off
chcp 65001 > nul
cd /d %~dp0
where python > nul 2>&1
if errorlevel 1 (
  echo Python 3 が見つかりません。python.org から入れてください。
  pause
  exit /b 1
)
python -c "import pyautogui" 2> nul
if errorlevel 1 (
  python -m pip install -r requirements.txt
)
start "" pythonw gui.py
