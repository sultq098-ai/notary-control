@echo off
cd /d "%~dp0"

set "PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
set "NOTARY_CONTROL_PASSWORD=123456"

if exist "%PYTHON%" (
  "%PYTHON%" "%~dp0app.py"
  goto end
)

py -3 "%~dp0app.py"
if %errorlevel% neq 0 (
  echo.
  echo Could not start the service.
  echo Please send me a screenshot of this window.
  pause
)

:end
