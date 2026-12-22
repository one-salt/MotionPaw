@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if exist "runtime\python.exe" set "PY=runtime\python.exe"
"%PY%" -E -s -m motionpaw --desktop %*
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
