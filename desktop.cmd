@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist "runtime\python.exe" goto launch
if not exist ".venv\Scripts\python.exe" (
  call setup.cmd
  if errorlevel 1 goto failed
)
:launch
call run.cmd --desktop %*
if not errorlevel 1 goto done
:failed
echo Motion Paw startup failed. Check setup.cmd and the error above.
pause
popd
exit /b 1
:done
popd
