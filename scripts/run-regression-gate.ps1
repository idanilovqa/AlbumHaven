[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions', 'focused')]
    [string]$Gate,
    # Focused gate only: functional cases (FTC ids or exact approved titles) and measured target names,
    # separated by commas or new lines. It runs just those, to reproduce or verify one failure quickly.
    [string]$Cases = '',
    [string]$Targets = '',
    [switch]$ListFixtureProfiles,
    [string]$FixtureDistribution = $env:ALBUM_HAVEN_FIXTURE_DISTRIBUTION,
    [string]$PythonPath = $env:PLAYWRIGHT_PYTHON,
    [string]$Pgbin = $env:PGBIN,
    [string]$ChromeExecutable = $env:PLAYWRIGHT_CHROME_EXECUTABLE,
    [ValidateSet('17', '18')][string]$PostgresMajor = '18',
    [ValidateRange(1025, 65000)][int]$PerformanceBasePort = 4810
)

# One entry point for the mandatory regression gates in AGENTS.md. Stages run serially.
# The search gate delegates to scripts/run-search-regressions.ps1, its single owner.
# Python stages fail on unexpected skips: a skipped database case does not satisfy a gate.

$ErrorActionPreference = 'Stop'
$env:PGCLIENTENCODING = 'UTF8'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($Pgbin)) { $Pgbin = "C:\PostgreSQL\$PostgresMajor\bin" }

$gates = @{
    # synthetic-production-library is the synthetic-large-library profile at the owner's library size.
    'search' = @{ FixtureProfiles = @('functional-core', 'synthetic-production-library') }
    'problematic-files' = @{
        FixtureProfiles = @('functional-core', 'utility-problematic-files')
        RequiredEnvironment = @('ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL')
        Pytest = @(
            @('tests/py/test_library_browse_postgres.py', 'tests/py/test_api_read_asgi_routes.py', '-k', 'problematic'),
            @('tests/py/test_multi_root_duplicates.py', 'tests/py/test_problematic_albums.py',
                'tests/py/test_problematic_detail_identity.py', 'tests/py/test_problematic_physical_files_postgres.py',
                'tests/py/test_problematic_file_projection_migration_postgres.py')
        )
        Node = @('tests/js/runtime/utility-problematic-load-diagnostics.test.js',
            'tests/js/runtime/problematic-files-virtual-list.test.js',
            'tests/js/runtime/utility-problematic-focused-track-render.test.js',
            'tests/js/runtime/problem-exclusion-mutations.test.js', 'tests/js/problematic-payload-evidence.test.js',
            'tests/js/performance-change-impact.test.js', 'tests/js/e2e-performance-helper-guards.test.js')
        Components = @('problematicFilesVirtualFocus.spec.js', 'problemFilterMenuScroll.spec.js', 'problematicListSelectionLeaves.spec.js')
        FunctionalArea = 'problematic-files'
        Performance = @{ Profile = 'utility-problematic-files'; Targets = 'utility-problematic-files,problematic-files-focused' }
    }
    'html-reload' = @{
        FixtureProfiles = @('synthetic-production-library')
        Pytest = @(, @('tests/py/test_web_bootstrap.py', 'tests/py/test_runtime_asset_versions.py',
                'tests/py/test_runtime_shutdown.py'))
        Performance = @{ Profile = 'synthetic-production-library'; Targets = 'artist-tree-scroll-navigation' }
    }
    'edit-tags' = @{
        FixtureProfiles = @('functional-core', 'synthetic-large-library', 'synthetic-production-library')
        Pytest = @(, @('tests/py/test_edit_workflows.py', 'tests/py/test_save_tasks.py', 'tests/py/test_edit_state.py',
                'tests/py/test_tag_edit_recovery.py', 'tests/py/test_tag_edit_intents_postgres.py',
                'tests/py/test_postgres_structural_tag_edit.py'))
        Node = @('tests/js/runtime/tag-editor-*.test.js', 'tests/js/runtime/utility-tag-edit-optimistic.test.js')
        FunctionalSuite = 'metadata-mutations'
        Performance = @{ Profile = 'synthetic-production-library'; Targets = 'edit-tags-post-edit' }
    }
    'bounded-interactions' = @{ FixtureProfiles = @() }
    'focused' = @{ FixtureProfiles = @() }
}
$definition = $gates[$Gate]

function Split-FocusedSelection([string]$Value) {
    return @($Value -split '[,\r\n]' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

$focusedCases = @()
$focusedTargets = @()
if ($Gate -eq 'focused') {
    $focusedCases = Split-FocusedSelection $Cases
    $focusedTargets = Split-FocusedSelection $Targets
    if ($focusedCases.Count -eq 0 -and $focusedTargets.Count -eq 0) {
        throw 'The focused gate needs -Cases, -Targets, or both.'
    }
    # A case naming a pytest node id (tests/py/...) runs in one Python stage on the gate's isolated
    # databases, with the gates' skip policy; the others are functional cases.
    $pythonCases = @($focusedCases | Where-Object { $_.StartsWith('tests/py/', [StringComparison]::Ordinal) })
    $focusedCases = @($focusedCases | Where-Object { -not $_.StartsWith('tests/py/', [StringComparison]::Ordinal) })
    if ($pythonCases.Count) { $definition.Pytest = @(, $pythonCases) }
    # The trusted copy of this script lists fixtures before the tested ref runs; it reads the tested ref's
    # registry as data from the working directory.
    $dataRoot = if (Test-Path -LiteralPath (Join-Path $repositoryRoot 'tests\ci\performance-targets.json')) {
        $repositoryRoot
    } else {
        (Get-Location).Path
    }
    $registry = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $dataRoot 'tests\ci\performance-targets.json') | ConvertFrom-Json
    $targetProfiles = [ordered]@{}
    $targetModes = [ordered]@{}
    # As in PR Gates, a generated-isolated target seeds its covers from its shard's download profile.
    $seedByTarget = @{}
    $shardScript = Join-Path $dataRoot 'scripts\ci\resolve-ci-shard.cjs'
    $seedJson = & node -e "const s=require(process.argv[1]).PERFORMANCE_SHARDS;const o={};for(const c of Object.values(s))for(const t of c.targets)o[t]=c.fixtureDownloadProfile||c.fixtureProfile;process.stdout.write(JSON.stringify(o))" $shardScript
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the performance shard seed profiles.' }
    $shardTargets = @(($seedJson | ConvertFrom-Json).PSObject.Properties)
    $shardTargets | ForEach-Object { $seedByTarget[$_.Name] = [string]$_.Value }
    # Targets run in PR Gates' shard order (the dispatch helper sorts them), so shared-app batches form as they do there.
    $shardOrder = @($shardTargets | ForEach-Object { $_.Name })
    $focusedTargets = @($focusedTargets | Sort-Object { $shardOrder.IndexOf($_) })
    $targetSeedProfiles = [ordered]@{}
    foreach ($targetName in $focusedTargets) {
        $target = @($registry.targets | Where-Object { $_.name -ceq $targetName })
        if ($target.Count -ne 1) { throw "Unknown measured target: $targetName" }
        $targetProfiles[$targetName] = if ($target[0].fixtureScale -eq 'production-calibration') {
            'synthetic-production-library'
        } else {
            [string]$target[0].fixtureProfile
        }
        $targetModes[$targetName] = [string]$target[0].fixtureMode
        $targetSeedProfiles[$targetName] = if ($targetModes[$targetName] -eq 'generated-isolated') { $seedByTarget[$targetName] } else { '' }
    }
    $definition.FixtureProfiles = @(@($(if ($focusedCases.Count) { 'functional-core' })) + @($targetProfiles.Values) + @($targetSeedProfiles.Values) |
        Where-Object { $_ } | Select-Object -Unique)
}

if ($ListFixtureProfiles) {
    $definition.FixtureProfiles | ForEach-Object { Write-Output $_ }
    exit 0
}

# Every stage runs even after an earlier failure so one run reports the complete failure set.
$failedStages = [System.Collections.Generic.List[string]]::new()
function Invoke-Checked([scriptblock]$Command, [string]$Label) {
    Write-Host "::group::$Gate gate: $Label"
    try {
        $global:LASTEXITCODE = 0
        & $Command
        if ($LASTEXITCODE -ne 0) { throw "exit code $LASTEXITCODE" }
    } catch {
        $failedStages.Add("$Label ($($_.Exception.Message))")
    } finally {
        Write-Host '::endgroup::'
    }
}

function Complete-Gate {
    if ($failedStages.Count -gt 0) {
        $failedStages | ForEach-Object { Write-Host "::error::$Gate gate stage failed: $_" }
        exit 1
    }
    Write-Host "$Gate gate passed."
    exit 0
}

function Get-ProfileRoot([string]$FixtureProfile) {
    return Join-Path ([IO.Path]::GetFullPath($FixtureDistribution)) "profiles\$FixtureProfile"
}

if ([string]::IsNullOrWhiteSpace($PythonPath)) { throw "PLAYWRIGHT_PYTHON is required for the $Gate gate." }
foreach ($name in @($definition.RequiredEnvironment)) {
    if ($name -and [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name))) {
        throw "$name must name an isolated database for the $Gate gate."
    }
}
if ($definition.FixtureProfiles.Count -gt 0) {
    if ([string]::IsNullOrWhiteSpace($FixtureDistribution)) { throw "FixtureDistribution is required for the $Gate gate." }
    if ([string]::IsNullOrWhiteSpace($ChromeExecutable)) { throw "PLAYWRIGHT_CHROME_EXECUTABLE is required for the $Gate gate." }
    foreach ($fixtureProfile in $definition.FixtureProfiles) {
        if (-not (Test-Path -LiteralPath (Get-ProfileRoot $fixtureProfile) -PathType Container)) {
            throw "Fixture profile is missing: $(Get-ProfileRoot $fixtureProfile)"
        }
    }
}

Set-Location $repositoryRoot
$env:PLAYWRIGHT_PYTHON = $PythonPath
$env:PLAYWRIGHT_CHROME_EXECUTABLE = $ChromeExecutable
$env:PGBIN = $Pgbin

if ($Gate -eq 'search') {
    Invoke-Checked {
        & (Join-Path $PSScriptRoot 'run-search-regressions.ps1') `
            -PythonPath $PythonPath `
            -FixtureRoot (Get-ProfileRoot 'synthetic-production-library') `
            -SyntheticScalePreset production-calibration `
            -FunctionalFixtureDistribution $FixtureDistribution `
            -Pgbin $Pgbin `
            -ChromeExecutable $ChromeExecutable `
            -PostgresMajor $PostgresMajor `
            -PerformanceBasePort $PerformanceBasePort
    } 'npm run test:search-regressions'
    Complete-Gate
}

if ($Gate -eq 'bounded-interactions') {
    $packageScripts = (Get-Content -Raw -LiteralPath (Join-Path $repositoryRoot 'package.json') | ConvertFrom-Json).scripts
    if (-not $packageScripts.'test:bounded-interactions') {
        throw 'This ref has no test:bounded-interactions script; the bounded-interaction gate is not available here.'
    }
    Invoke-Checked { & npm run test:bounded-interactions } 'npm run test:bounded-interactions'
    Complete-Gate
}

$junitRoot = Join-Path $repositoryRoot "test-results\regression-gates\$Gate"
New-Item -ItemType Directory -Force -Path $junitRoot | Out-Null
$index = 0
foreach ($selection in @($definition.Pytest)) {
    if (-not $selection) { continue }
    $index += 1
    $junit = Join-Path $junitRoot "pytest-$index.xml"
    Invoke-Checked { & $PythonPath -m pytest @selection -q "--junitxml=$junit" } "Python stage $index"
    Invoke-Checked {
        & node scripts/ci/validate-foundation-gates.cjs "--pytest-junit=$junit" '--allowed-skips=tests/ci/pytest-allowed-skips.json'
    } "Python stage $index skip policy"
}

if ($definition.Node) {
    $nodeTests = @($definition.Node | ForEach-Object {
        Get-ChildItem -Path (Join-Path $repositoryRoot $_) -File | ForEach-Object { $_.FullName }
    })
    Invoke-Checked { & node --test --test-concurrency=1 @nodeTests } 'JavaScript stage'
}

if ($definition.Components) {
    $playwright = Join-Path $repositoryRoot 'node_modules\.bin\playwright.cmd'
    Invoke-Checked {
        & $playwright test @($definition.Components) --config=playwright.component.config.js --workers=1
    } 'Component stage'
}

$functionalRunner = Join-Path $PSScriptRoot 'run-functional-e2e-local.ps1'
$functionalCommon = @{
    PythonPath = $PythonPath
    FixtureDistribution = $FixtureDistribution
    PostgresMajor = $PostgresMajor
    Pgbin = $Pgbin
}
function Invoke-MeasuredTargets([string]$TargetList, [string]$FixtureProfile, [string]$ShardName, [string]$FixtureMode = 'preloaded-release', [string]$SeedProfile = '') {
    $performanceTemp = Join-Path ([IO.Path]::GetTempPath()) "album-haven-$ShardName-performance-$PID"
    New-Item -ItemType Directory -Force -Path $performanceTemp | Out-Null
    $loaderProfile = if ($FixtureProfile -eq 'synthetic-production-library') { 'synthetic-large-library' } else { $FixtureProfile }
    $env:ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET = if ($loaderProfile -ne $FixtureProfile) { 'production-calibration' } else { '' }
    $env:ALBUM_HAVEN_FIXTURE_PROFILE = $loaderProfile
    if ($FixtureMode -eq 'generated-isolated') {
        # As in PR Gates: a generated-isolated target builds its own library from the released profile's approved
        # covers and refuses inherited fixture paths.
        $seed = if ($SeedProfile) { $SeedProfile } else { $FixtureProfile }
        $approvedCoverRoot = Join-Path (Get-ProfileRoot $seed) 'media\covers\approved'
        if (-not (Test-Path -LiteralPath $approvedCoverRoot -PathType Container)) {
            throw "Generated performance targets require the verified released approved-cover seed ($seed)."
        }
        $env:ALBUM_HAVEN_APPROVED_COVER_ROOT = $approvedCoverRoot
        Remove-Item Env:ALBUM_HAVEN_FIXTURE_ROOT, Env:ALBUM_HAVEN_MEDIA_ROOT -ErrorAction SilentlyContinue
    } else {
        Remove-Item Env:ALBUM_HAVEN_APPROVED_COVER_ROOT -ErrorAction SilentlyContinue
        $env:ALBUM_HAVEN_FIXTURE_ROOT = Get-ProfileRoot $FixtureProfile
        $env:ALBUM_HAVEN_MEDIA_ROOT = Join-Path $env:ALBUM_HAVEN_FIXTURE_ROOT 'media'
    }
    # As in PR Gates: the preloaded-derived target derives its fixture with the pinned artwork generator.
    $derivedFixture = @{}
    if ($FixtureMode -eq 'preloaded-derived') {
        $generatorCheckout = [string]$env:ALBUM_HAVEN_ARTWORK_GENERATOR_CHECKOUT
        $generatorCommit = '38aa02ef034c6235362950946fdf15a4a9a65dc4'
        if ([string]::IsNullOrWhiteSpace($generatorCheckout) -or -not [IO.Path]::IsPathRooted($generatorCheckout)) {
            throw 'Set ALBUM_HAVEN_ARTWORK_GENERATOR_CHECKOUT to the absolute path of the pinned album-haven-test-data checkout.'
        }
        $generatorHead = ([string](& git -C $generatorCheckout rev-parse HEAD)).Trim().ToLowerInvariant()
        if ($LASTEXITCODE -ne 0 -or $generatorHead -ne $generatorCommit) {
            throw "Artwork-diversity generator checkout HEAD mismatch: $generatorHead"
        }
        $derivedFixture = @{
            GeneratorCheckout = $generatorCheckout
            ExpectedFixtureRelease = 'fixtures-v1.0.30'
            BaseManifestSha256 = '0CBF9D17930C0347B40415A5B367DEBD93EC5CA7D8439CFAB7060A7E0BB13752'
            GeneratorCommit = $generatorCommit
            VariantCount = 512
            SourceMaxEdge = 960
        }
    }
    Invoke-Checked {
        & (Join-Path $PSScriptRoot 'ci\run-performance-shard.ps1') `
            -Targets $TargetList `
            -FixtureProfile $loaderProfile `
            -FixtureMode $FixtureMode `
            -BasePort $PerformanceBasePort `
            -DatabaseSuffixBase "$($ShardName.Replace('synthetic-production-library', 'synprod').Replace('-', '_'))_$PID" `
            -ExpectedPostgresMajor $PostgresMajor `
            -Pgbin $Pgbin `
            -RepositoryRoot $repositoryRoot `
            -RunnerTemp $performanceTemp `
            -GithubEnv (Join-Path $performanceTemp 'database.env') `
            -PythonPath $PythonPath `
            -ShardName $ShardName `
            -PerformanceContract local `
            @derivedFixture
    } "Measured targets $TargetList"
}

if ($Gate -eq 'focused') {
    # Each case runs in the shard that owns it, with that shard's isolated setup, exactly as in a full gate.
    $contract = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $repositoryRoot 'tests\ci\functional-shards.json') | ConvertFrom-Json
    $owned = @(foreach ($shard in $contract.shards) {
        foreach ($ownedCase in @($shard.invocations | ForEach-Object { $_.cases })) {
            [pscustomobject]@{ Shard = $shard.name; Title = [string]$ownedCase.case }
        }
    })
    $selected = @(foreach ($selector in $focusedCases) {
        $found = @($owned | Where-Object { $_.Title -ceq $selector -or $_.Title.StartsWith("$selector ", [StringComparison]::Ordinal) })
        if ($found.Count -eq 0) { throw "No approved functional case matches: $selector" }
        $found
    })
    foreach ($group in @($selected | Group-Object Shard)) {
        $titles = @($group.Group | ForEach-Object { $_.Title } | Select-Object -Unique)
        Invoke-Checked { & $functionalRunner -Shard $group.Name -Cases $titles @functionalCommon } "Functional cases in $($group.Name)"
    }
    # One performance shard per fixture profile and mode, each run the way PR Gates runs that kind of target.
    # Shard names are numbered: they also name the shard's databases, whose suffix is capped at 39 characters.
    $targetGroups = @($focusedTargets | Group-Object { "$($targetProfiles[$_])|$($targetModes[$_])|$($targetSeedProfiles[$_])" })
    for ($index = 0; $index -lt $targetGroups.Count; $index++) {
        $groupProfile, $groupMode, $groupSeed = $targetGroups[$index].Name.Split('|')
        Invoke-MeasuredTargets ($targetGroups[$index].Group -join ',') $groupProfile "focused-$($index + 1)" $groupMode $groupSeed
    }
    # DIAGNOSTIC ONLY (claude/diag-nav032-stall-probe): the Postgres server log's checkpoint and slow lines.
    try {
        Write-Host '::group::DIAG Postgres server log'
        $service = Get-CimInstance Win32_Service | Where-Object { $_.Name -like 'postgresql-x64-*' } | Select-Object -First 1
        Write-Host "service: $($service.Name) $($service.PathName)"
        $dataDir = if ($service.PathName -match '-D\s+"([^"]+)"') { $Matches[1] } elseif ($env:PGDATA) { $env:PGDATA } else { '' }
        Write-Host "data dir: $dataDir"
        foreach ($name in @('log', 'pg_log')) {
            $logDir = Join-Path $dataDir $name
            if (Test-Path -LiteralPath $logDir) {
                Get-ChildItem -LiteralPath $logDir | Sort-Object LastWriteTime | ForEach-Object {
                    Write-Host "== $($_.FullName) $($_.Length)"
                    Get-Content -LiteralPath $_.FullName | Select-String -Pattern 'checkpoint|duration|lock|slow|WARNING|ERROR|FATAL|autovacuum' | Select-Object -Last 400 | ForEach-Object { Write-Host $_.Line }
                }
            }
        }
        $conf = Join-Path $dataDir 'postgresql.auto.conf'
        Get-ChildItem -LiteralPath $dataDir -Filter 'postgresql*.conf' | ForEach-Object { Write-Host "== $($_.Name)"; Get-Content -LiteralPath $_.FullName | Where-Object { $_ -match '^\s*[a-z_]+\s*=' } | ForEach-Object { Write-Host $_ } }
    } catch { Write-Host "DIAG log read failed: $($_.Exception.Message)" } finally { Write-Host '::endgroup::' }
    Complete-Gate
}

# A suite or an area runs wherever the measured assignment places its cases, each shard's share
# with that shard's own isolated setup.
if ($definition.FunctionalSuite -or $definition.FunctionalArea) {
    $contract = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $repositoryRoot 'tests\ci\functional-shards.json') | ConvertFrom-Json
    $selection = if ($definition.FunctionalSuite) { "suite $($definition.FunctionalSuite)" } else { $definition.FunctionalArea }
    foreach ($shard in $contract.shards) {
        # Not $cases: variable names ignore case, so that would assign to the [string]$Cases parameter.
        $shardCases = @($shard.invocations | ForEach-Object { $_.cases } | Where-Object {
            if ($definition.FunctionalSuite) { $_.suite -ceq $definition.FunctionalSuite }
            else { @($_.areas) + @($_.area) -contains $definition.FunctionalArea }
        } | ForEach-Object { $_.case })
        if ($shardCases.Count -eq 0) { continue }
        Invoke-Checked {
            & $functionalRunner -Shard $shard.name -Cases $shardCases @functionalCommon
        } "Functional $selection cases in $($shard.name)"
    }
}

if ($definition.Performance) {
    Invoke-MeasuredTargets $definition.Performance.Targets $definition.Performance.Profile "$Gate-gate"
}

Complete-Gate
