@echo off
setlocal
cd /d "%~dp0"
echo DataFlow - Phase 1 setup
echo This checks Python 3.12-3.14 (64-bit), installs missing dependencies and runs the tests.
echo.
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0setup.ps1" -InstallPythonIfMissing
if errorlevel 1 (
    echo.
    echo Setup did not finish. Review the error above.
    pause
    exit /b 1
)
echo.
echo All setup checks passed. Opening DataFlow...
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py"
if errorlevel 1 (
    echo DataFlow failed to launch. Review the error above.
    pause
    exit /b 1
)
exit /b 0
