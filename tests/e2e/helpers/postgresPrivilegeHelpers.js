import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';

const execFileAsyncDefault = promisify(execFile);
const ALLOWED_DELETE_RELATIONS = new Set([
  'library.ignored_repairs',
  'library.ignored_versions',
  'library.manual_versions',
]);
const ALLOWED_INSERT_RELATIONS = new Set([
  'library.ignored_repairs',
  // U6.3a: start-up readiness fails to publish the relation index (FTC-RELATIONS-RETRY-001).
  'library.local_relation_projection_entries',
]);

function normalizeAllowedRelations(tableNames, allowedRelations, privilege) {
  if (!Array.isArray(tableNames) || tableNames.length < 1) {
    throw new Error('At least one Postgres relation is required.');
  }
  const normalized = [...new Set(
    tableNames.map((tableName) => String(tableName || '').trim()),
  )];
  for (const tableName of normalized) {
    if (!allowedRelations.has(tableName)) {
      throw new Error(
        `Postgres ${privilege} privilege fault injection rejects ${tableName || '(empty relation)'}.`,
      );
    }
  }
  return normalized.sort();
}

async function executePsql({
  args,
  env,
  execFileAsync,
  platform,
}) {
  const commands = resolvePsqlCommands(env, platform);
  for (let index = 0; index < commands.length; index += 1) {
    try {
      return await execFileAsync(commands[index], args, {
        encoding: 'utf8',
        env,
        windowsHide: true,
      });
    } catch (error) {
      const canTryFallback = error?.code === 'ENOENT' && index < commands.length - 1;
      if (!canTryFallback) throw error;
    }
  }
  throw new Error('No PostgreSQL client command was available.');
}

function psqlEnvironment(env, password, platform) {
  const childEnv = {
    ...env,
    PGCLIENTENCODING: 'UTF8',
  };
  delete childEnv.PGDATABASE;
  if (password) childEnv.PGPASSWORD = password;
  return childEnv;
}

function privilegeQuery(tableNames, privilege, runtimeRoleName) {
  const values = tableNames.map((tableName) => `('${tableName}')`).join(', ');
  return [
    "select requested.relation_name || '|' ||",
    `  has_table_privilege('${runtimeRoleName}', requested.relation_name, '${privilege}')::text`,
    `from (values ${values}) as requested(relation_name)`,
    'order by requested.relation_name',
  ].join(' ');
}

function parseGrantedRelations(stdout, requestedRelations) {
  const requested = new Set(requestedRelations);
  const granted = [];
  for (const rawLine of String(stdout || '').split(/\r?\n/u)) {
    const line = rawLine.trim();
    if (!line) continue;
    const [relationName, value, ...extra] = line.split('|');
    if (
      extra.length
      || !requested.has(relationName)
      || !['true', 'false', 't', 'f'].includes(value)
    ) {
      throw new Error(`Unexpected Postgres privilege probe output: ${line}`);
    }
    if (value === 'true' || value === 't') granted.push(relationName);
  }
  if (granted.length > requestedRelations.length) {
    throw new Error('Postgres privilege probe returned duplicate relations.');
  }
  return [...new Set(granted)].sort();
}

async function temporarilyRevokeRuntimePrivileges(
  tableNames,
  privilege,
  allowedRelations,
  {
    env = process.env,
    execFileAsync = execFileAsyncDefault,
    platform = process.platform,
  } = {},
) {
  const databaseUrl = String(
    env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '',
  ).trim();
  if (!databaseUrl) {
    throw new Error(
      'ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL is required for Postgres privilege fault injection.',
    );
  }
  const relations = normalizeAllowedRelations(tableNames, allowedRelations, privilege);
  const {
    databaseTarget,
    password,
    privilegeRoleName,
    runtimeRoleName,
  } = resolveIsolatedE2ESetupConnection(databaseUrl);
  const childEnv = psqlEnvironment(env, password, platform);
  const baseArgs = [
    '--no-psqlrc',
    '--quiet',
    '--tuples-only',
    '--no-align',
    `--dbname=${databaseTarget}`,
    '--set=ON_ERROR_STOP=1',
  ];
  const { stdout } = await executePsql({
    args: [...baseArgs, `--command=${privilegeQuery(relations, privilege, privilegeRoleName)}`],
    env: childEnv,
    execFileAsync,
    platform,
  });
  const revokedRelations = parseGrantedRelations(stdout, relations);
  if (revokedRelations.length !== relations.length) {
    const granted = new Set(revokedRelations);
    const missing = relations.filter((relation) => !granted.has(relation));
    throw new Error(
      `Expected ${runtimeRoleName} to have ${privilege} on every requested relation; missing ${missing.join(', ')}.`,
    );
  }
  if (revokedRelations.length) {
    await executePsql({
      args: [
        ...baseArgs,
        `--command=revoke ${privilege.toLowerCase()} on table ${revokedRelations.join(', ')} from ${privilegeRoleName}`,
      ],
      env: childEnv,
      execFileAsync,
      platform,
    });
  }

  let restored = false;
  return {
    async restore() {
      if (restored) return;
      if (revokedRelations.length) {
        await executePsql({
          args: [
            ...baseArgs,
            `--command=grant ${privilege.toLowerCase()} on table ${revokedRelations.join(', ')} to ${privilegeRoleName}`,
          ],
          env: childEnv,
          execFileAsync,
          platform,
        });
      }
      restored = true;
    },
  };
}

export async function temporarilyRevokeRuntimeDeletePrivileges(tableNames, options = {}) {
  return temporarilyRevokeRuntimePrivileges(
    tableNames,
    'DELETE',
    ALLOWED_DELETE_RELATIONS,
    options,
  );
}

export async function temporarilyRevokeRuntimeInsertPrivileges(tableNames, options = {}) {
  return temporarilyRevokeRuntimePrivileges(
    tableNames,
    'INSERT',
    ALLOWED_INSERT_RELATIONS,
    options,
  );
}

function scanPublicationConnection(env) {
  const setupUrl = env.ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL;
  const connection = resolveIsolatedE2ESetupConnection(setupUrl);
  let runtime;
  try {
    runtime = new URL(env.ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL);
  } catch {
    throw new Error('Scan publication fault requires an exact isolated runtime identity.');
  }
  const setup = new URL(connection.databaseTarget);
  if (!connection.databaseName.startsWith('album_haven_ci_')
    || runtime.protocol !== setup.protocol || runtime.hostname !== setup.hostname
    || runtime.port !== setup.port || runtime.pathname !== setup.pathname
    || decodeURIComponent(runtime.username) !== connection.runtimeRoleName
    || runtime.search || runtime.hash) {
    throw new Error('Scan publication fault requires an exact isolated setup/runtime identity.');
  }
  return { connection, setupUrl };
}

async function runScanSetupSql(sql, { connection, options }) {
  const env = options.env || process.env;
  const platform = options.platform || process.platform;
  const { stdout } = await executePsql({
    args: ['--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
      `--dbname=${connection.databaseTarget}`, '--set=ON_ERROR_STOP=1', `--command=${sql}`],
    env: psqlEnvironment(env, connection.password, platform),
    execFileAsync: options.execFileAsync || execFileAsyncDefault,
    platform,
  });
  return String(stdout).trim();
}

// A scan sends only the songs whose stored row differs, so a refused write needs one that does. The stored size of
// one song is changed instead of its file: the folder watcher would notice the file and could store it first.
export async function makeOneStoredSongDiffer(options = {}) {
  const { connection } = scanPublicationConnection(options.env || process.env);
  const changed = await runScanSetupSql(
    'update library.local_track_files set file_size_bytes = file_size_bytes + 1 where id = '
      + '(select min(id) from library.local_track_files where file_size_bytes is not null) '
      + "returning id || '|' || file_size_bytes || '|' || private_path",
    { connection, options },
  );
  const [, id, size, filePath] = /^(\d+)\|(\d+)\|([^\r\n]+)$/u.exec(changed) || [];
  if (!id) throw new Error('Expected exactly one stored song with a size to change.');
  return {
    filePath,
    changedSize: Number(size),
    readStoredSize: async () => Number(await runScanSetupSql(
      `select file_size_bytes from library.local_track_files where id = ${id}`, { connection, options },
    )),
  };
}

export async function withScanPublicationPrivilegeFailure(run, options = {}) {
  const env = options.env || process.env;
  const { connection, setupUrl } = scanPublicationConnection(env);
  if (typeof run !== 'function') throw new Error('Scan publication fault requires a scenario to run.');
  const relations = ['library.local_track_files'];
  const guard = await temporarilyRevokeRuntimePrivileges(relations, 'INSERT', new Set(relations), {
    ...options,
    env: { ...env, ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL: setupUrl },
  });
  const failures = [];
  let result;
  try {
    const probe = await runScanSetupSql(
      privilegeQuery(relations, 'INSERT', connection.runtimeRoleName), { connection, options },
    );
    if (!['library.local_track_files|f', 'library.local_track_files|false'].includes(probe)) {
      throw new Error('Scan publication INSERT privilege was not effectively revoked.');
    }
    result = await run();
  } catch (error) {
    failures.push(error);
  } finally {
    try { await guard.restore(); } catch (error) { failures.push(error); }
  }
  if (failures.length > 1) throw new AggregateError(failures, 'Scan failure scenario and privilege restoration failed.');
  if (failures.length) throw failures[0];
  return result;
}

// 6.5 (11-24), deadlock part 3: the database refuses to save one Problem Exclusion rule. A trigger with a name
// unique to this run raises for rules whose key contains `keyFragment`, only on the isolated E2E database
// (resolveIsolatedE2ESetupConnection refuses any other). It is dropped when `run` ends, failed or not, and
// the drop is checked.
export async function withRefusedIgnoredRepairWrite(keyFragment, run, {
  env = process.env,
  execFileAsync = execFileAsyncDefault,
  platform = process.platform,
} = {}) {
  const fragment = String(keyFragment || '').trim();
  if (!fragment) throw new Error('A rule key fragment is required to refuse its write.');
  const databaseUrl = String(env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim();
  if (!databaseUrl) {
    throw new Error('ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL is required to refuse a rule write.');
  }
  const { databaseTarget, password } = resolveIsolatedE2ESetupConnection(databaseUrl);
  const childEnv = psqlEnvironment(env, password, platform);
  const baseArgs = ['--no-psqlrc', '--quiet', '--tuples-only', '--no-align', `--dbname=${databaseTarget}`, '--set=ON_ERROR_STOP=1'];
  const psql = (command) => executePsql({ args: [...baseArgs, `--command=${command}`], env: childEnv, execFileAsync, platform });
  const name = `e2e_refuse_ignore_${process.pid}_${Date.now()}_${Math.floor(Math.random() * 1e6)}`;
  const literal = `'${fragment.replaceAll("'", "''")}'`;
  await psql([
    `create function library.${name}() returns trigger language plpgsql as $refuse$`,
    `begin if position(lower(${literal}) in lower(new.repair_key)) > 0 then`,
    "raise exception 'E2E: the database refuses this rule'; end if; return new; end $refuse$;",
    `create trigger ${name} before insert or update on library.ignored_repairs`,
    `for each row execute function library.${name}();`,
  ].join(' '));
  try {
    return await run();
  } finally {
    await psql(`drop trigger if exists ${name} on library.ignored_repairs; drop function if exists library.${name}();`);
    const { stdout } = await psql(`select count(*) from pg_catalog.pg_trigger where tgname = '${name}'`);
    if (String(stdout || '').trim() !== '0') {
      throw new Error(`The E2E rule-refusing trigger ${name} is still on library.ignored_repairs.`);
    }
  }
}
