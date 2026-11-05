param([string]$Root='C:\BOTS\Domovoy',[switch]$Disabled,[switch]$OnlyDailyBackup,[switch]$EnableAutoUpdate)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Assert-Admin
Assert-Root $Root
$ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$specs = @(
    @{Name='Domovoy.Bot';Script='RUN_CURRENT.ps1';Limit=0},
    @{Name='Domovoy.AutoUpdate';Script='UPDATE_DOMOVOY_WINDOWS.ps1';Limit=45},
    @{Name='Domovoy.DailyBackup';Script='BACKUP_DOMOVOY_WINDOWS.ps1';Limit=10}
)
foreach ($s in $specs) {
    if ($OnlyDailyBackup -and $s.Name -ne 'Domovoy.DailyBackup') { continue }
    $script = Join-Path $Root ('launcher\'+$s.Script)
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "'+$script+'" -Root "'+$Root+'"'
    $action = New-ScheduledTaskAction -Execute $ps -Argument $arguments -WorkingDirectory (Join-Path $Root 'launcher')
    $settingsArgs = @{StartWhenAvailable=$true;MultipleInstances='IgnoreNew';ExecutionTimeLimit=(New-TimeSpan -Minutes $s.Limit);AllowStartIfOnBatteries=$true;DontStopIfGoingOnBatteries=$true}
    if ($s.Name -eq 'Domovoy.Bot') { $settingsArgs.RestartCount=999; $settingsArgs.RestartInterval=(New-TimeSpan -Minutes 1) }
    $settings = New-ScheduledTaskSettingsSet @settingsArgs
    if ($s.Name -eq 'Domovoy.Bot') { $triggers = @(New-ScheduledTaskTrigger -AtStartup) }
    elseif ($s.Name -eq 'Domovoy.AutoUpdate') {
        # Twenty-four daily triggers; avoids unreliable ScheduledTask repetition setters.
        $triggers = @(for ($hour=0; $hour -lt 24; $hour++) { New-ScheduledTaskTrigger -Daily -At ((Get-Date).Date.AddHours($hour).AddMinutes(5)) })
    } else { $triggers = @(New-ScheduledTaskTrigger -Daily -At '04:00') }
    Register-ScheduledTask -TaskName $s.Name -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force | Out-Null
    if ($Disabled -or ($s.Name -eq 'Domovoy.AutoUpdate' -and -not $EnableAutoUpdate)) {
        Disable-ScheduledTask -TaskName $s.Name | Out-Null
    }
}
Write-Host 'TASK_REGISTRATION=PASS'
