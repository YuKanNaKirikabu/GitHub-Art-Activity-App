@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"

set "PORT=8765"
echo [GitHub-Art-Activity] http://127.0.0.1:%PORT%
where python >nul 2>&1
if not errorlevel 1 goto :python
where py >nul 2>&1
if not errorlevel 1 goto :py
echo [ERROR] Python 3 not found. 1>&2
exit /b 1

:python
python -u app.py
exit /b %errorlevel%

:py
py -3 -u app.py
exit /b %errorlevel%
