# Invoked inline by workbench_service.py; no machine policy changes.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
if (-not $ProjectRoot) { $ProjectRoot = Split-Path -Parent $PSScriptRoot }
if (-not $RequestedAction) { $RequestedAction = 'Start' }
$ProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
$UserIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$UserSid = $UserIdentity.User.Value
$Hasher = [System.Security.Cryptography.SHA256]::Create()
try {
    $Hash = [System.BitConverter]::ToString($Hasher.ComputeHash(
        [System.Text.Encoding]::UTF8.GetBytes($ProjectRoot.ToLowerInvariant() + '|' + $UserSid)
    )).Replace('-', '').Substring(0, 16)
} finally { $Hasher.Dispose() }
$TaskName = 'ViewpointWorkbench-' + $Hash
$PythonW = Join-Path $ProjectRoot '.venv\Scripts\pythonw.exe'
$ServiceScript = Join-Path $ProjectRoot 'scripts\workbench_service.py'
$Arguments = '"' + $ServiceScript + '" --supervise'
$Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Existing) {
    $Actions = @($Existing.Actions)
    $ExistingUser = [string]$Existing.Principal.UserId
    $ExistingSid = if ($ExistingUser.StartsWith('S-1-')) {
        ([System.Security.Principal.SecurityIdentifier]::new($ExistingUser)).Value
    } else {
        ([System.Security.Principal.NTAccount]::new($ExistingUser)).Translate(
            [System.Security.Principal.SecurityIdentifier]).Value
    }
    if ($Actions.Count -ne 1 -or $Actions[0].Execute -ne $PythonW -or
        $Actions[0].Arguments -ne $Arguments -or $Actions[0].WorkingDirectory -ne $ProjectRoot -or
        $ExistingSid -ne $UserSid) {
        throw 'A task with this name has a different owner/action. It was left unchanged.'
    }
}
if ($RequestedAction -eq 'Start') {
    if (-not (Test-Path -LiteralPath $PythonW -PathType Leaf) -or
        -not (Test-Path -LiteralPath $ServiceScript -PathType Leaf)) {
        throw 'Missing local PythonW or service script.'
    }
    $Action = New-ScheduledTaskAction -Execute $PythonW -Argument $Arguments -WorkingDirectory $ProjectRoot
    $LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $UserSid
    # A timed trigger is an independent safety net even when failure-retry
    # semantics differ for an on-demand task or its PythonW forwarding process.
    $WatchdogTrigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) `
        -RepetitionInterval (New-TimeSpan -Minutes 1)
    $Triggers = @($LogonTrigger, $WatchdogTrigger)
    $Principal = New-ScheduledTaskPrincipal -UserId $UserSid -LogonType Interactive -RunLevel Limited
    $Settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    if ($Existing) {
        Set-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Triggers `
            -Settings $Settings -Principal $Principal | Out-Null
    } else {
        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Triggers `
            -Settings $Settings -Principal $Principal `
            -Description 'Local research workbench. Loopback only. Stops via Stop-Background.cmd.' | Out-Null
    }
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
    Start-ScheduledTask -TaskName $TaskName
} elseif ($RequestedAction -eq 'Stop') {
    if ($Existing) {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        Stop-ScheduledTask -TaskName $TaskName
    }
} elseif ($RequestedAction -ne 'Status') {
    throw 'Unknown service action.'
}
$Current = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$Info = if ($Current) { Get-ScheduledTaskInfo -TaskName $TaskName } else { $null }
[pscustomobject]@{
    task_name = $TaskName
    registered = [bool]$Current
    state = if ($Current) { [string]$Current.State } else { 'Missing' }
    user = $UserSid
    execute = $PythonW
    arguments = $Arguments
    working_directory = $ProjectRoot
    last_result = if ($Info) { $Info.LastTaskResult } else { $null }
    watchdog_interval = 'PT1M'
} | ConvertTo-Json -Compress
