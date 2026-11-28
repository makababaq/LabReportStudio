@echo off
setlocal
pushd "%~dp0" || exit /b 1

if exist ".venv\Scripts\python.exe" goto check_venv

py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 (
    py -3 -m venv .venv
    if errorlevel 1 goto venv_failed
    goto check_venv
)

python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.11 or newer and enable its Windows launcher or add Python to PATH.
    goto failed
)
python -m venv .venv
if errorlevel 1 goto venv_failed

:check_venv
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if errorlevel 1 (
    echo The project .venv could not run Python 3.11 or newer. Recreate .venv and try again.
    goto failed
)
call ".venv\Scripts\activate.bat" || goto venv_failed
".venv\Scripts\python.exe" -m backend.launcher
if errorlevel 1 goto failed
popd
exit /b 0

:venv_failed
echo Could not create the project .venv. Check the Python output above.

:failed
popd
pause
exit /b 1
