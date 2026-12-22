@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if exist "runtime\python.exe" set "PY=runtime\python.exe"
"%PY%" -E -s -m tools.openmv_start COM7
if errorlevel 1 (
    echo OpenMV startup failed. Check the device, USB port, and error above.
    pause
    popd
    exit /b 1
)
"%PY%" -E -s -m motionpaw --desktop --openmv COM7 %*
set "result=%errorlevel%"
popd
exit /b %result%
