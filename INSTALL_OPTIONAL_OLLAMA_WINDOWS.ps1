param([string]$Root='C:\BOTS\Domovoy',[Parameter(Mandatory=$true)][string]$OllamaExecutable)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'installer\Common.ps1')
Assert-Admin
Assert-Root $Root
$exe = Get-Item $OllamaExecutable
if ($exe.Name -ne 'ollama.exe') { throw 'Укажите установленный ollama.exe из официального дистрибутива Ollama.' }
if ((Get-AuthenticodeSignature $exe.FullName).Status -ne 'Valid') { throw 'Подпись Ollama недействительна. Скачайте официальный дистрибутив.' }
if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { throw 'Порт 11434 занят. Закройте пользовательскую Ollama перед настройкой службы.' }
$dest = Join-Path $Root 'shared\ollama'
if (Test-Path $dest) { throw 'Ollama уже подготовлена. Не перезаписываем работающий сервис.' }
New-Item -ItemType Directory -Path $dest | Out-Null
Protect-Path $dest
Copy-Item (Join-Path $exe.DirectoryName '*') $dest -Recurse -Force
$ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script = Join-Path $Root 'launcher\RUN_OLLAMA_WINDOWS.ps1'
$action=New-ScheduledTaskAction -Execute $ps -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "'+$script+'" -Root "'+$Root+'"')
$principal=New-ScheduledTaskPrincipal -UserId SYSTEM -LogonType ServiceAccount -RunLevel Highest
$settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'Domovoy.Ollama' -Action $action -Principal $principal -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtStartup) -Force | Out-Null
Write-Host 'Закройте пользовательскую Ollama, если она занимает порт 11434. Модели будут храниться отдельно в shared\ollama-models.'
Start-ScheduledTask -TaskName 'Domovoy.Ollama'
$env:OLLAMA_HOST='127.0.0.1:11434'
$env:OLLAMA_MODELS=Join-Path $Root 'shared\ollama-models'
for ($i=0; $i -lt 30; $i++) {
    try { $null=Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2; break } catch { Start-Sleep -Seconds 1 }
}
if ($i -eq 30) { throw 'Служба Ollama не отвечает.' }
$textModel=Read-Host 'Текстовая модель для загрузки (точное имя)'
$visionModel=Read-Host 'Модель изображений для загрузки (точное имя)'
if (-not $textModel -or -not $visionModel) { throw 'Для локального режима нужны обе модели.' }
Invoke-Native (Join-Path $dest 'ollama.exe') @('pull',$textModel)
Invoke-Native (Join-Path $dest 'ollama.exe') @('pull',$visionModel)
Write-Host 'OLLAMA_SETUP=PASS. Эти же имена укажите в конфигурации бота.'
