@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "P=.venv\Scripts\python.exe"
if exist "%P%" goto run
if exist ".venv" goto fail
py -3.12 -m venv .venv
if errorlevel 1 goto fail
:run
"%P%" -I -c "import sys; sys.exit(sys.version_info[:2] != (3,12) or sys.prefix == sys.base_prefix)"
if errorlevel 1 goto fail
"%P%" -m pip --isolated --require-virtualenv install -r requirements.lock
if errorlevel 1 goto fail
"%P%" -m pip --isolated --require-virtualenv install -e . --no-deps
if errorlevel 1 goto fail
"%P%" -m compileall -q src scripts tests
if errorlevel 1 goto fail
"%P%" scripts\reproduce_buy_side.py
if errorlevel 1 goto fail
"%P%" -m pytest -q tests\test_buy_side_brief.py tests\test_buy_side_bridge.py tests\test_buy_side_facts.py tests\test_buy_side_scope.py tests\test_buy_side_valuation.py tests\test_buy_side_result_brief.py tests\test_valuation_context.py tests\test_deep_research_pdf.py tests\test_course_pipeline.py
if errorlevel 1 goto fail
echo Verified. Open outputs\teaching-case\DeepCheck-002407.pdf or run Setup-DeepCheck.cmd.
pause
exit /b 0
:fail
echo Validation stopped. Check the first error above. Requires Git, Python 3.12 and access to the locked packages.
pause
exit /b 1
