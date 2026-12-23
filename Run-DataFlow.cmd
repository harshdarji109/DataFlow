@echo off
setlocal
cd /d "%~dp0"
echo DataFlow - Verify and launch
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0setup.ps1" -VerifyOnly
if errorlevel 1 (
    echo.
    echo Verification failed. Review the error above.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py"
if errorlevel 1 (
    echo DataFlow failed to launch. Review the error above.
    pause
    exit /b 1
)
exit /b 0
