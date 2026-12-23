# One functional CI job (P9-CI-041): runs its shards side by side as lanes, each in its own process with its
# own RUNNER_TEMP, fixture copies, ports and PostgreSQL server (scripts/ci/run-functional-lane.ps1). Lane 1
# uses the runner's service on 5432; lane n > 1 a base backup of it taken before any lane provisions, on its
# own port. Every setup step is bounded and none is retried: a lane whose setup fails fails the job, and every
# lane's log is printed into this step's log.
param(
    [Parameter(Mandatory = $true)][string[]]$Lanes,
    [Parameter(Mandatory = $true)][string]$DatabaseSuffix,
    # Focused selection for validate-functional-shards.cjs (--run-case, --run-area, --run-suite), the same for every lane.
    [string[]]$RunArguments = @(),
    [string]$Pgbin = $env:PGBIN,
    [string]$RunnerTemp = $env:RUNNER_TEMP,
    [string]$SourceFixtureRoot = $env:ALBUM_HAVEN_FIXTURE_ROOT,
    [ValidateRange(1, 85)][int]$DeadlineMinutes = 75,
    # One job of a run (the plan's shortest functional job) measures, after its lanes, what restoring a migrated
    # cluster instead of migrating would cost (Measure-MigratedClusterRestore). It changes no lane and no result.
    [switch]$MeasureRestore
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if ($Lanes.Count -lt 1 -or @($Lanes | Select-Object -Unique).Count -ne $Lanes.Count) {
    throw 'A functional job runs one or more distinct shards.'
}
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

# The measurement for restoring a migrated cluster from a cache instead of migrating, on this job's own machine,
# after its lanes: a base backup of the service (its lanes' databases are torn down by then) on its own port, one
# provision there without the fixture load (its sub-timings print as [postgres-provision-timing]), the stopped
# cluster archived with tar, then extracted, started and its migration ledger read. Each step is bounded; a failed
# measurement is a warning and never fails the job. Every line is [restore-measure] JSON.
function Measure-MigratedClusterRestore {
    $root = Join-Path $RunnerTemp 'album-haven-restore-measure'
    $source = Join-Path $root 'source'
    $restored = Join-Path $root 'restored'
    $archive = Join-Path $root 'cluster.tar'
    $port = 9439
    $suffix = "$($DatabaseSuffix)_m"
    $result = [ordered]@{ machine = (node -e "process.stdout.write(require('os').cpus()[0].model.trim())") }
    $timed = {
        param([string]$Name, [scriptblock]$Work)
        $started = Get-Date
        & $Work
        $result["${Name}Seconds"] = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    }
    try {
        New-Item -ItemType Directory -Force -Path $root | Out-Null
        & $timed 'basebackup' { Invoke-BoundedStep 'measure-basebackup' (Join-Path $Pgbin 'pg_basebackup.exe') `
            @('-h', '127.0.0.1', '-p', '5432', '-U', 'postgres', '-w', '-D', "`"$source`"", '-X', 'stream', '-c', 'fast') 600 }
        Invoke-BoundedStep 'measure-grant' 'icacls.exe' @("`"$root`"", '/grant', "${env:USERNAME}:(OI)(CI)F", '/T', '/Q') 300
        & $timed 'start' { Invoke-BoundedStep 'measure-start' (Join-Path $Pgbin 'pg_ctl.exe') `
            @('-D', "`"$source`"", '-l', "`"$root\source.log`"", '-o', "`"-p $port -c listen_addresses=localhost`"", '-w', '-t', '120', 'start') 180 }
        & $timed 'provision' { Invoke-BoundedStep 'measure-provision' 'pwsh' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
            "`"$(Join-Path $PSScriptRoot 'bootstrap-windows-postgres.ps1')`"", '-Mode', 'Provision', '-ExpectedMajorVersion', '17',
            '-Pgbin', "`"$Pgbin`"", '-HostName', '127.0.0.1', '-Port', $port, '-DatabaseSuffix', $suffix, '-SkipFixtureLoad',
            '-RunnerTemp', "`"$root`"", '-GithubEnv', "`"$root\github-env`"", '-StatePath', "`"$root\state.json`"",
            '-ExpectedDataDirectory', "`"$source`"") 600 }
        Get-Content -LiteralPath (Join-Path $logRoot 'setup-measure-provision.out') |
            Where-Object { $_ -like '`[postgres-provision-timing`]*' } | ForEach-Object { Write-Host "[restore-measure] provision $_" }
        Invoke-BoundedStep 'measure-stop' (Join-Path $Pgbin 'pg_ctl.exe') @('-D', "`"$source`"", '-m', 'fast', '-w', 'stop') 120
        & $timed 'archive' { Invoke-BoundedStep 'measure-archive' 'tar.exe' @('-cf', "`"$archive`"", '-C', "`"$source`"", '.') 600 }
        $result.archiveMb = [math]::Round((Get-Item -LiteralPath $archive).Length / 1MB, 1)
        New-Item -ItemType Directory -Force -Path $restored | Out-Null
        & $timed 'extract' { Invoke-BoundedStep 'measure-extract' 'tar.exe' @('-xf', "`"$archive`"", '-C', "`"$restored`"") 600 }
        Invoke-BoundedStep 'measure-restored-grant' 'icacls.exe' @("`"$restored`"", '/grant', "${env:USERNAME}:(OI)(CI)F", '/T', '/Q') 300
        & $timed 'restoredStart' { Invoke-BoundedStep 'measure-restored-start' (Join-Path $Pgbin 'pg_ctl.exe') `
            @('-D', "`"$restored`"", '-l', "`"$root\restored.log`"", '-o', "`"-p $port -c listen_addresses=localhost`"", '-w', '-t', '120', 'start') 180 }
        & $timed 'ledger' {
            $count = & (Join-Path $Pgbin 'psql.exe') -X -w -h 127.0.0.1 -p $port -U postgres -d "album_haven_ci_$suffix" -tAc 'select count(*) from ops.schema_migrations;'
            if ($LASTEXITCODE -ne 0) { throw 'the restored cluster has no readable migration ledger' }
            $result.restoredMigrations = [int]"$count".Trim()
        }
        $result.restoreSeconds = $result.extractSeconds + $result.restoredStartSeconds
    } catch {
        $result.error = $_.Exception.GetType().Name
        Write-Host "::warning::The migrated-cluster restore measurement did not finish: $($_.Exception.Message)"
    } finally {
        foreach ($data in @($restored, $source)) {
            if (Test-Path -LiteralPath (Join-Path $data 'postmaster.pid')) {
                try { Invoke-BoundedStep 'measure-cleanup-stop' (Join-Path $Pgbin 'pg_ctl.exe') @('-D', "`"$data`"", '-m', 'immediate', '-w', 'stop') 120 } catch { }
            }
        }
        Write-Host "[restore-measure] $(ConvertTo-Json -InputObject $result -Compress)"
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
        [pscustomobject]@{ Lane = $lane; Shard = $shard; Process = $process; Log = $log; Started = Get-Date; Result = '' }
    })
    # The lanes share one deadline, inside the job's own timeout so their logs are still printed.
    $deadline = (Get-Date).AddMinutes($DeadlineMinutes)
    # While they run, the machine's memory every 5 s (functional-times-report.cjs): the peak commit (the commit
    # limit less the free commit) and the lowest available (free physical) memory, in MB.
    $memory = [ordered]@{ peakCommittedMb = 0; minAvailableMb = $null; samples = 0 }
    while (@($processes | Where-Object { -not $_.Process.HasExited }).Count -gt 0 -and (Get-Date) -lt $deadline) {
        $os = Get-CimInstance -ClassName Win32_OperatingSystem
        $committed = ($os.TotalVirtualMemorySize - $os.FreeVirtualMemory) / 1024
        $available = $os.FreePhysicalMemory / 1024
        $memory.peakCommittedMb = [math]::Max($memory.peakCommittedMb, [math]::Round($committed))
        $memory.minAvailableMb = if ($null -eq $memory.minAvailableMb) { [math]::Round($available) } else { [math]::Min($memory.minAvailableMb, [math]::Round($available)) }
        $memory.samples++
        Start-Sleep -Seconds 5
    }
    ConvertTo-Json -InputObject $memory | Set-Content -LiteralPath (Join-Path $RunnerTemp 'functional-job-memory.json') -Encoding utf8
    Write-Host "[functional-job] memory over $($memory.samples) samples: peak committed $($memory.peakCommittedMb) MB, lowest available $($memory.minAvailableMb) MB"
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
        Write-Host "[functional-job] lane $($entry.Lane) ($($entry.Shard)): $($entry.Result) after $([math]::Round(($ended - $entry.Started).TotalSeconds)) s ($($entry.Started.ToUniversalTime().ToString('o')) to $($ended.ToUniversalTime().ToString('o')))"
    }
    if ($MeasureRestore) { Measure-MigratedClusterRestore }
} finally {
    # Printed in order, so each lane's masking commands reach the runner before anything they mask.
    foreach ($entry in $processes) {
        Write-Host "::group::Lane $($entry.Lane): $($entry.Shard)"
        foreach ($stream in @($entry.Log, "$($entry.Log).err")) {
            if (Test-Path -LiteralPath $stream) { Get-Content -LiteralPath $stream }
        }
        Write-Host '::endgroup::'
    }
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
