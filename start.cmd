@echo off
setlocal
python -X utf8 "%~dp0start.py" %*
set "SYSPILOT_EXIT=%ERRORLEVEL%"
if not "%SYSPILOT_EXIT%"=="0" pause
exit /b %SYSPILOT_EXIT%
