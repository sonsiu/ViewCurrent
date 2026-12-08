@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONIOENCODING=utf-8"
python -m collector.plan %*
exit /b %errorlevel%
