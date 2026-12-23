@echo off
setlocal
cd /d "%~dp0"
set "LOG=%~dp0build-release.log"
echo Building DataFlow Windows package. See build-release.log for progress.
"%~dp0.venv\Scripts\python.exe" -m PyInstaller --noconfirm DataFlow.spec > "%LOG%" 2>&1
if errorlevel 1 goto failed
if exist "%~dp0dist\release-check.json" del "%~dp0dist\release-check.json"
xcopy "%~dp0samples" "%~dp0dist\DataFlow\samples\" /E /I /Y >> "%LOG%"
if errorlevel 1 goto failed
xcopy "%~dp0docs" "%~dp0dist\DataFlow\docs\" /E /I /Y >> "%LOG%"
if errorlevel 1 goto failed
copy /Y "%~dp0README.md" "%~dp0dist\DataFlow\README.md" >> "%LOG%"
if errorlevel 1 goto failed
echo Running isolated packaged acceptance checks... >> "%LOG%"
start "" /wait "%~dp0dist\DataFlow\DataFlow.exe" --release-test --verification-report "%~dp0dist\release-check.json"
if errorlevel 1 goto failed
if not exist "%~dp0dist\release-check.json" goto failed
type "%~dp0dist\release-check.json" >> "%LOG%"
echo PACKAGED ACCEPTANCE PASSED >> "%LOG%"
echo Build passed. Launch dist\DataFlow\DataFlow.exe or copy the entire DataFlow folder.
pause
exit /b 0
:failed
echo BUILD OR PACKAGED ACCEPTANCE FAILED >> "%LOG%"
echo Build or packaged acceptance failed. Review build-release.log and dist\release-check.json if present.
pause
exit /b 1

