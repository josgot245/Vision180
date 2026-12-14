@echo off
setlocal
set "PY=C:\Users\Josh\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
cd /d "%~dp0"

rem autodarts-desktop holds all three cameras exclusively. We must NOT kill it
rem automatically: that leaves autodarts in a bad state and its cameras keep
rem our manual DirectShow settings. If it is running, start Vision180 without
rem the camera pipeline so autodarts keeps working. Close autodarts manually
rem before starting if you want Vision180's own camera detection.
set "EXTRA="
tasklist /FI "IMAGENAME eq autodarts-desktop.exe" 2>NUL | find /I "autodarts-desktop.exe" >NUL
if not errorlevel 1 (
  echo [WARNUNG] autodarts-desktop laeuft und belegt die drei Kameras.
  echo           Vision180 startet deshalb OHNE Kamera-Erkennung.
  echo           autodarts bleibt unveraendert und funktioniert weiter.
  echo.
  echo           Fuer die Kamera-Erkennung autodarts schliessen und
  echo           start.bat erneut ausfuehren.
  set "EXTRA=--no-vision"
)

echo.
echo Vision180 wird gestartet ...
echo.
"%PY%" run.py %EXTRA% %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
  echo.
  echo [FEHLER] Der Server wurde mit Exit-Code %RC% beendet.
  echo          Moegliche Ursache: Port 8000 ist bereits belegt.
  echo          Dann zuerst den alten Server schliessen oder:
  echo          start.bat --port 8080
  echo.
  pause
)
endlocal
