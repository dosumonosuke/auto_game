@echo off
setlocal
rem Start local_operator (real input) AS ADMIN. Double-click this file.
rem ASCII only on purpose: Japanese text in .bat files can break on some PCs.
rem If the one-time task is registered (operator_autostart_setup.bat), start through it:
rem admin rights, no Yes/No screen, no window.
schtasks /query /tn auto_game_operator >nul 2>&1
if errorlevel 1 goto :noTask
cd /d "%~dp0"
if exist "local_operator\STOP" del "local_operator\STOP"
if exist "local_operator\QUIT" del "local_operator\QUIT"
schtasks /run /tn auto_game_operator >nul
if errorlevel 1 goto :noTask
echo local_operator started in the background (admin, no window).
echo To stop it: operator_quit.bat
timeout /t 3 >nul
exit /b 0
:noTask
rem StarRail.exe runs as ADMIN (requireAdministrator in its manifest).
rem Windows (UIPI) silently drops keys/mouse sent from a normal-rights program
rem to an admin window, so this tool must run as admin too.
net session >nul 2>&1
if not errorlevel 1 goto :isadmin
echo Asking Windows for admin rights. Please click "Yes" on the next screen.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b 0
:isadmin
cd /d "%~dp0"
if exist "local_operator\STOP" (
  del "local_operator\STOP"
  echo Old STOP file removed. The operator will run.
)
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
echo Starting local_operator as admin. Close this window or run operator_stop.bat to stop.
"%PY%" -m local_operator.operator
pause
exit /b 0

:nopython
echo [ERROR] Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
pause
exit /b 1