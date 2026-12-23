@echo off
setlocal
cd /d "%~dp0"
echo DataFlow - Stage D integration verification
if not exist ".venv\Scripts\python.exe" (
    echo DataFlow environment is missing. Run Setup-DataFlow.cmd first.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m pytest -q tests/test_stage_d.py
if errorlevel 1 (
    echo Stage D verification failed. Review the error above.
    pause
    exit /b 1
)
echo.
echo Stage D verification passed.
pause
exit /b 0
