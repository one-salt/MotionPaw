@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist "runtime\python.exe" (
    runtime\python.exe -E -s -m tools.model
    if errorlevel 1 exit /b 1
    popd
    exit /b 0
)
where uv >nul 2>nul
if errorlevel 1 goto python
if not exist ".venv\Scripts\python.exe" uv venv --python 3.11.18 .venv || exit /b 1
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.lock || exit /b 1
goto done
:python
if not exist ".venv\Scripts\python.exe" py -3.11 -m venv .venv || exit /b 1
.venv\Scripts\python.exe -m pip install -r requirements-dev.lock || exit /b 1
:done
.venv\Scripts\python.exe --version
.venv\Scripts\python.exe -m tools.model || exit /b 1
popd
