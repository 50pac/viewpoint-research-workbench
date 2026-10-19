@echo off
setlocal
call "%~dp0Stop-Background.cmd" %*
exit /b %errorlevel%
