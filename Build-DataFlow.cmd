@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0build-release.ps1" > build-release.log 2>&1
set "RESULT=%ERRORLEVEL%"
type build-release.log
pause
exit /b %RESULT%
