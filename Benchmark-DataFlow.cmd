@echo off
setlocal
cd /d "%~dp0"
echo Running DataFlow synthetic benchmark: 600, 6000, 30000 rows.
"%~dp0.venv\Scripts\python.exe" -m benchmarks.benchmark_pipeline > "%~dp0benchmark-run.log" 2>&1
if errorlevel 1 (
    type "%~dp0benchmark-run.log"
    echo Benchmark failed.
    pause
    exit /b 1
)
type "%~dp0benchmark-run.log"
echo Benchmark complete. Results: benchmarks\results.json
pause
