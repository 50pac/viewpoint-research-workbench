@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
echo Deep Check - Windows course launcher
echo Offline demo: open DeepCheck.html in this folder. No installation required.
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PY312="
if exist ".venv\Scripts\python.exe" goto existing
if exist ".venv" goto broken
py -3.12 -I -c "import sys; sys.exit(sys.version_info[:2] != (3,12))" >nul 2>&1
if not errorlevel 1 goto launcher
for /f "delims=" %%I in ('uv python find --offline --no-python-downloads --system 3.12 2^>nul') do set "PY312=%%I"
if defined PY312 goto uvpython
python -I -c "import sys; sys.exit(sys.version_info[:2] != (3,12))" >nul 2>&1
if errorlevel 1 goto missing
python -I scripts\setup_course.py
goto status

:existing
".venv\Scripts\python.exe" -I scripts\setup_course.py --local
goto status
:launcher
py -3.12 -I scripts\setup_course.py
goto status
:uvpython
"%PY312%" -I scripts\setup_course.py
:status
if not errorlevel 1 exit /b 0
echo Setup or launch failed. Check the message above.
goto failed

:broken
echo Existing .venv is incomplete. Keep it intact and extract the project into a fresh folder.
goto failed
:missing
echo Install 64-bit Python 3.12 from python.org or run "uv python install 3.12", then retry.
:failed
echo For the offline course demo, double-click DeepCheck.html.
pause
exit /b 1
