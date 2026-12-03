@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
set "PORT=8765"
echo [GitHub-Art-Activity] http://127.0.0.1:%PORT%/
if exist ".venv\Scripts\python.exe" goto :venv
where python.exe >nul 2>&1
if not errorlevel 1 goto :python
where py.exe >nul 2>&1
if not errorlevel 1 goto :py
echo [ERROR] Python 3 not found. 1>&2
exit /b 1

:venv
".venv\Scripts\python.exe" -u app.py
exit /b %errorlevel%

:python
python.exe -u app.py
exit /b %errorlevel%

:py
py.exe -3 -u app.py
exit /b %errorlevel%
