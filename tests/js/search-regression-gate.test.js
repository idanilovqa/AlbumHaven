const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { spawnSync } = require('node:child_process');

const repositoryRoot = path.resolve(__dirname, '..', '..');

test('search gate forwards its isolated PostgreSQL port to both browser runners', () => {
  const source = fs.readFileSync(path.join(repositoryRoot, 'scripts/run-search-regressions.ps1'), 'utf8');
  assert.match(source, /\[ValidateRange\(1, 65535\)\]\[int\]\$PostgresPort = \$\(/u);
  assert.match(source, /if \(\$env:ALBUM_HAVEN_TEST_POSTGRES_PORT\) \{ \[int\]\$env:ALBUM_HAVEN_TEST_POSTGRES_PORT \}/u);
  assert.match(source, /elseif \(\$env:GITHUB_ACTIONS -ceq 'true'\) \{ 5432 \} else \{ 0 \}/u);
  assert.match(source, /\$searchRun = @\{[^]*?PostgresPort = \$PostgresPort[^]*?& \$functionalRunner @searchRun/u);
  assert.match(source, /& \$performanceRunner[^]*?-PostgresPort \$PostgresPort/u);
});

test('search gate passes every multi-word case title to the functional runner\'s -Cases', {
  skip: process.platform !== 'win32',
}, () => {
  // The gate's own loop, run against a stub that keeps the functional runner's real parameter block.
  const gate = fs.readFileSync(path.join(repositoryRoot, 'scripts/run-search-regressions.ps1'), 'utf8');
  const loop = gate.match(/^foreach \(\$searchShard in \$searchContract\.shards\) \{[^]*?^\}/mu)?.[0];
  assert.ok(loop, 'the search gate loop over the shard contract must exist');
  const runner = fs.readFileSync(path.join(repositoryRoot, 'scripts/run-functional-e2e-local.ps1'), 'utf8');
  const parameters = runner.match(/^\[CmdletBinding[^]*?^\)\r?$/mu)?.[0];
  assert.ok(parameters, 'the functional runner parameter block must exist');

  const directory = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'search-gate-binding-'));
  try {
    const stub = path.join(directory, 'runner.ps1');
    fs.writeFileSync(stub, `${parameters}\n[pscustomobject]@{ Set = $PSCmdlet.ParameterSetName; Shard = $Shard; Cases = @($Cases); Port = $PostgresPort; Fixtures = $FixtureDistribution } | ConvertTo-Json -Compress\n`, 'utf8');
    const titles = [
      'FTC-TAGS-020 keeps the 60-album DDT gallery stable while searching',
      'FTC-SEARCH-001 clears the query, keeps the selection; and "quotes"',
    ];
    const contract = {
      shards: [
        { name: 'functional-1', invocations: [{ cases: [
          { suite: 'gallery-search-visual', case: titles[0] },
          { suite: 'metadata-mutations', case: 'FTC-OTHER-1 not a search case' },
          { suite: 'gallery-search-visual', case: titles[1] },
        ] }] },
        { name: 'functional-2', invocations: [{ cases: [{ suite: 'cover-providers', case: 'FTC-COVER-1 no search' }] }] },
      ],
    };
    const contractPath = path.join(directory, 'contract.json');
    fs.writeFileSync(contractPath, JSON.stringify(contract), 'utf8');
    const script = [
      "$ErrorActionPreference = 'Stop'",
      'function Invoke-Checked([scriptblock]$Command, [string]$Label) { & $Command }',
      `$searchContract = Get-Content -Raw -Encoding UTF8 -LiteralPath '${contractPath}' | ConvertFrom-Json`,
      `$functionalRunner = '${stub}'`,
      "$PythonPath = 'python.exe'; $fixtureDistributionRoot = 'C:\fixtures'; $PostgresPort = 55432",
      "$PostgresMajor = '17'; $Pgbin = 'C:\pg\bin'",
      loop,
    ].join('\n');
    const scriptPath = path.join(directory, 'gate-loop.ps1');
    fs.writeFileSync(scriptPath, `\ufeff${script}`, 'utf8');
    const result = spawnSync('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', scriptPath], {
      encoding: 'utf8', windowsHide: true,
    });
    assert.equal(result.status, 0, result.stderr);
    const runs = result.stdout.trim().split(/\r?\n/u).map((line) => JSON.parse(line));
    assert.deepEqual(runs, [{ Set: 'Shard', Shard: 'functional-1', Cases: titles, Port: 55432, Fixtures: 'C:\fixtures' }]);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('search gate binds all performance targets to the shard string parameter', {
  skip: process.platform !== 'win32',
}, () => {
  const runner = fs.readFileSync(path.join(repositoryRoot, 'scripts/run-search-regressions.ps1'), 'utf8');
  const argument = runner.match(/-Targets\s+([^\r\n`]+)/u)?.[1];
  assert.ok(argument, 'performance target argument must exist');
  const result = spawnSync('powershell.exe', ['-NoProfile', '-Command',
    `function Bind-Targets { [CmdletBinding()] param([string]$Targets) $Targets }; Bind-Targets -Targets ${argument}`,
  ], { encoding: 'utf8', windowsHide: true });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), 'artist-family,search-all-artists,search-browse');
});

test('search regression gate keeps the complete required suite in one command', () => {
  const packageJson = JSON.parse(fs.readFileSync(path.join(repositoryRoot, 'package.json'), 'utf8'));
  const runner = fs.readFileSync(
    path.join(repositoryRoot, 'scripts', 'run-search-regressions.ps1'),
    'utf8',
  );

  assert.equal(
    packageJson.scripts['test:search-regressions'],
    'powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run-search-regressions.ps1',
  );
  assert.match(runner, /test_duplicate_source_attachment_defers_global_index_cache_miss/u);
  assert.match(runner, /or duplicate_absence/u);
  assert.match(runner, /test_gallery_album_capability_projection\.py/u);
  assert.match(runner, /or gallery_summary_projects_request_edit_permission/u);
  assert.match(runner, /search or selected_artist/u);
  assert.match(runner, /test_api_read_asgi_routes\.py/u);
  assert.match(runner, /test_multi_root_duplicates\.py/u);
  assert.match(runner, /test_web_asgi_routes\.py/u);
  assert.match(runner, /gallery-search-clear-continuity\.test\.js/u);
  assert.match(runner, /search-toolbar-query-state\.test\.js/u);
  assert.match(runner, /search-toolbar-anchor-geometry\.test\.js/u);
  assert.match(runner, /search-input-clear\.test\.js/u);
  assert.match(runner, /gallery-tree-selection-performance\.test\.js/u);
  assert.match(runner, /root-gallery-pagination\.test\.js/u);
  assert.match(runner, /gallery-refresh-and-status\.test\.js/u);
  assert.match(runner, /sidebar-selection-visibility\.test\.js/u);
  assert.match(runner, /sidebar-virtualization\.test\.js/u);
  assert.match(runner, /view-state-helpers\.test\.js/u);
  assert.match(runner, /bootstrap-gallery-event-handlers\.test\.js/u);
  assert.match(runner, /synthetic-performance-benchmark\.test\.js/u);
  assert.match(runner, /performance-change-impact\.test\.js/u);
  assert.match(runner, /searchInput\.spec\.js/u);
  assert.match(runner, /foreach \(\$searchShard in \$searchContract\.shards\)/u);
  assert.match(runner, /\$_\.suite -ceq 'gallery-search-visual'/u);
  assert.match(runner, /Shard = \$searchShard\.name/u);
  assert.match(
    runner,
    /\$fixtureDistributionRoot\s*=\s*Split-Path -Parent \(Split-Path -Parent \(\[IO\.Path\]::GetFullPath\(\$FixtureRoot\)\)\)/u,
  );
  assert.match(runner, /FixtureDistribution = \$fixtureDistributionRoot/u);
  assert.match(runner, /artist-family,search-all-artists,search-browse/u);
});

test('agent instructions require the complete search gate for relevant changes', () => {
  const guidance = fs.readFileSync(path.join(repositoryRoot, 'AGENTS.md'), 'utf8');

  assert.match(guidance, /npm run test:search-regressions/u);
  assert.match(guidance, /search\s+algorithms/u);
  assert.match(guidance, /cache\s+invalidation/u);
  assert.match(guidance, /gallery.*rebuild/isu);
  assert.match(guidance, /artist-tree/iu);
  assert.match(guidance, /watcher\s+reconciliation/iu);
  assert.match(guidance, /pagination/iu);
  assert.match(guidance, /search-related\s+rendering/iu);
});


test('calibrated search gate keeps functional release selection independent', () => {
  const runner = fs.readFileSync(path.join(repositoryRoot, 'scripts/run-search-regressions.ps1'), 'utf8');
  assert.match(runner, /\[string\]\$FunctionalFixtureDistribution/u);
  assert.match(runner, /if \(-not \[string\]::IsNullOrWhiteSpace\(\$FunctionalFixtureDistribution\)\) \{\s*\$fixtureDistributionRoot = \[IO\.Path\]::GetFullPath\(\$FunctionalFixtureDistribution\)/u);
  assert.match(runner, /FixtureDistribution = \$fixtureDistributionRoot/u);
  assert.match(runner, /\$env:ALBUM_HAVEN_FIXTURE_ROOT = \$FixtureRoot/u);
  assert.match(runner, /\$env:ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET = \$SyntheticScalePreset/u);
});

// A failing stage must not hide the stages after it: CI needs the whole failure inventory in one run.
test('search gate runs every stage after a failure and fails at the end with every failed stage', {
  skip: process.platform !== 'win32',
}, () => {
  const script = path.join(repositoryRoot, 'scripts/run-search-regressions.ps1');
  const scenario = [
    "$ErrorActionPreference = 'Stop'",
    '$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:SEARCH_GATE_SCRIPT, [ref]$null, [ref]$null)',
    // The script's stage bookkeeping: its failure list and the stage functions, without running any stage.
    '$ast.EndBlock.Statements | Where-Object {',
    '  $_ -is [System.Management.Automation.Language.FunctionDefinitionAst] -or',
    "  ($_ -is [System.Management.Automation.Language.AssignmentStatementAst] -and $_.Left.Extent.Text -eq '$script:failedStages')",
    '} | ForEach-Object { Invoke-Expression $_.Extent.Text }',
    "Invoke-Checked { cmd /c exit 3 } 'First functional shard'",
    "Invoke-Checked { cmd /c echo second-stage-ran } 'Second functional shard'",
    "Invoke-Checked { throw 'runner crashed' } 'Performance targets'",
    'Assert-SearchGatePassed',
  ].join('\n');
  const result = spawnSync('powershell.exe', ['-NoProfile', '-Command', scenario], {
    encoding: 'utf8', windowsHide: true, env: { ...process.env, SEARCH_GATE_SCRIPT: script },
  });
  assert.notEqual(result.status, 0, 'the gate fails when any stage failed');
  assert.match(result.stdout, /second-stage-ran/u, 'a later stage still runs after a failed one');
  const output = `${result.stdout}${result.stderr}`;
  assert.match(output, /First functional shard failed with exit code 3/u);
  assert.match(output, /Performance targets failed: runner crashed/u);
  assert.doesNotMatch(output, /Second functional shard failed/u);
});
