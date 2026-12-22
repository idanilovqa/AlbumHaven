# One functional CI job (P9-CI-041): runs its shards side by side as lanes, each in its own process with its
# own RUNNER_TEMP, fixture copies, ports and PostgreSQL server (scripts/ci/run-functional-lane.ps1). Lane 1
# uses the runner's service on 5432; lane n > 1 a base backup of it taken before any lane provisions, on its
# own port. Every setup step is bounded and none is retried: a lane whose setup fails fails the job, and every
# lane's log is printed into this step's log. While the lanes run, functional-job-report.cjs prints one line per
# finished invocation, so a hung lane shows; afterwards it adds the job's preparation time to the summary.
param(
    [Parameter(Mandatory = $true)][string[]]$Lanes,
    [Parameter(Mandatory = $true)][string]$DatabaseSuffix,
    # Focused selection for validate-functional-shards.cjs (--run-case, --run-area, --run-suite), the same for every lane.
    [string[]]$RunArguments = @(),
    [string]$Pgbin = $env:PGBIN,
    [string]$RunnerTemp = $env:RUNNER_TEMP,
    [string]$SourceFixtureRoot = $env:ALBUM_HAVEN_FIXTURE_ROOT,
    [ValidateRange(1, 85)][int]$DeadlineMinutes = 75
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if ($Lanes.Count -lt 1 -or @($Lanes | Select-Object -Unique).Count -ne $Lanes.Count) {
    throw 'A functional job runs one or more distinct shards.'
}
$jobStarted = Get-Date
$logRoot = Join-Path $RunnerTemp 'functional-job-logs'
New-Item -ItemType Directory -Force -Path $logRoot | Out-Null

# Never through a pipe: a server pg_ctl starts inherits the pipe's handle and keeps it open.
function Invoke-BoundedStep([string]$Step, [string]$File, [string[]]$Arguments, [int]$TimeoutSeconds) {
    $started = Get-Date
    $output = Join-Path $logRoot "setup-$Step"
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -NoNewWindow -PassThru `
        -RedirectStandardOutput "$output.out" -RedirectStandardError "$output.err"
    $null = $process.Handle
    $finished = $process.WaitForExit($TimeoutSeconds * 1000)
    if (-not $finished) { & taskkill /PID $process.Id /T /F 2>&1 | Out-Null }
    $seconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    Write-Host "[functional-job] $Step $(if ($finished) { "exit $($process.ExitCode)" } else { 'timed out' }) after $seconds s"
    if (-not $finished -or $process.ExitCode -ne 0) {
        foreach ($stream in @("$output.out", "$output.err")) {
            if (Test-Path -LiteralPath $stream) { Get-Content -LiteralPath $stream }
        }
        throw $(if ($finished) { "$Step failed with exit code $($process.ExitCode)." } else { "$Step did not finish within $TimeoutSeconds s." })
    }
}

# Report only: neither mode of functional-job-report.cjs can change a lane's result or stop the job.
$reportManifest = Join-Path $logRoot 'job-report.json'
$reportStopFile = Join-Path $logRoot 'job-report.stop'
function Write-JobReportManifest([object[]]$Entries, [double]$SetupMs) {
    $manifestLanes = @($Entries | ForEach-Object {
        @{ lane = $_.Lane; shard = $_.Shard; log = $_.Log; startedAt = $_.Started.ToUniversalTime().ToString('o'); endedAt = $_.Ended.ToUniversalTime().ToString('o') }
    })
    ConvertTo-Json -Depth 4 -InputObject @{ setupMs = [math]::Round($SetupMs); stopFile = $reportStopFile; lanes = $manifestLanes } |
        Set-Content -LiteralPath $reportManifest -Encoding utf8
}
function Start-LaneProgress([object[]]$Entries) {
    try {
        Write-JobReportManifest $Entries 0
        $watcher = Start-Process -FilePath 'node' -NoNewWindow -PassThru -ArgumentList @(
            "`"$(Join-Path $PSScriptRoot 'functional-job-report.cjs')`"", '--watch', "`"--manifest=$reportManifest`"")
        $null = $watcher.Handle
        return $watcher
    } catch {
        Write-Host "::warning::Lane progress lines are unavailable: $($_.Exception.Message)"
    }
}
function Stop-LaneProgress([object]$Watcher) {
    if (-not $Watcher) { return }
    try {
        Set-Content -LiteralPath $reportStopFile -Value ''
        if (-not $Watcher.WaitForExit(15000)) { $Watcher.Kill() }
    } catch {
        Write-Host "::warning::The lane progress reporter did not stop cleanly: $($_.Exception.Message)"
    }
}
function Write-PreparationSummary([object[]]$Entries) {
    try {
        if ($Entries.Count -eq 0) { return }
        Write-JobReportManifest $Entries ($Entries[0].Started - $jobStarted).TotalMilliseconds
        & node (Join-Path $PSScriptRoot 'functional-job-report.cjs') --summary "--manifest=$reportManifest"
        if ($LASTEXITCODE -ne 0) { Write-Host '::warning::The preparation summary failed.' }
    } catch {
        Write-Host "::warning::The preparation summary failed: $($_.Exception.Message)"
    }
}

# A lane server listens on localhost (::1 and 127.0.0.1) like the service: the app connects to "localhost", and
# on Windows a refused ::1 connection costs about 2 s before the IPv4 fallback, longer than its 1 s pool timeout.
# Its port sits below the runner's expanded dynamic range (10000 and up), so no outgoing connection can hold it.
$servers = @(for ($lane = 1; $lane -le $Lanes.Count; $lane++) {
    if ($lane -eq 1) { [pscustomobject]@{ Port = 5432; DataDirectory = '' }; continue }
    [pscustomobject]@{ Port = 9430 + $lane; DataDirectory = Join-Path $RunnerTemp "album-haven-functional-lane-postgres-$lane\data" }
})
$processes = @()
$progress = $null
try {
    if ($Lanes.Count -gt 1) {
        # A runner's service is disabled and stopped until a provision first needs it; the base backups need it
        # before that. The bootstrap's own preflight enables, starts and waits for it (-Mode Ready).
        Invoke-BoundedStep 'service-ready' 'pwsh' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
            "`"$(Join-Path $PSScriptRoot 'bootstrap-windows-postgres.ps1')`"", '-Mode', 'Ready', '-ExpectedMajorVersion', '17',
            '-Pgbin', "`"$Pgbin`"", '-HostName', '127.0.0.1', '-DatabaseSuffix', $DatabaseSuffix) 180
    }
    for ($lane = 2; $lane -le $Lanes.Count; $lane++) {
        $data = $servers[$lane - 1].DataDirectory
        $root = Split-Path -Parent $data
        New-Item -ItemType Directory -Force -Path $root | Out-Null
        Invoke-BoundedStep "lane-$lane-basebackup" (Join-Path $Pgbin 'pg_basebackup.exe') `
            @('-h', '127.0.0.1', '-p', '5432', '-U', 'postgres', '-w', '-D', "`"$data`"", '-X', 'stream', '-c', 'fast') 600
        Invoke-BoundedStep "lane-$lane-grant" 'icacls.exe' @("`"$root`"", '/grant', "${env:USERNAME}:(OI)(CI)F", '/T', '/Q') 300
        Invoke-BoundedStep "lane-$lane-start" (Join-Path $Pgbin 'pg_ctl.exe') `
            @('-D', "`"$data`"", '-l', "`"$root\server.log`"", '-o', "`"-p $($servers[$lane - 1].Port) -c listen_addresses=localhost`"", '-w', '-t', '120', 'start') 180
    }

    $argumentsFile = Join-Path $logRoot 'run-arguments.json'
    ConvertTo-Json -InputObject @($RunArguments) | Set-Content -LiteralPath $argumentsFile -Encoding utf8
    $laneScript = Join-Path $PSScriptRoot 'run-functional-lane.ps1'
    $processes = @(for ($lane = 1; $lane -le $Lanes.Count; $lane++) {
        $shard = $Lanes[$lane - 1]
        $log = Join-Path $logRoot "lane-$lane-$shard.log"
        $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$laneScript`"",
            '-Shard', $shard, '-Port', $servers[$lane - 1].Port, '-DatabaseSuffix', "$($DatabaseSuffix)_$lane",
            '-RunArgumentsFile', "`"$argumentsFile`"", '-JobRunnerTemp', "`"$RunnerTemp`"",
            '-SourceFixtureRoot', "`"$SourceFixtureRoot`"", '-Pgbin', "`"$Pgbin`"")
        if ($servers[$lane - 1].DataDirectory) { $arguments += @('-ExpectedDataDirectory', "`"$($servers[$lane - 1].DataDirectory)`"") }
        $process = Start-Process -FilePath 'pwsh' -ArgumentList $arguments -NoNewWindow -PassThru `
            -RedirectStandardOutput $log -RedirectStandardError "$log.err"
        $null = $process.Handle
        Write-Host "[functional-job] lane $lane runs $shard on PostgreSQL port $($servers[$lane - 1].Port)"
        [pscustomobject]@{ Lane = $lane; Shard = $shard; Process = $process; Log = $log; Started = Get-Date; Ended = Get-Date; Result = '' }
    })
    $progress = Start-LaneProgress $processes
    # The lanes share one deadline, inside the job's own timeout so their logs are still printed.
    $deadline = (Get-Date).AddMinutes($DeadlineMinutes)
    foreach ($entry in $processes) {
        $remaining = [math]::Max(0, [int]($deadline - (Get-Date)).TotalMilliseconds)
        if ($entry.Process.WaitForExit($remaining)) {
            $entry.Result = "exit $($entry.Process.ExitCode)"
        } else {
            & taskkill /PID $entry.Process.Id /T /F 2>&1 | Out-Null
            $entry.Result = "stopped at the $DeadlineMinutes-minute deadline"
        }
        # Each lane's own time: an earlier lane's wait can return after a later lane has already exited.
        $ended = if ($entry.Process.HasExited) { $entry.Process.ExitTime } else { Get-Date }
        $entry.Ended = $ended
        Write-Host "[functional-job] lane $($entry.Lane) ($($entry.Shard)): $($entry.Result) after $([math]::Round(($ended - $entry.Started).TotalSeconds)) s ($($entry.Started.ToUniversalTime().ToString('o')) to $($ended.ToUniversalTime().ToString('o')))"
    }
} finally {
    Stop-LaneProgress $progress
    # Printed in order, so each lane's masking commands reach the runner before anything they mask.
    foreach ($entry in $processes) {
        Write-Host "::group::Lane $($entry.Lane): $($entry.Shard)"
        foreach ($stream in @($entry.Log, "$($entry.Log).err")) {
            if (Test-Path -LiteralPath $stream) { Get-Content -LiteralPath $stream }
        }
        Write-Host '::endgroup::'
    }
    Write-PreparationSummary $processes
    # Each lane's server log, before any stop can throw: a server process killed under a lane shows in its app
    # log only as "recovery mode"; the server log names the process and how it ended.
    $serverLog = Join-Path $PSScriptRoot 'write-postgres-server-log.ps1'
    for ($lane = 1; $lane -le $Lanes.Count; $lane++) {
        $data = $servers[$lane - 1].DataDirectory
        if (-not $data) { & $serverLog -Label "lane $lane, service port $($servers[$lane - 1].Port)"; continue }
        & $serverLog -Label "lane $lane, port $($servers[$lane - 1].Port)" -DataDirectory $data `
            -ServerLogFile (Join-Path (Split-Path -Parent $data) 'server.log')
    }
    for ($lane = 2; $lane -le $Lanes.Count; $lane++) {
        $data = $servers[$lane - 1].DataDirectory
        if (Test-Path -LiteralPath (Join-Path $data 'postmaster.pid')) {
            Invoke-BoundedStep "lane-$lane-stop" (Join-Path $Pgbin 'pg_ctl.exe') @('-D', "`"$data`"", '-m', 'fast', '-w', 'stop') 120
        }
    }
}
$failed = @($processes | Where-Object { $_.Result -ne 'exit 0' })
foreach ($entry in $failed) { Write-Host "::error::Functional lane $($entry.Lane) ($($entry.Shard)) failed: $($entry.Result)" }
if ($processes.Count -ne $Lanes.Count -or $failed.Count -gt 0) { exit 1 }
exit 0
