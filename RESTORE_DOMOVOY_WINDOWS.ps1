param([string]$Root='C:\BOTS\Domovoy',[Parameter(Mandatory=$true)][string]$Backup)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Invoke-Engine $Root 'restore' @('--backup',$Backup)
