# One lane of a functional CI job (P9-CI-041), started by scripts/ci/run-functional-job.ps1: prepares the
# shard's own RUNNER_TEMP and fixture copies, provisions its PostgreSQL database on the lane's server, runs
# the shard and tears the database down. No step is retried.
param(
    [Parameter(Mandatory = $true)][string]$Shard,
    [Parameter(Mandatory = $true)][int]$Port,
    [Parameter(Mandatory = $true)][string]$DatabaseSuffix,
    [Parameter(Mandatory = $true)][string]$RunArgumentsFile,
    [Parameter(Mandatory = $true)][string]$JobRunnerTemp,
    [Parameter(Mandatory = $true)][string]$SourceFixtureRoot,
    [Parameter(Mandatory = $true)][string]$Pgbin,
    # A lane's own base-backup server; empty for the runner's service.
    [string]$ExpectedDataDirectory = ''
)

$ErrorActionPreference = 'Stop'
# The lane-start window (P9-CI-034): each step before the shard runs prints the shard runner's timing line
# (validate-functional-shards.cjs writeTiming), with wall-clock bounds, since the lane's log is printed later.
function Write-LaneTiming([string]$Phase, [datetime]$Started) {
    $ended = [DateTime]::UtcNow
    $line = [ordered]@{ shard = $Shard; phase = $Phase; ms = [int][math]::Round(($ended - $Started).TotalMilliseconds)
        startedAt = $Started.ToString('yyyy-MM-ddTHH:mm:ss.fffZ'); endedAt = $ended.ToString('yyyy-MM-ddTHH:mm:ss.fffZ') }
    Write-Host "[functional-shard-timing] $(ConvertTo-Json -InputObject $line -Compress)"
}
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $repositoryRoot
$fixtureProfile = 'functional-core'

function Assert-Fixture([string]$Root, [string]$Label) {
    if (-not (Test-Path -LiteralPath (Join-Path $Root 'manifest.json') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $Root 'database') -PathType Container) -or
        -not (Test-Path -LiteralPath (Join-Path $Root 'media') -PathType Container)) {
        throw "$Label functional fixture is incomplete."
    }
}

$laneTemp = [IO.Path]::GetFullPath((Join-Path $JobRunnerTemp "functional-lane-$Shard"))
if (Test-Path -LiteralPath $laneTemp) { throw "Functional lane root must not already exist: $laneTemp" }
New-Item -ItemType Directory -Path $laneTemp | Out-Null
$env:RUNNER_TEMP = $laneTemp
# Each lane compiles the tests into its own Playwright transform cache, which lives under TEMP. Two lanes starting
# on one cold cache read each other's half-written entries ("does not provide an export named ...", run
# 51058187926); a listing before the lanes used to warm it.
$laneTmp = Join-Path $laneTemp 'tmp'
New-Item -ItemType Directory -Path $laneTmp | Out-Null
$env:TEMP = $laneTmp
$env:TMP = $laneTmp
$env:GITHUB_ENV = Join-Path $laneTemp 'postgres.env'
$env:GITHUB_OUTPUT = Join-Path $laneTemp 'shard.out'
$statePath = Join-Path $laneTemp 'postgres.state.json'

$started = [DateTime]::UtcNow
& node scripts/ci/resolve-ci-shard.cjs functional $Shard
if ($LASTEXITCODE -ne 0) { throw "Functional shard $Shard could not be resolved." }
Write-LaneTiming 'lane-resolve' $started
$config = @{}
foreach ($line in (Get-Content -LiteralPath $env:GITHUB_OUTPUT)) {
    if ($line -match '^([a-z_]+)=(.*)$') { $config[$Matches[1]] = $Matches[2] }
}
$portBase = [int]$config['port_base']

# The run restores media from an immutable copy and writes to a shared one, both inside the lane's RUNNER_TEMP.
Assert-Fixture $SourceFixtureRoot 'Downloaded'
$started = [DateTime]::UtcNow
$immutableRoot = Join-Path $laneTemp 'source-fixture'
$workRoot = Join-Path $laneTemp "album-haven-e2e-functional-fixtures-$Shard"
$sharedRoot = Join-Path $workRoot 'shared'
Copy-Item -LiteralPath $SourceFixtureRoot -Destination $immutableRoot -Recurse
New-Item -ItemType Directory -Path $workRoot | Out-Null
Copy-Item -LiteralPath $SourceFixtureRoot -Destination $sharedRoot -Recurse
Assert-Fixture $immutableRoot 'Immutable'
Assert-Fixture $sharedRoot 'Writable'
Write-LaneTiming 'fixture-copy' $started
$env:ALBUM_HAVEN_FIXTURE_PROFILE = $fixtureProfile
$env:ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT = $workRoot
$env:ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT = $immutableRoot
$env:ALBUM_HAVEN_FIXTURE_ROOT = $sharedRoot
$env:ALBUM_HAVEN_MEDIA_ROOT = Join-Path $sharedRoot 'media'
$env:PLAYWRIGHT_PROVIDER_PORT = [string]($portBase + 2)

$bootstrapCommon = @{
    ExpectedMajorVersion = '18'
    Pgbin = $Pgbin
    HostName = '127.0.0.1'
    Port = $Port
    DatabaseSuffix = $DatabaseSuffix
    StatePath = $statePath
    RunnerTemp = $laneTemp
    GithubEnv = $env:GITHUB_ENV
}
if ($ExpectedDataDirectory) { $bootstrapCommon.ExpectedDataDirectory = $ExpectedDataDirectory }
if (-not (Test-Path -LiteralPath 'scripts\ci\load-fixture-profile.py' -PathType Leaf)) {
    throw 'scripts/ci/load-fixture-profile.py is required.'
}
$exitCode = 1
try {
    $started = [DateTime]::UtcNow
    & scripts/ci/bootstrap-windows-postgres.ps1 -Mode Provision @bootstrapCommon
    Write-LaneTiming 'postgres-provision' $started
    foreach ($line in (Get-Content -LiteralPath $env:GITHUB_ENV)) {
        $separator = $line.IndexOf('=')
        if ($separator -gt 0) { [Environment]::SetEnvironmentVariable($line.Substring(0, $separator), $line.Substring($separator + 1), 'Process') }
    }
    $env:PGPASSWORD = $null
    $env:PLAYWRIGHT_PYTHON = Join-Path $env:pythonLocation 'python.exe'
    $started = [DateTime]::UtcNow
    & node scripts/ci/write-foundation-version-manifest.cjs --profile=windows "--output=$(Join-Path $JobRunnerTemp "foundation-version-manifest-functional-$Shard.json")"
    if ($LASTEXITCODE -ne 0) { throw 'The functional foundation version manifest could not be written.' }
    Write-LaneTiming 'foundation-manifest' $started

    $env:ALBUM_HAVEN_FUNCTIONAL_PORT_BASE = [string]$portBase
    $env:ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT = Join-Path $laneTemp $config['output_dir']
    $env:ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT = Join-Path $laneTemp 'functional-blobs'
    $runArguments = @(Get-Content -Raw -LiteralPath $RunArgumentsFile | ConvertFrom-Json)
    & node scripts/ci/validate-functional-shards.cjs "--run-shard=$Shard" @runArguments
    $exitCode = $LASTEXITCODE
} finally {
    if (Test-Path -LiteralPath $statePath -PathType Leaf) {
        & scripts/ci/bootstrap-windows-postgres.ps1 -Mode Teardown @bootstrapCommon
    }
}
exit $exitCode
