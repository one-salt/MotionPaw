@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=.venv\Scripts\python.exe"
if exist "runtime\python.exe" set "PY=runtime\python.exe"
"%PY%" -E -s -m tools.evaluate || exit /b 1
"%PY%" -E -s -m tools.desktop_check || exit /b 1
popd
