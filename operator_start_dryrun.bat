@echo off
setlocal
cd /d %~dp0
rem Start local_operator in dry-run mode. No real keyboard/mouse input is sent.
rem ASCII only on purpose: Japanese text in .bat files can break on some PCs.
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
if not exist "local_operator\config.json" (
  copy "local_operator\config.example.json" "local_operator\config.json" >nul
  echo Created local_operator\config.json (dry_run stays ON)
)
if exist "local_operator\STOP" del "local_operator\STOP"
echo Starting local_operator (dry run). Press Ctrl+C in this window to stop.
"%PY%" -m local_operator.operator --config local_operator/config.json
pause
exit /b 0

:nopython
echo [ERROR] Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
echo and make sure "Add python.exe to PATH" is checked during setup.
pause
exit /b 1
