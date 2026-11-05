param([string]$Root='C:\BOTS\Domovoy')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
$env:OLLAMA_HOST='127.0.0.1:11434'
$env:OLLAMA_MODELS=Join-Path $Root 'shared\ollama-models'
Invoke-Native (Join-Path $Root 'shared\ollama\ollama.exe') @('serve')
