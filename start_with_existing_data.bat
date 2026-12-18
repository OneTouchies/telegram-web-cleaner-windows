@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment missing. Run install.bat first.
  pause
  exit /b 1
)
echo Enter the full path to the existing Telegram Cleaner data folder.
echo Example: C:\Users\YourName\Downloads\TelegramCleaner_v5_1_1
set /p TGCLEANER_HOME=Folder path: 
if not defined TGCLEANER_HOME (
  echo No folder path was entered.
  pause
  exit /b 1
)
set "TGCLEANER_HOME=%TGCLEANER_HOME:"=%"
if not exist "%TGCLEANER_HOME%\data\accounts.json" (
  echo data\accounts.json was not found. Check the selected compatible data folder.
  pause
  exit /b 1
)
if not exist "%TGCLEANER_HOME%\profiles" (
  echo profiles folder was not found. Check the selected compatible data folder.
  pause
  exit /b 1
)
echo Telegram Cleaner 1.0.0 will use the selected existing profiles and data.
echo Do not run the old and new versions at the same time.
if exist ".venv\Scripts\pythonw.exe" (
  start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run.py"
) else (
  start "Telegram Cleaner" /D "%~dp0" "%~dp0.venv\Scripts\python.exe" "%~dp0run.py"
)
