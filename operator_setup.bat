@echo off
setlocal
cd /d %~dp0
rem One-time setup for local_operator: creates config.json and installs packages.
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
) else (
  echo local_operator\config.json already exists. Keeping it.
)
echo Installing required packages. This can take a few minutes...
"%PY%" -m pip install -r requirements-local-operator.txt
if errorlevel 1 goto :failed
echo.
echo Setup finished. Next: double-click operator_start_dryrun.bat
pause
exit /b 0

:failed
echo.
echo [ERROR] Package install failed. Please copy the text above and show it to Muse.
pause
exit /b 1

:nopython
echo [ERROR] Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
echo and make sure "Add python.exe to PATH" is checked during setup.
pause
exit /b 1
