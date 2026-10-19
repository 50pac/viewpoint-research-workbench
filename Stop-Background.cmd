@echo off
setlocal
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\start_background.py" --stop
if errorlevel 1 (
    echo Workbench could not be stopped. See the message above.
    pause
    exit /b 1
)
exit /b 0
