@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 goto directory_error

if exist ".venv\Scripts\python.exe" goto use_venv
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3.11 -c "import sys; raise SystemExit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 goto use_py

:try_python
where python >nul 2>nul
if not errorlevel 1 goto use_python
echo Python 3.11 or newer was not found. Install Python with Tcl/Tk support.
set "launch_exit=1"
goto finished

:use_venv
".venv\Scripts\python.exe" -m video_processor.launcher %*
set "launch_exit=%errorlevel%"
goto finished

:use_py
py -3.11 -m video_processor.launcher %*
set "launch_exit=%errorlevel%"
goto finished

:use_python
python -m video_processor.launcher %*
set "launch_exit=%errorlevel%"
goto finished

:directory_error
echo Cannot open application folder: "%~dp0"
pause
exit /b 1

:finished
if not "%launch_exit%"=="0" pause
popd
exit /b %launch_exit%
