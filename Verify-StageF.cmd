@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=%~dp0.venv\Scripts\python.exe"
set "LOG=%~dp0stage-f-verification.log"
echo DataFlow Stage F verification > "%LOG%"
call "%~dp0Verify-DataFlow-Native.cmd" <nul >> "%LOG%" 2>&1
if errorlevel 1 goto failed
call "%~dp0Benchmark-DataFlow.cmd" <nul >> "%LOG%" 2>&1
if errorlevel 1 goto failed
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0build-release.ps1" >> "%LOG%" 2>&1
if errorlevel 1 goto failed
type "%~dp0dist\release-check.json" >> "%LOG%"
echo Stage F verification passed. >> "%LOG%"
echo Stage F verification passed. See stage-f-verification.log.
pause
exit /b 0
:failed
echo Stage F verification failed. >> "%LOG%"
echo Stage F verification failed. See stage-f-verification.log.
pause
exit /b 1
