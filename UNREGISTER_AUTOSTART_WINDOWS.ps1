param([string]$Root='C:\BOTS\Domovoy')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Assert-Admin
Invoke-Engine $Root 'stop'
foreach ($name in @('Domovoy.Bot','Domovoy.AutoUpdate','Domovoy.DailyBackup')) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
}
