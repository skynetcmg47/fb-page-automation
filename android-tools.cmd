@echo off
setlocal
title Android Tools
py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "LAUNCHER=py -3"
    goto launch
)
python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "LAUNCHER=python"
    goto launch
)
echo Python 3.9 or newer with Tcl/Tk support is required.
echo Install Python with Tcl/Tk selected, then run this launcher again.
pause
exit /b 1

:launch
for /f "delims=" %%P in ('%LAUNCHER% -c "import sys; print(sys.executable)"') do set "PYTHON=%%P"
for %%P in ("%PYTHON%") do set "PYTHONW=%%~dpPpythonw.exe"
if not exist "%PYTHONW%" (
    echo Windowless Python not found: "%PYTHONW%"
    pause
    exit /b 1
)
%LAUNCHER% -c "import subprocess, sys; subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)" "%PYTHONW%" "%~dp0android_tools.py"
if errorlevel 1 (
    echo Android Tools could not start. Check Python installation.
    pause
    exit /b 1
)
exit /b 0
