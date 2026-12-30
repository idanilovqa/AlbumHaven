import { spawn } from 'node:child_process';

import { expect } from '@playwright/test';

import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePreferredPsqlCommand } from './postgresClientCommand.js';

const READY_MARKER = 'ALBUM_HAVEN_STRUCTURAL_SAVE_GATE_READY';
const PREPARED_MARKER = 'ALBUM_HAVEN_STRUCTURAL_SAVE_GATE_PREPARED';
const REACHED_MARKER = 'ALBUM_HAVEN_STRUCTURAL_SAVE_GATE_REACHED';
const COMMITTED_AT = 'ALBUM_HAVEN_STRUCTURAL_SAVE_GATE_COMMITTED_AT';
const EXIT_TIMEOUT_MS = 15000;
const REACHED_TIMEOUT_MS = 10000;
const TERMINATION_TIMEOUT_MS = 5000;

function resolvePsqlConnection(environment) {
  const databaseUrl = String(
    environment.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '',
  ).trim();
  if (!databaseUrl) {
    throw new Error(
      'ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL is required to gate structural saves.',
    );
  }

  return resolveIsolatedE2ESetupConnection(databaseUrl);
}

function waitWithTimeout(promise, timeoutMs, message) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(message)), timeoutMs);
    }),
  ]).finally(() => clearTimeout(timer));
}

function childIsRunning(child) {
  return child.exitCode === null && child.signalCode === null;
}

function createExitPromise(child, output) {
  return new Promise((resolve, reject) => {
    child.once('error', reject);
    child.stdin.once('error', (error) => { output.stdinError = error; });
    child.once('exit', (code, signal) => {
      resolve({
        code,
        signal,
        stdout: output.stdout,
        stderr: output.stderr,
        stdinError: output.stdinError,
      });
    });
  });
}

async function terminateAndVerifyExit(child, exitPromise, operation) {
  if (childIsRunning(child) && !child.kill() && childIsRunning(child)) {
    throw new Error(`Structural save gate could not terminate after ${operation}.`);
  }
  return waitWithTimeout(
    exitPromise,
    TERMINATION_TIMEOUT_MS,
    `Structural save gate did not exit after termination during ${operation}.`,
  );
}

function waitForReady(child, output, marker = READY_MARKER) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (error = null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      child.stdout.off('data', onStdout);
      child.off('exit', onExit);
      child.off('error', onError);
      if (error) reject(error);
      else resolve();
    };
    const onStdout = () => {
      if (output.stdout.includes(marker)) finish();
    };
    const onExit = (code, signal) => finish(new Error(
      `Structural save gate exited before readiness (code=${code}, signal=${signal}). `
      + `stderr: ${output.stderr}`,
    ));
    const onError = (error) => finish(error);
    const timer = setTimeout(() => finish(new Error(
      `Timed out waiting for the structural save gate. stderr: ${output.stderr}`,
    )), EXIT_TIMEOUT_MS);

    child.stdout.on('data', onStdout);
    child.once('exit', onExit);
    child.once('error', onError);
  });
}

async function waitForCleanExit(child, exitPromise, operation) {
  let result;
  try {
    result = await waitWithTimeout(
      exitPromise,
      EXIT_TIMEOUT_MS,
      `Timed out waiting for the structural save gate to ${operation}.`,
    );
  } catch (error) {
    try {
      await terminateAndVerifyExit(child, exitPromise, operation);
    } catch (terminationError) {
      throw new AggregateError(
        [error, terminationError],
        `Structural save gate failed during ${operation} and cleanup.`,
      );
    }
    throw error;
  }
  if (result.code !== 0) {
    throw new Error(
      `Structural save gate failed to ${operation} `
      + `(code=${result.code}, signal=${result.signal}). stderr: ${result.stderr}`,
    );
  }
  if (result.stdinError) {
    throw new Error(
      `Structural save gate stdin failed during ${operation}: ${result.stdinError.message}`,
    );
  }
  if (childIsRunning(child)) {
    throw new Error('Structural save gate child did not exit cleanly.');
  }
}

// A save records its intent before it writes any file, so held here, none has been written. Before that it reads
// its files: a test that renames or replaces one of them first awaits reached(), when the save waits for this lock.
export function holdSaveBeforeMediaWrite(options = {}) {
  return holdStructuralSavePersistence({
    ...options,
    lockSql: 'LOCK TABLE library.tag_edit_intents IN SHARE MODE;',
    reachedSql: `DO $$
      DECLARE give_up timestamptz := clock_timestamp() + interval '${REACHED_TIMEOUT_MS} milliseconds';
      BEGIN
        WHILE NOT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND locktype = 'relation'
          AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND relation = 'library.tag_edit_intents'::regclass) LOOP
          IF clock_timestamp() > give_up THEN RAISE EXCEPTION 'No save reached this gate.'; END IF;
          PERFORM pg_sleep(0.02);
        END LOOP;
      END $$;`,
  });
}

// The lock a scan's or startup build's publication takes while it writes: held, a running scan stays running.
export function holdInventoryPublication(options = {}) {
  return holdStructuralSavePersistence({
    ...options, lockSql: "SELECT pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));",
  });
}

// The fold decision reads the separate releases; nothing else that draws a card waits for them.
export function holdFoldDecision(options = {}) {
  return holdStructuralSavePersistence({
    ...options, lockSql: 'LOCK TABLE library.separate_releases IN ACCESS EXCLUSIVE MODE;',
  });
}

// Another writer commits while the decision is being made, so its answer is outdated. The writer's change is made
// by prepare(), inside the open transaction and before the test starts its clock, so release() is only the COMMIT
// on a connection already open; it answers with Postgres's clock right after the commit, for failure messages.
export function holdFoldDecisionThenOutdateIt(options = {}) {
  return holdStructuralSavePersistence({
    ...options,
    lockSql: 'LOCK TABLE library.separate_releases IN ACCESS EXCLUSIVE MODE;',
    prepareSql: `UPDATE library.libraries SET metadata = metadata || jsonb_build_object('inventory_mutation_revision',
      coalesce(nullif(metadata ->> 'inventory_mutation_revision', '')::bigint, 0) + 1)
      WHERE name = 'Local Library' AND library_kind = 'local';`,
    releaseSql: `COMMIT;\nSELECT '${COMMITTED_AT} ' || to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"');`,
  });
}

export async function holdStructuralSavePersistence({
  lockSql = 'LOCK TABLE library.local_albums IN SHARE MODE;',
  prepareSql = null,
  reachedSql = null,
  releaseSql = 'COMMIT;',
  env = process.env,
  platform = process.platform,
  spawnProcess = spawn,
} = {}) {
  const { databaseTarget, password } = resolvePsqlConnection(env);
  const childEnv = { ...env, PGCLIENTENCODING: 'UTF8' };
  delete childEnv.PGDATABASE;
  if (password) childEnv.PGPASSWORD = password;

  const command = resolvePreferredPsqlCommand(env, platform);
  const child = spawnProcess(command, [
    '--no-psqlrc',
    '--quiet',
    `--dbname=${databaseTarget}`,
    '--set=ON_ERROR_STOP=1',
  ], {
    env: childEnv,
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true,
  });
  const output = { stdout: '', stderr: '', stdinError: null };
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output.stdout += chunk; });
  child.stderr.on('data', (chunk) => { output.stderr += chunk; });
  const exitPromise = createExitPromise(child, output);

  child.stdin.write(
    `BEGIN;\n${lockSql}\n\\echo ${READY_MARKER}\n`,
  );
  try {
    await waitForReady(child, output);
  } catch (error) {
    try {
      await terminateAndVerifyExit(child, exitPromise, 'readiness');
    } catch (terminationError) {
      throw new AggregateError(
        [error, terminationError],
        'Structural save gate failed readiness and cleanup.',
      );
    }
    throw error;
  }

  let closed = false;
  const close = async (sql, operation) => {
    if (closed) return;
    closed = true;
    if (childIsRunning(child)) child.stdin.end(`${sql}\n\\quit\n`);
    await waitForCleanExit(child, exitPromise, operation);
  };

  return {
    // Runs prepareSql in the held transaction and returns once Postgres has run it.
    async prepare() {
      if (!prepareSql || closed) throw new Error('This structural save gate has nothing to prepare.');
      child.stdin.write(`${prepareSql}\n\\echo ${PREPARED_MARKER}\n`);
      await waitForReady(child, output, PREPARED_MARKER);
    },
    // Returns once a save waits at this gate.
    async reached() {
      if (!reachedSql || closed) throw new Error('This structural save gate cannot tell who waits at it.');
      child.stdin.write(`${reachedSql}\n\\echo ${REACHED_MARKER}\n`);
      await waitForReady(child, output, REACHED_MARKER);
    },
    async release() {
      await close(releaseSql, 'release');
      const committedAt = new RegExp(`${COMMITTED_AT} (\\S+)`, 'u').exec(output.stdout);
      return { committedAt: committedAt ? committedAt[1] : null };
    },
    async dispose() {
      await close('ROLLBACK;', 'dispose');
    },
  };
}

export async function waitForProductionSaveTaskCompletion(
  request,
  taskId,
  { timeout = 60000 } = {},
) {
  const normalizedTaskId = String(taskId || '').trim();
  if (!normalizedTaskId) throw new Error('A production save-task id is required.');
  let completedTask = null;
  await expect.poll(async () => {
    const response = await request.get(
      `/utilities/save-task/${encodeURIComponent(normalizedTaskId)}`,
      { headers: { Accept: 'application/json' } },
    );
    const payload = await response.json().catch(() => ({}));
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Production save-task probe failed with HTTP ${response.status()}: `
        + JSON.stringify(payload),
      );
    }
    if (String(payload.id || '').trim() !== normalizedTaskId) {
      throw new Error(`Production save-task probe returned the wrong task: ${payload.id}.`);
    }
    if (payload.status === 'failed') {
      throw new Error(payload.error || `Save task ${normalizedTaskId} failed.`);
    }
    if (payload.status === 'completed') completedTask = payload;
    return payload.status;
  }, {
    message: `Expected save task ${normalizedTaskId} to complete after releasing persistence.`,
    timeout,
    intervals: [100, 250, 500, 750],
  }).toBe('completed');
  return completedTask;
}
