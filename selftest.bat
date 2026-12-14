@echo off
setlocal
set "PY=C:\Users\Josh\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
cd /d "%~dp0"
"%PY%" run.py --selftest
endlocal
