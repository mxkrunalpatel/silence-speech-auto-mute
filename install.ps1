# Install Speech Auto-Mute to start automatically when you log in.
# Creates ONE scheduled task "SpeechAutoMute" for your user (no admin needed).
# Safe to re-run: it replaces the previous task.
$ErrorActionPreference = "Stop"
$Dir = $PSScriptRoot

# 1) Python (windowless pythonw so nothing pops up on screen)
$python = (Get-Command python -ErrorAction Stop).Source
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = $python }

# 2) Dependencies, if anything is missing
$missingCheck = & $python -c "import numpy, sounddevice, pycaw, comtypes, vosk; print('ok')" 2>$null
if ($missingCheck -ne "ok") {
    Write-Host "Installing Python packages (numpy, sounddevice, pycaw, comtypes)..."
    & $python -m pip install -r (Join-Path $Dir "requirements.txt")
}

# 3) Config (never overwrite yours)
$config = Join-Path $Dir "config.json"
if (-not (Test-Path $config)) {
    Copy-Item (Join-Path $Dir "config.example.json") $config
    Write-Host "Created config.json from the example (5 second rule)."
}

# 4) Scheduled task at logon
$script = Join-Path $Dir "speech_automute.py"
$action  = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName "SpeechAutoMute" -Action $action -Trigger $trigger `
    -Settings $settings -Description "Mute all mics after 5s without speech (companion for Silence)" -Force | Out-Null

# 5) Start it now
Start-ScheduledTask -TaskName "SpeechAutoMute"
Start-Sleep -Seconds 2
$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*speech_automute.py*" }

Write-Host ""
if ($running) {
    Write-Host "Done. Speech Auto-Mute is running and will start at every logon."
    Write-Host "Watch for the corner icon (green/red). Log: $Dir\speech_automute.log"
} else {
    Write-Host "Task created, but the process did not seem to start."
    Write-Host "Check the log: $Dir\speech_automute.log  -- or run: python `"$script`" --check-devices"
}
Write-Host "To remove: .\uninstall.ps1"
