const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const runnerPath = path.join(repoRoot, 'scripts', 'run-functional-e2e-local.ps1');
const packagePath = path.join(repoRoot, 'package.json');
const guidePath = path.join(repoRoot, 'docs', 'local-functional-e2e.md');
const windowsPowerShell = path.join(
  process.env.SystemRoot || 'C:\\Windows',
  'System32',
  'WindowsPowerShell',
  'v1.0',
  'powershell.exe',
);
const powerShellExecutable = process.platform === 'win32' ? windowsPowerShell : 'pwsh';

test('functional bootstrap uses the requested PostgreSQL port for provision and teardown', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  // The parameter exists; its default is the throwaway port the environment names (5432 only on GitHub's runner).
  assert.match(source, /\[ValidateRange\(1, 65535\)\]\[int\]\$PostgresPort = \$\(/u);
  assert.match(source, /if \(\$env:ALBUM_HAVEN_TEST_POSTGRES_PORT\) \{ \[int\]\$env:ALBUM_HAVEN_TEST_POSTGRES_PORT \}/u);
  assert.match(source, /elseif \(\$env:GITHUB_ACTIONS -ceq 'true'\) \{ 5432 \} else \{ 0 \}/u);
  // One variable: nothing after the parameter block assigns the port again.
  assert.doesNotMatch(source, /^\s*\$postgresPort\s*=/imu);
  const script = `
$source = Get-Content -Raw -LiteralPath '${runnerPath.replace(/'/g, "''")}'
$tokens = $null; $parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$parseErrors)
$definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-PostgresBootstrap' }, $true)
Invoke-Expression $definition.Extent.Text
function Capture-Bootstrap { $global:LASTEXITCODE = 0; $args | ConvertTo-Json -Compress }
$bootstrapPowerShell = 'Capture-Bootstrap'
$bootstrap = $postgresBin = $repositoryRoot = $python = 'unused'
$PostgresPort = 49972
Invoke-PostgresBootstrap -Mode Provision -DatabaseSuffix test -RunnerTemp unused -GithubEnv unused -StatePath unused
Invoke-PostgresBootstrap -Mode Teardown -DatabaseSuffix test -RunnerTemp unused -GithubEnv unused -StatePath unused
`;
  const result = spawnSync(powerShellExecutable, ['-NoProfile', '-Command', script], {
    encoding: 'utf8', windowsHide: true,
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const calls = result.stdout.trim().split(/\r?\n/u).map((line) => JSON.parse(line));
  assert.equal(calls.length, 2);
  for (const call of calls) assert.equal(String(call[call.indexOf('-Port') + 1]), '49972');
  assert.deepEqual(calls.map((call) => call[call.indexOf('-Mode') + 1]), ['Provision', 'Teardown']);
});

test('functional admin password lookup reads only localhost at the throwaway port and refuses 5432 off GitHub', () => {
  const script = `
$source = Get-Content -Raw -LiteralPath '${runnerPath.replace(/'/g, "''")}'
$tokens = $null; $parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$parseErrors)
foreach ($name in @('Assert-ThrowawayPostgresPort', 'Get-PostgresAdminPassword')) {
  $definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
  Invoke-Expression $definition.Extent.Text
}
function Get-Content { param($LiteralPath) $script:entries }
$env:GITHUB_ACTIONS = $null
$PostgresPort = 49972
$script:entries = @('localhost:5432:*:postgres:other', '127.0.0.1:49972:*:postgres:loopback', 'localhost:49972:*:postgres:owned')
if ((Get-PostgresAdminPassword unused) -ne 'owned') { throw 'Wrong target credential selected' }
$script:entries = @('localhost:5432:*:postgres:other', '127.0.0.1:49972:*:postgres:loopback', '*:*:*:postgres:wildcard')
$rejected = $false
try { $null = Get-PostgresAdminPassword unused } catch { $rejected = $true }
if (-not $rejected) { throw 'Only a localhost entry at the throwaway port may be read' }
foreach ($port in @(5432, 0)) {
  $PostgresPort = $port
  $script:entries = @('localhost:5432:*:postgres:other')
  $refused = $false
  try { $null = Get-PostgresAdminPassword unused } catch { $refused = $_.Exception.Message -match 'throwaway' }
  if (-not $refused) { throw "Port $port must be refused outside GitHub Actions" }
}
$env:GITHUB_ACTIONS = 'true'
$PostgresPort = 5432
if ((Get-PostgresAdminPassword unused) -ne 'other') { throw "GitHub's own service port must be accepted there" }
$env:GITHUB_ACTIONS = $null
Write-Output 'verified'
`;
  const result = spawnSync(powerShellExecutable, ['-NoProfile', '-Command', script], {
    encoding: 'utf8', windowsHide: true,
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(result.stdout.trim(), 'verified');
});
const testPortPairHelpers = `
function Open-TestListener([int]$Port) {
  $socket = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
  $socket.Server.ExclusiveAddressUse = $true
  try { $socket.Start(); return $socket } catch { $socket.Stop(); throw }
}
# Bases come from below Windows' dynamic port range (49152-65535): a port the test releases there can be
# taken by any outbound connection before the code under test probes it again.
$script:testPortRandom = [System.Random]::new()
function Open-TestPair {
  for ($attempt = 0; $attempt -lt 100; $attempt += 1) {
    $first = $second = $null
    try {
      $base = $script:testPortRandom.Next(20000, 49150)
      $first = Open-TestListener $base
      $second = Open-TestListener ($base + 2)
      return @{ Base = $base; First = $first; Second = $second }
    } catch {
      if ($first) { $first.Stop() }
      if ($second) { $second.Stop() }
    }
  }
  throw 'Unable to establish the test-owned TCP pair.'
}
`;

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, 'utf8'));
}

test('local functional runner lists every lane of its plan and every exact case without provisioning', () => {
  assert.equal(fs.existsSync(runnerPath), true, 'Missing scripts/run-functional-e2e-local.ps1');
  const { readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
  const result = spawnSync(
    powerShellExecutable,
    ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', runnerPath, '-List'],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true },
  );

  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.doesNotMatch(result.stdout, /Provisioning|PostgreSQL|Copying fixture/i);
  assert.match(result.stdout, /^functional-1$/m);
  for (const ownedCase of readRegistry().cases) {
    assert.match(result.stdout, new RegExp(`^  ${ownedCase.case.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`, 'm'));
  }
});

test('local functional runner owns safe setup, exact delegation, and teardown', () => {
  assert.equal(fs.existsSync(runnerPath), true, 'Missing scripts/run-functional-e2e-local.ps1');
  const source = fs.readFileSync(runnerPath, 'utf8');

  assert.match(source, /fixtures-v1.0.30/);
  assert.match(source, /functional-core/);
  assert.match(source, /manifest\.json/);
  assert.match(source, /Import-Module\s+Microsoft\.PowerShell\.Utility/);
  assert.match(source, /WindowsPowerShell[\\/]v1\.0[\\/]powershell\.exe/);
  assert.match(source, /PGPASSFILE/);
  assert.match(source, /GetFolderPath/);
  assert.match(source, /postgresql[\\\\/]pgpass\.conf/);
  assert.doesNotMatch(source, /C:[\\\\/]Users[\\\\/]/i);
  assert.match(source, /['"]-HostName['"]\s*,\s*['"]localhost['"]/);
  assert.match(source, /\[ValidateSet\('17', '18'\)\]\[string\]\$PostgresMajor = '18'/);
  assert.match(source, /['"]-ExpectedMajorVersion['"]\s*,\s*\$PostgresMajor/);
  assert.match(source, /['"]-ServiceName['"]\s*,\s*"postgresql-x64-\$PostgresMajor"/);
  assert.match(source, /bootstrap-windows-postgres\.ps1/);
  assert.match(source, /load-fixture-profile\.py/);
  assert.match(source, /validate-functional-shards\.cjs/);
  assert.match(source, /--run-shard=/);
  assert.match(source, /--run-case=/);
  assert.match(source, /album-haven-functional-local-/);
  assert.match(source, /\[guid\]::NewGuid/);
  assert.match(source, /finally\s*\{/i);
  assert.match(source, /-Mode\s+Teardown/);
  assert.match(
    source,
    /POSTGRESQL_ADMIN_PASSWORD\s*=\s*\$postgresAdminPassword[\s\S]*?-Mode\s+Teardown/,
  );
  assert.match(source, /Remove-Item\s+-LiteralPath/);
  for (const key of [
    'MUSIC_DIR',
    'MUSIC_APP_DATA_DIR',
    'PLAYWRIGHT_REAL_APP_URL',
  ]) {
    assert.match(source, new RegExp(`Remove-Item Env:${key}`));
  }
});

test('local functional runner does not promote bootstrap stderr notices to terminating errors', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const start = source.indexOf('function Invoke-PostgresBootstrap');
  const end = source.indexOf('\n$environmentKeys', start);
  const bootstrapFunction = source.slice(start, end);

  assert.match(bootstrapFunction, /\$previousErrorActionPreference\s*=\s*\$ErrorActionPreference/i);
  assert.match(bootstrapFunction, /\$ErrorActionPreference\s*=\s*['"]Continue['"]/i);
  assert.match(bootstrapFunction, /\$bootstrapExitCode\s*=\s*\$LASTEXITCODE/i);
  assert.match(bootstrapFunction, /finally\s*\{[\s\S]*?\$ErrorActionPreference\s*=\s*\$previousErrorActionPreference/i);
  assert.match(bootstrapFunction, /if\s*\(\$bootstrapExitCode\s*-ne\s*0\)/i);
});

test('local functional runner preserves fixtures and stops all lanes after process cleanup failure', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const loopStart = source.indexOf('$overallFailed = $false');
  assert.ok(loopStart >= 0);
  const result = spawnSync(powerShellExecutable, [
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$ErrorActionPreference = 'Stop'
$selectedLanes = @(@{ name = 'first' }, @{ name = 'second' })
$selectedCases = @()
$runRoot = $planFile = 'unused'
$planned = @{ sha256 = 'unused' }
$environmentKeys = @()
$expectedRelease = 'test-release'
$fixtureProfile = 'functional-core'
$profileRoot = $manifestPath = $configuredPgpass = $postgresAdminPassword = 'unused'
$Case = ''
$python = 'Invoke-TestPython'
$node = 'Invoke-TestNode'
$loader = $validator = 'unused'
function Assert-OwnedTempRoot { param($Root) return $Root }
function Get-FreePortBase { return 5200 }
function Copy-FixtureProfile {}
function Import-EnvironmentFile {}
function New-Item {}
function Test-Path { return $true }
function Remove-Item {
  if ($args -contains '-LiteralPath') { Write-Output 'FIXTURE_DELETED' }
}
function Invoke-PostgresBootstrap {
  param($Mode)
  Write-Output "BOOTSTRAP:$Mode"
}
function Invoke-TestPython { $global:LASTEXITCODE = 0 }
function Invoke-TestNode {
  Write-Output 'SHARD_EXECUTED'
  $global:LASTEXITCODE = 2
}
${source.slice(loopStart)}
`,
  ], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });

  assert.equal(result.status, 2, result.stderr || result.stdout);
  assert.equal((result.stdout.match(/SHARD_EXECUTED/g) || []).length, 1);
  assert.equal((result.stdout.match(/BOOTSTRAP:Provision/g) || []).length, 1);
  assert.doesNotMatch(result.stdout, /BOOTSTRAP:Teardown|FIXTURE_DELETED/);
});

test('local functional runner hands each lane a blob root its validator accepts and proves passed and failed lanes from their blobs', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const loopStart = source.indexOf('$environmentKeys = @(');
  assert.ok(loopStart >= 0);
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'functional-local-blobs-'));
  // Playwright's part of a lane: the real validator's check of the roots it is handed, then one blob; lane "second" fails.
  const shard = path.join(root, 'shard.cjs');
  fs.writeFileSync(shard, `
const fs = require('node:fs');
const path = require('node:path');
const { assertRunnerTempChild } = require(${JSON.stringify(path.join(repoRoot, 'scripts', 'ci', 'validate-functional-shards.cjs'))});
const blobRoot = assertRunnerTempChild(process.env.ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT, process.env.RUNNER_TEMP, 'functional blob root');
fs.mkdirSync(blobRoot, { recursive: true });
fs.writeFileSync(path.join(blobRoot, 'wave-1.zip'), 'blob');
process.exitCode = process.argv.includes('--run-shard=second') ? 1 : 0;
`);
  let result;
  try {
    result = spawnSync(powerShellExecutable, [
      '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `
$ErrorActionPreference = 'Stop'
$selectedLanes = @(@{ name = 'first' }, @{ name = 'second' })
$selectedCases = @()
$runRoot = '${root}'
$repositoryRoot = '${repoRoot}'
$planFile = 'unused'
$planned = @{ sha256 = 'unused' }
$expectedRelease = 'test-release'
$fixtureProfile = 'functional-core'
$profileRoot = $manifestPath = $configuredPgpass = $postgresAdminPassword = 'unused'
$python = 'Invoke-TestPython'
$node = 'Invoke-TestNode'
$loader = $validator = 'unused'
function Assert-OwnedTempRoot { param($Root) return $Root }
function Get-FreePortBase { return 5200 }
function Copy-FixtureProfile {}
function Import-EnvironmentFile {}
function Invoke-PostgresBootstrap {}
function Invoke-TestPython { $global:LASTEXITCODE = 0 }
function Invoke-TestNode {
  if ($args -contains 'local-verify') {
    $blobs = $args[[array]::IndexOf($args, '--blobs') + 1]
    # Each lane folder and blob by name: a full path's prefix or separator differs between hosts.
    Get-ChildItem -LiteralPath $blobs -Directory | ForEach-Object {
      $lane = $_.Name
      Get-ChildItem -LiteralPath $_.FullName -File | ForEach-Object { "VERIFY:$lane/$($_.Name)" }
    }
    $global:LASTEXITCODE = 0
  } else {
    & '${process.execPath}' '${shard}' @($args | Select-Object -Skip 1)
  }
}
${source.slice(loopStart)}
`,
    ], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  } finally {
    for (const [, retained] of (result?.stdout || '').matchAll(/Failure artifacts retained at: (.+)/g)) {
      fs.rmSync(retained.trim(), { recursive: true, force: true });
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
  assert.equal(result.status, 1, result.stderr || result.stdout);
  assert.doesNotMatch(result.stdout + result.stderr, /must be a non-root child of RUNNER_TEMP/);
  assert.deepEqual(result.stdout.match(/VERIFY:.+/g), ['VERIFY:first/wave-1.zip', 'VERIFY:second/wave-1.zip']);
  assert.equal((result.stdout.match(/Failure artifacts retained at:/g) || []).length, 1);
});

test('bootstrap shell prefers installed PowerShell 7 and preserves the legacy fallback', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const helperStart = source.indexOf('function Resolve-Executable(');
  const helperEnd = source.indexOf('\nfunction ', helperStart + 1);
  const selection = source.match(/^\$bootstrapPowerShell = Resolve-Executable[^\r\n]+/m);
  assert.ok(selection, 'bootstrap must reuse the executable resolver');
  const result = spawnSync(powerShellExecutable, ['-NoProfile', '-NonInteractive', '-Command', `
$ErrorActionPreference = 'Stop'
${source.slice(helperStart, helperEnd)}
function Get-Command {
  param($Name, $ErrorAction)
  if ($script:available -contains $Name) { [pscustomobject]@{ Source = $Name } }
}
function Test-Path { param($LiteralPath, $PathType) return $false }
$results = foreach ($scenario in @('modern', 'legacy', 'missing')) {
  $script:available = switch ($scenario) {
    'modern' { @('pwsh.exe', 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe') }
    'legacy' { @('C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe') }
    'missing' { @() }
  }
  try {
    ${selection[0]}
    [pscustomobject]@{ selected = $bootstrapPowerShell }
  } catch { [pscustomobject]@{ error = $_.Exception.Message } }
}
ConvertTo-Json -InputObject @($results) -Compress
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(JSON.parse(result.stdout.trim()), [
    { selected: 'pwsh.exe' },
    { selected: 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe' },
    { error: 'PowerShell executable was not found.' },
  ]);
  assert.match(source, /& \$bootstrapPowerShell @bootstrapArguments 2>&1 \| Where-Object/);
});

test('npm aliases and local guide expose only the supported runner', () => {
  const packageJson = readJson(packagePath);
  assert.equal(
    packageJson.scripts['test:e2e:functional:local'],
    'powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run-functional-e2e-local.ps1',
  );
  assert.equal(
    packageJson.scripts['test:e2e:functional:local:list'],
    'powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run-functional-e2e-local.ps1 -List',
  );
  assert.equal(fs.existsSync(guidePath), true, 'Missing docs/local-functional-e2e.md');
  const guide = fs.readFileSync(guidePath, 'utf8');
  assert.match(guide, /npm run test:e2e:functional:local:list/);
  assert.match(guide, /npm run test:e2e:functional:local -- -Suite metadata-mutations/);
  assert.match(guide, /npm run test:e2e:functional:local -- -Plan [^\n]*-Lane functional-/);
  assert.doesNotMatch(guide, /-Shard functional-\d/, 'the guide names no shard of the old fixed assignment');
  assert.match(guide, /npm run test:e2e:functional:local -- -Case "FTC-MOBILE-WEB-007/);
  assert.match(guide, /npm run test:e2e:functional:local -- -All/);
  assert.match(guide, /localhost/);
  assert.match(guide, /PGPASSFILE/);
  assert.match(guide, /fixtures-v1\.0\.25/);
  assert.match(guide, /Do not[^.]*run-playwright\.cjs/is);
});

test('port allocation rejects a candidate whose provider port alone is occupied', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const start = source.indexOf('function Get-FreePortBase {');
  const end = source.indexOf('\nfunction ', start + 1);
  assert.ok(start >= 0 && end > start);
  const result = spawnSync(powerShellExecutable, ['-NoProfile', '-NonInteractive', '-Command', `
$ErrorActionPreference = 'Stop'
${testPortPairHelpers}
$blocked = $available = $null
try {
  $blocked = Open-TestPair
  $available = Open-TestPair
  # Snapshot rejection must work even after these test sockets are released.
  foreach ($pair in @($blocked, $available)) { $pair.First.Stop(); $pair.Second.Stop() }
  $script:candidates = @($blocked.Base, $available.Base)
  $script:requests = 0
  function Get-Random {
    param($Minimum, $Maximum)
    $value = $script:candidates[[Math]::Min($script:requests, 1)]
    $script:requests += 1
    return $value
  }
  function Get-NetTCPConnection {
    param($State, $ErrorAction)
    [pscustomobject]@{ LocalPort = ($blocked.Base + 2) }
  }
  ${source.slice(start, end)}
  $selected = Get-FreePortBase
  @{ Selected = $selected; Expected = $available.Base; Requests = $script:requests } | ConvertTo-Json -Compress
} finally {
  foreach ($pair in @($blocked, $available)) {
    if ($pair) { $pair.First.Stop(); $pair.Second.Stop() }
  }
}
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  assert.equal(result.status, 0, result.stderr);
  const observed = JSON.parse(result.stdout.trim());
  assert.equal(observed.Selected, observed.Expected);
  assert.equal(observed.Requests, 2, 'a provider-only listener must reject the first candidate');
});

test('port allocation bind-checks both ports despite an empty listener snapshot', () => {
  const source = fs.readFileSync(runnerPath, 'utf8');
  const start = source.indexOf('function Get-FreePortBase {');
  const end = source.indexOf('\nfunction ', start + 1);
  assert.ok(start >= 0 && end > start);
  const result = spawnSync(powerShellExecutable, ['-NoProfile', '-NonInteractive', '-Command', `
$ErrorActionPreference = 'Stop'
${testPortPairHelpers}
$blocked = $available = $null
$rebound = @()
try {
  $blocked = Open-TestPair
  $available = Open-TestPair
  # Leave only the first candidate's second port occupied by a real socket.
  $blocked.First.Stop()
  $available.First.Stop()
  $available.Second.Stop()
  $script:candidates = @($blocked.Base, $available.Base)
  $script:requests = 0
  function Get-Random {
    param($Minimum, $Maximum)
    $value = $script:candidates[[Math]::Min($script:requests, 1)]
    $script:requests += 1
    return $value
  }
  function Get-NetTCPConnection { param($State, $ErrorAction) return @() }
  ${source.slice(start, end)}
  $selected = Get-FreePortBase
  if ($selected -eq $available.Base) {
    # A rejected partial pair and both accepted probes must be released.
    foreach ($port in @($blocked.Base, $available.Base, ($available.Base + 2))) {
      $rebound += Open-TestListener $port
    }
  }
  @{ Selected = $selected; Expected = $available.Base; Requests = $script:requests; Rebound = $rebound.Count } | ConvertTo-Json -Compress
} finally {
  foreach ($listener in $rebound) { $listener.Stop() }
  foreach ($pair in @($blocked, $available)) {
    if ($pair) { $pair.First.Stop(); $pair.Second.Stop() }
  }
}
`], { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const observed = JSON.parse(result.stdout.trim());
  assert.equal(observed.Selected, observed.Expected, 'an occupied provider port must reject the entire pair');
  assert.equal(observed.Requests, 2);
  assert.equal(observed.Rebound, 3, 'both accepted probes and the rejected partial probe must be disposed');
});


test('focused selection plans exact titles, refuses ambiguous, empty, conflicting or old -Shard requests before setup', () => {
  const { readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
  const cases = readRegistry().cases;
  const [alpha, beta] = cases.filter((ownedCase) => ownedCase.suite === 'metadata-mutations');
  const gamma = cases.find((ownedCase) => ownedCase.suite === 'cover-providers');
  // Through -Command, so -Cases binds an array: -File passes each argument as one string, and titles hold commas.
  const quote = (value) => (Array.isArray(value) ? `@(${value.map(quote).join(', ')})` : String(value).startsWith('-') && !String(value).includes(' ')
    ? String(value) : `'${String(value).replace(/'/gu, "''")}'`);
  const run = (...args) => spawnSync(powerShellExecutable,
    ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `& ${quote(runnerPath)} -List ${args.map(quote).join(' ')}; exit $LASTEXITCODE`],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  const listed = (result) => result.stdout.split(/\r?\n/u).filter((line) => line.startsWith('  ')).map((line) => line.slice(2));
  // Exact titles, also from different suites, are planned into lanes of their own; nothing else runs.
  for (const titles of [[alpha.case, beta.case], [alpha.case, gamma.case]]) {
    const result = run('-Cases', titles);
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.deepEqual(listed(result).sort(), [...titles].sort());
  }
  assert.deepEqual(listed(run('-Case', alpha.case)), [alpha.case]);
  assert.equal(listed(run('-All')).length, cases.length);
  // Refused before any setup, each with its reason.
  for (const [args, reason] of [
    [['-Shard', 'functional-1'], /-Shard functional-1 names a shard of the old fixed assignment, which no longer exists: use -Suite <suite>, -Cases <exact titles> or -Plan <plan file> \[-Lane <lane>\] instead\./],
    [['-Cases', alpha.case.split(' ')[0]], /Functional case must match one exact approved title/],
    [['-Cases', [alpha.case, alpha.case]], /Duplicate functional case/],
    [['-Case', ''], /requires at least one nonempty exact approved title/],
    [['-Case', alpha.case, '-Cases', beta.case], /mutually exclusive/],
    [['-All', '-Case', alpha.case], /mutually exclusive/],
    [['-Suite', 'no-such-suite'], /Unknown functional suite: no-such-suite/],
  ]) {
    const result = run(...args);
    assert.notEqual(result.status, 0, args.join(' '));
    // pwsh on Linux colours its error view and wraps the message at the console width, each continuation line
    // after a '| '; Windows PowerShell writes it plainly.
    const output = `${result.stdout}${result.stderr}`.replace(/\u001b\[[0-9;]*m/gu, '').replace(/\r?\n\s*\| /gu, ' ');
    assert.match(output.replace(/\s+/gu, ' '), reason, args.join(' '));
    assert.doesNotMatch(result.stdout, /Provisioning|Preparing/i);
  }
  const source = fs.readFileSync(runnerPath, 'utf8');
  assert.match(source, /foreach \(\$selectedCase in \$selectedCases\)\s*\{\s*\$validatorArguments \+= "--run-case=\$selectedCase"/);
  assert.match(source, /"--run-shard=\$\(\$selectedLane\.name\)", "--plan=\$planFile", "--plan-sha256=\$\(\$planned\.sha256\)"/);
  assert.match(source, /'local-verify', '--plan', \$planFile/);
});
