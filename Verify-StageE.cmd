@echo off
setlocal
cd /d "%~dp0"
echo DataFlow - Stage E advanced workflow verification
if not exist ".venv\Scripts\python.exe" (
    echo DataFlow environment is missing. Run Setup-DataFlow.cmd first.
    pause
    exit /b 1
)
set "QT_QPA_PLATFORM=offscreen"
set "LOG=%~dp0stage-e-verification.log"
if /I "%~1"=="--desktop" (
    set "QT_QPA_PLATFORM=windows"
    set "LOG=%~dp0stage-e-desktop-verification.log"
)
"%~dp0.venv\Scripts\python.exe" -m pytest -q tests/test_stage_e.py > "%LOG%" 2>&1
if errorlevel 1 (
    type "%LOG%"
    echo Stage E verification failed. Review the error above.
    pause
    exit /b 1
)
type "%LOG%"
echo.
echo Stage E verification passed.
pause
exit /b 0
