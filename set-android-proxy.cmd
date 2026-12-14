@echo off
setlocal
title Android USB Proxy
cd /d "%~dp0"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "PYTHON=py -3"
    goto run
)
python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "PYTHON=python"
    goto run
)
echo Python 3.9 or newer is required. Install Python, then run this launcher again.
pause
exit /b 1

:run
%PYTHON% -u "%~dp0start_proxy.py" %*
set "RESULT=%errorlevel%"
echo.
if not "%RESULT%"=="0" echo Setup failed. See error above; relay details are in relay.log.
pause
exit /b %RESULT%
