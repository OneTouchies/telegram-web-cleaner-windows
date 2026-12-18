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
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py"
echo.
echo Program exited. Copy the error text if one appeared.
pause
