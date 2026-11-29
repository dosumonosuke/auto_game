@echo off
setlocal
cd /d %~dp0
rem Easy launcher for local_operator (GUI). Double-click this file.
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
"%PY%" -m local_operator.launcher_gui
if errorlevel 1 pause
exit /b 0

:nopython
echo [ERROR] Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
echo and make sure "Add python.exe to PATH" is checked during setup.
pause
exit /b 1
