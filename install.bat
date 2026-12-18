@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo Installer failed. See %LOCALAPPDATA%\TelegramCleaner\install.log for details.
  pause
)
exit /b %RC%
