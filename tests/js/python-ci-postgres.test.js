const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '..', '..');
const workflow = fs.readFileSync(path.join(root, '.github', 'workflows', 'pr-gates.yml'), 'utf8');
const bootstrap = fs.readFileSync(
  path.join(root, 'scripts', 'ci', 'bootstrap-windows-postgres.ps1'),
  'utf8',
);

function jobSource(jobName, nextJobName) {
  const start = workflow.indexOf(`  ${jobName}:`);
  const end = workflow.indexOf(`\n  ${nextJobName}:`, start);
  assert.notEqual(start, -1, `${jobName} job must exist`);
  assert.notEqual(end, -1, `${nextJobName} job must follow ${jobName}`);
  return workflow.slice(start, end);
}

test('Python CI provisions and tears down an exact disposable PostgreSQL 17 database', () => {
  const job = jobSource('test_python', 'e2e_production_parity');
  assert.match(job, /runs-on:\s*windows-2025/);
  assert.match(job, /needs:\s*[\s\S]*?- review_scope[\s\S]*?- review_prerequisites[\s\S]*?- pr_agent_review[\s\S]*?- codex_review/);
  assert.match(job, /if:\s*\$\{\{[^\r\n]*!cancelled\(\) && needs\.review_prerequisites\.result == 'success'[^\r\n]*run_python == 'true'[^\r\n]*github\.event\.pull_request\.head\.repo\.full_name == github\.repository[^\r\n]*\}\}/);
  assert.doesNotMatch(job, /ALBUM_HAVEN_FIXTURES_TOKEN/);
  assert.match(job, /-Mode\s+Provision/);
  assert.match(job, /-Mode\s+Teardown/);
  assert.equal((job.match(/album-haven-python-postgres\.state\.json/g) || []).length, 2);
  assert.match(job, /-DatabaseSuffix\s+["']py_\$\{\{\s*github\.run_id\s*\}\}_\$\{\{\s*github\.run_attempt\s*\}\}["']/);
  assert.match(job, /-ExpectedMajorVersion\s+17/);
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
  const job = jobSource('test_python', 'e2e_production_parity');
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
