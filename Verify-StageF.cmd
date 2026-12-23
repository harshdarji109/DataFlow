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
set "REPORT=%~dp0dist\standalone-check.json"
if exist "%REPORT%" del "%REPORT%"
set "PYTHONPATH="
set "PYTHONHOME="
set "PATH=%SystemRoot%\System32;%SystemRoot%"
pushd "%~dp0dist\DataFlow"
start "" /wait "%CD%\DataFlow.exe" --release-test --verification-report "%REPORT%"
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" goto failed
if not exist "%REPORT%" goto failed
type "%REPORT%" >> "%LOG%"
echo Stage F verification passed. >> "%LOG%"
echo Stage F verification passed. See stage-f-verification.log.
pause
exit /b 0
:failed
echo Stage F verification failed. >> "%LOG%"
echo Stage F verification failed. See stage-f-verification.log.
pause
exit /b 1
