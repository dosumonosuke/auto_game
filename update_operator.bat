@echo off
setlocal
rem ===========================================================
rem  auto_game updater - double-click this file to update the
rem  local operator to the latest version from GitHub.
rem  Your config.json (settings) and out folder (logs/photos)
rem  are NOT overwritten: the GitHub zip does not contain them.
rem ===========================================================
set "DEST=C:\muse\auto_game-main"
set "WORK=%TEMP%\auto_game_update"
set "ZIP=%TEMP%\auto_game_main.zip"
set "ZIPURL=https://github.com/dosumonosuke/auto_game/archive/refs/heads/main.zip"

echo === auto_game updater ===
echo.
echo NOTE: Stop the operator first (Ctrl+C in its window).
echo.
echo [1/4] Downloading latest code from GitHub...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%ZIPURL%' -OutFile '%ZIP%'"
if errorlevel 1 goto fail

echo [2/4] Extracting...
if exist "%WORK%" rmdir /s /q "%WORK%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Path '%ZIP%' -DestinationPath '%WORK%' -Force"
if errorlevel 1 goto fail

echo [3/4] Copying files over %DEST% ...
xcopy "%WORK%\auto_game-main\*" "%DEST%\" /E /Y /Q >nul
if errorlevel 1 goto fail

echo [4/4] Fixing config (measured 2026-11-30: steering_sign=1, px_per_degree=14, no-button camera)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p='%DEST%\local_operator\config.json'; $c=Get-Content $p -Raw -Encoding UTF8 | ConvertFrom-Json; $c.walker.steering_sign=1; $c.walker.px_per_degree=14; $c.walker | Add-Member -Force turn_align_walk_sec 0.35; if(-not $c.input){ $c | Add-Member -Force input ([pscustomobject]@{}) }; $c.input | Add-Member -Force drag_button $false; $c | Add-Member -Force game_exe 'StarRail.exe'; $c | ConvertTo-Json -Depth 10 | Set-Content $p -Encoding UTF8"

echo.
echo Version after update:
findstr /C:"steering_sign" "%DEST%\local_operator\config.json"
findstr /C:"__version__" "%DEST%\local_operator\__init__.py"
echo.
echo DONE. The operator is up to date.
echo Next: start the operator again, then tell Muse.
pause
exit /b 0

:fail
echo.
echo FAILED. Please send a photo of this window to Muse.
pause
exit /b 1
