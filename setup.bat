@echo off
rem One-time setup: creates .venv and installs everything, picking the AI
rem back-end that matches this PC's graphics card (CUDA / ROCm / XPU / CPU).
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv || python -m venv .venv
if not exist ".venv\Scripts\python.exe" (
  echo Could not create a Python environment. Install Python 3.12 from python.org first.
  pause
  exit /b 1
)
:install
".venv\Scripts\python.exe" tools\install_deps.py %*
pause
