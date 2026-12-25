# Runs functional cases locally the way CI runs them: each lane of a plan with its own isolated setup
# (scripts/ci/validate-functional-shards.cjs --run-shard). The plan is planned here from the fallback times
# (scripts/ci/plan-ci.cjs local) for every case, a suite, an area or exact titles, or it is a given plan, such
# as a red hosted job's ci-plan artifact (its lanes' cases, order and neighbours, though not the load of two lanes on
# one runner). Afterwards every planned case must have run once.
[CmdletBinding()]
param(
    [switch]$List,
    [switch]$All,
    [string[]]$Suite,
    [string[]]$Area,
    [string]$Case,
    [string[]]$Cases,
    [string]$Plan,
    [string]$Lane,
    # A folder that receives the blobs of the lanes run (<folder>\<lane>), passed or failed: a hosted lane job
    # publishes them for the run's exactly-once proof (scripts/ci/heavy-gate-parts.cjs verdict).
    [string]$BlobsOut,
    # The fixed shard assignment is gone; an old -Shard command stops and says what to use instead.
    [string]$Shard,
    [string]$FixtureDistribution,
    [string]$PythonPath = $env:PLAYWRIGHT_PYTHON,
    # GitHub's runner owns port 5432; on any other machine that is the installed server, possibly
    # production's, so a local run names a throwaway cluster's port (Assert-ThrowawayPostgresPort).
    [ValidateRange(1, 65535)][int]$PostgresPort = $(
        if ($env:ALBUM_HAVEN_TEST_POSTGRES_PORT) { [int]$env:ALBUM_HAVEN_TEST_POSTGRES_PORT }
        elseif ($env:GITHUB_ACTIONS -ceq 'true') { 5432 } else { 0 }
    ),
    [ValidateSet('17', '18')][string]$PostgresMajor = '18',
    [string]$Pgbin = 'C:\PostgreSQL\18\bin'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

$expectedRelease = 'fixtures-v1.0.30'
function Assert-ThrowawayPostgresPort {
    if ($PostgresPort -lt 1 -or ($PostgresPort -eq 5432 -and $env:GITHUB_ACTIONS -cne 'true')) {
        throw 'Set -PostgresPort or ALBUM_HAVEN_TEST_POSTGRES_PORT to a throwaway cluster''s port (not 5432), or run the hosted gates.'
    }
}
$fixtureProfile = 'functional-core'
$repositoryRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
if ($PSBoundParameters.ContainsKey('Shard')) {
    throw "-Shard $Shard names a shard of the old fixed assignment, which no longer exists: use -Suite <suite>, -Cases <exact titles> or -Plan <plan file> [-Lane <lane>] instead."
}
$caseSpecified = $PSBoundParameters.ContainsKey('Case')
$casesSpecified = $PSBoundParameters.ContainsKey('Cases')
if (($caseSpecified -and $casesSpecified) -or ($All -and ($caseSpecified -or $casesSpecified -or $Suite -or $Area -or $Plan))) {
    throw '-Case, -Cases, and -All are mutually exclusive.'
}
$requestedCases = @()
if ($caseSpecified) { $requestedCases = @($Case) }
if ($casesSpecified) { $requestedCases = @($Cases) }
if (($caseSpecified -or $casesSpecified) -and ($requestedCases.Count -eq 0 -or
    @($requestedCases | Where-Object { [string]::IsNullOrWhiteSpace($_) }).Count -gt 0)) {
    throw 'Focused selection requires at least one nonempty exact approved title.'
}

Import-Module Microsoft.PowerShell.Utility -ErrorAction Stop

function Resolve-Executable([string]$Requested, [string[]]$Fallbacks, [string]$Label) {
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        $requestedCommand = Get-Command $Requested -ErrorAction SilentlyContinue
        if ($requestedCommand) { return $requestedCommand.Source }
        if (Test-Path -LiteralPath $Requested -PathType Leaf) {
            return [IO.Path]::GetFullPath($Requested)
        }
    }
    foreach ($fallback in $Fallbacks) {
        $command = Get-Command $fallback -ErrorAction SilentlyContinue
        if ($command) { return $command.Source }
        if (Test-Path -LiteralPath $fallback -PathType Leaf) {
            return [IO.Path]::GetFullPath($fallback)
        }
    }
    throw "$Label executable was not found."
}

function Get-FreePortBase {
    for ($attempt = 0; $attempt -lt 100; $attempt += 1) {
        $candidate = Get-Random -Minimum 20000 -Maximum 60000
        $ports = @($candidate, ($candidate + 2))
        $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object {
            $_.LocalPort -in $ports
        })
        if ($listeners.Count -ne 0) { continue }
        $portProbes = @()
        try {
            foreach ($port in $ports) {
                $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
                $probe.Server.ExclusiveAddressUse = $true
                $portProbes += $probe
                $probe.Start()
            }
            return $candidate
        } catch [System.Net.Sockets.SocketException] {
            # An empty listener snapshot does not guarantee bindable ports.
            continue
        } finally {
            foreach ($probe in $portProbes) { $probe.Stop() }
        }
    }
    throw 'Unable to allocate an unused local E2E port base.'
}

function Copy-FixtureProfile([string]$ProfileRoot, [string]$ManifestPath, [string]$Destination) {
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    Get-ChildItem -LiteralPath $ProfileRoot -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $Destination -Recurse -Force
    }
    Copy-Item -LiteralPath $ManifestPath -Destination (Join-Path $Destination 'manifest.json') -Force
}

function Import-EnvironmentFile([string]$Path) {
    foreach ($line in (Get-Content -LiteralPath $Path)) {
        $separator = $line.IndexOf('=')
        if ($separator -le 0) { continue }
        $name = $line.Substring(0, $separator)
        $value = $line.Substring($separator + 1)
        [Environment]::SetEnvironmentVariable($name, $value, 'Process')
    }
}

function Get-PostgresAdminPassword([string]$PgpassPath) {
    Assert-ThrowawayPostgresPort
    foreach ($line in (Get-Content -LiteralPath $PgpassPath)) {
        if ($line -match "^localhost:${PostgresPort}:(?:\*|postgres):postgres:(.+)`$") {
            return $Matches[1].Replace('\:', ':').Replace('\\', '\')
        }
    }
    throw "PGPASSFILE has no localhost:${PostgresPort} entry for the postgres role: $PgpassPath"
}

function Assert-OwnedTempRoot([string]$Candidate) {
    # The listing also runs on Linux (the portable JavaScript tests), where the separator is '/'.
    $separator = [IO.Path]::DirectorySeparatorChar
    $systemTemp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd($separator) + $separator
    $resolved = [IO.Path]::GetFullPath($Candidate)
    $prefix = $systemTemp + 'album-haven-functional-local-'
    if (-not $resolved.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing unexpected local E2E temp root: $resolved"
    }
    return $resolved
}

$node = Resolve-Executable '' @('node.exe', 'node', 'C:\Program Files\nodejs\node.exe') 'Node.js'
# The run's plan: planned from the fallback times, or the given one; the run's own copy stays in its root.
$runRoot = Assert-OwnedTempRoot (Join-Path ([IO.Path]::GetTempPath()) "album-haven-functional-local-$([guid]::NewGuid().ToString('N').Substring(0, 12))-run")
New-Item -ItemType Directory -Force -Path $runRoot | Out-Null
$planFile = Join-Path $runRoot 'ci-plan.json'
$planArguments = @((Join-Path $repositoryRoot 'scripts/ci/plan-ci.cjs'), 'local', '--out', $planFile)
if ($Plan) { $planArguments += @('--plan', [IO.Path]::GetFullPath($Plan)) }
if ($Lane) { $planArguments += @('--lane', $Lane) }
foreach ($selected in @($Suite)) { if ($selected) { $planArguments += @('--suite', $selected) } }
foreach ($selected in @($Area)) { if ($selected) { $planArguments += @('--area', $selected) } }
foreach ($selected in $requestedCases) { $planArguments += @('--case', $selected) }
$planned = & $node @planArguments
if ($LASTEXITCODE -ne 0) {
    Remove-Item -LiteralPath $runRoot -Recurse -Force
    throw 'The functional selection could not be planned; the message above says why.'
}
$planned = $planned | ConvertFrom-Json
$planLanes = @((Get-Content -Raw -Encoding UTF8 -LiteralPath $planFile | ConvertFrom-Json).jobs |
    Where-Object { $_.suite -ceq 'functional' } | ForEach-Object { $_.lanes })
$selectedLanes = @($planLanes | Where-Object { @($planned.lanes) -ccontains $_.name })
# Only a focused run of a given plan names cases inside its lanes; a planned selection holds just its cases.
$selectedCases = @()
if ($planned.partial) { $selectedCases = @($requestedCases) }

if ($List) {
    foreach ($selectedLane in $selectedLanes) {
        Write-Output $selectedLane.name
        foreach ($ownedCase in @($selectedLane.invocations | ForEach-Object { $_.cases } | ForEach-Object { $_ })) {
            if ($selectedCases.Count -eq 0 -or $selectedCases -ccontains $ownedCase.case) { Write-Output "  $($ownedCase.case)" }
        }
    }
    Remove-Item -LiteralPath $runRoot -Recurse -Force
    exit 0
}
Write-Host "Plan $planFile ($($planned.sha256)): $($planned.cases) cases in $($selectedLanes.Count) lanes."

$python = Resolve-Executable $PythonPath @('python.exe', 'python') 'Python'
$postgresBin = $Pgbin
foreach ($executable in @('psql.exe', 'pg_isready.exe', 'postgres.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $postgresBin $executable) -PathType Leaf)) {
        throw "PostgreSQL $PostgresMajor executable is missing: $executable"
    }
}

if ([string]::IsNullOrWhiteSpace($FixtureDistribution)) {
    $FixtureDistribution = Join-Path (Split-Path -Parent $repositoryRoot) 'album-haven-test-data\dist'
}
$fixtureDistributionRoot = [IO.Path]::GetFullPath($FixtureDistribution)
$manifestPath = Join-Path $fixtureDistributionRoot 'manifest.json'
$profileRoot = Join-Path $fixtureDistributionRoot "profiles\$fixtureProfile"
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "Fixture manifest was not found: $manifestPath"
}
$manifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
if ($manifest.release -cne $expectedRelease) {
    throw "Local fixture release must be $expectedRelease; found $($manifest.release)."
}
foreach ($requiredPath in @(
    $profileRoot,
    (Join-Path $profileRoot 'database'),
    (Join-Path $profileRoot 'media'),
    (Join-Path $profileRoot 'loopback')
)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Container)) {
        throw "Expanded $fixtureProfile fixture path is missing: $requiredPath"
    }
}

$configuredPgpass = [Environment]::GetEnvironmentVariable('PGPASSFILE', 'Process')
if ([string]::IsNullOrWhiteSpace($configuredPgpass)) {
    $applicationData = [Environment]::GetFolderPath(
        [Environment+SpecialFolder]::ApplicationData
    )
    if ([string]::IsNullOrWhiteSpace($applicationData)) {
        throw 'Set PGPASSFILE because the current application-data directory could not be resolved.'
    }
    $configuredPgpass = Join-Path $applicationData 'postgresql\pgpass.conf'
}
if (-not (Test-Path -LiteralPath $configuredPgpass -PathType Leaf)) {
    throw "PostgreSQL password file was not found. Set PGPASSFILE or create: $configuredPgpass"
}
$configuredPgpass = [IO.Path]::GetFullPath($configuredPgpass)
$postgresAdminPassword = [Environment]::GetEnvironmentVariable(
    'POSTGRESQL_ADMIN_PASSWORD',
    'Process'
)
if ([string]::IsNullOrWhiteSpace($postgresAdminPassword)) {
    $postgresAdminPassword = Get-PostgresAdminPassword $configuredPgpass
}

$bootstrap = Join-Path $repositoryRoot 'scripts\ci\bootstrap-windows-postgres.ps1'
$loader = Join-Path $repositoryRoot 'scripts\ci\load-fixture-profile.py'
$validator = Join-Path $repositoryRoot 'scripts\ci\validate-functional-shards.cjs'
$bootstrapPowerShell = Resolve-Executable '' @('pwsh.exe', 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe') 'PowerShell'

function Invoke-PostgresBootstrap(
    [ValidateSet('Provision', 'Teardown')][string]$Mode,
    [string]$DatabaseSuffix,
    [string]$RunnerTemp,
    [string]$GithubEnv,
    [string]$StatePath
) {
    $bootstrapArguments = @(
        '-NoProfile',
        '-ExecutionPolicy', 'Bypass',
        '-File', $bootstrap,
        '-Mode', $Mode,
        '-ServiceName', "postgresql-x64-$PostgresMajor",
        '-ExpectedMajorVersion', $PostgresMajor,
        '-Pgbin', $postgresBin,
        '-HostName', 'localhost',
        '-DatabaseSuffix', $DatabaseSuffix,
        '-RepositoryRoot', $repositoryRoot,
        '-RunnerTemp', $RunnerTemp,
        '-GithubEnv', $GithubEnv,
        '-StatePath', $StatePath,
        '-PythonPath', $python,
        '-Port', [string]$PostgresPort,
        '-SkipFixtureLoad'
    )
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $bootstrapPowerShell @bootstrapArguments 2>&1 | Where-Object { $_ -notmatch '^::add-mask::' }
        $bootstrapExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($bootstrapExitCode -ne 0) { throw "PostgreSQL $($Mode.ToLowerInvariant()) failed." }
}

$environmentKeys = @(
    'RUNNER_TEMP',
    'GITHUB_ENV',
    'PGPASSFILE',
    'POSTGRESQL_ADMIN_PASSWORD',
    'DATABASE_MIGRATOR_URL',
    'DATABASE_APP_URL',
    'DATABASE_READONLY_URL',
    'DATABASE_IMAGE_CLONER_URL',
    'ALBUM_HAVEN_CI_DATABASE',
    'ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL',
    'ALBUM_HAVEN_FAKE_E2E_DATABASE_URL',
    'ALBUM_HAVEN_APP_DATABASE_URL',
    'ALBUM_HAVEN_FIXTURE_PROFILE',
    'ALBUM_HAVEN_FIXTURE_ROOT',
    'ALBUM_HAVEN_MEDIA_ROOT',
    'ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT',
    'ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT',
    'ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT',
    'ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT',
    'ALBUM_HAVEN_FUNCTIONAL_PORT_BASE',
    'PLAYWRIGHT_PROVIDER_PORT',
    'PLAYWRIGHT_PYTHON',
    'MUSIC_DIR',
    'MUSIC_APP_DATA_DIR',
    'PLAYWRIGHT_REAL_APP_URL'
)

$overallFailed = $false
# Matches PROCESS_CLEANUP_FAILURE_EXIT_CODE in playwright-exit-codes.cjs.
$processCleanupFailureExitCode = 2
$processCleanupFailed = $false
foreach ($selectedLane in $selectedLanes) {
    $invocationId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $safeShard = ([string]$selectedLane.name).Replace('-', '_')
    $databaseSuffix = "local_$($invocationId)"
    $runnerTemp = Assert-OwnedTempRoot (Join-Path ([IO.Path]::GetTempPath()) "album-haven-functional-local-$invocationId-$safeShard")
    $fixtureWorkRoot = Join-Path $runnerTemp 'fixture-work'
    $writableFixtureRoot = Join-Path $fixtureWorkRoot 'shared'
    $immutableFixtureRoot = Join-Path $runnerTemp 'source-fixture'
    $outputRoot = Join-Path $runnerTemp 'output'
    # Inside the lane's temp root, as the validator requires (and as a CI lane's functional-blobs); the finally block
    # moves them to $laneBlobs before that root is removed, since the run's proof reads every lane's blobs.
    $blobRoot = Join-Path $runnerTemp 'functional-blobs'
    $laneBlobs = Join-Path $runRoot "blobs\$($selectedLane.name)"
    $githubEnv = Join-Path $runnerTemp 'postgres.env'
    $statePath = Join-Path $runnerTemp 'postgres.state.json'
    $portBase = Get-FreePortBase
    $savedEnvironment = @{}
    foreach ($key in $environmentKeys) {
        $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    }
    $runFailed = $false
    $provisionAttempted = $false
    $teardownFailed = $false
    try {
        New-Item -ItemType Directory -Path $runnerTemp -Force | Out-Null
        Write-Host "Preparing $expectedRelease/$fixtureProfile for lane $($selectedLane.name)..."
        Copy-FixtureProfile $profileRoot $manifestPath $immutableFixtureRoot
        Copy-FixtureProfile $profileRoot $manifestPath $writableFixtureRoot

        $env:RUNNER_TEMP = $runnerTemp
        $env:GITHUB_ENV = $githubEnv
        $env:PGPASSFILE = $configuredPgpass
        $env:POSTGRESQL_ADMIN_PASSWORD = $postgresAdminPassword
        $env:PLAYWRIGHT_PROVIDER_PORT = [string]($portBase + 2)
        $provisionAttempted = $true
        Invoke-PostgresBootstrap `
            -Mode Provision `
            -DatabaseSuffix $databaseSuffix `
            -RunnerTemp $runnerTemp `
            -GithubEnv $githubEnv `
            -StatePath $statePath
        Remove-Item Env:POSTGRESQL_ADMIN_PASSWORD -ErrorAction SilentlyContinue
        Import-EnvironmentFile $githubEnv

        $env:ALBUM_HAVEN_FIXTURE_PROFILE = $fixtureProfile
        $env:ALBUM_HAVEN_FIXTURE_ROOT = $writableFixtureRoot
        $env:ALBUM_HAVEN_MEDIA_ROOT = Join-Path $writableFixtureRoot 'media'
        $env:ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT = $outputRoot
        $env:ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT = $blobRoot
        $env:ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT = $fixtureWorkRoot
        $env:ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT = $immutableFixtureRoot
        $env:ALBUM_HAVEN_FUNCTIONAL_PORT_BASE = [string]$portBase
        $env:PLAYWRIGHT_PROVIDER_PORT = [string]($portBase + 2)
        $env:PLAYWRIGHT_PYTHON = $python
        Remove-Item Env:MUSIC_DIR -ErrorAction SilentlyContinue
        Remove-Item Env:MUSIC_APP_DATA_DIR -ErrorAction SilentlyContinue
        Remove-Item Env:PLAYWRIGHT_REAL_APP_URL -ErrorAction SilentlyContinue

        Write-Host 'Loading the isolated PostgreSQL fixture projection...'
        & $python $loader `
            --fixture-root $writableFixtureRoot `
            --profile $fixtureProfile `
            --database-url $env:DATABASE_MIGRATOR_URL `
            --replace-existing
        if ($LASTEXITCODE -ne 0) { throw 'Functional fixture loading failed.' }

        $validatorArguments = @($validator, "--run-shard=$($selectedLane.name)", "--plan=$planFile", "--plan-sha256=$($planned.sha256)")
        foreach ($selectedCase in $selectedCases) {
            $validatorArguments += "--run-case=$selectedCase"
        }
        Write-Host "Running lane $($selectedLane.name) on ports $portBase/$($portBase + 2)..."
        & $node @validatorArguments
        $shardExitCode = $LASTEXITCODE
        if ($shardExitCode -eq $processCleanupFailureExitCode) {
            $processCleanupFailed = $true
            throw "Process cleanup is unproven for lane $($selectedLane.name); stopping remaining lanes."
        }
        if ($shardExitCode -ne 0) { throw "Functional lane failed: $($selectedLane.name)" }
    } catch {
        $runFailed = $true
        $overallFailed = $true
        Write-Host $_.Exception.Message -ForegroundColor Red
        if (-not [string]::IsNullOrWhiteSpace($_.ScriptStackTrace)) {
            Write-Host $_.ScriptStackTrace -ForegroundColor DarkGray
        }
    } finally {
        if (-not $processCleanupFailed -and $provisionAttempted -and (Test-Path -LiteralPath $statePath -PathType Leaf)) {
            try {
                $env:POSTGRESQL_ADMIN_PASSWORD = $postgresAdminPassword
                Invoke-PostgresBootstrap `
                    -Mode Teardown `
                    -DatabaseSuffix $databaseSuffix `
                    -RunnerTemp $runnerTemp `
                    -GithubEnv $githubEnv `
                    -StatePath $statePath
            } catch {
                $teardownFailed = $true
                $runFailed = $true
                $overallFailed = $true
                Write-Host "Teardown error: $($_.Exception.Message)" -ForegroundColor Red
            }
        }
        foreach ($key in $environmentKeys) {
            [Environment]::SetEnvironmentVariable($key, $savedEnvironment[$key], 'Process')
        }

        # A passed or a failed lane's blobs; after a process cleanup failure everything stays where it is.
        if (-not $processCleanupFailed -and (Test-Path -LiteralPath $blobRoot)) {
            try {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $laneBlobs) | Out-Null
                Move-Item -LiteralPath $blobRoot -Destination $laneBlobs
            } catch {
                # The blobs stay in the lane's temp root, which a failed lane keeps.
                $runFailed = $true
                $overallFailed = $true
                Write-Host "Could not move the lane's blobs: $($_.Exception.Message)" -ForegroundColor Red
            }
        }
        $ownedRoot = Assert-OwnedTempRoot $runnerTemp
        if ($processCleanupFailed) {
            Write-Host "Database, fixtures, and failure artifacts retained until process shutdown is verified: $ownedRoot"
        } elseif ($runFailed) {
            $disposablePaths = @($immutableFixtureRoot, $fixtureWorkRoot)
            if (-not $teardownFailed) { $disposablePaths += @($githubEnv, $statePath) }
            foreach ($disposable in $disposablePaths) {
                if (Test-Path -LiteralPath $disposable) {
                    Remove-Item -LiteralPath $disposable -Recurse -Force
                }
            }
            Write-Host "Failure artifacts retained at: $ownedRoot"
        } elseif (Test-Path -LiteralPath $ownedRoot) {
            Remove-Item -LiteralPath $ownedRoot -Recurse -Force
        }
    }
    if ($processCleanupFailed) { break }
}

if ($processCleanupFailed) { exit $processCleanupFailureExitCode }
# Every planned case of the lanes run (or each named case of a focused run) ran exactly once (plan-ci.cjs local-verify).
$verifyArguments = @((Join-Path $repositoryRoot 'scripts\ci\plan-ci.cjs'), 'local-verify', '--plan', $planFile, '--blobs', (Join-Path $runRoot 'blobs'))
foreach ($selectedLane in $selectedLanes) { $verifyArguments += @('--lane', $selectedLane.name) }
foreach ($selectedCase in $selectedCases) { $verifyArguments += @('--case', $selectedCase) }
& $node @verifyArguments
if ($LASTEXITCODE -ne 0) { $overallFailed = $true }
if ($BlobsOut -and (Test-Path -LiteralPath (Join-Path $runRoot 'blobs'))) {
    New-Item -ItemType Directory -Force -Path $BlobsOut | Out-Null
    Copy-Item -Path (Join-Path $runRoot 'blobs\*') -Destination $BlobsOut -Recurse -Force
}
if ($overallFailed) {
    Write-Host "The plan and the lanes' blobs are kept at: $runRoot"
    exit 1
}
Remove-Item -LiteralPath (Join-Path $runRoot 'blobs') -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Every planned case ran exactly once; the plan stays at $planFile to repeat this run (-Plan)."
exit 0
