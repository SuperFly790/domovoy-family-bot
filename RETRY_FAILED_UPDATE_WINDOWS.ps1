param([string]$Root='C:\BOTS\Domovoy')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Invoke-Engine $Root 'retry-update'
