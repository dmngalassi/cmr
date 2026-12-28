# Register (or update) the Windows Task Scheduler job for runners/run_daily.py.
# Run once from the repo root in PowerShell:  powershell -ExecutionPolicy Bypass -File runners\register_daily_task.ps1
# Remove it with:  Unregister-ScheduledTask -TaskName "CMR daily data" -Confirm:$false

$TaskName = "CMR daily data"
$RunAt    = "10:00"   # local time (Rome), the morning after: settles, COT and EIA of the day before are out

$Repo   = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "venv python not found at $Python" }

$Action   = New-ScheduledTaskAction -Execute $Python -Argument "-m runners.run_daily" -WorkingDirectory $Repo
$Trigger  = New-ScheduledTaskTrigger -Daily -At $RunAt
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -RestartCount 1 -RestartInterval (New-TimeSpan -Minutes 30)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Description "CMR: fetch prices, COT, EIA and JODI data (config/schedule.yaml). Logs in logs\." -Force | Out-Null

Write-Host "Registered '$TaskName' daily at $RunAt using $Python"
Write-Host "Test it now with:  Start-ScheduledTask -TaskName '$TaskName'"
