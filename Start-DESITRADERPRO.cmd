@echo off
cd /d "%~dp0"
if exist "DESITRADERPRO-EA.exe" (
  start "" "DESITRADERPRO-EA.exe"
  exit /b
)
if exist "..\app-execution\DESITRADERPRO-EA\DESITRADERPRO-EA.exe" (
  start "" "..\app-execution\DESITRADERPRO-EA\DESITRADERPRO-EA.exe"
  exit /b
)
if exist "..\app\DESITRADERPRO-EA.exe" (
  start "" "..\app\DESITRADERPRO-EA.exe"
  exit /b
)
if exist "..\app\DESITRADERPRO-EA\DESITRADERPRO-EA.exe" (
  start "" "..\app\DESITRADERPRO-EA\DESITRADERPRO-EA.exe"
  exit /b
)
if exist "portable\DESITRADERPRO-EA\DESITRADERPRO-EA.exe" (
  start "" "portable\DESITRADERPRO-EA\DESITRADERPRO-EA.exe"
  exit /b
)
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "launch_desktop.py"
  exit /b
)
echo Run scripts\Install.ps1 with Python 3.12 to install DESITRADERPRO EA.
pause

