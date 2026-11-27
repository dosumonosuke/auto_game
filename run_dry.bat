@echo off
chcp 65001 > nul
cd /d %~dp0
python -c "import pyautogui" 2> nul
if errorlevel 1 (
  python -m pip install -r requirements.txt
)
echo スターレイル用をドライランします（実際のクリックはしません）
python launcher.py --automation starrail_daily --dry-run
pause
