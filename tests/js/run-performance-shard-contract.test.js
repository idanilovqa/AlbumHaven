const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const runnerPath = path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1');
const targetRunnerPath = path.join(repoRoot, 'scripts', 'run-performance-playwright.cjs');

test('performance shard exports its runner temp root to managed child processes', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');

  assert.match(
    source,
    /Set-Item\s+-LiteralPath\s+['"]Env:RUNNER_TEMP['"]\s+-Value\s+\$RunnerTemp/i,
  );
});

function shardFunctionSource(source, name) {
  const start = source.indexOf(`function ${name} {`);
  assert.ok(start >= 0, `missing ${name}`);
  const end = source.slice(start).search(/\r?\n\}\r?\n/);
  return source.slice(start, start + end + 3);
}

// The unit planner is real; the performance runner and everything around it is stubbed.
const SHARD_PLANNER_STUBS = `
$sharedAppBatchPlanner = 'planner'
function Invoke-TestPlanner { & node scripts/performance-shared-app-batch.cjs @args }
`;

test('performance shard passes each optional argument to node as one whole argument', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const declarations = ['grepArgument', 'measuredTimeoutArgument'].map((name) => {
    const line = source.split(/\r?\n/).find((candidate) => candidate.includes(`$${name} = if`));
    assert.ok(line, `${name} declaration`);
    return line;
  });
  const echoPath = path.join(fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'shard-args-')), 'echo.cjs');
  fs.writeFileSync(echoPath, 'process.stdout.write(JSON.stringify(process.argv.slice(2)));');
  const powerShell = process.platform === 'win32'
    ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    : 'pwsh';
  const run = (grep, githubActions) => {
    const result = spawnSync(powerShell, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$Grep = '${grep}'
$env:GITHUB_ACTIONS = '${githubActions}'
${declarations.join('\n')}
& '${process.execPath}' '${echoPath}' @grepArgument --prepared-fixture @measuredTimeoutArgument
`], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
  };
  assert.deepEqual(run('Search', 'true'), ['--grep=Search', '--prepared-fixture', '--measured-test-timeouts']);
  assert.deepEqual(run('', 'false'), ['--prepared-fixture']);
});

test('performance shard stops on process cleanup failure even when target ports are clear', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const tailStart = source.indexOf('$statePath = Join-Path $stateRoot');
  assert.ok(tailStart >= 0);
  const powerShell = process.platform === 'win32'
    ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    : 'pwsh';
  const result = spawnSync(powerShell, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$ErrorActionPreference = 'Stop'
$targetNames = @('first', 'second')
$failedTargets = [System.Collections.Generic.List[string]]::new()
$targetIndex = 0
$databaseMutatingTargets = $selfRestoringTargets = @()
${SHARD_PLANNER_STUBS}
${shardFunctionSource(source, 'Get-SharedAppUnits')}
$stateRoot = $foundationRoot = $profileSessionRoot = [IO.Path]::GetTempPath()
$verifiedBaseFixtureRoot = [IO.Path]::GetTempPath()
$ShardName = 'unit'
$bootstrap = 'Invoke-TestBootstrap'
$nodePath = 'Invoke-TestNode'
$foundationWriter = 'foundation'
$performanceRunner = 'performance'
$FixtureMode = 'preloaded-release'
$FixtureProfile = $PythonPath = $Pgbin = $DatabaseSuffixBase = 'unused'
$RepositoryRoot = $RunnerTemp = $GithubEnv = $postgresServiceName = 'unused'
$ExpectedPostgresMajor = '17'
$PostgresPort = 5432
$Browser = 'chrome'
$PerformanceContract = 'ci'
function Write-CiJob {}
function Write-ShardProgress {}
function Stop-HostedRunnerStorageMaintenance {}
function Set-ClearedRuntimeSelectors {}
function Import-DatabaseEnvironmentExports {}
function Prepare-PerformanceFixture {}
function Get-SafeTargetPort { return 5200 }
function Wait-TargetPortsClear { Write-Output 'PORTS_CLEAR' }
function Test-Path { return $true }
function Remove-Item { Write-Output 'FIXTURE_DELETED' }
function Invoke-TestBootstrap { param($Mode) Write-Output "BOOTSTRAP:$Mode" }
function Invoke-TestNode {
  param($Script)
  if ($Script -eq 'planner') { return Invoke-TestPlanner @args }
  $global:LASTEXITCODE = 0
  if ($Script -eq 'performance') {
    Write-Output 'TARGET_LAUNCHED'
    $global:LASTEXITCODE = 2
  }
}
${source.slice(tailStart)}
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });

  assert.equal(result.status, 2, result.stderr || result.stdout);
  assert.equal((result.stdout.match(/TARGET_LAUNCHED/g) || []).length, 1);
  assert.doesNotMatch(result.stdout, /BOOTSTRAP:Teardown|FIXTURE_DELETED/);
});

test('performance profile runner prepares one isolated fixture before compatible sequential targets', () => {
  assert.equal(fs.existsSync(runnerPath), true, 'missing run-performance-shard.ps1');
  const source = fs.readFileSync(runnerPath, 'utf8');

  for (const parameter of [
    'Targets',
    'FixtureProfile',
    'FixtureMode',
    'BasePort',
    'DatabaseSuffixBase',
    'ExpectedPostgresMajor',
    'PostgresPort',
  ]) {
    assert.match(source, new RegExp(`\\$${parameter}\\b`));
  }
  assert.match(source, /\[string\]\$ExpectedPostgresMajor\s*=\s*['"]17['"]/);
  assert.match(source, /foreach\s*\(\$target\s+in\s+\$targetNames\)/i);
  assert.match(source, /\$targetIndex\s*\+=\s*1/);
  assert.doesNotMatch(source, /targetSuffix/i);
  assert.match(source, /PLAYWRIGHT_PORT[^\n]*targetPort/);
  assert.match(source, /PLAYWRIGHT_REAL_APP_PORT[^\n]*targetPort/);
  assert.match(
    source,
    /\$targetPort\s*=\s*Get-SafeTargetPort\s+-SequenceIndex\s*\(\$targetIndex\s*-\s*1\)/i,
    'sequential targets need non-overlapping browser-safe diagnostic port blocks',
  );
  assert.match(source, /function\s+Test-TargetPortBlockSafe/i);
  assert.match(source, /6665[\s\S]*6669/, 'the allocator must reject the browser-forbidden IRC port range');
  assert.match(source, /bootstrap-windows-postgres\.ps1/);
  assert.match(source, /Mode\s*=\s*['"]Provision['"]/i);
  assert.match(source, /ExpectedMajorVersion\s*=\s*\$ExpectedPostgresMajor/);
  assert.match(source, /Port\s*=\s*\$PostgresPort/);
  assert.match(source, /\$postgresServiceName\s*=\s*["']postgresql-x64-\$ExpectedPostgresMajor["']/);
  assert.match(source, /ServiceName\s*=\s*\$postgresServiceName/);
  assert.match(source, /finally\s*\{/i);
  assert.match(source, /&\s*\$bootstrap\s+`[\s\S]*-Mode\s+Teardown/i);
  assert.match(source, /-ExpectedMajorVersion\s+\$ExpectedPostgresMajor/);
  assert.match(source, /-Port\s+\$PostgresPort/);
  assert.match(source, /run-performance-playwright\.cjs[\s\S]*--test=/i);
  assert.match(source, /write-foundation-version-manifest\.cjs/);
  assert.match(
    source,
    /&\s*\$nodePath\s+\$foundationWriter\s+--profile=windows\s+["']--postgres-major=\$ExpectedPostgresMajor["']/i,
    'the foundation manifest must validate the same PostgreSQL major selected for provisioning',
  );
  assert.match(source, /ci-job\.json/);
  assert.match(source, /Get-NetTCPConnection/);
  assert.match(source, /0\.\.6/, 'teardown must audit every app/provider diagnostic port in the target block');
  assert.match(source, /&\s*\$bootstrap\s+@provisionArguments\s+-SkipFixtureLoad/, 'database provisioning must not also prepare the profile fixture');
  assert.match(
    source,
    /&\s*\$bootstrap\s+@provisionArguments\s+-SkipFixtureLoad[\s\S]{0,300}Import-DatabaseEnvironmentExports\s+-Path\s+\$GithubEnv/,
    'the shard must import the database identities provisioned into GITHUB_ENV before fixture preparation',
  );
  const targetLoopIndex = source.search(/foreach\s*\(\$target\s+in\s+\$targetNames\)\s*\{\s*\$targetIndex\s*\+=\s*1/i);
  const provisionIndex = source.search(/&\s*\$bootstrap\s+@provisionArguments\s+-SkipFixtureLoad/i);
  const teardownIndex = source.search(/&\s*\$bootstrap\s+`[\s\S]*-Mode\s+Teardown/i);
  assert.ok(provisionIndex >= 0 && provisionIndex < targetLoopIndex, 'provision once before the target loop');
  assert.ok(teardownIndex > targetLoopIndex, 'teardown once after the target loop');
  assert.equal((source.match(/Mode\s*=\s*['"]Provision['"]/gi) || []).length, 1);
  assert.equal((source.match(/-Mode\s+Teardown/gi) || []).length, 1);
  assert.match(source, /target port audit:[\s\S]*database teardown:/i, 'database teardown must still run after a target port-audit failure');
  assert.match(source, /throw[^\n]*teardown/i);
  assert.match(source, /\$failedTargets/);

  for (const key of [
    'MUSIC_DIR',
    'MUSIC_APP_DATA_DIR',
    'PLAYWRIGHT_REAL_APP_URL',
  ]) {
    assert.match(source, new RegExp(`['"]${key}['"]`));
  }
  assert.match(source, /Set-Item\s+-LiteralPath\s+["']Env:\$key["']/i);
});

test('performance profile runner accepts the seventeen-target synthetic profile', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(
    source,
    /\$targetNames\.Count\s+-gt\s+17\b/,
    'the synthetic profile runner must accept its complete seventeen-target registry',
  );
});

test('performance shard stops hosted-runner storage maintenance before provisioning anything', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const stopCall = /\n\s*Stop-HostedRunnerStorageMaintenance\r?\n/g;
  const stopCalls = source.match(stopCall) || [];
  const provisionIndex = source.search(/&\s*\$bootstrap\s+@provisionArguments\s+-SkipFixtureLoad/i);
  assert.equal(stopCalls.length, 1);
  const stopIndex = source.search(stopCall);
  assert.ok(stopIndex > source.search(/\ntry \{/) && stopIndex < provisionIndex, 'stop before provisioning, inside the cleanup try');

  const powerShell = process.platform === 'win32'
    ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    : 'pwsh';
  const run = (runnerEnvironment) => spawnSync(powerShell, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$ErrorActionPreference = 'Stop'
$env:RUNNER_ENVIRONMENT = '${runnerEnvironment}'
$script:status = 'Running'
function Write-ShardProgress($Message) { Write-Output "PROGRESS:$Message" }
function Get-Service { [pscustomobject]@{ Status = $script:status } }
function Set-Service { param($Name, $StartupType) Write-Output "SET:$($Name):$StartupType" }
function Stop-Service { param($Name, [switch]$Force) $script:status = 'Stopped'; Write-Output "STOP:$Name" }
${shardFunctionSource(source, 'Stop-HostedRunnerStorageMaintenance')}
Stop-HostedRunnerStorageMaintenance
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });

  const hosted = run('github-hosted');
  assert.equal(hosted.status, 0, hosted.stderr);
  assert.match(hosted.stdout, /SET:StorSvc:Disabled\r?\nSTOP:StorSvc\r?\nPROGRESS:.*StorSvc\) stopped and disabled/);
  for (const runnerEnvironment of ['', 'self-hosted']) {
    const kept = run(runnerEnvironment);
    assert.equal(kept.status, 0, kept.stderr);
    assert.equal(kept.stdout.trim(), '', `${runnerEnvironment || 'a local machine'} keeps its services`);
  }
});

test('performance profile runner prepares its fixture exactly once before the target loop', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const targetLoopIndex = source.search(/foreach\s*\(\$target\s+in\s+\$targetNames\)\s*\{\s*\$targetIndex\s*\+=\s*1/i);
  const provisionIndex = source.search(/&\s*\$bootstrap\s+@provisionArguments\s+-SkipFixtureLoad/i);
  const preparationCalls = source.match(/(?:^|\r?\n)\s*Prepare-PerformanceFixture\b/gi) || [];
  const prepareIndex = source.search(/(?:^|\r?\n)\s*Prepare-PerformanceFixture\b/i);

  assert.equal(preparationCalls.length, 1, 'profile preparation must be invoked exactly once');
  assert.ok(prepareIndex > provisionIndex && prepareIndex < targetLoopIndex, 'prepare after provisioning and before targets');
});

test('performance shard restores the prepared database after every mutating target', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');

  assert.match(
    source,
    /\$databaseMutatingTargets\s*=\s*@\([\s\S]*['"]edit-tags-post-edit['"][\s\S]*['"]cover-lookup['"][\s\S]*\)/i,
  );
  assert.match(
    source,
    /foreach\s*\(\$target\s+in\s+\$targetNames\)[\s\S]*if\s*\(\$restorePreparedDatabaseBeforeNextTarget\)[\s\S]*Restore-PerformanceDatabase/i,
    'a dirty target must restore the prepared database before the next target starts',
  );
  assert.match(
    source,
    /\$restorePreparedDatabaseBeforeNextTarget\s*=\s*\$databaseMutatingTargets\s+-contains\s+\$target/i,
    'failed mutating targets must also mark the shared database dirty',
  );
});

// Prints RUN for every runner call, RESTORE for every restore and JOB for every ci-job conclusion.
// failingMembers fail their own policy result, and their unit's runner call exits 1.
function runShardTargetLoop(targetNames, { failingMembers = [], grep = '' } = {}) {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const loopStart = source.indexOf('$selfRestoringTargets = @(');
  const tailStart = source.indexOf('$statePath = Join-Path $stateRoot');
  assert.ok(loopStart >= 0 && tailStart > loopStart);
  const powerShell = process.platform === 'win32'
    ? path.join(process.env.SystemRoot || 'C:\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    : 'pwsh';
  // The shard's own target lists and loop state, exactly as declared.
  const targetLists = source.slice(
    source.indexOf('$databaseMutatingTargets = @('),
    source.indexOf('$postgresServiceName = '),
  );
  return spawnSync(powerShell, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$ErrorActionPreference = 'Stop'
$targetNames = @(${targetNames.map((name) => `'${name}'`).join(', ')})
$failedTargets = [System.Collections.Generic.List[string]]::new()
${targetLists}
${SHARD_PLANNER_STUBS}
${shardFunctionSource(source, 'Get-SharedAppUnits')}
$failingMembers = @(${failingMembers.map((name) => `'${name}'`).join(', ')})
$grepArgument = @(${grep ? `'--grep=${grep}'` : ''})
function Test-TargetPolicyPassed([string]$Target) { return $failingMembers -notcontains $Target }
$stateRoot = $foundationRoot = $profileSessionRoot = [IO.Path]::GetTempPath()
$verifiedBaseFixtureRoot = [IO.Path]::GetTempPath()
$ShardName = 'unit'
$bootstrap = 'Invoke-TestBootstrap'
$nodePath = 'Invoke-TestNode'
$foundationWriter = 'foundation'
$performanceRunner = 'performance'
$FixtureMode = 'preloaded-release'
$FixtureProfile = $PythonPath = $Pgbin = $DatabaseSuffixBase = 'unused'
$RepositoryRoot = $RunnerTemp = $GithubEnv = $postgresServiceName = 'unused'
$ExpectedPostgresMajor = '17'
$PostgresPort = 5432
$Browser = 'chrome'
$PerformanceContract = 'ci'
function Write-CiJob { param($Target, $Conclusion) Write-Output "JOB:$Target=$Conclusion" }
function Write-ShardProgress {}
function Stop-HostedRunnerStorageMaintenance {}
function Set-ClearedRuntimeSelectors {}
function Import-DatabaseEnvironmentExports {}
function Prepare-PerformanceFixture {}
function Prepare-EditTagsWritableMedia {}
function Add-PerformanceFixtureScenario {}
function Restore-PerformanceDatabase { Write-Output 'RESTORE' }
function Get-SafeTargetPort { return 5200 }
function Wait-TargetPortsClear {}
function Test-Path { return $false }
function Invoke-TestBootstrap {}
function Invoke-TestNode {
  param($Script)
  if ($Script -eq 'planner') { return Invoke-TestPlanner @args }
  $global:LASTEXITCODE = 0
  if ($Script -eq 'performance') {
    Write-Output "RUN:$($args[0])"
    $unit = ([string]$args[0]).Substring('--test='.Length).Split(',')
    if (@($unit | Where-Object { $failingMembers -contains $_ }).Count) { $global:LASTEXITCODE = 1 }
  }
}
${source.slice(tailStart)}
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
}

function shardSteps(result, prefixes = ['RUN:', 'RESTORE']) {
  return result.stdout.trim().split(/\r?\n/).filter((line) => prefixes.some((prefix) => line.startsWith(prefix)));
}

function shardJobConclusions(result) {
  return shardSteps(result, ['JOB:']).filter((line) => !line.endsWith('=initialized'));
}

// P9-PERFTEST-006/007: consecutive members of one shared-app batch run as one runner call (one app); each
// member still gets its own foundation manifest and its own ci-job conclusion from its own policy result.
test('performance shard runs a shared-app batch as one unit with per-member conclusions', () => {
  const targets = [
    'cover-lookup', 'search-browse', 'search-all-artists', 'artist-family', 'artist-tree-scroll-navigation',
    'notification-history',
  ];
  const passing = runShardTargetLoop(targets);
  assert.equal(passing.status, 0, passing.stderr || passing.stdout);
  assert.deepEqual(shardSteps(passing), [
    'RUN:--test=cover-lookup',
    'RESTORE',
    'RUN:--test=search-browse',
    'RUN:--test=search-all-artists,artist-family,artist-tree-scroll-navigation',
    'RUN:--test=notification-history',
  ]);
  assert.deepEqual(shardJobConclusions(passing), targets.map((target) => `JOB:${target}=success`));

  const failing = runShardTargetLoop(targets, { failingMembers: ['artist-family'] });
  assert.notEqual(failing.status, 0);
  assert.deepEqual(shardJobConclusions(failing), targets.map((target) => (
    `JOB:${target}=${target === 'artist-family' ? 'failure' : 'success'}`
  )));
});

test('performance shard runs every target alone under a -Grep selection', () => {
  const result = runShardTargetLoop(['search-all-artists', 'artist-family'], { grep: 'FTC-SEARCH-NAV-005A' });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(shardSteps(result), ['RUN:--test=search-all-artists', 'RUN:--test=artist-family']);
});

test('performance shard runs batch members out of their batch order one at a time', () => {
  const result = runShardTargetLoop(['artist-family', 'search-all-artists', 'search-browse']);
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(shardSteps(result), [
    'RUN:--test=artist-family',
    'RUN:--test=search-all-artists',
    'RUN:--test=search-browse',
  ]);
});

// P9-PERFTEST-008: cold-start reloads its own deploy-state fixture, so the shard does not restore just before it.
test('performance shard skips its restore before a target that reloads its own fixture', () => {
  const result = runShardTargetLoop(['edit-tags-api-consecutive', 'cold-start', 'loose-tracks-open', 'search-browse']);
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(shardSteps(result), [
    'RUN:--test=edit-tags-api-consecutive',
    'RUN:--test=cold-start',
    'RESTORE',
    'RUN:--test=loose-tracks-open',
    'RESTORE',
    'RUN:--test=search-browse',
  ]);
});

// P9-PERFTEST-009: notification-history removes its own rows and fails on a leftover, so the next target
// reuses the database without a full reload.
test('performance shard does not restore after notification-history, which proves it leaves no rows', () => {
  const result = runShardTargetLoop(['notification-history', 'edit-tags-split-merge', 'search-browse']);
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(shardSteps(result), [
    'RUN:--test=notification-history',
    'RUN:--test=edit-tags-split-merge',
    'RESTORE',
    'RUN:--test=search-browse',
  ]);

  const spec = fs.readFileSync(
    path.join(repoRoot, 'tests', 'e2e', 'syntheticLargeLibrary', 'notificationHistoryPerformance.spec.js'),
    'utf8',
  );
  assert.match(
    spec,
    /const coverLookupTaskBaseline = await countCoverLookupTasks\(\);\s*const notificationHistorySize = await seedCoverLookupNotificationHistory\(\);/,
  );
  assert.match(
    spec,
    /finally \{\s*await clearCoverLookupNotificationHistory\(\);\s*await expectCoverLookupTasksRestored\(coverLookupTaskBaseline\);\s*\}/,
  );
});

test('every target that reloads its own fixture state is a self-restoring shard target', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const { PERFORMANCE_TARGETS } = require(targetRunnerPath);
  const declared = source.slice(source.indexOf('$selfRestoringTargets = @('));
  const selfRestoring = [...declared.slice(0, declared.indexOf(')')).matchAll(/'([a-z-]+)'/g)].map((match) => match[1]);
  const withOwnFixtureState = Object.entries(PERFORMANCE_TARGETS)
    .filter(([, target]) => target.fixtureState)
    .map(([name]) => name);
  assert.deepEqual(selfRestoring, withOwnFixtureState);
});

test('Edit Tags performance target receives only a private writable DDT media copy', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');

  assert.match(
    source,
    /if\s*\(\$target\s+-eq\s+['"]edit-tags-post-edit['"]\)[\s\S]*Prepare-EditTagsWritableMedia/i,
  );
  assert.match(
    source,
    /\$ddtArtist\s*=\s*\[string\]::Concat\(\[char\]0x0414,\s*\[char\]0x0414,\s*\[char\]0x0422\)/i,
  );
  assert.match(
    source,
    /Join-Path\s+\(Join-Path\s+\$env:ALBUM_HAVEN_MEDIA_ROOT\s+['"]writable['"]\)\s+\$ddtArtist/i,
  );
  assert.doesNotMatch(source, /ДДТ/);
  assert.match(
    source,
    /\$writableMediaRoot\s*=\s*Join-Path\s+\$profileSessionRoot\s+['"]edit-tags-writable-media['"]/i,
    'the writable root must be a sibling of the prepared fixture media tree',
  );
  assert.doesNotMatch(
    source,
    /\$writableMediaRoot\s*=\s*Join-Path\s+\$profileSessionRoot\s+['"]media[\\/]writable['"]/i,
    'the writable root must not overlap the persisted main media root',
  );
  assert.match(source, /Copy-Item\s+-LiteralPath\s+\$sourceArtistRoot[\s\S]*ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT/i);
  assert.match(
    source,
    /ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT[^\r\n]*\$null[\s\S]*foreach\s*\(\$target\s+in\s+\$targetNames\)/i,
    'the writable override must be cleared before sequential targets',
  );
  assert.doesNotMatch(
    source,
    /Copy-Item[^\r\n]*\$verifiedBaseFixtureRoot[^\r\n]*-Recurse/i,
    'the runner must not copy or mutate the complete retained release fixture',
  );
});

test('performance shard prepares and owns the preloaded artwork derivative before fixture loading', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  for (const parameter of [
    'GeneratorCheckout',
    'ExpectedFixtureRelease',
    'BaseManifestSha256',
    'GeneratorCommit',
    'VariantCount',
    'SourceMaxEdge',
  ]) {
    assert.match(source, new RegExp(`\\$${parameter}\\b`), `missing derived-fixture parameter ${parameter}`);
  }
  assert.match(
    source,
    /ValidateSet\([^)]*['"]preloaded-release['"][^)]*['"]generated-isolated['"][^)]*['"]preloaded-derived['"][^)]*\)/i,
  );
  assert.match(source, /prepare-artwork-diversity-fixture\.ps1/i);
  assert.match(
    source,
    /\$derivedRoot\s*=\s*Join-Path\s+\$profileSessionRoot\s+['"]artwork-diversity-derived['"]/i,
  );
  assert.match(
    source,
    /\$artworkDiversityProvenancePath\s*=\s*Join-Path\s+\$stateRoot\s+['"]artwork-diversity-provenance\.json['"]/i,
  );
  assert.equal(
    (source.match(/&\s*\$prepareArtworkDiversityFixture\b/gi) || []).length,
    1,
    'the shard must invoke the generator helper exactly once',
  );

  const helperIndex = source.search(/&\s*\$prepareArtworkDiversityFixture\b/i);
  const loaderIndex = source.search(/&\s*\$PythonPath\s+\$loader\b/i);
  const targetLoopIndex = source.search(/foreach\s*\(\$target\s+in\s+\$targetNames\)\s*\{\s*\$targetIndex\s*\+=\s*1/i);
  assert.ok(helperIndex >= 0 && helperIndex < loaderIndex, 'generate before loading the fixture into Postgres');
  assert.ok(loaderIndex < targetLoopIndex, 'load the derivative before application targets start');
  assert.match(
    source,
    /Set-Item\s+-LiteralPath\s+['"]Env:ALBUM_HAVEN_FIXTURE_ROOT['"]\s+-Value\s+\$derivedRoot/i,
  );
  assert.match(
    source,
    /Set-Item\s+-LiteralPath\s+['"]Env:ALBUM_HAVEN_MEDIA_ROOT['"]\s+-Value\s+\(Join-Path\s+\$derivedRoot\s+['"]media['"]\)/i,
  );
  assert.match(
    source,
    /if\s*\(\$FixtureMode\s+-in\s+@\([^)]*preloaded-release[^)]*preloaded-derived[^)]*\)\)/i,
  );
  assert.match(
    source,
    /Process cleanup is unproven;[^"]*\$derivedRoot[^"]*\$artworkDiversityProvenancePath/i,
    'cleanup failure must report and retain exact derivative evidence paths',
  );
});

test('performance shard restores verified preloaded release roots after clearing runtime selectors', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(
    source,
    /Set-ClearedRuntimeSelectors[\s\S]*?if\s*\(\$FixtureMode\s+-eq\s+['"]preloaded-release['"]\)\s*\{[\s\S]*?Env:ALBUM_HAVEN_FIXTURE_ROOT['"]\s+-Value\s+\$verifiedBaseFixtureRoot[\s\S]*?Env:ALBUM_HAVEN_MEDIA_ROOT['"]\s+-Value\s+\(Join-Path\s+\$verifiedBaseFixtureRoot\s+['"]media['"]\)/i,
  );
});

test('performance profile runner removes copied derived provenance only after cleanup is proven', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const databaseTeardownIndex = source.search(/&\s*\$bootstrap\s+`[\s\S]*?-Mode\s+Teardown/i);
  const provenanceTeardownIndex = source.indexOf('$sourceProvenanceHash');
  const profileTeardownIndex = source.search(
    /Remove-Item\s+-LiteralPath\s+\$profileSessionRoot\s+-Recurse\s+-Force/i,
  );
  const stateRootTeardownIndex = source.search(
    /Remove-Item\s+-LiteralPath\s+\$stateRoot\s+-Force/i,
  );
  assert.match(
    source,
    /\$retainedArtworkDiversityProvenancePath\s*=\s*Join-Path[\s\S]*gallery-artwork-diversity[\s\S]*artwork-diversity-provenance\.json/i,
  );
  assert.match(
    source,
    /Get-FileHash[\s\S]*\$artworkDiversityProvenancePath[\s\S]*Get-FileHash[\s\S]*\$retainedArtworkDiversityProvenancePath/i,
    'the source provenance must be removed only after its retained copy is byte-identical',
  );
  assert.match(
    source,
    /Remove-Item\s+-LiteralPath\s+\$artworkDiversityProvenancePath\s+-Force/i,
  );
  assert.match(
    source,
    /Get-ChildItem\s+-LiteralPath\s+\$stateRoot\s+-Force[\s\S]*Remove-Item\s+-LiteralPath\s+\$stateRoot\s+-Force/i,
    'the stable state root must be removed only when cleanup leaves it empty',
  );
  assert.ok(
    databaseTeardownIndex >= 0 && provenanceTeardownIndex > databaseTeardownIndex,
    'derived provenance cleanup must run only after successful database teardown',
  );
  assert.ok(
    profileTeardownIndex > provenanceTeardownIndex,
    'derived fixture cleanup must run only after database and provenance teardown are proven',
  );
  assert.ok(
    stateRootTeardownIndex > profileTeardownIndex,
    'the stable state root can be removed only after its prepared-profile child is deleted',
  );
});

test('performance profile runner explicitly marks every sequential target as fixture-prepared', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(
    source,
    /&\s*\$nodePath\s+\$performanceRunner\s+["']--test=\$\(\$unitTargets -join ','\)["'][^\r\n]*--prepared-fixture/i,
    'every sequential target must explicitly consume the already prepared fixture',
  );
});

test('performance profile runner defaults local imitation to local and propagates an explicit contract selector', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(
    source,
    /\[ValidateSet\(['"]local['"],\s*['"]ci['"]\)\]\[string\]\$PerformanceContract\s*=\s*['"]local['"]/i,
    'local shared-setup imitation must retain the local timing contract by default',
  );
  assert.match(
    source,
    /&\s*\$nodePath\s+\$performanceRunner\s+["']--test=\$\(\$unitTargets -join ','\)["'][^\r\n]*--performance-contract=\$PerformanceContract/i,
    'every shard target must propagate the validated local-or-CI timing contract',
  );
});

test('performance profile runner can select one exact case without broadening the target', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(source, /\[string\]\$Grep\s*=\s*['"]['"]/i);
  assert.match(source, /\$grepArgument\s*=\s*if\s*\(\[string\]::IsNullOrWhiteSpace\(\$Grep\)\)/i);
  assert.match(source, /--test=\$\(\$unitTargets -join ','\)["'][^\r\n]*@grepArgument[^\r\n]*--prepared-fixture/i);
});

test('performance shard runner applies measured test timeouts only on hosted runners and logs target progress', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(
    source,
    /\$measuredTimeoutArgument\s*=\s*if\s*\(\$env:GITHUB_ACTIONS\s+-ceq\s+'true'\)\s*\{\s*@\('--measured-test-timeouts'\)\s*\}\s*else\s*\{\s*@\(\)\s*\}/,
  );
  assert.match(source, /--test=\$\(\$unitTargets -join ','\)["'][^\r\n]*--prepared-fixture @measuredTimeoutArgument/);
  assert.match(source, /Write-ShardProgress "target \$targetIndex\/\$\(\$targetNames\.Count\) \$\(\$unitTargets -join '\+'\) started/);
  assert.match(source, /Write-ShardProgress "target \$unitTarget finished: \$conclusion/);
});

test('performance shard runner never parallelizes targets or hides the one-worker runner contract', () => {
  const source = fs.existsSync(runnerPath) ? fs.readFileSync(runnerPath, 'utf8') : '';
  assert.doesNotMatch(source, /Start-Job|ForEach-Object\s+-Parallel|Start-ThreadJob/i);
  assert.match(source, /--headless/);
  assert.match(source, /ValidateSet\(['"]chrome['"]\)/);
  assert.match(source, /--browser=\$Browser/);
});

test('prepared-fixture target mode validates identity but suppresses target-level fixture reloads', () => {
  const source = fs.readFileSync(targetRunnerPath, 'utf8');
  const runnerModule = require('../../scripts/run-performance-playwright.cjs');
  const options = runnerModule._private.parseCliArgs(['--test=all-artists', '--prepared-fixture']);

  assert.equal(options.preparedFixture, true);
  assert.match(source, /preparedFixture\s*:\s*false/);
  assert.match(
    source,
    /if\s*\(\s*!\s*(?:options\.)?preparedFixture\s*\|\|\s*target\.fixtureState\s*\)\s*\{\s*reloadPreloadedFixtureForAttempt\(/s,
    'standalone runs reload normally while prepared profile runs skip the target-level reload, '
      + 'except a target that owns its fixture state (cold-start)',
  );
  assert.match(
    source,
    /assertPerformanceTargetFixtureConfiguration\([^;]+\);[\s\S]{0,500}preparedFixture/s,
    'prepared mode must retain the normal fixture-profile and owner-database identity preflight',
  );
});

test('a restored performance database starts with its relation projection published', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1'), 'utf8');
  const restore = source.slice(source.indexOf('function Restore-PerformanceDatabase {'));
  const body = restore.slice(0, restore.indexOf('\n}\n'));
  assert.match(body, /Import-FixtureIntoDatabase 'ready'/, 'a shard without an image reloads the ready state');
  assert.match(body, /--mode=restore[^\n]*'--variant=ready'/, 'a shard with an image clones its ready variant');
  assert.match(body, /--mode=verify/, 'every clone is verified against its image');
  assert.match(source, /--relation-projection \$RelationProjection/);
  const tool = source.match(/\$goldenImageTool = Join-Path \$RepositoryRoot '([^']+)'/);
  assert.ok(tool && fs.existsSync(path.join(repoRoot, ...tool[1].split('\\'))), 'the golden image tool path resolves');
});
