@echo off
setlocal
cd /d "%~dp0"
echo DataFlow - Stage C processing engine verification
if not exist ".venv\Scripts\python.exe" (
    echo DataFlow environment is missing. Run Setup-DataFlow.cmd first.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m dataflow.engine.demo
if errorlevel 1 (
    echo Stage C sample verification failed. Review the error above.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m pytest -q tests/test_rules.py tests/test_pipeline.py
if errorlevel 1 (
    echo Stage C automated tests failed. Review the error above.
    pause
    exit /b 1
)
echo.
echo Stage C engine verification passed.
pause
exit /b 0
