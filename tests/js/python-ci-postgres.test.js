const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { jobSource: readJob, readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const root = path.resolve(__dirname, '..', '..');
const workflow = readPrGates();
const bootstrap = fs.readFileSync(
  path.join(root, 'scripts', 'ci', 'bootstrap-windows-postgres.ps1'),
  'utf8',
);

// The job alone, as GitHub runs it (scripts/ci/workflow-source.cjs): its copy for wave two is the same job.
function jobSource(jobName) {
  const job = readJob(workflow, jobName);
  assert.ok(job, `${jobName} job must exist`);
  return job;
}

test('Python CI provisions and tears down an exact disposable PostgreSQL 18 database', () => {
  const job = jobSource('test_python');
  assert.match(job, /runs-on:\s*windows-2025/);
  assert.match(job, /needs:\s*[\s\S]*?- review_scope[\s\S]*?- review_prerequisites[\s\S]*?- pr_agent_review[\s\S]*?- codex_review/);
  assert.match(job, /if:\s*\$\{\{[^\r\n]*!cancelled\(\) && needs\.review_prerequisites\.result == 'success'[^\r\n]*run_python == 'true'[^\r\n]*github\.event\.pull_request\.head\.repo\.full_name == github\.repository[^\r\n]*\}\}/);
  assert.doesNotMatch(job, /ALBUM_HAVEN_FIXTURES_TOKEN/);
  assert.match(job, /-Mode\s+Provision/);
  assert.match(job, /-Mode\s+Teardown/);
  assert.equal((job.match(/album-haven-python-postgres\.state\.json/g) || []).length, 2);
  assert.match(job, /-DatabaseSuffix\s+["']py_\$\{\{\s*github\.run_id\s*\}\}_\$\{\{\s*github\.run_attempt\s*\}\}["']/);
  assert.match(job, /-ExpectedMajorVersion\s+18/);
  assert.match(job, /-Pgbin\s+\$env:PGBIN/);
  assert.equal((job.match(/-HostName\s+127\.0\.0\.1/g) || []).length, 4);
  assert.match(job, /-SkipFixtureLoad/);
  assert.match(job, /if:\s*\$\{\{\s*always\(\)\s*\}\}/);
  assert.ok(job.indexOf('-Mode Provision') < job.indexOf('python -m pytest -q'));
  assert.ok(job.indexOf('python -m pytest -q') < job.indexOf('-Mode Teardown'));
  assert.match(job, /\$env:PGPASSWORD\s*=\s*\$null[\s\S]*?python -m pytest -q/);
});

test('bootstrap checks native command exit codes without promoting stderr notices', () => {
  assert.match(bootstrap, /&\s*\$Executable\s+@Arguments\s+2>&1\s*\|\s*Write-Output/i);
  assert.match(
    bootstrap,
    /function\s+Invoke-Checked[\s\S]*?\$previousErrorActionPreference\s*=\s*\$ErrorActionPreference[\s\S]*?\$ErrorActionPreference\s*=\s*['"]Continue['"][\s\S]*?\$exitCode\s*=\s*\$LASTEXITCODE[\s\S]*?\$ErrorActionPreference\s*=\s*\$previousErrorActionPreference[\s\S]*?if\s*\(\$exitCode\s*-ne\s*0\)/i,
  );
});

test('bootstrap reuses a ready PostgreSQL server only after verifying its process and data directory', () => {
  // The service start and readiness wait (Wait-ServiceReady, also -Mode Ready) and the identity checks after it.
  const start = bootstrap.indexOf('function Wait-ServiceReady');
  const provision = bootstrap.indexOf('function Assert-ProvisionPreflight');
  const end = bootstrap.indexOf('\nfunction ', provision + 1);
  const preflight = bootstrap.slice(start, end);
  assert.ok(start > 0 && bootstrap.indexOf('\nfunction ', start + 1) === provision - 1, 'the preflight follows the wait directly');
  assert.match(bootstrap.slice(provision, end), /^function Assert-ProvisionPreflight\(\[object\]\$Contract\) \{\r?\n\s+Wait-ServiceReady \$Contract/);

  assert.ok(preflight.indexOf('& $ready') < preflight.indexOf('Set-Service'));
  assert.match(preflight, /if\s*\(-not\s+\$alreadyReady\)\s*\{[\s\S]*?Set-Service[\s\S]*?Start-Service/i);
  assert.match(preflight, /pg_read_file\('postmaster\.pid'/i);
  assert.doesNotMatch(preflight, /pg_backend_pid\(\)/i);
  assert.match(preflight, /Get-CimInstance\s+Win32_Process/i);
  assert.match(preflight, /Get-CimInstance\s+Win32_Service/i);
  assert.match(preflight, /Join-Path\s+\$Pgbin\s+['"]postgres\.exe['"]/i);
});

// 209 migrations took 32 s as two psql processes each (the file, then its ledger row); in one session about 2 s.
test('the plain migrations run in order in one psql session, each file in its own transaction with its ledger row', () => {
  const text = bootstrap.replace(/\r\n/g, '\n');
  const start = text.indexOf('function Invoke-MigrationSession(');
  const session = text.slice(start, text.indexOf('\nfunction ', start + 1));
  assert.ok(start > 0, 'Invoke-MigrationSession exists');
  // One file: its own transaction, the ledger row inside it, then a clean session for the next file.
  const perFile = ["'begin;'", "\\i '$file'", 'insert into ops.schema_migrations (migration_name, checksum)', "'commit;'", "'discard all;'",
    "'[migration-done] $($migration.name) '"].map((part) => session.indexOf(part));
  assert.ok(perFile.every((index, position) => index > 0 && (position === 0 || index > perFile[position - 1])), `per-file order ${perFile}`);
  assert.equal(session.match(/& \$Psql /g).length, 1, 'one psql process for the whole batch');
  assert.match(session, /& \$Psql -X -w -q -At -v ON_ERROR_STOP=1 [^\n]*-f \$driverPath/);
  assert.match(session, /throw "Migration failed: \$\(\$migration\.name\)"/, 'an error names its file');
  assert.match(session, /if \(\$migration\.name -notmatch '\^\[\\w\.-\]\+\$'\)/, 'a file name is checked before it reaches SQL');
  // The files' NOTICE lines stay out of the log as the session's start value, which DISCARD ALL keeps (a SET in the
  // driver would hold for the first file only); warnings and errors still print, and the caller's PGOPTIONS returns.
  assert.doesNotMatch(session, /client_min_messages[^\n]*AppendLine|AppendLine[^\n]*client_min_messages/);
  const quiet = session.indexOf('$env:PGOPTIONS = "$previousPgOptions -c client_min_messages=warning".Trim()');
  assert.ok(quiet > session.indexOf('$previousPgOptions = $env:PGOPTIONS') && quiet < session.indexOf('& $Psql '), 'set for the one psql call');
  assert.ok(session.indexOf('$env:PGOPTIONS = $previousPgOptions') > session.indexOf('} finally {'), 'restored afterwards, also on failure');
  // Only a migration that needs nothing around it joins the session; the others keep their own path, in order.
  const loop = text.slice(text.indexOf('foreach ($migration in $Contract.migrations)'), text.indexOf('$slowest = [ordered]@{}'));
  assert.match(loop, /if \(\$migration\.transactional -and -not \$migration\.prerequisite -and \$migration\.requiredValidIndexes\.Count -eq 0\) \{\n\s+\$session\.Add\(\$migration\)\n\s+continue\n\s+\}\n\s+Invoke-MigrationSession \$psql \$names \$migrationRoot \$session\.ToArray\(\) \$migrationSeconds\n\s+\$session\.Clear\(\)/);
  assert.match(loop, /\n    \}\n    Invoke-MigrationSession \$psql \$names \$migrationRoot \$session\.ToArray\(\) \$migrationSeconds\n\s*$/, 'the batch after the last one');
});

test('schema-only bootstrap skips only fixture loading and preserves migrations and privilege probes', () => {
  assert.match(bootstrap, /Import-Module\s+Microsoft\.PowerShell\.Utility\s+-ErrorAction\s+Stop/);
  assert.match(bootstrap, /\[switch\]\$SkipFixtureLoad/);
  assert.match(
    bootstrap,
    /if\s*\(-not\s+\$SkipFixtureLoad\)\s*\{[\s\S]*?load-fixture-profile|if\s*\(-not\s+\$SkipFixtureLoad\)\s*\{[\s\S]*?\$Contract\.fixtureLoad\.script/,
  );
  assert.ok(bootstrap.indexOf('foreach ($migration in $Contract.migrations)') < bootstrap.indexOf('if (-not $SkipFixtureLoad)'));
  assert.ok(bootstrap.indexOf('$migratorProbeSql') < bootstrap.indexOf('if (-not $SkipFixtureLoad)'));
  assert.ok(bootstrap.indexOf('$appProbeSql') < bootstrap.indexOf('if (-not $SkipFixtureLoad)'));
  assert.ok(bootstrap.indexOf('$readonlyProbeSql') < bootstrap.indexOf('if (-not $SkipFixtureLoad)'));
  assert.match(
    bootstrap,
    /finally\s*\{\s*Clear-AdminAuthentication\s*\}[\s\S]*?\$env:PGPASSFILE\s*=\s*\$Contract\.pgpass\.path/,
  );
  assert.doesNotMatch(bootstrap, /1\s*\/\s*0/);
  assert.match(bootstrap, /raise exception 'migrator role attributes are overbroad'/);
  assert.match(bootstrap, /raise exception 'app privilege boundary is incomplete or overbroad'/);
  assert.match(bootstrap, /raise exception 'readonly privilege boundary is incomplete or overbroad'/);
  assert.match(bootstrap, /grant temporary on database[^;]+to album_haven_app/i);
  assert.match(bootstrap, /create temporary table ci_app_privilege_probe/i);
  assert.match(bootstrap, /create temporary table ci_readonly_privilege_probe/i);
  assert.match(bootstrap, /not has_database_privilege\(current_user,current_database\(\),'temporary'\)/i);
  assert.doesNotMatch(bootstrap, /AppendAllLines/);
  assert.match(bootstrap, /\[IO\.StreamWriter\]::new\([\s\S]*?\$GithubEnv[\s\S]*?\$true/);
});

test('Python CI copies the pristine contract database from the migrated one instead of migrating it again', () => {
  const job = jobSource('test_python');
  const pristine = job.slice(job.indexOf('- name: Provision pristine PostgreSQL'), job.indexOf('- name: Write Python foundation version manifest'));
  assert.ok(job.indexOf('-DatabaseSuffix "py_${{') < job.indexOf('- name: Provision pristine PostgreSQL'));
  assert.match(pristine, /-TemplateDatabaseSuffix\s+"py_\$\{\{\s*github\.run_id\s*\}\}_\$\{\{\s*github\.run_attempt\s*\}\}"/);
  assert.match(pristine, /-AppPrivilegeMode\s+Inherited/);

  const provision = bootstrap.slice(bootstrap.indexOf('function Invoke-Provision'), bootstrap.indexOf('function Invoke-Teardown'));
  assert.match(bootstrap, /\$AppPrivilegeMode -cne 'Inherited'[\s\S]*?throw 'Template database suffix is invalid\.'/);
  assert.match(provision, /create database \$\(\$names\.Database\) template \$\(\$template\.Database\)/);
  assert.match(provision, /reassign owned by \$\(\$template\.Roles\.migrator\) to \$\(\$names\.Roles\.migrator\); alter database \$\(\$template\.Database\) owner to \$\(\$template\.Roles\.migrator\)/);
  assert.match(provision, /alter default privileges for role/);
  assert.match(provision, /The template database does not carry this checkout''s migrations\./);
  // The probes still run on a copy, and the sequences they advance are put back afterwards.
  assert.ok(provision.indexOf('$restoreSequencesSql = ') < provision.indexOf('$names.Roles.migrator $names.Database $migratorProbeSql'));
  assert.ok(provision.indexOf('$readonlyProbeSql') < provision.lastIndexOf('$restoreSequencesSql'));
});

test('a CI Postgres names lock waits over 200 ms and statements over 500 ms, and its printed log keeps them', () => {
  const enable = bootstrap.slice(bootstrap.indexOf('function Enable-LockWaitLog'), bootstrap.indexOf('function Invoke-Provision'));
  assert.match(enable, /if \(-not \$onGithubActions\) \{ return \}/, 'never on a developer\'s server');
  for (const setting of ['log_lock_waits = on', "deadlock_timeout = '200ms'", 'log_checkpoints = on',
    "log_min_duration_statement = '500ms'", 'log_parameter_max_length = 0', 'log_parameter_max_length_on_error = 0']) assert.ok(enable.includes(setting), setting);
  assert.ok(enable.indexOf('alter system') < enable.indexOf('pg_reload_conf'));
  // A slow statement's plan: nothing is measured inside a statement, so no other statement runs slower for it.
  for (const setting of ["session_preload_libraries = 'auto_explain'", "auto_explain.log_min_duration = '250ms'",
    ...['log_analyze', 'log_timing', 'log_buffers', 'log_nested_statements'].map((name) => `auto_explain.${name} = off`),
    'auto_explain.log_parameter_max_length = 0']) assert.ok(enable.includes(setting), setting);
  assert.match(bootstrap, /WriteAllText\(\$StatePath[\s\S]*?Enable-LockWaitLog \$psql/);

  // The new roles' secrets are statement text, not parameters: that session logs none of its statements.
  const roleSql = bootstrap.slice(bootstrap.indexOf('$roleSql = @"'));
  assert.match(roleSql, /^\$roleSql = @"\r?\n--[^\n]*\nset log_min_duration_statement = -1;\r?\nbegin;/);

  const printer = fs.readFileSync(path.join(root, 'scripts/ci/write-postgres-server-log.ps1'), 'utf8');
  const pattern = new RegExp(/-Pattern '([^']+)'/u.exec(printer)[1], 'i');
  for (const line of [
    'LOG:  process 4120 still waiting for ShareLock on transaction 9120 after 211.402 ms',
    'DETAIL:  Process holding the lock: 5204. Wait queue: 4120.',
    'LOG:  process 4120 acquired ShareLock on transaction 9120 after 1362.118 ms',
    'LOG:  duration: 2140.310 ms  statement: COMMIT',
  ]) assert.match(line, pattern);
  assert.doesNotMatch('STATEMENT:  select private_path from library.cover_references', pattern);
});

const LOG_AT = '2026-01-02 03:04:05 UTC LOG:  ';
const onWindows = { skip: process.platform !== 'win32' && 'the printer runs on Windows runners only' };

function printServerLog(lines) {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'postgres-log-'));
  try {
    fs.mkdirSync(path.join(data, 'log'));
    fs.writeFileSync(path.join(data, 'log', 'server.log'), lines.join('\n'));
    const run = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
      path.join(root, 'scripts/ci/write-postgres-server-log.ps1'), '-DataDirectory', data], {
      encoding: 'utf8', env: { ...process.env, GITHUB_ACTIONS: 'true' }, timeout: 60000,
    });
    assert.equal(run.status, 0, run.stderr);
    return run.stdout;
  } finally {
    fs.rmSync(data, { recursive: true, force: true });
  }
}

test('the printed Postgres log shows a slow statement\'s plan whole, without the rest of its text, and cuts a very long one', onWindows, () => {
  const at = LOG_AT;
  const stdout = printServerLog([
    `${at}duration: 700.1 ms  plan:`,
    '\tQuery Text: /* named */',
    '\t    select second_line_of_the_text',
    '\tInsert on made_up  (cost=0.00..1.00 rows=1 width=4)',
    '\t  ->  Seq Scan on made_up_files  (cost=0.00..1.00 rows=1 width=4)',
    "\t        Filter: ((made_up_column = 'it''s value_one'::text) AND (other = 'value_two",
    "\t value_three'::text) AND (third = ANY ('{value_four}'::text[])))",
    `${at}duration: 700.1 ms  plan:`,
    "\tQuery Text: select 'value_five",
    "\t value_six', made_up_column",
    '\tSeq Scan on made_up_other  (cost=0.00..1.00 rows=1 width=4)',
    "\t  Filter: (made_up_column = 'value_seven'::text)",
    `${at}duration: 700.2 ms  execute <unnamed>: /* named */`,
    '\t    select second_line_of_the_text',
    `${at}checkpoint starting: time`,
    `${at}duration: 900.0 ms  plan:`,
    '\tQuery Text: select long_plan',
    ...Array.from({ length: 300 }, (_, n) => `\t  ->  Seq Scan on part_${n}  (cost=0.00..1.00 rows=1 width=4)`),
  ]);
  assert.match(stdout, /plan:\r?\n\s+Query Text: \/\* named \*\/\r?\n\s+Insert on made_up .*\r?\n\s+->  Seq Scan on made_up_files .*\r?\n\s+Filter: \(\(made_up_column/u);
  assert.match(stdout, /made_up_column = '\?'::text\) AND \(other = '\?'::text\) AND \(third = ANY \('\?'::text\[\]\)/u);
  assert.match(stdout, /Query Text: select '\?'\r?\n\s+Seq Scan on made_up_other .*\r?\n\s+Filter: \(made_up_column = '\?'::text\)/u);
  assert.doesNotMatch(stdout, /value_/u);
  assert.doesNotMatch(stdout, /second_line_of_the_text/u);
  assert.match(stdout, /execute <unnamed>: \/\* named \*\//u);
  assert.match(stdout, /checkpoint starting/u);
  assert.match(stdout, /part_0 /u);
  assert.doesNotMatch(stdout, /part_299 /u);
  assert.match(stdout, /\[plan cut at 4000 characters\]/u);
  assert.ok(stdout.length < 7000, String(stdout.length));
});

const MARK = '/* media-write-grant */';
const planOf = (ms, text, nodes = ['Result']) => [`${LOG_AT}duration: ${ms} ms  plan:`, ...text.map((line) => `\t${line}`),
  ...nodes.map((node) => `\t${node}  (cost=0.00..1.00 rows=1 width=4)`)];

test('a printed plan is named by its statement\'s first line that is not blank, without its values', onWindows, () => {
  const stdout = printServerLog([
    ...planOf('300.0', ['Query Text: ', '', "            select 'value_one", " value_two' from made_up"]),
    ...planOf('300.0', ['Query Text: ', "  select 'value_three'", '  from second_line_of_the_text']),
  ]);
  assert.match(stdout, /Query Text: select '\?'\r?\n\s+Result .*\r?\n.*plan:\r?\n\s+Query Text: select '\?'\r?\n\s+Result /u);
  assert.doesNotMatch(stdout, /value_|made_up|second_line/u);
});

test('a reservation\'s plan is printed whole however early it ran, and the log says how many others it leaves out', onWindows, () => {
  const parts = Array.from({ length: 300 }, (_, n) => `Seq Scan on part_${n}`);
  const stdout = printServerLog([
    ...planOf('403.5', [`Query Text: ${MARK} /* made_up words */`, ' with requested as ('], [...parts, "Filter: (key = 'value_one'::text)"]),
    ...Array.from({ length: 43 }, (_, n) => planOf('300.0', [`Query Text: select other_${n}_`, ` ${MARK}`])).flat(),
  ]);
  assert.match(stdout, /Query Text: \/\* media-write-grant \*\/ \/\* made_up words \*\//u);
  assert.match(stdout, /part_299 .*\r?\n\s+Filter: \(key = '\?'::text\)/u);
  assert.doesNotMatch(stdout, /plan cut|value_|other_2_/u);
  assert.match(stdout, /\[3 earlier plans left out\]/u);
  assert.ok(stdout.includes('other_3_') && stdout.includes('other_42_'));

  const module = fs.readFileSync(path.join(root, 'music_app/services/media_write_reservations.py'), 'utf8');
  assert.ok(module.includes(`GRANT_STATEMENT_MARK = "${MARK}"`), 'the app\'s own mark');
});

test('of more than 40 reservation plans the slowest 40 are printed, in the order they ran', onWindows, () => {
  const stdout = printServerLog(Array.from({ length: 42 }, (_, n) => (
    planOf(n === 0 ? '1000.5' : `${900 - n}.0`, [`Query Text: ${MARK} /* call_${n}_ */`]))).flat());
  assert.match(stdout, /\[2 faster reservation plans left out\]/u);
  assert.deepEqual([...stdout.matchAll(/call_(\d+)_/gu)].map((match) => Number(match[1])), Array.from({ length: 40 }, (_, n) => n));
});
