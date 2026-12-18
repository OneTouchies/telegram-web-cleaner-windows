@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment missing. Running installer...
  call "%~dp0install.bat"
  if errorlevel 1 exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Python environment was not created. See install.log.
  pause
  exit /b 1
)
if exist ".venv\Scripts\pythonw.exe" (
  start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run.py"
) else (
  echo pythonw.exe is unavailable. Starting with a console window.
  start "Telegram Cleaner" /D "%~dp0" "%~dp0.venv\Scripts\python.exe" "%~dp0run.py"
)
