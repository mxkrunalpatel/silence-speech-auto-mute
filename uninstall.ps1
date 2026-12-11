# Remove Speech Auto-Mute auto-start and stop it now.
# Your config.json and log are kept on disk (delete the folder to remove everything).
$ErrorActionPreference = "Continue"

$task = Get-ScheduledTask -TaskName "SpeechAutoMute" -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName "SpeechAutoMute" -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName "SpeechAutoMute" -Confirm:$false
    Write-Host "Removed the SpeechAutoMute logon task."
} else {
    Write-Host "No SpeechAutoMute task found (already removed?)."
}

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*speech_automute.py*" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force
        Write-Host "Stopped running companion (PID $($_.ProcessId))."
    }
Write-Host "Done. Silence itself is untouched."
