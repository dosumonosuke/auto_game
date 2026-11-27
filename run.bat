@echo off
chcp 65001 > nul
cd /d %~dp0
where python > nul 2>&1
if errorlevel 1 (
  echo Python 3 が見つかりません。python.org から入れて、インストール時に Add Python to PATH にチェックしてください。
  pause
  exit /b 1
)
python -c "import pyautogui" 2> nul
if errorlevel 1 (
  echo 必要な部品をインストールします（初回のみ）...
  python -m pip install -r requirements.txt
)
python launcher.py
pause
