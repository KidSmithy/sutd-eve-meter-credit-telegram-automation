<#
.SYNOPSIS
Registers (or removes) the daily EVS credit check in Windows Task Scheduler.

.DESCRIPTION
Runs check_credit.py with the repository's virtual environment once a day.
The time of day comes from EVS_SCHEDULE_TIME in .env (24-hour HH:MM, local
time); pass -At to override it for one registration. Default is 16:00.
Wake timers, catch-up after a missed start, and running on battery are all
enabled.

After changing EVS_SCHEDULE_TIME in .env, run this script again to apply it.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1

.EXAMPLE
# Register for a different time without editing .env:
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -At "09:30"

.EXAMPLE
# Also run while you are logged off / at the lock screen (Windows stores your
# password for the task; you will be prompted for it securely):
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -RunWhetherLoggedOn

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Remove
#>
[CmdletBinding()]
param(
    [string]$TaskName = "EVS Credit Telegram",
    [string]$At = "",
    [string]$RepoDir = "",
    [switch]$RunWhetherLoggedOn,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
# $PSScriptRoot is not reliably populated in param() defaults on Windows PowerShell 5.1.
if (-not $RepoDir) {
    $RepoDir = Split-Path -Parent $PSScriptRoot
}
$RepoDir = (Resolve-Path -LiteralPath $RepoDir).Path

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'."
    return
}

$python = Join-Path $RepoDir ".venv\Scripts\python.exe"
$script = Join-Path $RepoDir "check_credit.py"
$envFile = Join-Path $RepoDir ".env"

foreach ($required in @($python, $script, $envFile)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Missing $required. Finish setup (venv + .env) before registering the task."
    }
}

function Get-EnvValue {
    param([string]$Path, [string]$Key)
    foreach ($line in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        if ($trimmed.StartsWith("export ")) { $trimmed = $trimmed.Substring(7).Trim() }
        $eq = $trimmed.IndexOf("=")
        if ($eq -lt 1) { continue }
        if ($trimmed.Substring(0, $eq).Trim() -ne $Key) { continue }
        $value = $trimmed.Substring($eq + 1).Trim()
        if ($value.Length -ge 1 -and ($value[0] -eq '"' -or $value[0] -eq "'")) {
            $quote = $value[0]
            $end = $value.IndexOf($quote, 1)
            if ($end -gt 0) { return $value.Substring(1, $end - 1).Trim() }
        }
        $hash = $value.IndexOf("#")
        if ($hash -ge 0) { $value = $value.Substring(0, $hash).Trim() }
        return $value.Trim('"').Trim("'")
    }
    return ""
}

# Schedule time: -At parameter > EVS_SCHEDULE_TIME in .env > default 16:00.
$scheduleTime = $At.Trim()
$scheduleSource = "-At parameter"
if (-not $scheduleTime) {
    $scheduleTime = Get-EnvValue -Path $envFile -Key "EVS_SCHEDULE_TIME"
    if ($scheduleTime) {
        $scheduleSource = "EVS_SCHEDULE_TIME in .env"
    }
    else {
        $scheduleTime = "16:00"
        $scheduleSource = "default (set EVS_SCHEDULE_TIME in .env to change it)"
    }
}
if ($scheduleTime -notmatch '^([01]?\d|2[0-3]):[0-5]\d$') {
    throw "Invalid schedule time '$scheduleTime' (from $scheduleSource). Use 24-hour HH:MM, for example 16:00 or 09:30; set EVS_SCHEDULE_TIME in .env or pass -At."
}
$timeParts = $scheduleTime.Split(":")
$scheduleTime = "{0:D2}:{1}" -f [int]$timeParts[0], $timeParts[1].PadLeft(2, "0")

try {
    $tz = [System.TimeZoneInfo]::Local
    if ($tz.Id -ne "Singapore Standard Time") {
        Write-Warning "Windows time zone is '$($tz.DisplayName)', not Singapore Standard Time. The task fires at $scheduleTime local time; message timestamps are always SGT."
    }
}
catch { }

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`"" -WorkingDirectory $RepoDir
$trigger = New-ScheduledTaskTrigger -Daily -At $scheduleTime
$settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -RestartCount 2 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

if ($RunWhetherLoggedOn) {
    $credential = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" `
        -Message "Windows password for Task Scheduler (stored by Windows so the task can run while you are logged off)"
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -User $credential.UserName -Password $credential.GetNetworkCredential().Password -Force | Out-Null
}
else {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered '$TaskName'."
Write-Host "  Command:   $python `"$script`""
Write-Host "  Work dir:  $RepoDir"
Write-Host "  Schedule:  daily at $scheduleTime local time (from $scheduleSource)"
Write-Host "  Options:   wake computer, run ASAP after a missed start, battery allowed, restart twice 1 min apart"
$logonMode = if ($RunWhetherLoggedOn) { "whether user is logged on or not (Windows stores the password)" } else { "only when user is logged on" }
Write-Host "  Logon:     $logonMode"
Write-Host "  Next run:  $($info.NextRunTime)"
Write-Host ""
Write-Host "To change the time later: edit EVS_SCHEDULE_TIME in .env, then run this script again."
Write-Host "Run it once now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Check result:     Get-ScheduledTaskInfo -TaskName '$TaskName' | Format-List LastRunTime,LastTaskResult,NextRunTime"
