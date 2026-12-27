# Daily backup of the database named by DATABASE_URL in backend/.env.
# Run by the "SCAS Database Backup" scheduled task; safe to run by hand too.
#
# Restore (into a NEW, empty database, so nothing live is overwritten):
#   createdb -U postgres scas-restored
#   pg_restore -U postgres -d scas-restored --no-owner --exit-on-error <file>.dump
param(
    [string]$BackupDir = 'D:\scas-backups',
    [int]$Keep = 30   # newest N dumps; by count, so time spent switched off never deletes history
)
$ErrorActionPreference = 'Stop'

function Write-Log([string]$Message) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Message"
    Write-Host $line
    Add-Content -Path (Join-Path $BackupDir 'backup.log') -Value $line -Encoding UTF8
}

function Invoke-Pg([string]$Exe, [string[]]$Arguments) {
    # Windows PowerShell turns redirected native stderr into errors; judge by exit code instead.
    $ErrorActionPreference = 'Continue'
    $out = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "$(Split-Path $Exe -Leaf) exit ${LASTEXITCODE}: $($out -join ' ')" }
    return $out
}

if (-not (Test-Path $BackupDir)) {
    New-Item -ItemType Directory -Path $BackupDir | Out-Null
    # Dumps hold Aadhaar numbers: only this user, Administrators and SYSTEM may read them.
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    icacls $BackupDir /inheritance:r /grant:r "*${me}:(OI)(CI)F" '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict access to $BackupDir" }
}

$partial = $null
try {
    $envFile = Join-Path $PSScriptRoot '..\.env'
    $match = Select-String -Path $envFile -Pattern '^\s*DATABASE_URL\s*=\s*(.+?)\s*$' | Select-Object -First 1
    if (-not $match) { throw "DATABASE_URL not found in $envFile" }
    $url = $match.Matches[0].Groups[1].Value.Trim('"', "'")
    if ($url -notmatch '^postgresql(?:\+\w+)?://([^:@/]+):([^@]*)@([^:/]+)(?::(\d+))?/([^?]+)') {
        throw 'DATABASE_URL is not in the expected form'
    }
    $user, $pass, $hostName, $port, $db = 1..5 | ForEach-Object { [Uri]::UnescapeDataString("$($Matches[$_])") }
    if (-not $port) { $port = '5432' }

    $bin = Get-ChildItem 'C:\Program Files\PostgreSQL\*\bin\pg_dump.exe' |
        Sort-Object { [int]$_.Directory.Parent.Name } | Select-Object -Last 1 -ExpandProperty DirectoryName
    if (-not $bin) { throw 'pg_dump.exe not found' }

    $final = Join-Path $BackupDir "$db-$(Get-Date -Format 'yyyy-MM-dd_HHmmss').dump"
    $partial = "$final.partial"
    $env:PGPASSWORD = $pass
    Invoke-Pg "$bin\pg_dump.exe" @('-h', $hostName, '-p', $port, '-U', $user, '-w', '-Fc', '-f', $partial, $db) | Out-Null

    # Read the whole archive back, so a truncated or corrupt file is never called a backup.
    Invoke-Pg "$bin\pg_restore.exe" @('-f', 'NUL', $partial) | Out-Null
    Move-Item $partial $final
    Write-Log "OK      $(Split-Path $final -Leaf) ($([math]::Round((Get-Item $final).Length / 1KB)) KB)"

    # Reached only after a good backup, so failures never eat into the old ones.
    Get-ChildItem $BackupDir -Filter "$db-????-??-??_??????.dump" | Sort-Object Name -Descending |
        Select-Object -Skip $Keep | ForEach-Object { Remove-Item $_.FullName; Write-Log "PRUNED  $($_.Name)" }
}
catch {
    if ($partial -and (Test-Path $partial)) { Remove-Item $partial }
    Write-Log "FAILED  $($_.Exception.Message)"
    exit 1
}
finally { $env:PGPASSWORD = $null }
