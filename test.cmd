@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=.venv\Scripts\python.exe"
if exist "runtime\python.exe" set "PY=runtime\python.exe"
if not exist "%PY%" (
    echo Run setup.cmd first.
    exit /b 1
)
"%PY%" -E -s -m pytest -q -rA > reports\pytest.txt
if errorlevel 1 (
    type reports\pytest.txt
    exit /b 1
)
type reports\pytest.txt
"%PY%" -E -s -m tools.acceptance || exit /b 1
popd
