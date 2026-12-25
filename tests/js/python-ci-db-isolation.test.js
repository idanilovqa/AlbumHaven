const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { jobSource, readPrGates } = require('../../scripts/ci/workflow-source.cjs');
const workflow = readPrGates();
// The job alone, as GitHub runs it: its copy for wave two is the same job (scripts/ci/workflow-source.cjs).
const job = jobSource(workflow, 'test_python');

test('Python CI keeps destructive and persistent contract stores in distinct owned databases', () => {
  assert.equal((job.match(/-Mode Provision/g) || []).length, 2);
  assert.equal((job.match(/-Mode Teardown/g) || []).length, 2);
  assert.match(job, /-DatabaseSuffix "py_contract_\$\{\{ github\.run_id \}\}_\$\{\{ github\.run_attempt \}\}"/);
  assert.match(job, /ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL=\$env:PYTEST_DESTRUCTIVE_SETUP_DATABASE_URL/);
  assert.match(job, /ALBUM_HAVEN_FAKE_E2E_DATABASE_URL=\$env:PYTEST_DESTRUCTIVE_DATABASE_URL/);
  assert.match(job, /ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL=\$env:PYTEST_DESTRUCTIVE_SETUP_DATABASE_URL/);
  assert.match(job, /ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL=\$env:PYTEST_DESTRUCTIVE_DATABASE_URL/);
  assert.match(job, /ALBUM_HAVEN_POSTGRES_CONTRACT_DATABASE_URL=\$env:DATABASE_APP_URL/);
});

test('Python CI retains both protected credentials while the second bootstrap replaces its exports', () => {
  const capture = job.indexOf('PYTEST_DESTRUCTIVE_PGPASSFILE=$env:PGPASSFILE');
  const secondProvision = job.indexOf('-DatabaseSuffix "py_contract_');
  assert.ok(capture >= 0 && capture < secondProvision);
  assert.match(job, /Get-Content -LiteralPath \$env:PYTEST_DESTRUCTIVE_PGPASSFILE/);
  assert.match(job, /Get-Content -LiteralPath \$env:PGPASSFILE/);
  assert.match(job, /\[IO\.File\]::WriteAllLines\(\$combinedPgpass/);
  assert.match(job, /PGPASSFILE=\$combinedPgpass/);
  assert.match(job, /Remove-Item -LiteralPath \$combinedPgpass -Force/);
  assert.doesNotMatch(job, /Write-(?:Host|Output)\s+\$(?:combinedPgpassLines|pgpassLines)/);
});

test('Python CI gives each dedicated empty-database module its own database in a disposable loopback cluster', () => {
  const provision = job.indexOf('Provision disposable PostgreSQL cluster for dedicated empty-database tests');
  const collection = job.indexOf('Collect Python test inventory');
  assert.ok(provision >= 0 && provision < collection);
  for (const [name, prefix] of [
    ['ALBUM_HAVEN_DUPLICATE_RETIREMENT_TEST_DATABASE', 'pytest_duplicate_retirement_'],
    ['ALBUM_HAVEN_ORDERED_COVER_TEST_DATABASE', 'pytest_ordered_cover_'],
    ['ALBUM_HAVEN_SELECTED_COVER_TEST_DATABASE', 'pytest_ordered_cover_'],
    ['ALBUM_HAVEN_RULE_STATE_TEST_DATABASE', 'pytest_rule_state_'],
  ]) {
    assert.match(job, new RegExp(`${name} = "${prefix}\\$\\(New-Hex 8\\)"`));
  }
  assert.match(job, /"::add-mask::\$password"/);
  assert.match(job, /listen_addresses=127\.0\.0\.1/);
  assert.match(job, /Teardown disposable PostgreSQL cluster[\s\S]*if: \$\{\{ always\(\) \}\}[\s\S]*pg_ctl\.exe" -D "\$root\\data" -m fast -w stop/);
});

test('Python CI Postgres ports sit below the Windows dynamic range and a failed start prints the excluded ranges', () => {
  // Hyper-V/WinNAT exclusions land inside 49152-65535 and differ per boot; binding one fails "Permission denied".
  assert.doesNotMatch(job, /dynamicport/, 'the Python job keeps the default dynamic range that these ports sit below');
  const workers = Number(job.match(/PYTEST_WORKERS: (\d+)/)[1]);
  const bases = [
    Number(job.match(/\$port = (\d+)\r?\n\s+\$owner = 'pytest_dedicated_owner'/)[1]),
    Number(job.match(/\$port = (\d+) \+ \$worker/)[1]),
    Number(job.match(/\$dedicatedPort = (\d+) \+ \$worker/)[1]),
  ];
  const ports = [bases[0]];
  for (let worker = 1; worker < workers; worker += 1) ports.push(bases[1] + worker, bases[2] + worker);
  assert.equal(new Set([...ports, 5432]).size, ports.length + 1, `distinct ports: ${ports.join(', ')}`);
  for (const port of ports) assert.ok(port > 1024 && port < 49152, `port ${port} below 49152`);
  const starts = job.match(/pg_ctl\.exe" -D "[^"]+" -l "[^"]+" -o "-p \$\w+ -c listen_addresses=127\.0\.0\.1" -w start\r?\n\s+if \(\$LASTEXITCODE -ne 0\) \{[\s\S]*?throw "pg_ctl start[^"]*"/g) || [];
  assert.equal(starts.length, 3, 'every pg_ctl start in the Python job');
  for (const start of starts) assert.match(start, /& netsh int ipv4 show excludedportrange protocol=tcp/);
});
