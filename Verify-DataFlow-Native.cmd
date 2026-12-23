@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=%~dp0.venv\Scripts\python.exe"
set "LOG=%~dp0native-verification.log"
echo Running DataFlow verification in the local Python environment...
echo DataFlow native verification > "%LOG%"
"%PYTHON%" --version >> "%LOG%" 2>&1
if errorlevel 1 goto failed
"%PYTHON%" -m pip check >> "%LOG%" 2>&1
if errorlevel 1 goto failed
"%PYTHON%" main.py --check-environment >> "%LOG%" 2>&1
if errorlevel 1 goto failed
set "QT_QPA_PLATFORM=offscreen"
"%PYTHON%" main.py --smoke-test >> "%LOG%" 2>&1
if errorlevel 1 goto failed
"%PYTHON%" -m pytest -q --tb=short >> "%LOG%" 2>&1
if errorlevel 1 goto failed
"%PYTHON%" -m ruff check . >> "%LOG%" 2>&1
if errorlevel 1 goto failed
echo Native verification passed. >> "%LOG%"
type "%LOG%"
pause
exit /b 0
:failed
echo Native verification failed. >> "%LOG%"
type "%LOG%"
pause
exit /b 1
