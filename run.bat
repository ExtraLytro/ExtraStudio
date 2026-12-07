@echo off
rem Launch ExtraStudio (run setup.bat once first on a new PC).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: setting up...
  call setup.bat
)
start "" ".venv\Scripts\pythonw.exe" -m studio
