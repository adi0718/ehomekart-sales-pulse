<#
.SYNOPSIS
Installs (or updates) an always-on Windows Scheduled Task `eHomeKartOpsWorker`
for `scraper/ops_worker.py` with Startup trigger + automatic restart on failure,
without modifying any existing `GitHubActionsRunner-*` tasks.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\install_ops_worker_task.ps1
powershell -ExecutionPolicy Bypass -File scripts\install_ops_worker_task.ps1 -WorkerHost "office-pc-2"
#>

param(
    [string]$TaskName = "eHomeKartOpsWorker",
    [string]$WorkerHost = "",
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$WorkerScript = Join-Path $RepoRoot "scraper\ops_worker.py"
if (-not (Test-Path $WorkerScript)) {
    throw "Cannot locate worker script at $WorkerScript"
}

if (-not $PythonExe) {
    $cand = Get-Command python -ErrorAction SilentlyContinue
    if ($cand) {
        $PythonExe = $cand.Source
    }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    throw "Python executable not found in PATH. Pass -PythonExe 'C:\Path\To\python.exe'."
}

# Prefer windowless pythonw.exe when available alongside python.exe
$PythonDir = Split-Path -Parent $PythonExe
$PythonW = Join-Path $PythonDir "pythonw.exe"
$LaunchExe = if (Test-Path $PythonW) { $PythonW } else { $PythonExe }

$LogDir = "C:\ehomekart-bot-profiles\logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

$HostArg = if ($WorkerHost) { "--host `"$WorkerHost`"" } else { "" }
$LauncherVbs = Join-Path $PSScriptRoot "start_ops_worker_silent.vbs"
$CmdLine = "`"$LaunchExe`" `"$WorkerScript`" $HostArg >> `"$LogDir\ops_worker.log`" 2>&1"
$VbsCmd = ("cmd.exe /c `"$CmdLine`"").Replace('"', '""')

@"
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "$RepoRoot"
rc = WshShell.Run("$VbsCmd", 0, True)
WScript.Quit rc
"@ | Set-Content -Path $LauncherVbs -Encoding ASCII

$Action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$LauncherVbs`"" -WorkingDirectory $RepoRoot
$TriggerStartup = New-ScheduledTaskTrigger -AtStartup
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Highest

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($TriggerStartup, $TriggerLogon) `
    -Settings $Settings `
    -Principal $Principal `
    -Description "eHomeKart Sales Pulse always-on Supabase ops_jobs worker" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "Installed and started Scheduled Task '$TaskName' ($CurrentUser) -> $WorkerScript"
Write-Host "Logs: $LogDir\ops_worker.log"
