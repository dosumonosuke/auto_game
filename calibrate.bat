@echo off
chcp 65001 > nul
cd /d %~dp0
python -c "import pyautogui" 2> nul
if errorlevel 1 (
  python -m pip install -r requirements.txt
)
echo スターレイル用の校正をします。対象ソフトを全画面で開いた状態で行ってください。
echo 他の自動化の校正は run.bat のメニューから選べます。
python calibrate.py --dir automations/starrail_daily
pause
