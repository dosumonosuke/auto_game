@echo off
setlocal
cd /d %~dp0
rem Quit local_operator completely (it exits within a few seconds). ASCII only on purpose.
if not exist "local_operator\out" mkdir "local_operator\out"
type nul > "local_operator\QUIT"
echo QUIT signal placed. local_operator will exit within a few seconds.
pause
