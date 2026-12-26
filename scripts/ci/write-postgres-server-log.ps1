#Requires -Version 5.1
<#
Prints a CI Postgres server's checkpoint, wait, crash and error lines in a collapsed log group (FTC-GALLERY-NAV-032:
a gallery request on PR Gates was held 3.07 s before its handler, and the Postgres log was not kept; FTC-COVERS-028:
a killed server process showed only as "recovery mode" in the app log). Without -DataDirectory it reads the runner's
service; with it, a server pg_ctl started from that data directory (a functional lane's base backup), plus the
-ServerLogFile pg_ctl wrote before the logging collector took over.
GitHub runners only: on a developer's machine the service is their own server, so this prints nothing.
#>
param(
    [ValidatePattern('^\d+$')][string]$PostgresMajor = '18',
    [string]$DataDirectory = '',
    [string]$ServerLogFile = '',
    [string]$Label = ''
)

if ($env:GITHUB_ACTIONS -ne 'true') { return }
$serviceName = "postgresql-x64-$PostgresMajor"
$title = if ($Label) { $Label } elseif ($DataDirectory) { 'pg_ctl server' } else { "service $serviceName" }
Write-Host "::group::Postgres server log ($title): checkpoints, waits, crashes and errors"
try {
    if (-not $DataDirectory) {
        $service = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
        $DataDirectory = if ($service -and $service.PathName -match '-D\s+"([^"]+)"') { $Matches[1] } else { '' }
    }
    $logDir = if ($DataDirectory) { Join-Path $DataDirectory 'log' } else { '' }
    $files = @()
    $notBefore = [datetime]::MinValue
    if ($ServerLogFile -and (Test-Path -LiteralPath $ServerLogFile -PathType Leaf)) {
        $startLog = Get-Item -LiteralPath $ServerLogFile
        $files += $startLog
        # pg_ctl creates it as the server starts; older files in log\ are the service's, copied by the base backup.
        $notBefore = $startLog.CreationTime
    }
    if ($logDir -and (Test-Path -LiteralPath $logDir -PathType Container)) {
        $files += @(Get-ChildItem -LiteralPath $logDir -File | Where-Object { $_.LastWriteTime -ge $notBefore })
    }
    if ($files.Count -eq 0) {
        Write-Host "No server log for $title."
        return
    }
    $files | Sort-Object LastWriteTime | ForEach-Object {
        Write-Host "== $($_.Name)"
        # "server process (PID n) was terminated / exited", "terminating any other active server processes",
        # "all server processes terminated; reinitializing" and "database system was interrupted" are LOG lines. A lock
        # wait is "still waiting for" then "acquired ... after n ms", with who held the lock in a "Process holding" DETAIL.
        # A slow statement is "duration: n ms", cut short here: its start names it.
        $lines = @(Get-Content -LiteralPath $_.FullName)
        $lines |
            Select-String -Pattern 'checkpoint|still waiting|acquired \w+Lock|Process(es)? holding the lock|LOG:\s+duration: |deadlock|server process|terminat|reinitializ|database system was|WARNING|ERROR|FATAL|PANIC' |
            Where-Object { $_.Line -notmatch 'LOG:\s+duration: .* plan:$' } |
            Select-Object -Last 400 | ForEach-Object { Write-Host $_.Line.Substring(0, [Math]::Min(400, $_.Line.Length)) }
        # A slow statement's plan spans lines that start with a tab: the statement's text, of which the first line
        # names it, then the plan from its first "(cost=" on. The last 40 plans, each cut at 4000 characters. A plan
        # made for one call holds the call's values as quoted constants: each prints as '?', also one that spans
        # lines or has no end.
        $quoted = "'(?:[^']|'')*(?:'|$)"
        $plans = New-Object Collections.Generic.List[string]
        $plan = $null
        foreach ($line in $lines) {
            if (-not $line.StartsWith("`t")) {
                if ($null -ne $plan) { $plans.Add($plan.ToString()) }
                $plan = if ($line -match 'LOG:\s+duration: .* plan:$') { New-Object Text.StringBuilder $line } else { $null }
                $inPlan = $false
                continue
            }
            if ($null -eq $plan) { continue }
            if ($line -match '\(cost=\d') { $inPlan = $true }
            if ($inPlan) { [void]$plan.Append("`n$line") }
            # On its own: a quote left open on this one line must not pair with one in the plan.
            elseif ($line.StartsWith("`tQuery Text:")) { [void]$plan.Append("`n" + [regex]::Replace($line, $quoted, "'?'")) }
        }
        if ($null -ne $plan) { $plans.Add($plan.ToString()) }
        $plans | Select-Object -Last 40 | ForEach-Object { [regex]::Replace($_, $quoted, "'?'") } | ForEach-Object {
            if ($_.Length -gt 4000) { Write-Host "$($_.Substring(0, 4000))`n[plan cut at 4000 characters]" } else { Write-Host $_ }
        }
    }
} catch {
    Write-Host "Postgres server log unreadable: $($_.Exception.GetType().Name)"
} finally {
    Write-Host '::endgroup::'
}
