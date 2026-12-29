const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const { expandAliases, jobSource } = require('../../scripts/ci/workflow-source.cjs');

const root = path.resolve(__dirname, '..', '..');
const actionRoot = path.join(root, '.github', 'actions', 'windows-postgres');
const script = path.join(actionRoot, 'windows-postgres.ps1');
const read = (...parts) => fs.readFileSync(path.join(root, ...parts), 'utf8').replace(/\r\n/g, '\n');
const pins = JSON.parse(read('.github', 'actions', 'windows-postgres', 'binaries.json'));
const action = read('.github', 'actions', 'windows-postgres', 'action.yml');
const windows = process.platform === 'win32';
const shell = windows ? 'powershell.exe' : 'pwsh';
const flags = ['-NoProfile', '-NonInteractive', ...(windows ? ['-ExecutionPolicy', 'Bypass'] : [])];

const WORKFLOWS = { pr: expandAliases(read('.github', 'workflows', 'pr-gates.yml')),
  coverage: read('.github', 'workflows', 'coverage.yml'), heavy: read('.github', 'workflows', 'heavy-gates.yml') };
const START = 'mode: start';
const FILL = 'mode: fill';
const JOIN = 'windows-postgres.ps1 -Mode Join';
// What first needs the server in a job.
const DATABASE_STEP = /\.\\scripts\\ci\\(?:bootstrap-windows-postgres|run-functional-job|run-performance-shard)\.ps1 |\\initdb\.exe/;

function temporary(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'windows-postgres-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }));
  return directory;
}

const run = (args, env = {}) => spawnSync(shell, [...flags, '-File', script, ...args],
  { encoding: 'utf8', env: { ...process.env, ...env } });
// PowerShell wraps an error to the console's width and prefixes the wrapped lines.
const output = (result) => `${result.stdout}${result.stderr}`.replace(/\x1b\[[0-9;]*m/g, '').replace(/\r?\n[ |]*/g, ' ');
const timing = (result) => JSON.parse(/\[windows-postgres-timing\] (\{.*\})/.exec(result.stdout)[1]);

/** A vendor archive with these entries, and the pins that name it. */
function vendorArchive(directory, names) {
  const archive = path.join(directory, 'vendor.zip');
  const built = spawnSync(shell, [...flags, '-Command', `$ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::Open($env:ARCHIVE, 'Create')
    foreach ($name in $env:NAMES.Split(';')) {
      $stream = $zip.CreateEntry($name).Open()
      if (-not $name.EndsWith('/')) { $bytes = [Text.Encoding]::UTF8.GetBytes($name); $stream.Write($bytes, 0, $bytes.Length) }
      $stream.Dispose()
    }
    $zip.Dispose()`], { encoding: 'utf8', env: { ...process.env, ARCHIVE: archive, NAMES: names.join(';') } });
  assert.equal(built.status, 0, built.stderr);
  const pinsPath = path.join(directory, 'pins.json');
  const sha256 = crypto.createHash('sha256').update(fs.readFileSync(archive)).digest('hex');
  const write = (overrides = {}) => fs.writeFileSync(pinsPath, JSON.stringify({ version: '18.7-4', trim: 1,
    url: pathToFileURL(archive).href, sha256, ...overrides }));
  write();
  return { pinsPath, write, sha256 };
}

function entries(archive) {
  const listed = spawnSync(shell, [...flags, '-Command', `Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($env:ARCHIVE)
    foreach ($entry in $zip.Entries) { "$($entry.FullName)=$([IO.StreamReader]::new($entry.Open()).ReadToEnd())" }
    $zip.Dispose()`], { encoding: 'utf8', env: { ...process.env, ARCHIVE: archive } });
  assert.equal(listed.status, 0, listed.stderr);
  return listed.stdout.trim().split(/\r?\n/);
}

const EXECUTABLES = ['postgres', 'initdb', 'pg_ctl', 'pg_isready', 'psql', 'pg_basebackup', 'pg_dump', 'pg_restore']
  .map((name) => `pgsql/bin/${name}.exe`);

test('the binaries are pinned by an exact version and hash, and the cache key names the version', (t) => {
  assert.match(pins.version, /^18\.\d+-\d+$/);
  assert.match(pins.sha256, /^[0-9a-f]{64}$/);
  assert.equal(pins.url, `https://get.enterprisedb.com/postgresql/postgresql-${pins.version}-windows-x64-binaries.zip`);
  const outputs = path.join(temporary(t), 'outputs');
  const result = run(['-Mode', 'Key'], { GITHUB_OUTPUT: outputs });
  assert.equal(result.status, 0, result.stderr);
  assert.match(fs.readFileSync(outputs, 'utf8'), new RegExp(`^key=postgres-windows-x64-${pins.version}-trim-${pins.trim}\\nstarted_ms=\\d{13}\\n$`));
});

test('the fill keeps the server and its client tools only, and leaves no download behind', (t) => {
  const directory = temporary(t);
  const { pinsPath } = vendorArchive(directory, [...EXECUTABLES, 'pgsql/', 'pgsql/bin/', 'pgsql/bin/libpq.dll', 'pgsql/lib/pg_trgm.dll',
    'pgsql/lib/libpq.lib', 'pgsql/share/extension/pg_trgm.control', 'pgsql/share/locale/de/LC_MESSAGES/postgres.mo',
    'pgsql/pgAdmin 4/bin/pgAdmin4.exe', 'pgsql/symbols/postgres.pdb', 'pgsql/doc/index.html', 'pgsql/include/libpq-fe.h']);
  const archive = path.join(directory, 'cache', 'postgresql.zip');
  const result = run(['-Mode', 'Fill', '-Archive', archive, '-PinsPath', pinsPath]);
  assert.equal(result.status, 0, output(result));
  const expected = [...EXECUTABLES, 'pgsql/bin/libpq.dll', 'pgsql/lib/pg_trgm.dll', 'pgsql/share/extension/pg_trgm.control'];
  assert.deepEqual(entries(archive).sort(), expected.map((name) => `${name.slice('pgsql/'.length)}=${name}`).sort());
  assert.deepEqual(fs.readdirSync(path.dirname(archive)), ['postgresql.zip']);
  assert.equal(timing(result).files, expected.length);
});

test('a download that is not the pinned one, cannot be fetched or lacks a tool fails the fill and is not cached', (t) => {
  const directory = temporary(t);
  const { pinsPath, write, sha256 } = vendorArchive(directory, EXECUTABLES.slice(1));
  const archive = path.join(directory, 'cache', 'postgresql.zip');
  for (const [overrides, message] of [
    [{ sha256: '0'.repeat(64) }, new RegExp(sha256)],
    [{ url: pathToFileURL(path.join(directory, 'absent.zip')).href }, /failed with exit code/],
    [{}, /postgres\.exe/],
  ]) {
    write(overrides);
    const result = run(['-Mode', 'Fill', '-Archive', archive, '-PinsPath', pinsPath]);
    assert.notEqual(result.status, 0);
    assert.match(output(result), message);
    assert.deepEqual(fs.readdirSync(path.dirname(archive)), []);
  }
});

/** The state a start leaves, with a stand-in for its background process. */
function startedBy(t, processId, result) {
  const directory = temporary(t);
  const state = path.join(directory, 'windows-postgres');
  fs.mkdirSync(state);
  fs.writeFileSync(path.join(state, 'started.json'), JSON.stringify({ processId, restored: true, cacheRestore: 3.2 }));
  const finish = () => {
    fs.writeFileSync(path.join(state, 'partial'), JSON.stringify(result));
    fs.renameSync(path.join(state, 'partial'), path.join(state, 'result.json'));
  };
  return { directory, finish };
}

function sleeper(t) {
  const child = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 60000)'], { stdio: 'ignore' });
  t.after(() => child.kill());
  return child;
}

test('the join returns at once for a ready server and prints every phase and its own wait', (t) => {
  const { directory, finish } = startedBy(t, process.pid, { ok: true, server: 'PostgreSQL 18.7', error: '',
    seconds: { unpack: 4.1, initdb: 6.2, serviceReady: 1.3, background: 11.9 } });
  finish();
  const result = run(['-Mode', 'Join', '-RunnerTemp', directory]);
  assert.equal(result.status, 0, output(result));
  const { waited, ...phases } = timing(result);
  assert.deepEqual(phases, { phase: 'join', binaries: 'cache', cacheRestore: 3.2, unpack: 4.1, initdb: 6.2, serviceReady: 1.3, background: 11.9 });
  assert.ok(waited < 5, `waited ${waited} s`);
  assert.match(result.stdout, /PostgreSQL 18\.7/);
});

test('the join waits for a server that is still starting', async (t) => {
  const { directory, finish } = startedBy(t, sleeper(t).pid, { ok: true, server: 'ready', error: '', seconds: { background: 9 } });
  const child = spawn(shell, [...flags, '-File', script, '-Mode', 'Join', '-RunnerTemp', directory]);
  let stdout = '';
  child.stdout.on('data', (chunk) => { stdout += chunk; });
  const closed = new Promise((resolve) => { child.on('close', resolve); });
  await new Promise((resolve) => { setTimeout(resolve, 3000); });
  assert.equal(child.exitCode, null, 'the join still waits');
  finish();
  assert.equal(await closed, 0);
  assert.match(stdout, /ready/);
});

test('a failed, vanished, hung or missing start fails the job at the join with its cause', (t) => {
  const failed = startedBy(t, process.pid, { ok: false, server: '', error: 'initdb.exe failed with exit code 1: disk full', seconds: { unpack: 4 } });
  failed.finish();
  const gone = spawnSync(process.execPath, ['-e', '0']);
  const hung = sleeper(t);
  for (const [directory, extra, message] of [
    [failed.directory, [], /did not start: initdb\.exe failed with exit code 1: disk full/],
    [startedBy(t, gone.pid, {}).directory, [], /ended without a result/],
    [startedBy(t, hung.pid, {}).directory, ['-JoinTimeoutSeconds', '1'], /did not finish within 1 s/],
    [temporary(t), [], /must start it first/],
  ]) {
    const result = run(['-Mode', 'Join', '-RunnerTemp', directory, ...extra]);
    assert.notEqual(result.status, 0);
    assert.match(output(result), message);
  }
});

test('the start hands over to a process that outlives the step, and its failure reaches the join', { skip: !windows }, (t) => {
  const directory = temporary(t);
  const { pinsPath } = vendorArchive(directory, ['bin/psql.exe']);
  const archive = path.join(directory, 'checkout', '.windows-postgres', 'postgresql.zip');
  fs.mkdirSync(path.dirname(archive), { recursive: true });
  fs.copyFileSync(path.join(directory, 'vendor.zip'), archive);
  const environment = path.join(directory, 'environment');
  // Never a GitHub runner for the background process here: it must refuse to install a service on this machine.
  const env = { GITHUB_ENV: environment, GITHUB_ACTIONS: 'false', RESTORE_STARTED_MS: String(Date.now() - 2000) };
  const common = ['-PinsPath', pinsPath, '-RunnerTemp', directory, '-InstallRoot', path.join(directory, 'server')];
  const start = run(['-Mode', 'Start', '-Archive', archive, ...common], env);
  assert.equal(start.status, 0, output(start));
  assert.ok(!fs.existsSync(path.dirname(archive)), 'the restored copy left the checkout');
  const installation = path.join(directory, 'server', '18');
  assert.equal(fs.readFileSync(environment, 'utf8'),
    `PGBIN=${path.join(installation, 'bin')}\nPGROOT=${installation}\nPGDATA=${path.join(installation, 'data')}\n`);
  const join = run(['-Mode', 'Join', ...common], env);
  assert.notEqual(join.status, 0);
  assert.match(output(join), /installed on GitHub runners only/);
  assert.ok(timing(join).cacheRestore >= 2);
  assert.ok(!fs.existsSync(installation), 'nothing was installed');
});

test('one Ubuntu entry serves the Windows jobs: the same path, key and cross-OS setting everywhere', () => {
  const uses = action.split(/\n(?= {4}- )/).filter((step) => /uses: actions\/cache\//.test(step));
  assert.equal(uses.length, 2);
  for (const step of uses) {
    assert.match(step, /\n {8}path: \.windows-postgres\n/);
    assert.match(step, /\n {8}key: \$\{\{ steps\.key\.outputs\.key \}\}\n/);
    assert.match(step, /\n {8}enableCrossOsArchive: true(?:\n|$)/);
    assert.doesNotMatch(step, /restore-keys/);
  }
  // A Windows job never downloads for the cache: only the fill saves.
  assert.match(uses[1], /if: \$\{\{ inputs\.mode == 'fill' && steps\.cache\.outputs\.cache-hit != 'true' \}\}/);
});

test('every job with a database starts the server after its secrets and waits for it before the first database step', () => {
  const jobs = [
    ...['e2e_performance_library_image', 'test_node_windows', 'test_python', 'test_python_wave2', 'e2e_phase7', 'e2e_phase7_boundary',
      'e2e_mobile', 'e2e_mobile_wave2', 'e2e_functional', 'e2e_functional_wave2', 'e2e_performance_ci', 'e2e_performance_ci_wave3']
      .map((name) => [name, jobSource(WORKFLOWS.pr, name)]),
    ['coverage python', jobSource(WORKFLOWS.coverage, 'python')], ['heavy gate', jobSource(WORKFLOWS.heavy, 'gate')],
  ];
  for (const [name, job] of jobs) {
    const [start, join, database] = [job.indexOf(START), job.indexOf(JOIN), job.search(DATABASE_STEP)];
    assert.ok(start > 0 && start < join && join < database, `${name}: start ${start}, join ${join}, database ${database}`);
    assert.equal(job.split(START).length, 2, `${name} starts one server`);
    assert.equal(job.split(JOIN).length, 2, `${name} waits once`);
    const installs = job.search(/run: (?:npm ci|uv pip install)|\n {10}npm ci\n/);
    assert.ok(start < installs && installs < join, `${name}: the installs run while the server starts`);
    const fetch = job.indexOf('fetch-test-fixtures.ps1"');
    assert.ok(fetch < start, `${name}: nothing runs beside the fixture fetch`);
  }
  // No other pull-request job provisions one.
  const provisioning = [...WORKFLOWS.pr.matchAll(/^ {2}([a-z0-9_]+):\n/gm)].map(([, name]) => name)
    .filter((name) => DATABASE_STEP.test(jobSource(WORKFLOWS.pr, name).replace(/^\s*#.*$/gm, '')));
  assert.deepEqual(provisioning.filter((name) => !jobs.some(([known]) => known === name)), []);
});

test('one job a run fills the cache, before the jobs that restore it', () => {
  const fills = (workflow) => [...workflow.matchAll(/^ {2}([a-z0-9_-]+):\n/gm)].map(([, name]) => name)
    .filter((name) => jobSource(workflow, name).includes(FILL));
  assert.deepEqual(fills(WORKFLOWS.pr), ['review_scope']);
  assert.deepEqual(fills(WORKFLOWS.coverage), ['windows_postgres']);
  assert.match(jobSource(WORKFLOWS.coverage, 'python'), /\n {4}needs: windows_postgres\n/);
  assert.deepEqual(fills(WORKFLOWS.heavy), ['plan']);
  // On a hit it costs the lookup, so a run without a Windows database job does not even look.
  const scope = jobSource(WORKFLOWS.pr, 'review_scope');
  const step = scope.slice(scope.indexOf("- name: Cache the Windows jobs' PostgreSQL binaries"), scope.indexOf(FILL));
  for (const flag of ['python', 'node_windows', 'functional', 'performance', 'mobile_e2e', 'phase7_auth', 'phase7_admin']) {
    assert.ok(step.includes(`steps.classify.outputs.run_${flag} == 'true'`), flag);
  }
});

test('every workflow, script default and library image key names the pinned major', () => {
  const major = pins.version.split('.')[0];
  for (const [name, workflow] of Object.entries({ ...WORKFLOWS, mobile: read('.github', 'workflows', 'mobile-layout-checks.yml') })) {
    const named = [...workflow.matchAll(/(?:ExpectedMajorVersion |PostgresMajor |image: postgres:|-image-postgres-)(\d+)/g)].map((match) => match[1]);
    assert.ok(named.length > 0, name);
    assert.deepEqual([...new Set(named)], [major], name);
  }
  for (const [file, pattern] of [
    ['bootstrap-windows-postgres.ps1', /\$ExpectedMajorVersion = '(\d+)'/],
    ['run-functional-job.ps1', /'-ExpectedMajorVersion', '(\d+)'/],
    ['run-functional-lane.ps1', /ExpectedMajorVersion = '(\d+)'/],
    ['run-performance-shard.ps1', /\$ExpectedPostgresMajor = '(\d+)'/],
    ['write-postgres-server-log.ps1', /\$PostgresMajor = '(\d+)'/],
    ['write-foundation-version-manifest.cjs', /postgresMajor: (\d+)/],
  ]) assert.equal(pattern.exec(read('scripts', 'ci', file))[1], major, file);
});
