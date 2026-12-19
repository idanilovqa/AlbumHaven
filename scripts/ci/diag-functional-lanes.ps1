# P9-CI-041 diagnosis only (never merged). Runs one functional shard's cases as 1, 2 and 3 side-by-side
# lanes on this runner. Each lane is scripts/run-functional-e2e-local.ps1 on its own Postgres server (the
# service for lane 1, a pg_basebackup copy for the others), its own fixture copy, temp root and ports.
# Budgets, timeouts and retries are the runner's own and untouched. Writes a timeline, a CPU/memory
# sample CSV and one log per lane under test-results/regression-gates/focused/diag-lanes.
param(
    [string]$PythonPath,
    [string]$FixtureDistribution,
    [string]$PostgresMajor,
    [string]$Pgbin
)
$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$config = Get-Content -Raw -LiteralPath (Join-Path $repositoryRoot 'tests\ci\diag-functional-lanes.json') | ConvertFrom-Json
$contract = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $repositoryRoot 'tests\ci\functional-shards.json') | ConvertFrom-Json
$weights = (Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $repositoryRoot 'tests\ci\functional-shard-weights.json') | ConvertFrom-Json).cases
$outRoot = Join-Path $repositoryRoot 'test-results\regression-gates\focused\diag-lanes'
New-Item -ItemType Directory -Force -Path $outRoot | Out-Null
$timeline = Join-Path $outRoot 'timeline.jsonl'
function Write-Event([hashtable]$Fields) {
    $Fields['at'] = (Get-Date).ToUniversalTime().ToString('o')
    $line = $Fields | ConvertTo-Json -Compress -Depth 5
    Add-Content -LiteralPath $timeline -Value $line -Encoding utf8
    Write-Host "[diag-lanes] $line"
}

$cpu = Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfLogicalProcessors -Sum
$memory = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
Write-Event @{ event = 'machine'; logicalProcessors = $cpu.Sum; totalMemoryMB = [math]::Round($memory / 1MB) }

# Cases of the shard with their measured weights (30 s when unmeasured), longest first.
$shard = @($contract.shards | Where-Object { $_.name -ceq $config.shard })[0]
$cases = @(foreach ($case in @($shard.invocations | ForEach-Object { $_.cases })) {
    $key = "$($case.config) | $($case.project) | $(Split-Path -Leaf $case.test) | $($case.case)"
    $seconds = $weights.PSObject.Properties[$key]
    [pscustomobject]@{ Title = [string]$case.case; Seconds = $(if ($seconds) { [double]$seconds.Value } else { 30.0 }) }
}) | Sort-Object Seconds -Descending
Write-Event @{ event = 'shard'; shard = $config.shard; cases = $cases.Count; caseSeconds = [math]::Round(($cases | Measure-Object Seconds -Sum).Sum, 1) }

# Each setup step runs as its own process with a bound: never through a pipe (a server pg_ctl starts inherits
# the pipe's handle and keeps it open), and a step that outlives its bound is stopped and fails the run.
function Invoke-BoundedStep([string]$Step, [string]$File, [string[]]$Arguments, [int]$TimeoutSeconds) {
    $started = Get-Date
    $output = Join-Path $outRoot "setup-$Step"
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -NoNewWindow -PassThru `
        -RedirectStandardOutput "$output.out" -RedirectStandardError "$output.err"
    $null = $process.Handle
    $seconds = { [math]::Round(((Get-Date) - $started).TotalSeconds, 1) }
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        & taskkill /PID $process.Id /T /F 2>&1 | Out-Null
        Write-Event @{ event = 'setup-step'; step = $Step; status = 'timeout'; timeoutSeconds = $TimeoutSeconds; seconds = (& $seconds) }
        throw "$Step did not finish within $TimeoutSeconds s."
    }
    Write-Event @{ event = 'setup-step'; step = $Step; status = 'done'; exitCode = $process.ExitCode; seconds = (& $seconds) }
    if ($process.ExitCode -ne 0) { throw "$Step failed with exit code $($process.ExitCode)." }
}

# Lane servers: lane 1 uses the service on 5432; lane n > 1 a base backup of it on 55440 + n. A lane server
# listens on localhost (::1 and 127.0.0.1) like the service: the runner connects to "localhost", and on Windows a
# refused ::1 connection costs about 2 s before the IPv4 fallback, longer than the app's 1 s pool timeout.
# The runner image's disposable service password reaches pg_basebackup through the environment only.
$env:PGPASSWORD = $env:POSTGRESQL_ADMIN_PASSWORD
$laneServers = @{ 1 = @{ Port = 5432; DataDirectory = '' } }
$maxLanes = ($config.laneCounts | Measure-Object -Maximum).Maximum
for ($lane = 2; $lane -le $maxLanes; $lane++) {
    $port = 55440 + $lane
    $root = Join-Path $env:RUNNER_TEMP "album-haven-diag-lane-postgres-$lane"
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    $started = Get-Date
    Invoke-BoundedStep "lane-$lane-basebackup" (Join-Path $Pgbin 'pg_basebackup.exe') `
        @('-h', '127.0.0.1', '-p', '5432', '-U', 'postgres', '-w', '-D', "`"$root\data`"", '-X', 'stream', '-c', 'fast') 600
    Invoke-BoundedStep "lane-$lane-grant" 'icacls.exe' @("`"$root`"", '/grant', "${env:USERNAME}:(OI)(CI)F", '/T', '/Q') 300
    Invoke-BoundedStep "lane-$lane-start" (Join-Path $Pgbin 'pg_ctl.exe') `
        @('-D', "`"$root\data`"", '-l', "`"$root\server.log`"", '-o', "`"-p $port -c listen_addresses=localhost`"", '-w', '-t', '120', 'start') 180
    $laneServers[$lane] = @{ Port = $port; DataDirectory = "$root\data" }
    Write-Event @{ event = 'lane-server'; lane = $lane; port = $port; seconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1) }
}
Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue

# CPU and memory, every 2 s, for the whole experiment.
$samples = Join-Path $outRoot 'samples.csv'
$sampler = Start-Job -ArgumentList $samples -ScriptBlock {
    param($Path)
    'at,cpuPercent,availableMB,processorQueueLength' | Set-Content -LiteralPath $Path -Encoding utf8
    while ($true) {
        $counter = Get-Counter -Counter @('\Processor(_Total)\% Processor Time', '\Memory\Available MBytes', '\System\Processor Queue Length') -SampleInterval 2 -MaxSamples 1
        $values = @($counter.CounterSamples | ForEach-Object { [math]::Round($_.CookedValue, 1) })
        "$((Get-Date).ToUniversalTime().ToString('o')),$($values -join ',')" | Add-Content -LiteralPath $Path -Encoding utf8
    }
}

$runner = Join-Path $repositoryRoot 'scripts\run-functional-e2e-local.ps1'
$failed = @()
try {
    foreach ($laneCount in $config.laneCounts) {
        # Longest case first onto the lane with the least predicted work.
        $lanes = @(for ($lane = 1; $lane -le $laneCount; $lane++) { [pscustomobject]@{ Lane = $lane; Seconds = 0.0; Titles = [Collections.Generic.List[string]]::new() } })
        foreach ($case in $cases) {
            $target = $lanes | Sort-Object Seconds, Lane | Select-Object -First 1
            $target.Titles.Add($case.Title)
            $target.Seconds += $case.Seconds
        }
        Write-Event @{ event = 'round-start'; lanes = $laneCount; plan = @($lanes | ForEach-Object { @{ lane = $_.Lane; cases = $_.Titles.Count; caseSeconds = [math]::Round($_.Seconds, 1) } }) }
        $processes = @(foreach ($lane in $lanes) {
            $server = $laneServers[$lane.Lane]
            $log = Join-Path $outRoot "lanes-$laneCount-lane-$($lane.Lane).log"
            $titlesFile = Join-Path $outRoot "lanes-$laneCount-lane-$($lane.Lane).cases.json"
            ConvertTo-Json -InputObject @($lane.Titles) | Set-Content -LiteralPath $titlesFile -Encoding utf8
            $command = "`$t = @(Get-Content -Raw -LiteralPath '$titlesFile' | ConvertFrom-Json); & '$runner' -Shard '$($config.shard)' -Cases `$t -PythonPath '$PythonPath' -FixtureDistribution '$FixtureDistribution' -PostgresMajor '$PostgresMajor' -Pgbin '$Pgbin' -PostgresPort $($server.Port) -PostgresDataDirectory '$($server.DataDirectory)'; exit `$LASTEXITCODE"
            $started = Get-Date
            $process = Start-Process -FilePath 'pwsh' -ArgumentList @('-NoProfile', '-Command', $command) -RedirectStandardOutput $log -RedirectStandardError "$log.err" -PassThru -NoNewWindow
            [pscustomobject]@{ Lane = $lane.Lane; Process = $process; Started = $started; Log = $log }
        })
        # A round is bounded too: its lanes share one deadline, and a lane still running then is stopped.
        $roundDeadline = (Get-Date).AddMinutes(100)
        foreach ($entry in $processes) {
            $null = $entry.Process.Handle
            $remainingMs = [math]::Max(0, [int]($roundDeadline - (Get-Date)).TotalMilliseconds)
            if (-not $entry.Process.WaitForExit($remainingMs)) {
                & taskkill /PID $entry.Process.Id /T /F 2>&1 | Out-Null
                Write-Event @{ event = 'lane-timeout'; lanes = $laneCount; lane = $entry.Lane; seconds = [math]::Round(((Get-Date) - $entry.Started).TotalSeconds, 1) }
                $failed += "lanes=$laneCount lane=$($entry.Lane) timed out"
                continue
            }
            $exitCode = $entry.Process.ExitCode
            Write-Event @{ event = 'lane-end'; lanes = $laneCount; lane = $entry.Lane; exitCode = $exitCode; seconds = [math]::Round(((Get-Date) - $entry.Started).TotalSeconds, 1) }
            if ($exitCode -ne 0) { $failed += "lanes=$laneCount lane=$($entry.Lane) exit=$exitCode" }
        }
        Write-Event @{ event = 'round-end'; lanes = $laneCount }
    }
} finally {
    Stop-Job $sampler -ErrorAction SilentlyContinue
    Remove-Job $sampler -Force -ErrorAction SilentlyContinue
    for ($lane = 2; $lane -le $maxLanes; $lane++) {
        if ($laneServers[$lane]) {
            try {
                Invoke-BoundedStep "lane-$lane-stop" (Join-Path $Pgbin 'pg_ctl.exe') @('-D', "`"$($laneServers[$lane].DataDirectory)`"", '-m', 'fast', '-w', 'stop') 120
            } catch { Write-Host "::warning::$($_.Exception.Message)" }
        }
    }
}
# Lane logs go into the step log too, so every first-attempt failure is readable there.
foreach ($log in @(Get-ChildItem -LiteralPath $outRoot -Filter '*.log*')) {
    Write-Host "::group::$($log.Name)"
    Get-Content -LiteralPath $log.FullName | Where-Object { $_ -notmatch '^::add-mask::' }
    Write-Host '::endgroup::'
}
if ($failed.Count -gt 0) { Write-Host "::error::diag lanes failed: $($failed -join '; ')"; exit 1 }
exit 0
