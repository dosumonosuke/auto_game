@echo off
setlocal
rem ONE-TIME setup: register the task that starts local_operator as ADMIN with NO prompt and NO window.
rem After this, operator_start.bat starts it without the Yes/No screen.
rem ASCII only on purpose.
net session >nul 2>&1
if not errorlevel 1 goto :isadmin
echo Asking Windows for admin rights. Please click "Yes" on the next screen.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b 0
:isadmin
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0local_operator\register_task.ps1" -Root "%~dp0."
if errorlevel 1 goto :failed
echo.
echo Done. From now on, operator_start.bat starts the operator without asking.
pause
exit /b 0
:failed
echo [ERROR] Registration failed. Please send a photo of this window to Muse.
pause
exit /b 1
