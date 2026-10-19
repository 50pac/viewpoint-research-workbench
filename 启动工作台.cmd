@echo off
setlocal
call "%~dp0Start-Background.cmd" %*
exit /b %errorlevel%
