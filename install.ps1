$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$dataRoot = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'TelegramCleaner' } elseif ($env:USERPROFILE) { Join-Path $env:USERPROFILE 'AppData\Local\TelegramCleaner' } else { Join-Path $env:TEMP 'TelegramCleaner' }
New-Item -ItemType Directory -Force -Path $dataRoot | Out-Null
$logPath = Join-Path $dataRoot 'install.log'
$transcriptStarted = $false

try {
    Start-Transcript -Path $logPath -Append | Out-Null
    $transcriptStarted = $true
    Write-Host '=== Telegram Cleaner 1.0.0 installer ===' -ForegroundColor Cyan

    $pythonCommand = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    $pythonPrefix = @()
    if ($pythonCommand) {
        $pythonExe = $pythonCommand.Source
        $pythonPrefix = @('-3')
    }
    else {
        $pythonCommand = Get-Command 'python.exe' -ErrorAction SilentlyContinue
        if (-not $pythonCommand) {
            throw 'Python 3.11 or newer was not found. Install Python and enable Add Python to PATH.'
        }
        $pythonExe = $pythonCommand.Source
    }

    Write-Host 'Checking Python version...'
    $versionOutput = & $pythonExe @pythonPrefix -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ($LASTEXITCODE -ne 0 -or -not $versionOutput) {
        throw 'Could not run Python. Check the Python installation.'
    }
    $versionParts = ([string]$versionOutput).Trim().Split('.')
    $major = [int]$versionParts[0]
    $minor = [int]$versionParts[1]
    if (($major -lt 3) -or (($major -eq 3) -and ($minor -lt 11))) {
        throw "Python 3.11 or newer is required. Detected $versionOutput."
    }
    Write-Host "Python $versionOutput detected."

    $venvDir = Join-Path $PSScriptRoot '.venv'
    $venvPython = Join-Path $venvDir 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython)) {
        if (Test-Path -LiteralPath $venvDir) {
            Write-Host 'Removing an incomplete .venv environment...'
            Remove-Item -LiteralPath $venvDir -Recurse -Force
        }
        Write-Host 'Creating virtual environment...'
        & $pythonExe @pythonPrefix -m venv $venvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
            throw 'Could not create .venv. Check that Python includes the venv component.'
        }
    }

    Write-Host 'Preparing pip...'
    & $venvPython -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { throw 'ensurepip failed.' }

    Write-Host 'Installing dependencies. This may take several minutes...'
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw 'Could not upgrade pip.' }
    & $venvPython -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check your internet connection and install.log.' }

    Write-Host 'Checking installed modules...'
    & $venvPython -c "import PySide6, playwright, psutil; print('Required modules: OK')"
    if ($LASTEXITCODE -ne 0) { throw 'One or more required modules are missing.' }

    $chromeCandidates = @()
    if ($env:ProgramFiles) { $chromeCandidates += (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe') }
    if (${env:ProgramFiles(x86)}) { $chromeCandidates += (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe') }
    if ($env:LOCALAPPDATA) { $chromeCandidates += (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe') }
    $chromeFound = $false
    foreach ($candidate in $chromeCandidates) {
        if (Test-Path -LiteralPath $candidate) { $chromeFound = $true; break }
    }

    if (-not $chromeFound) {
        Write-Host 'Google Chrome was not found. Installing Playwright Chromium...'
        & $venvPython -m playwright install chromium
        if ($LASTEXITCODE -ne 0) { throw 'Could not download Playwright Chromium. Install Google Chrome or check network access.' }
    }

    Write-Host ''
    Write-Host 'Installation completed successfully.' -ForegroundColor Green
    Write-Host 'Run start.bat to open Telegram Cleaner.'
    Stop-Transcript | Out-Null
    $transcriptStarted = $false
    Read-Host 'Press Enter to close this window' | Out-Null
    exit 0
}
catch {
    Write-Host ''
    Write-Host ('INSTALL ERROR: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host ('Full details are saved in ' + $logPath) -ForegroundColor Yellow
    if ($transcriptStarted) {
        try { Stop-Transcript | Out-Null } catch { }
        $transcriptStarted = $false
    }
    Read-Host 'Press Enter to close this window' | Out-Null
    exit 1
}
