@echo off
setlocal
cd /d %~dp0
echo Running probe_read (read-only diagnosis). No game input is sent.
where py >nul 2>&1
if errorlevel 1 goto :nopython
py -m local_operator.probe_read
echo.
pause
exit /b 0
:nopython
echo [ERROR] Python launcher (py) was not found.
pause
exit /b 1
