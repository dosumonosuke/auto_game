@echo off
setlocal
cd /d %~dp0
rem Emergency stop for local_operator: creates the STOP file it watches for.
rem ASCII only on purpose: Japanese text in .bat files can break on some PCs.
if not exist "local_operator\out" mkdir "local_operator\out"
type nul > "local_operator\STOP"
echo STOP signal placed. local_operator will halt within a few seconds.
pause
