@echo off
setlocal
cd /d %~dp0
set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py"
if defined PY goto :pyfound
where python >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :pyfound
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
if defined PY goto :pyfound
for /d %%D in ("C:\Python3*") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
if not defined PY goto :nopython
:pyfound
"%PY%" -c "import pyautogui" >nul 2>&1
if errorlevel 1 (
  echo Installing required packages. This happens only on the first run.
  "%PY%" -m pip install -r requirements.txt
)
echo Calibration for Star Rail automation.
echo Open the game in fullscreen before calibrating.
echo For other automations, use the menu in run.bat.
"%PY%" calibrate.py --dir automations/starrail_daily
pause

:nopython
echo [ERROR] Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
echo and make sure "Add Python to PATH" is checked during setup.
echo Note: on a managed PC (school / company), installation may be blocked
echo by the administrator. In that case, use your own PC instead.
pause
exit /b 1
