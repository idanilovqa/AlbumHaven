#Requires -Version 5.1
<#
Prints the CI Postgres server's checkpoint, wait and error lines in a collapsed log group (FTC-GALLERY-NAV-032:
a gallery request on PR Gates was held 3.07 s before its handler, and the Postgres log was not kept).
GitHub runners only: on a developer's machine the service is their own server, so this prints nothing.
#>
param(
    [ValidatePattern('^\d+$')][string]$PostgresMajor = '17'
)

if ($env:GITHUB_ACTIONS -ne 'true') { return }
$serviceName = "postgresql-x64-$PostgresMajor"
Write-Host '::group::Postgres server log: checkpoints, waits and errors'
try {
    $service = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
    $dataDir = if ($service -and $service.PathName -match '-D\s+"([^"]+)"') { $Matches[1] } else { '' }
    $logDir = if ($dataDir) { Join-Path $dataDir 'log' } else { '' }
    if (-not $logDir -or -not (Test-Path -LiteralPath $logDir -PathType Container)) {
        Write-Host "No server log directory for service $serviceName."
        return
    }
    Get-ChildItem -LiteralPath $logDir -File | Sort-Object LastWriteTime | ForEach-Object {
        Write-Host "== $($_.Name)"
        Get-Content -LiteralPath $_.FullName | Select-String -Pattern 'checkpoint|still waiting|deadlock|WARNING|ERROR|FATAL|PANIC' |
            Select-Object -Last 400 | ForEach-Object { Write-Host $_.Line }
    }
} catch {
    Write-Host "Postgres server log unreadable: $($_.Exception.GetType().Name)"
} finally {
    Write-Host '::endgroup::'
}
