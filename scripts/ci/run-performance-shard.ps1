param(
    # Empty only with -LibraryImageExport, which runs no target.
    [string]$Targets = '',
    [Parameter(Mandatory = $true)][string]$FixtureProfile,
    [Parameter(Mandatory = $true)][ValidateSet('preloaded-release', 'generated-isolated', 'preloaded-derived')][string]$FixtureMode,
    [Parameter(Mandatory = $true)][ValidateRange(1025, 65000)][int]$BasePort,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z0-9]+(?:_[a-z0-9]+)*$')][string]$DatabaseSuffixBase,
    [string]$GeneratorCheckout = '',
    [string]$ExpectedFixtureRelease = '',
    [string]$BaseManifestSha256 = '',
    [string]$GeneratorCommit = '',
    [int]$VariantCount = 0,
    [int]$SourceMaxEdge = 0,
    [ValidatePattern('^\d+$')][string]$ExpectedPostgresMajor = '18',
    # 5432 is the default only on GitHub Actions; elsewhere the isolated test port must be named.
    [ValidateRange(1, 65535)][int]$PostgresPort = $(
        if ($env:ALBUM_HAVEN_TEST_POSTGRES_PORT) { [int]$env:ALBUM_HAVEN_TEST_POSTGRES_PORT }
        elseif ($env:GITHUB_ACTIONS -ceq 'true') { 5432 } else { 0 }
    ),
    [string]$RepositoryRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$RunnerTemp = $env:RUNNER_TEMP,
    [string]$GithubEnv = $env:GITHUB_ENV,
    [string]$Pgbin = $env:PGBIN,
    [string]$PythonPath = $env:PLAYWRIGHT_PYTHON,
    [string]$RunAttempt = $env:GITHUB_RUN_ATTEMPT,
    [string]$ShardName = 'performance-shard',
    [ValidateSet('chrome')][string]$Browser = 'chrome',
    [ValidateSet('local', 'ci')][string]$PerformanceContract = 'local',
    [string]$Grep = '',
    # The run's shared synthetic-library image (P9-CI-047): -LibraryImageExport builds and dumps it and runs no
    # target (the image job); -LibraryImage restores it instead of loading and preparing the library (a shard).
    [string]$LibraryImageExport = '',
    [string]$LibraryImage = '',
    # Its raw level, the fixture as loaded (the prepared image is cached under the app code, the raw one only under
    # the fixture, migrations and loader): -RawLibraryImage restores it and prepares the library from it instead of
    # loading the fixture; -RawLibraryImageExport has the image job dump it beside the prepared image.
    [string]$RawLibraryImage = '',
    [string]$RawLibraryImageExport = '',
    # gallery-artwork-diversity's derivative cache (P9-CI-056), handed to prepare-artwork-diversity-fixture.ps1.
    [string]$ArtworkDiversityCache = '',
    # The CI planner's time report (scripts/ci/ci-times.cjs mergeReports): the units this job ran, each with its
    # seconds and result, and its preparation and restores under the plan's profile name.
    [string]$TimesReport = '',
    [string]$TimesProfile = ''
)

$ErrorActionPreference = 'Stop'
if ($PostgresPort -eq 0) {
    throw 'Set ALBUM_HAVEN_TEST_POSTGRES_PORT (or pass -PostgresPort) to the isolated test PostgreSQL port. Port 5432 is the default only on GitHub Actions.'
}
$targetNames = @($Targets.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
[string[]]$grepArgument = if ([string]::IsNullOrWhiteSpace($Grep)) { @() } else { @("--grep=$Grep") }
# Hosted runs use the per-target test timeouts measured on hosted runners (tests/ci/performance-test-timeouts.json);
# a local machine keeps the spec or default timeouts because those measurements do not describe it.
[string[]]$measuredTimeoutArgument = if ($env:GITHUB_ACTIONS -ceq 'true') { @('--measured-test-timeouts') } else { @() }
if ($LibraryImageExport -or $LibraryImage -or $RawLibraryImage -or $RawLibraryImageExport) {
    if ($LibraryImageExport -and $LibraryImage) { throw 'A shard either exports or restores the library image, not both.' }
    if ($LibraryImage -and $RawLibraryImage) { throw 'A shard restores the prepared or the raw library image, not both.' }
    if ($RawLibraryImageExport -and (-not $LibraryImageExport -or $RawLibraryImage)) {
        throw 'Only the image job exports the raw library image, and only when it loaded the fixture itself.'
    }
    if ($FixtureMode -ne 'preloaded-release' -or $FixtureProfile -ne 'synthetic-large-library') {
        throw 'The library image holds only the released synthetic-large-library fixture.'
    }
    foreach ($path in @($LibraryImageExport, $LibraryImage, $RawLibraryImage, $RawLibraryImageExport) | Where-Object { $_ }) {
        if (-not [IO.Path]::IsPathRooted($path)) { throw 'The library image path must be absolute.' }
    }
}
if ($LibraryImageExport) {
    if ($targetNames.Count -ne 0) { throw 'The library image export runs no performance target.' }
} elseif ($targetNames.Count -lt 1 -or $targetNames.Count -gt 17) {
    throw 'Performance profile runner must own between one and seventeen targets.'
}
if ((@($targetNames | Select-Object -Unique)).Count -ne $targetNames.Count) {
    throw 'Performance shard target list contains a duplicate.'
}
if ([string]::IsNullOrWhiteSpace($RunnerTemp)) { throw 'RUNNER_TEMP is required.' }
if ([string]::IsNullOrWhiteSpace($GithubEnv)) { throw 'GITHUB_ENV is required.' }
if ([string]::IsNullOrWhiteSpace($Pgbin)) { throw 'PGBIN is required.' }
if ([string]::IsNullOrWhiteSpace($PythonPath)) { throw 'PLAYWRIGHT_PYTHON is required.' }
if ($ArtworkDiversityCache -and $FixtureMode -ne 'preloaded-derived') {
    throw 'ArtworkDiversityCache is only for the preloaded-derived fixture mode.'
}
if ($FixtureMode -eq 'preloaded-derived') {
    if ($targetNames.Count -ne 1 -or $targetNames[0] -ne 'gallery-artwork-diversity') {
        throw 'The preloaded-derived fixture mode is reserved for gallery-artwork-diversity.'
    }
    if ($FixtureProfile -ne 'synthetic-large-library') {
        throw 'The artwork-diversity derivative requires the synthetic-large-library profile.'
    }
    if ([string]::IsNullOrWhiteSpace($GeneratorCheckout) -or
        -not [IO.Path]::IsPathRooted($GeneratorCheckout)) {
        throw 'GeneratorCheckout must be an explicit absolute path for preloaded-derived mode.'
    }
    if ([string]::IsNullOrWhiteSpace($ExpectedFixtureRelease)) {
        throw 'ExpectedFixtureRelease is required for preloaded-derived mode.'
    }
    if ($BaseManifestSha256 -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'BaseManifestSha256 must be a full SHA-256 for preloaded-derived mode.'
    }
    if ($GeneratorCommit -notmatch '^[0-9a-f]{40}$') {
        throw 'GeneratorCommit must be a full lowercase Git commit for preloaded-derived mode.'
    }
    if ($VariantCount -lt 1 -or $SourceMaxEdge -lt 1) {
        throw 'VariantCount and SourceMaxEdge must be positive for preloaded-derived mode.'
    }
    if ([string]::IsNullOrWhiteSpace($env:ALBUM_HAVEN_FIXTURE_ROOT)) {
        throw 'ALBUM_HAVEN_FIXTURE_ROOT must identify the verified base fixture for preloaded-derived mode.'
    }
}

$bootstrap = Join-Path $RepositoryRoot 'scripts\ci\bootstrap-windows-postgres.ps1'
$performanceRunner = Join-Path $RepositoryRoot 'scripts\run-performance-playwright.cjs'
$foundationWriter = Join-Path $RepositoryRoot 'scripts\ci\write-foundation-version-manifest.cjs'
$sharedAppBatchPlanner = Join-Path $RepositoryRoot 'scripts\performance-shared-app-batch.cjs'
$prepareArtworkDiversityFixture = Join-Path $RepositoryRoot 'scripts\ci\prepare-artwork-diversity-fixture.ps1'
$nodePath = (Get-Command node -ErrorAction Stop).Source
# The library variants this shard's targets start from besides 'ready': each target's declared fixtureState
# (run-performance-playwright.cjs), once each, in target order. The image build and restore take them from here.
$fixtureStates = @(& $nodePath -e "const t = require(process.argv[1]).PERFORMANCE_TARGETS; process.stdout.write([...new Set(process.argv.slice(2).map((name) => t[name.split('#')[0]]?.fixtureState).filter(Boolean))].join('\n'))" $performanceRunner @targetNames)
if ($LASTEXITCODE -ne 0) { throw 'Could not read the targets'' fixture states.' }
$stateRoot = Join-Path $RunnerTemp "album-haven-performance-shard-$ShardName"
$profileSessionRoot = Join-Path $stateRoot 'prepared-profile'
$foundationRoot = Join-Path $RunnerTemp 'album-haven-performance-foundations'
$resultRoot = Join-Path $RepositoryRoot 'test-results\playwright-performance-targets'
$failedTargets = [System.Collections.Generic.List[string]]::new()
$databaseMutatingTargets = @(
    # FTC-GALLERY-STARTUP-005Q stales the relation projection before its cold start.
    'selected-artist',
    'edit-tags-post-edit',
    'cover-lookup',
    # notification-history is absent: it deletes its own rows and fails on any leftover task (P9-PERFTEST-009).
    'edit-tags-split-merge',
    'edit-tags-api-consecutive',
    # The cold-start target restores the deploy step's state for itself.
    'cold-start',
    # Seeds its loose tracks before its app starts (Add-PerformanceFixtureScenario).
    'loose-tracks-open',
    # A full rescan of the logical-only fixture marks its unmaterialized files missing.
    'search-during-scan',
    'presses-during-scan-worker'
)
# Targets that reload their own fixture state on every attempt (fixtureState in run-performance-playwright.cjs).
# A shard restore just before one of them would be a second full reload of the same database (P9-PERFTEST-008).
$selfRestoringTargets = @('cold-start')
$restorePreparedDatabaseBeforeNextTarget = $false
$targetIndex = 0
$shardClock = [Diagnostics.Stopwatch]::StartNew()
# The workflow's steps before this runner (checkout, tools, caches): a hosted job's Runner.Worker process starts
# with the job.
$jobSetupSeconds = $null
if ($env:GITHUB_ACTIONS -ceq 'true') {
    $worker = @(Get-Process -Name 'Runner.Worker' -ErrorAction SilentlyContinue | Sort-Object StartTime -Descending)
    if ($worker.Count -gt 0) { $jobSetupSeconds = [Math]::Round(((Get-Date) - $worker[0].StartTime).TotalSeconds, 1) }
}
$prepareSeconds = $null
# How this job prepared its library, set where it happens: a restore that fails throws, never falls back to a build.
$script:imageCase = 'built'
$restoreSeconds = [System.Collections.Generic.List[double]]::new()
# Each declared fixture state's own restore (Restore-PerformanceLibraryImage), reported apart from the prepare time.
$stateSeconds = [ordered]@{}
$unitTimes = [System.Collections.Generic.List[object]]::new()
$postgresServiceName = "postgresql-x64-$ExpectedPostgresMajor"
$verifiedBaseFixtureRoot = $env:ALBUM_HAVEN_FIXTURE_ROOT
$goldenImageTool = Join-Path $RepositoryRoot 'scripts\ci\functional-golden-image.py'
$imageClonerUrl = $null
$env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY = $null
$env:ALBUM_HAVEN_PERFORMANCE_IMAGE_CLONER_URL = $null
New-Item -ItemType Directory -Path $stateRoot, $foundationRoot, $resultRoot -Force | Out-Null

function Write-ShardProgress([string]$Message) {
    Write-Host "[performance-shard $([DateTime]::UtcNow.ToString('o'))] $Message"
}

# FTC-GALLERY-NAV-032: a gallery request on PR Gates was held 3.07 s before its handler with a silent app log.
# On GitHub runners only, the app logs event-loop and threadpool stalls (music_app/services/stall_watch.py).
if ($env:GITHUB_ACTIONS -eq 'true') { $env:ALBUM_HAVEN_STALL_WATCH = '1' }

# The machine's speed right now (scripts/ci/cpu-sample.cjs --steady). Measurement only: no sample, no failure.
function Read-MachineSample {
    try { return (& $nodePath (Join-Path $RepositoryRoot 'scripts\ci\cpu-sample.cjs') --steady | ConvertFrom-Json) } catch { return $null }
}

# The late-wake recorder of each attempt (scripts/ci/late-wakes.cjs). Not yet shown to leave the clocks alone, so only
# a hosted repeat (REPEAT above 1, heavy-gates.yml) runs it: on, off, off, on through its repetitions, one machine
# giving both sides of each pair. The workflow moves each ended repetition's results, passed or failed, to
# test-results/repetitions/<n> before the next one starts, so this one's number is the folders there plus one.
function Get-Repetition([string]$Root) {
    if ($env:GITHUB_ACTIONS -ne 'true' -or ($env:REPEAT -as [int]) -lt 2) { return 0 }
    $ended = Join-Path $Root 'test-results\repetitions'
    return @(Get-ChildItem -LiteralPath $ended -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^\d+$' }).Count + 1
}
function Get-LateWakeParts([int]$Repetition) {
    if ($Repetition -gt 0 -and ($Repetition % 4) -in 0, 1) { return 'process,app,page' }
    return ''
}
$repetition = Get-Repetition $RepositoryRoot
$env:ALBUM_HAVEN_LATE_WAKES = Get-LateWakeParts $repetition
if ($repetition) { Write-ShardProgress "repetition $repetition, late wakes: $(if ($env:ALBUM_HAVEN_LATE_WAKES) { 'on' } else { 'off' })" }

# How the library a target starts on came to be and when it was ready, for each attempt's record.
function Set-LibraryReady([string]$State) {
    $env:ALBUM_HAVEN_PERFORMANCE_LIBRARY = $State
    $env:ALBUM_HAVEN_PERFORMANCE_LIBRARY_READY_AT = [string][DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
}

# What runs in the background right now: the virus scanner's processor time so far and the vacuums and analyzes in
# progress. Measurement only, two numbers; one that cannot be read is null.
function Read-BackgroundSample {
    $scanner = $null
    try {
        # Get-Process gives no processor time for this guarded process; CIM does, in 100 ns units. No scanner, no number.
        $process = Get-CimInstance Win32_Process -Filter "Name='MsMpEng.exe'" -Property KernelModeTime, UserModeTime -ErrorAction Stop
        if ($process) { $scanner = [Math]::Round(($process.KernelModeTime + $process.UserModeTime) / 1e7, 1) }
    } catch { }
    $vacuums = $null
    try {
        # The login's address without its password: psql reads that from PGPASSFILE.
        $database = [Uri]$env:DATABASE_MIGRATOR_URL
        $login = [Uri]::UnescapeDataString($database.UserInfo.Split(':')[0])
        $psql = Join-Path $Pgbin 'psql.exe'
        $count = & $psql -X -w -At -h $database.Host -p $database.Port -U $login -d $database.AbsolutePath.TrimStart('/') -c 'select (select count(*) from pg_stat_progress_vacuum) + (select count(*) from pg_stat_progress_analyze)' 2>$null
        if ($LASTEXITCODE -eq 0) { $vacuums = [int]$count }
    } catch { }
    return [ordered]@{ at = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); scannerCpuSeconds = $scanner; vacuumsRunning = $vacuums }
}

function Write-CiJob([string]$Target, [string]$Conclusion) {
    $targetRoot = Join-Path $resultRoot $Target
    New-Item -ItemType Directory -Path $targetRoot -Force | Out-Null
    [ordered]@{
        target = $Target
        shard = $ShardName
        fixtureProfile = $FixtureProfile
        fixtureMode = $FixtureMode
        blocking = $true
        runAttempt = $RunAttempt
        conclusion = $Conclusion
        # The machine as this target's turn began and after its cases; absent until the target has run.
        machine = $machineSamples[$Target]
        background = $backgroundSamples[$Target]
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $targetRoot 'ci-job.json') -Encoding utf8
}

function Set-ClearedRuntimeSelectors {
    foreach ($key in @(
        'MUSIC_DIR',
        'MUSIC_APP_DATA_DIR',
        'PLAYWRIGHT_REAL_APP_URL'
    )) {
        Set-Item -LiteralPath "Env:$key" -Value ' '
    }
}

function Import-DatabaseEnvironmentExports([string]$Path) {
    $requiredNames = @('PGPASSFILE', 'DATABASE_MIGRATOR_URL', 'DATABASE_APP_URL')
    $exports = @{}
    foreach ($line in (Get-Content -LiteralPath $Path)) {
        $separator = $line.IndexOf('=')
        if ($separator -le 0) { continue }
        $name = $line.Substring(0, $separator)
        if ($name -notin $requiredNames) { continue }
        $exports[$name] = $line.Substring($separator + 1)
    }
    foreach ($name in $requiredNames) {
        if (-not $exports.ContainsKey($name) -or [string]::IsNullOrWhiteSpace($exports[$name])) {
            throw "PostgreSQL provisioning did not export $name."
        }
        Set-Item -LiteralPath "Env:$name" -Value $exports[$name]
    }
    # Harness-only: the golden image's cloner login stays in this script, out of every child's environment.
    $clonerLine = @(Get-Content -LiteralPath $Path | Where-Object { $_ -like 'DATABASE_IMAGE_CLONER_URL=*' }) | Select-Object -Last 1
    if (-not $clonerLine) { throw 'PostgreSQL provisioning did not export DATABASE_IMAGE_CLONER_URL.' }
    $script:imageClonerUrl = $clonerLine.Substring('DATABASE_IMAGE_CLONER_URL='.Length)
}

function Wait-TargetPortsClear([int]$AppPort) {
    $ports = @(0..6 | ForEach-Object { $AppPort + $_ })
    for ($attempt = 0; $attempt -lt 40; $attempt += 1) {
        $active = @($ports | ForEach-Object {
            Get-NetTCPConnection -LocalPort $_ -ErrorAction SilentlyContinue |
                Where-Object { $_.State -ne 'TimeWait' -and $_.OwningProcess -ne 0 }
        })
        if ($active.Count -eq 0) { return }
        Start-Sleep -Milliseconds 250
    }
    throw "Performance target teardown left an owned listener in the $($ports -join ', ') port set."
}

function Test-TargetPortBlockSafe([int]$AppPort) {
    $browserUnsafePorts = @(
        1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
        6665, 6666, 6667, 6668, 6669, 6697, 10080
    )
    if ($AppPort -lt 1025 -or ($AppPort + 6) -gt 65535) { return $false }
    return -not @(0..6 | Where-Object { $browserUnsafePorts -contains ($AppPort + $_) }).Count
}

function Get-SafeTargetPort([int]$SequenceIndex) {
    $candidatePort = $BasePort
    $safeSequenceIndex = 0
    while ($candidatePort -le 65529) {
        if (Test-TargetPortBlockSafe $candidatePort) {
            if ($safeSequenceIndex -eq $SequenceIndex) { return $candidatePort }
            $safeSequenceIndex += 1
        }
        $candidatePort += 8
    }
    throw "Performance target port allocation exceeds the available browser-safe range from base port $BasePort."
}

function Prepare-EditTagsWritableMedia {
    $ddtArtist = [string]::Concat([char]0x0414, [char]0x0414, [char]0x0422)
    $sourceArtistRoot = Join-Path (Join-Path $env:ALBUM_HAVEN_MEDIA_ROOT 'writable') $ddtArtist
    if (-not (Test-Path -LiteralPath $sourceArtistRoot -PathType Container)) {
        throw "Edit Tags performance source media is missing: $sourceArtistRoot"
    }
    $writableMediaRoot = Join-Path $profileSessionRoot 'edit-tags-writable-media'
    if (Test-Path -LiteralPath $writableMediaRoot) {
        throw "Edit Tags writable media already exists: $writableMediaRoot"
    }
    New-Item -ItemType Directory -Path $writableMediaRoot -Force | Out-Null
    Copy-Item -LiteralPath $sourceArtistRoot -Destination $writableMediaRoot -Recurse
    Set-Item `
        -LiteralPath 'Env:ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT' `
        -Value $writableMediaRoot
}

function Prepare-PerformanceFixture {
    New-Item -ItemType Directory -Path $profileSessionRoot -Force | Out-Null
    $env:ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION = '1'
    $env:ALBUM_HAVEN_E2E_TEMP_ROOT = $profileSessionRoot
    $env:ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN = '1'
    $env:ALBUM_HAVEN_E2E_REUSE_STATE = $null

    if ($FixtureMode -eq 'preloaded-derived') {
        & $prepareArtworkDiversityFixture `
            -BaseFixtureRoot $verifiedBaseFixtureRoot `
            -GeneratorCheckout $GeneratorCheckout `
            -Destination $derivedRoot `
            -ProvenancePath $artworkDiversityProvenancePath `
            -ExpectedRelease $ExpectedFixtureRelease `
            -BaseManifestSha256 $BaseManifestSha256 `
            -GeneratorCommit $GeneratorCommit `
            -VariantCount $VariantCount `
            -SourceMaxEdge $SourceMaxEdge `
            -PythonPath $PythonPath `
            -Cache $ArtworkDiversityCache
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_FIXTURE_ROOT' -Value $derivedRoot
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_MEDIA_ROOT' -Value (Join-Path $derivedRoot 'media')
        Set-Item `
            -LiteralPath 'Env:ALBUM_HAVEN_ARTWORK_DIVERSITY_PROVENANCE' `
            -Value $artworkDiversityProvenancePath
    }

    if ($FixtureMode -in @('preloaded-release', 'preloaded-derived')) {
        $restoresDatabase = @($targetNames | Where-Object { $databaseMutatingTargets -contains $_ }).Count -gt 0
        if ($LibraryImageExport) {
            Build-PerformanceImage
            Export-PerformanceLibraryImage
        } elseif ($LibraryImage) {
            Restore-PerformanceLibraryImage
        } elseif ($RawLibraryImage -or ($FixtureMode -eq 'preloaded-release' -and $restoresDatabase)) {
            Build-PerformanceImage
        } else {
            Restore-PerformanceDatabase
        }
        $env:ALBUM_HAVEN_E2E_REUSE_STATE = '1'
        return
    }

    if ($FixtureProfile -eq 'playback-media') {
        $isolatedApp = Join-Path $RepositoryRoot 'tests\e2e\support\isolatedLibraryApp.py'
        & $PythonPath $isolatedApp --prepare-only --provider-port ($BasePort + 2)
    } elseif ($FixtureProfile -eq 'scan-library') {
        $env:ALBUM_HAVEN_COVER_PROVIDER_GROUPS = 'offline'
        $scanApp = Join-Path $RepositoryRoot 'tests\e2e\support\scanPerformanceApp.py'
        & $PythonPath $scanApp --prepare-only
    } else {
        throw "Unsupported generated performance fixture profile: $FixtureProfile"
    }
    if ($LASTEXITCODE -ne 0) { throw "Fixture preparation failed for $FixtureProfile." }
    $env:ALBUM_HAVEN_E2E_REUSE_STATE = '1'
}

# Seeds the product rows a user's own edits would have written (tests/ci/fixture-scenarios.json), before the
# target's app starts; the target is database-mutating, so the next target gets the prepared database back.
function Add-PerformanceFixtureScenario([string]$Scenario) {
    $loader = Join-Path $RepositoryRoot 'scripts\ci\load-fixture-profile.py'
    & $PythonPath $loader `
        --fixture-root $env:ALBUM_HAVEN_FIXTURE_ROOT `
        --profile $FixtureProfile `
        --database-url $env:DATABASE_MIGRATOR_URL `
        --scenario $Scenario
    if ($LASTEXITCODE -ne 0) { throw "Fixture scenario $Scenario failed for $FixtureProfile." }
}

# Compatible targets that share one app run as one unit (P9-PERFTEST-006/007); its first member runs the unit.
# A -Grep run selects within one target, so it runs every target alone.
function Get-SharedAppUnits {
    $units = @{}
    if ($grepArgument.Count -gt 0 -or $targetNames.Count -eq 0) { return $units }
    $plannedUnits = @(& $nodePath $sharedAppBatchPlanner "--plan=$($targetNames -join ',')")
    if ($LASTEXITCODE -ne 0) { throw 'Shared-app unit planning failed.' }
    foreach ($line in $plannedUnits) {
        $members = @(([string]$line).Split(',') | Where-Object { $_ })
        if ($members.Count -lt 2) { continue }
        foreach ($member in $members) {
            if ($databaseMutatingTargets -contains $member -or $selfRestoringTargets -contains $member) {
                throw "Shared-app unit member $member changes or reloads the database."
            }
        }
        $units[$members[0]] = $members
    }
    return $units
}

# A shared-app member passes on its own policy result (run-performance-playwright.cjs writes one per target).
function Test-TargetPolicyPassed([string]$Target) {
    $policyPath = Join-Path (Join-Path $resultRoot $Target) 'policy-result.json'
    if (-not (Test-Path -LiteralPath $policyPath -PathType Leaf)) { return $false }
    return (Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json).finalStatus -eq 'passed'
}

function Import-FixtureIntoDatabase([string]$RelationProjection) {
    $loader = Join-Path $RepositoryRoot 'scripts\ci\load-fixture-profile.py'
    & $PythonPath $loader `
        --fixture-root $env:ALBUM_HAVEN_FIXTURE_ROOT `
        --profile $FixtureProfile `
        --database-url $env:DATABASE_MIGRATOR_URL `
        --replace-existing `
        --relation-projection $RelationProjection `
        @(if ($env:ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET) { '--synthetic-scale-preset', $env:ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET })
    if ($LASTEXITCODE -ne 0) { throw "Fixture restoration failed for $FixtureProfile." }
}

function Invoke-PerformanceImage([string[]]$Arguments) {
    $output = @(& $PythonPath $goldenImageTool @Arguments "--database-url=$env:DATABASE_MIGRATOR_URL")
    if ($LASTEXITCODE -ne 0) { throw "Golden image $($Arguments[0]) failed for $FixtureProfile." }
    $result = [string]($output | Select-Object -Last 1)
    Write-Host "[performance-image] $result"
    return ($result | ConvertFrom-Json)
}

# A shard whose targets change the database loads the fixture once and freezes it as golden images
# (scripts/ci/functional-golden-image.py); every later restore is a verified clone instead of a reload.
function Build-PerformanceImage {
    $arguments = @(
        '--mode=build', "--cloner-url=$imageClonerUrl", "--fixture-root=$env:ALBUM_HAVEN_FIXTURE_ROOT",
        "--profile=$FixtureProfile"
    )
    if ($RawLibraryImage) {
        # The raw image restores, is proved against its dump and is frozen as missing; the build only prepares it.
        [void](Invoke-PerformanceImage @(
            '--mode=restore-library-image', '--kind=raw', '--variants=missing', "--cloner-url=$imageClonerUrl",
            "--library-image=$RawLibraryImage", "--pgbin=$Pgbin", "--fixture-root=$env:ALBUM_HAVEN_FIXTURE_ROOT",
            "--profile=$FixtureProfile"
        ))
        $script:imageCase = 'raw'
        $arguments += '--from-library-image'
    } else {
        Import-FixtureIntoDatabase 'missing'
    }
    # A target that declares the deploy state starts from it; the library image carries it for every shard.
    if ($fixtureStates -contains 'deploy' -or $LibraryImageExport) { $arguments += '--with-deploy-variant' }
    $built = Invoke-PerformanceImage $arguments
    $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY = [string]$built.key
    [void](Invoke-PerformanceImage @('--mode=verify', "--expected-key=$($built.key)"))
}

# The image job: dumps the built deploy and ready images, and after a load the raw missing image, each with the
# inventory a shard's restore is proved against.
function Export-PerformanceLibraryImage {
    $exports = [ordered]@{ prepared = $LibraryImageExport }
    if ($RawLibraryImageExport) { $exports.raw = $RawLibraryImageExport }
    foreach ($kind in $exports.Keys) {
        [void](Invoke-PerformanceImage @(
            '--mode=dump-library-image', "--kind=$kind", "--cloner-url=$imageClonerUrl",
            "--library-image=$($exports[$kind])", "--pgbin=$Pgbin",
            "--expected-key=$env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY", "--fixture-root=$env:ALBUM_HAVEN_FIXTURE_ROOT",
            "--profile=$FixtureProfile"
        ))
    }
}

# A shard given the run's library image restores it instead of loading and preparing the library, and freezes each
# restored variant as its golden image, so the restores between targets are the same clones as after a build.
function Restore-PerformanceLibraryImage {
    $variants = @($fixtureStates) + @('ready')
    $restored = Invoke-PerformanceImage @(
        '--mode=restore-library-image', "--cloner-url=$imageClonerUrl", "--library-image=$LibraryImage",
        "--pgbin=$Pgbin", "--fixture-root=$env:ALBUM_HAVEN_FIXTURE_ROOT", "--profile=$FixtureProfile",
        "--variants=$($variants -join ',')"
    )
    foreach ($state in $fixtureStates) {
        $stateSeconds[$state] = [Math]::Round((@($restored.variants.$state.phase_ms.PSObject.Properties.Value) | Measure-Object -Sum).Sum / 1000, 1)
    }
    $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY = [string]$restored.key
    [void](Invoke-PerformanceImage @('--mode=verify', "--expected-key=$($restored.key)"))
    $script:imageCase = 'prepared'
}

function Restore-PerformanceDatabase {
    if (-not $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY) {
        Import-FixtureIntoDatabase 'ready'
        return
    }
    $key = $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY
    [void](Invoke-PerformanceImage @('--mode=restore', "--cloner-url=$imageClonerUrl", '--variant=ready', "--expected-key=$key"))
    [void](Invoke-PerformanceImage @('--mode=verify', "--expected-key=$key"))
}

# The worker account's preference rows (view, folds, sources, appearance) outlive the app: a target that
# changes them leaves the next target in the same job a different starting view. Each target starts from
# the rows the one before it found, and a target that left a change is named. The later cases of one
# target still run in the state its earlier cases leave: only the target's end restores.
$workerPreferenceTables = @('app.user_client_layout_preferences', 'app.user_appearance_preferences')
$workerAccountReset = Join-Path $RepositoryRoot 'tests\e2e\support\worker_account_reset.py'
function Invoke-WorkerAccountReset([string[]]$Arguments, [string]$InputText) {
    $previous = $env:ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL
    $env:ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL = $env:DATABASE_MIGRATOR_URL
    try {
        # A [string] parameter left out is '', not $null: only a given one is piped.
        $output = if ($PSBoundParameters.ContainsKey('InputText')) { $InputText | & $PythonPath $workerAccountReset @Arguments } else { & $PythonPath $workerAccountReset @Arguments }
        if ($LASTEXITCODE -ne 0) { throw "The worker account's preference $($Arguments[0]) failed; the message above says why." }
        return [string]($output -join "`n")
    } finally {
        $env:ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL = $previous
    }
}
# scan-library truncates the accounts with its whole database as each target starts (scanPerformanceApp.py
# _reset_scan_performance_database_sql), so no row outlives its target there.
$guardsWorkerPreferences = $FixtureProfile -ne 'scan-library'
function Get-WorkerPreferences {
    if (-not $guardsWorkerPreferences) { return '' }
    Invoke-WorkerAccountReset (@('--mode=capture') + @($workerPreferenceTables | ForEach-Object { "--table=$_" }))
}
# A piece of a cut target starts from the layout rows its first group finds uncut (its group's startsFrom in
# scripts/run-performance-playwright.cjs); a whole target or a first piece starts from what it finds.
function Set-PieceStartingLayout([string]$Target) {
    if (-not $Target.Contains('#')) { return }
    $layout = & $nodePath -e "process.stdout.write(JSON.stringify(require(process.argv[1]).pieceStartingLayout(process.argv[2])))" $performanceRunner $Target
    if ($LASTEXITCODE -ne 0) { throw "The starting layout of $Target could not be read." }
    if ($layout -ceq 'null') { return }
    [void](Invoke-WorkerAccountReset @('--mode=set-layout') $layout)
    Write-ShardProgress "target $Target starts from its declared layout rows: $layout"
}

# Restores the captured rows after the target's app stopped; returns the tables the target changed.
function Restore-WorkerPreferences([string]$Target, [string]$Before) {
    $after = Get-WorkerPreferences
    if ($after -ceq $Before) { return @() }
    $counts = Invoke-WorkerAccountReset @('--mode=restore') $Before | ConvertFrom-Json
    $changed = @($counts.PSObject.Properties | Where-Object {
        $_.Value.deleted -or $_.Value.inserted -or $_.Value.updated } | ForEach-Object { $_.Name })
    if ((Get-WorkerPreferences) -cne $Before) {
        throw "target $Target left the worker account's preferences changed and the restore did not put them back"
    }
    # The app rewrites unchanged values on most loads, which moves only updated_at: put back, not named.
    $stamp = '"updated_at": "[^"]*"'
    if (($after -creplace $stamp, '') -ceq ($Before -creplace $stamp, '')) { return @() }
    Write-ShardProgress "target $Target left the worker account's preferences changed ($($changed -join ', ')); restored them for the next target"
    # The rows it left: the starting state a later piece of a cut target needs (layout and appearance only).
    Write-ShardProgress "worker account preferences after ${Target}: $after"
    return $changed
}

Set-Location $RepositoryRoot
if ($DatabaseSuffixBase.Length -gt 39) { throw 'Database suffix is too long for the performance shard.' }
$statePath = Join-Path $stateRoot "$ShardName.state.json"
$derivedRoot = Join-Path $profileSessionRoot 'artwork-diversity-derived'
$artworkDiversityProvenancePath = Join-Path $stateRoot 'artwork-diversity-provenance.json'
$retainedArtworkDiversityProvenancePath = $null
if ($FixtureMode -eq 'preloaded-derived') {
    $retainedArtworkDiversityProvenancePath = Join-Path `
        (Join-Path $resultRoot 'gallery-artwork-diversity') `
        'artwork-diversity-provenance.json'
}
$setupFailure = $null
$teardownFailure = $null
# Matches PROCESS_CLEANUP_FAILURE_EXIT_CODE in ../playwright-exit-codes.cjs.
$processCleanupFailureExitCode = 2
$processCleanupFailed = $false
$targetPortCleanupFailed = $false
$machineSamples = @{}
$backgroundSamples = @{}
foreach ($target in $targetNames) { Write-CiJob $target 'initialized' }

try {
    $sharedAppUnits = Get-SharedAppUnits
    $sharedAppFollowers = @($sharedAppUnits.Values | ForEach-Object { $_ | Select-Object -Skip 1 })
    $provisionArguments = @{
        Mode = 'Provision'
        ServiceName = $postgresServiceName
        ExpectedMajorVersion = $ExpectedPostgresMajor
        Port = $PostgresPort
        Pgbin = $Pgbin
        HostName = '127.0.0.1'
        DatabaseSuffix = $DatabaseSuffixBase
        RepositoryRoot = $RepositoryRoot
        RunnerTemp = $RunnerTemp
        GithubEnv = $GithubEnv
        StatePath = $statePath
        PythonPath = $PythonPath
    }
    & $bootstrap @provisionArguments -SkipFixtureLoad
    Import-DatabaseEnvironmentExports -Path $GithubEnv

    $env:PGPASSWORD = $null
    $env:PLAYWRIGHT_PYTHON = $PythonPath
    Set-Item -LiteralPath 'Env:RUNNER_TEMP' -Value $RunnerTemp
    $env:ALBUM_HAVEN_FIXTURE_PROFILE = $FixtureProfile
    $env:ALBUM_HAVEN_ARTWORK_DIVERSITY_PROVENANCE = $null
    Set-ClearedRuntimeSelectors
    if ($FixtureMode -eq 'preloaded-release') {
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_FIXTURE_ROOT' -Value $verifiedBaseFixtureRoot
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_MEDIA_ROOT' -Value (Join-Path $verifiedBaseFixtureRoot 'media')
    }
    if ($FixtureMode -eq 'generated-isolated') {
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_FIXTURE_ROOT' -Value ' '
        Set-Item -LiteralPath 'Env:ALBUM_HAVEN_MEDIA_ROOT' -Value ' '
    }
    if ($FixtureProfile -eq 'scan-library') {
        $env:ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL = $env:DATABASE_MIGRATOR_URL
        $env:ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL = $env:DATABASE_APP_URL
    } else {
        $env:ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL = $null
        $env:ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL = $null
    }

    Prepare-PerformanceFixture
    Set-LibraryReady $script:imageCase

    $env:ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT = $null
    foreach ($target in $targetNames) {
        $targetIndex += 1
        if ($sharedAppFollowers -contains $target) { continue }
        $unitTargets = @(if ($sharedAppUnits.ContainsKey($target)) { $sharedAppUnits[$target] } else { $target })
        # A piece of a split target (<target>#<group>+<group>) shares its target's database rules.
        $baseTarget = $target.Split('#')[0]
        if ($restorePreparedDatabaseBeforeNextTarget) {
            if ($selfRestoringTargets -notcontains $baseTarget) {
                $restoreClock = [Diagnostics.Stopwatch]::StartNew()
                Restore-PerformanceDatabase
                Set-LibraryReady 'restored-between-targets'
                $restoreSeconds.Add([Math]::Round($restoreClock.Elapsed.TotalSeconds, 1))
            }
            $restorePreparedDatabaseBeforeNextTarget = $false
        }
        # The machine as this target's turn begins: after the restore, before the target's preparation, its app's
        # start and every clock. The after-sample is taken once the runner has returned, with every clock read.
        $machineBefore = Read-MachineSample
        $machineAfter = $null
        $preferencesBefore = Get-WorkerPreferences
        if ($guardsWorkerPreferences) { Set-PieceStartingLayout $target }
        $backgroundBefore = Read-BackgroundSample
        $backgroundAfter = $null
        if ($null -eq $prepareSeconds) { $prepareSeconds = [Math]::Round($shardClock.Elapsed.TotalSeconds, 1) }
        $targetPort = Get-SafeTargetPort -SequenceIndex ($targetIndex - 1)
        $targetClock = [Diagnostics.Stopwatch]::StartNew()
        Write-ShardProgress "target $targetIndex/$($targetNames.Count) $($unitTargets -join '+') started on port $targetPort"
        $targetFailure = $null
        $targetPortFailure = $null
        $targetExitCode = 1
        try {
            $env:ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT = $null
            if ($baseTarget -eq 'edit-tags-post-edit') {
                Prepare-EditTagsWritableMedia
            }
            if ($baseTarget -eq 'loose-tracks-open') {
                Add-PerformanceFixtureScenario 'looseTracksLargeLibrary'
            }
            $env:PLAYWRIGHT_PORT = [string]$targetPort
            $env:PLAYWRIGHT_REAL_APP_PORT = [string]$targetPort
            $env:PLAYWRIGHT_PROVIDER_PORT = [string]($targetPort + 2)

            foreach ($unitTarget in $unitTargets) {
                $foundationPath = Join-Path $foundationRoot "foundation-version-manifest-performance-$unitTarget.json"
                & $nodePath $foundationWriter --profile=windows "--postgres-major=$ExpectedPostgresMajor" "--output=$foundationPath"
                if ($LASTEXITCODE -ne 0) { throw "Foundation manifest failed for $unitTarget." }
            }

            # The runner restores a target's own starting state (cold-start) and keeps the login from its children.
            if ($env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY) { $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_CLONER_URL = $imageClonerUrl }
            try {
                & $nodePath $performanceRunner "--test=$($unitTargets -join ',')" @grepArgument --headless "--browser=$Browser" --prepared-fixture @measuredTimeoutArgument "--performance-contract=$PerformanceContract"
                $targetExitCode = $LASTEXITCODE
            } finally {
                $env:ALBUM_HAVEN_PERFORMANCE_IMAGE_CLONER_URL = $null
            }
            $machineAfter = Read-MachineSample
            $backgroundAfter = Read-BackgroundSample
            if ($targetExitCode -eq $processCleanupFailureExitCode) {
                $processCleanupFailed = $true
            }
        } catch {
            $targetFailure = $_
        } finally {
            if (-not $processCleanupFailed) {
                try {
                    Wait-TargetPortsClear $targetPort
                } catch {
                    $targetPortFailure = "target port audit: $($_.Exception.Message)"
                    $targetPortCleanupFailed = $true
                }
            }
            if (-not $processCleanupFailed -and -not $targetPortFailure) {
                try {
                    [void](Restore-WorkerPreferences ($unitTargets -join '+') $preferencesBefore)
                } catch {
                    $targetPortFailure = "worker account preferences: $($_.Exception.Message)"
                }
            }
            foreach ($unitTarget in $unitTargets) {
                $memberFailed = $targetFailure -or $targetPortFailure -or ($targetExitCode -ne 0 -and (
                    $unitTargets.Count -eq 1 -or -not (Test-TargetPolicyPassed $unitTarget)))
                if ($memberFailed -and -not $failedTargets.Contains($unitTarget)) { [void]$failedTargets.Add($unitTarget) }
                $conclusion = if ($memberFailed) { 'failure' } else { 'success' }
                $backgroundSamples[$unitTarget] = [ordered]@{ before = $backgroundBefore; after = $backgroundAfter }
                $machineSamples[$unitTarget] = [ordered]@{ before = $machineBefore; after = $machineAfter }
                Write-CiJob $unitTarget $conclusion
                # A shared-app batch shares its span equally among its members.
                $unitTimes.Add([ordered]@{
                    unit = "performance:$unitTarget"
                    seconds = [Math]::Round($targetClock.Elapsed.TotalSeconds / $unitTargets.Count, 1)
                    passed = -not $memberFailed
                })
                Write-ShardProgress "target $unitTarget finished: $conclusion in $([Math]::Round($targetClock.Elapsed.TotalSeconds, 1)) s"
            }
        }
        $restorePreparedDatabaseBeforeNextTarget = $databaseMutatingTargets -contains $baseTarget
        if ($processCleanupFailed) { throw "Performance target $target process cleanup is unproven; stopping remaining targets." }
        if ($targetPortFailure) { throw "Performance target $target cleanup failed; shard continuation is unsafe: $targetPortFailure" }
    }
} catch {
    $setupFailure = $_
    foreach ($target in $targetNames) {
        if (-not $failedTargets.Contains($target)) {
            [void]$failedTargets.Add($target)
            Write-CiJob $target 'failure'
        }
    }
} finally {
    if (-not $processCleanupFailed -and -not $targetPortCleanupFailed -and (Test-Path -LiteralPath $statePath -PathType Leaf)) {
        try {
            & $bootstrap `
                -Mode Teardown `
                -ServiceName $postgresServiceName `
                -ExpectedMajorVersion $ExpectedPostgresMajor `
                -Port $PostgresPort `
                -Pgbin $Pgbin `
                -HostName 127.0.0.1 `
                -DatabaseSuffix $DatabaseSuffixBase `
                -RepositoryRoot $RepositoryRoot `
                -RunnerTemp $RunnerTemp `
                -GithubEnv $GithubEnv `
                -StatePath $statePath `
                -PythonPath $PythonPath
        } catch {
            $databaseTeardownFailure = "database teardown: $($_.Exception.Message)"
            $teardownFailure = if ($teardownFailure) {
                "$teardownFailure; $databaseTeardownFailure"
            } else {
                $databaseTeardownFailure
            }
        }
    }
        if (-not $processCleanupFailed -and
            -not $targetPortCleanupFailed -and
            -not $teardownFailure -and
            $FixtureMode -eq 'preloaded-derived' -and
            (Test-Path -LiteralPath $artworkDiversityProvenancePath -PathType Leaf)) {
            try {
                if (Test-Path -LiteralPath $retainedArtworkDiversityProvenancePath -PathType Leaf) {
                    $sourceProvenanceHash = (Get-FileHash `
                        -LiteralPath $artworkDiversityProvenancePath `
                        -Algorithm SHA256).Hash
                    $retainedProvenanceHash = (Get-FileHash `
                        -LiteralPath $retainedArtworkDiversityProvenancePath `
                        -Algorithm SHA256).Hash
                    if ($sourceProvenanceHash -cne $retainedProvenanceHash) {
                        throw 'Retained artwork-diversity provenance does not match its source.'
                    }
                    Remove-Item -LiteralPath $artworkDiversityProvenancePath -Force
                } elseif (-not $setupFailure -and $failedTargets.Count -eq 0) {
                    throw 'Artwork-diversity provenance was not retained by the completed target.'
                }
            } catch {
                $teardownFailure = "derived provenance teardown: $($_.Exception.Message)"
            }
        }
    if (-not $processCleanupFailed -and
        -not $targetPortCleanupFailed -and
        -not $teardownFailure -and
        (Test-Path -LiteralPath $profileSessionRoot)) {
        try {
            Remove-Item -LiteralPath $profileSessionRoot -Recurse -Force
        } catch {
            $teardownFailure = "profile fixture teardown: $($_.Exception.Message)"
        }
    }
    if (-not $processCleanupFailed -and
        -not $targetPortCleanupFailed -and
        -not $teardownFailure -and
        (Test-Path -LiteralPath $stateRoot -PathType Container) -and
        @(Get-ChildItem -LiteralPath $stateRoot -Force).Count -eq 0) {
        try {
            Remove-Item -LiteralPath $stateRoot -Force
        } catch {
            $teardownFailure = "state root teardown: $($_.Exception.Message)"
        }
    }
}

# Only a job that reached its first target reports a preparation; a failed unit is reported and gives no sample.
if ($TimesReport) {
    $setups = [ordered]@{}
    if ($null -ne $jobSetupSeconds -and $jobSetupSeconds -ge 0) { $setups['performance:job'] = $jobSetupSeconds }
    if ($null -ne $prepareSeconds -and $TimesProfile) {
        $stateTotal = 0
        foreach ($state in $stateSeconds.Keys) {
            $setups["performance:${TimesProfile}:state:${state}:$($script:imageCase)"] = $stateSeconds[$state]
            $stateTotal += $stateSeconds[$state]
        }
        $setups["performance:${TimesProfile}:prepare:$($script:imageCase)"] = [Math]::Round($prepareSeconds - $stateTotal, 1)
        if ($restoreSeconds.Count -gt 0) { $setups["performance:${TimesProfile}:restore"] = @($restoreSeconds) }
    }
    [ordered]@{
        run = [string]$env:GITHUB_RUN_ID
        attempt = [string]$RunAttempt
        job = "performance:$ShardName"
        # The plan's case for this job and what the job took up to here, for the summary's drift table.
        imageCase = $script:imageCase
        seconds = [Math]::Round($(if ($null -ne $jobSetupSeconds) { $jobSetupSeconds } else { 0 }) + $shardClock.Elapsed.TotalSeconds, 1)
        units = @($unitTimes)
        setups = $setups
        # The machine's CPU model (scripts/ci/cpu-sample.cjs), as every time report records it.
        cpu = [string](& $nodePath -e "process.stdout.write(require(process.argv[1]).cpuModel())" (Join-Path $RepositoryRoot 'scripts\ci\cpu-sample.cjs'))
    } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $TimesReport -Encoding utf8
}

if ($processCleanupFailed -or $targetPortCleanupFailed) {
    if ($FixtureMode -eq 'preloaded-derived') {
        Write-Host "Process cleanup is unproven; database and diagnostics retained at $stateRoot; derivative retained at $derivedRoot; provenance retained at $artworkDiversityProvenancePath." -ForegroundColor Red
    } else {
        Write-Host "Process cleanup is unproven; database, prepared fixture, and diagnostics retained at $stateRoot." -ForegroundColor Red
    }
    exit $processCleanupFailureExitCode
}
if ($teardownFailure) { throw "Performance shard teardown failed: $teardownFailure" }
if ($setupFailure) { throw "Performance shard setup or continuation failed: $setupFailure" }

if ($failedTargets.Count -gt 0) {
    Write-Error "Performance shard completed with failed targets: $($failedTargets -join ', ')"
    exit 1
}
exit 0
