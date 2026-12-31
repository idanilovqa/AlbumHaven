param(
    [Parameter(Mandatory = $true)][string]$HeadRoot,
    [Parameter(Mandatory = $true)][string]$FixtureRoot,
    [Parameter(Mandatory = $true)][string]$PythonPath,
    [Parameter(Mandatory = $true)][string]$Pgbin,
    [Parameter(Mandatory = $true)][string]$PostgresMajor
)

# Run-only, never merged: the selected-artist target five times on the published head and five times on main, in turns
# on this machine. Each version runs from its own checkout with its own scripts, app and library image, as a PR Gates
# shard runs it: the image is built once, and every turn restores it into a database of its own.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -cne 'true') { throw 'This comparison runs on a GitHub-hosted runner only.' }

$mainCommit = '6d97dddc64666986b441991f4c22b2b6fd26a5ad'
$order = @('head', 'main', 'main', 'head', 'head', 'main', 'main', 'head', 'head', 'main')
$work = Join-Path $env:RUNNER_TEMP 'cold-home'
$roots = @{ head = $HeadRoot; main = Join-Path (Split-Path -Parent $HeadRoot) 'compare-main' }
New-Item -ItemType Directory -Force -Path $work | Out-Null

function Invoke-Native([string]$What, [scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)." }
}

$env:GIT_TERMINAL_PROMPT = '0'
Invoke-Native 'git init' { git init --quiet $roots.main }
Invoke-Native 'git fetch' { git -C $roots.main fetch --quiet --depth 1 "https://github.com/$env:GITHUB_REPOSITORY.git" $mainCommit }
Invoke-Native 'git checkout' { git -C $roots.main checkout --quiet --detach $mainCommit }
$checkedOut = [string](git -C $roots.main rev-parse HEAD)
if ($checkedOut -cne $mainCommit) { throw "main's checkout is at $checkedOut." }
Push-Location $roots.main
try { Invoke-Native 'npm ci' { npm ci } } finally { Pop-Location }

$env:ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET = 'production-calibration'
$env:ALBUM_HAVEN_FIXTURE_PROFILE = 'synthetic-large-library'
$env:ALBUM_HAVEN_FIXTURE_ROOT = $FixtureRoot
$env:ALBUM_HAVEN_MEDIA_ROOT = Join-Path $FixtureRoot 'media'
Remove-Item Env:ALBUM_HAVEN_APPROVED_COVER_ROOT -ErrorAction SilentlyContinue

# A process of its own for each call: the shard runner changes its environment and folder. Its exit code comes back.
function Invoke-Shard([string]$Version, [string]$Name, [hashtable]$Extra) {
    $temp = Join-Path $work $Name
    New-Item -ItemType Directory -Force -Path $temp | Out-Null
    $shard = @{
        FixtureProfile = 'synthetic-large-library'
        FixtureMode = 'preloaded-release'
        BasePort = 4373
        DatabaseSuffixBase = "cmp_$($env:GITHUB_RUN_ID)_$($Name.Replace('-', '_'))"
        ShardName = $Name
        ExpectedPostgresMajor = $PostgresMajor
        Pgbin = $Pgbin
        RepositoryRoot = $roots[$Version]
        RunnerTemp = $temp
        GithubEnv = Join-Path $temp 'database.env'
        PythonPath = $PythonPath
    } + $Extra
    $script = Join-Path $roots[$Version] 'scripts\ci\run-performance-shard.ps1'
    Push-Location $roots[$Version]
    try {
        pwsh -NoProfile -Command { param($Script, $Shard) & $Script @Shard; exit $LASTEXITCODE } -args $script, $shard | Out-Host
        return $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

foreach ($version in @('head', 'main')) {
    Write-Host "::group::Library image of $version"
    $code = Invoke-Shard $version "image-$version" @{ LibraryImageExport = Join-Path $work "library-$version" }
    Write-Host '::endgroup::'
    if ($code -ne 0) { throw "The library image of $version was not built (exit $code)." }
}

$summary = @('## Cold Home in turns', '', '| Turn | Version | Exit code |', '| --- | --- | --- |')
$failed = @()
for ($index = 0; $index -lt $order.Count; $index++) {
    $version = $order[$index]
    $turn = '{0:d2}-{1}' -f ($index + 1), $version
    Write-Host "::group::Turn $turn"
    $code = Invoke-Shard $version "turn-$turn" @{
        Targets = 'selected-artist'
        Browser = 'chrome'
        PerformanceContract = 'local'
        LibraryImage = Join-Path $work "library-$version"
    }
    Write-Host '::endgroup::'
    Write-Host "[cold-home-compare] turn=$turn exit=$code"
    $summary += "| $($index + 1) | $version | $code |"
    if ($code -ne 0) { $failed += $turn }
    $kept = Join-Path $HeadRoot "test-results\repetitions\$turn"
    New-Item -ItemType Directory -Force -Path $kept | Out-Null
    foreach ($part in @('playwright-performance-targets', 'playwright-artifacts')) {
        $results = Join-Path $roots[$version] "test-results\$part"
        if (Test-Path -LiteralPath $results) { Move-Item -LiteralPath $results -Destination $kept }
    }
    # A version whose first turn never measured has a fault in this script or its setup: stop before the other turns.
    if ($index -lt 2 -and -not (Test-Path -LiteralPath (Join-Path $kept 'playwright-performance-targets\selected-artist\history\selectedArtistColdLocal'))) {
        throw "Turn $turn measured nothing; its log says why."
    }
}
$summary | Out-File -FilePath $env:GITHUB_STEP_SUMMARY -Append -Encoding utf8
# A turn over its limit stays a failure of the job, on either version.
if ($failed.Count -gt 0) { throw "Turns with a failure: $($failed -join ', ')." }
