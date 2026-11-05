param([string]$Root='C:\BOTS\Domovoy')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Assert-Admin
$cfg=Get-Content (Join-Path $Root 'launcher\install.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$dest=Join-Path $Root 'shared\docling'
Invoke-Native $cfg.python @('-m','venv',$dest)
Invoke-Native (Join-Path $dest 'Scripts\python.exe') @('-m','pip','install','docling')
Write-Host 'DOCLING_SETUP=PASS (качество OCR проверяется на ваших документах).'
