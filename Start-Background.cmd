@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Missing .venv Python. Install project dependencies first.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\start_background.py" %*
if errorlevel 1 (
    echo Workbench startup failed. See the message and log paths above.
    pause
    exit /b 1
)
exit /b 0
