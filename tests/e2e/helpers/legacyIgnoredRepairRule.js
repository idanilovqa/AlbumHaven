import { execFile } from 'node:child_process';
import { Buffer } from 'node:buffer';
import { promisify } from 'node:util';

import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';

const execFileAsyncDefault = promisify(execFile);

// A rule saved before track references, for a file the library has since lost: no reference was ever named for
// its path. It is written as such a rule was (a stored repair key, no label), through the isolated setup role.
export async function runSetupSql(sql, { env = process.env, execFileAsync = execFileAsyncDefault, platform = process.platform } = {}) {
  const databaseUrl = String(env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim();
  if (!databaseUrl) {
    throw new Error('ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL is required to stage a legacy rule.');
  }
  const { databaseTarget, password } = resolveIsolatedE2ESetupConnection(databaseUrl);
  const childEnv = { ...env, PGCLIENTENCODING: 'UTF8' };
  delete childEnv.PGDATABASE;
  if (password) childEnv.PGPASSWORD = password;
  const args = ['--no-psqlrc', '--quiet', '--tuples-only', '--no-align', `--dbname=${databaseTarget}`,
    '--set=ON_ERROR_STOP=1', `--command=${sql}`];
  const commands = resolvePsqlCommands(childEnv, platform);
  for (let index = 0; index < commands.length; index += 1) {
    try {
      return await execFileAsync(commands[index], args, { encoding: 'utf8', env: childEnv, windowsHide: true });
    } catch (error) {
      if (error?.code !== 'ENOENT' || index === commands.length - 1) throw error;
    }
  }
  throw new Error('No PostgreSQL client command was available.');
}

// The key travels as base64, so no character of a path reaches the SQL text.
const keyLiteral = (repairKey) => `convert_from(decode('${Buffer.from(String(repairKey), 'utf8').toString('base64')}', 'base64'), 'UTF8')`;

export async function stageLegacyIgnoredRepairRule(repairKey, options) {
  await runSetupSql(`insert into library.ignored_repairs (library_id, repair_key)
    select id, ${keyLiteral(repairKey)} from library.libraries where name = 'Local Library' and library_kind = 'local'`, options);
}

export async function removeLegacyIgnoredRepairRule(repairKey, options) {
  await runSetupSql(`delete from library.ignored_repairs where repair_key = ${keyLiteral(repairKey)}`, options);
}
