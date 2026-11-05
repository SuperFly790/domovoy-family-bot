# Offline QA runner. No production deployment, no actual Telegram messages.
# Run from an EXTRACTED FIX12 RC4 REVIEW_ONLY candidate directory (NOT C:\BOTS\Domovoy).
$ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Protected = [System.IO.Path]::GetFullPath('C:\BOTS\Domovoy')
if ($Root.TrimEnd('\') -ieq $Protected.TrimEnd('\') -or $Root.StartsWith(($Protected.TrimEnd('\') + '\'), [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'REFUSE_PRODUCTION_DIR: Extract FIX12 into a separate directory.'
}
Set-Location -LiteralPath $Root
$VenvPython = Join-Path $Root '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $VenvPython) {
    $PythonCmd = $VenvPython
    $PythonPrefix = @()
} else {
    $PythonCmd = 'py'
    $PythonPrefix = @('-3.12')
}
$Version = & $PythonCmd @PythonPrefix -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")'
if ($LASTEXITCODE -ne 0 -or $Version -ne '3.12') {
    throw "Python 3.12 required (found: $Version). Set up a clean venv."
}
$Log = Join-Path $Root 'FIX12_GATE1_WINDOWS_LOG.txt'
& $PythonCmd @PythonPrefix -m scripts.verify *>&1 | Tee-Object -FilePath $Log
if ($LASTEXITCODE -ne 0) {
    throw "GATE1_TESTS_FAILED: inspect $Log. Do NOT deploy."
}
Write-Host 'GATE1_VERIFY_OVERALL=PASS (offline only; Windows/Telegram smoke still required)'
Write-Host "Evidence: $Log"
