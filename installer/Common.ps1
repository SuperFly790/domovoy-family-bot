Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Запустите PowerShell от имени администратора.'
    }
}
function Invoke-Native {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Ошибка внешней команды: $File (код $LASTEXITCODE)" }
}
function Assert-Root {
    param([string]$Root)
    if ($Root -notmatch '^[A-Za-z]:\\[A-Za-z0-9_\\ -]+$' -or $Root.Length -lt 8) {
        throw 'Используйте абсолютный путь на локальном NTFS-диске, например C:\BOTS\Domovoy. Только латиница, цифры, пробел, _ и -.'
    }
    $drive = Get-Volume -DriveLetter $Root.Substring(0,1)
    if ($drive.FileSystem -ne 'NTFS') { throw 'Требуется NTFS для защиты файлов ACL.' }
    $parts = $Root.Split('\')
    $current = $parts[0] + '\'
    foreach ($part in $parts[1..($parts.Length-1)]) {
        if ($part) {
            $current = Join-Path $current $part
            if ((Test-Path $current) -and ((Get-Item $current -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Reparse points в пути установки запрещены.' }
        }
    }
}
function Protect-Path {
    param([string]$Path)
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sidValue in @('S-1-5-18','S-1-5-32-544')) {
        $sid = New-Object Security.Principal.SecurityIdentifier($sidValue)
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
        $acl.AddAccessRule($rule)
    }
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')))
    Set-Acl -LiteralPath $Path -AclObject $acl
}
function Invoke-Engine {
    param([string]$Root,[string]$Command,[string[]]$Extra=@())
    Assert-Admin
    $cfg = Get-Content (Join-Path $Root 'launcher\install.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Push-Location (Join-Path $Root 'launcher')
    try {
        Invoke-Native $cfg.python (@('-m','deploy.engine','--root',$Root,$Command)+$Extra)
    } finally { Pop-Location }
}
