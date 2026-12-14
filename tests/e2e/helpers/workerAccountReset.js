// Puts the worker account's rows in the tables a case declares (test-data-matrix.json
// workerAccountReset) back exactly as the case found them (P9-CI-033 fix d). The capture and the
// restore run in tests/e2e/support/worker_account_reset.py, which names the tables a reset may hold
// and why the others are left out.
//
// Exact only while one test at a time uses the account: it refuses to run with more than one worker,
// or while another reset is open in this process. Raising functional workers above one means
// revisiting this reset first.
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');

const RESET_PATH = fileURLToPath(new URL('../support/worker_account_reset.py', import.meta.url));
const MATRIX_PATH = fileURLToPath(new URL('../../ci/test-data-matrix.json', import.meta.url));
const AREA_TAGS = /(?:\s+@area:[a-z-]+)+$/u;

let declared = null;
let open = null;

// Each declaring case's tables, by case title, read once per worker.
export function declaredWorkerAccountResets() {
  if (!declared) {
    declared = new Map();
    for (const row of JSON.parse(fs.readFileSync(MATRIX_PATH, 'utf8'))) {
      if (row.workerAccountReset?.length) declared.set(row.case, row.workerAccountReset);
    }
  }
  return declared;
}

export function workerAccountResetTables(title, resets = declaredWorkerAccountResets()) {
  return resets.get(String(title).replace(AREA_TAGS, '')) || [];
}

// The capture is the child's output text, passed back unchanged: parsing it here would re-encode its
// values (a jsonb 1.50 would come back as 1.5).
function runReset(mode, args, input, env) {
  const result = spawnSync(resolvePlaywrightPython(env), [RESET_PATH, `--mode=${mode}`, ...args], {
    encoding: 'utf8', env, input, windowsHide: true,
  });
  if (result.error || result.status !== 0) {
    throw new Error(`Worker-account ${mode} failed: ${String(result.stderr || result.error?.message || '').trim()}`);
  }
  return mode === 'capture' ? result.stdout : JSON.parse(result.stdout);
}

// Captures the declared tables, or returns null when the case declares none.
export function openWorkerAccountReset(testInfo, { env = process.env, run = runReset, resets } = {}) {
  const tables = workerAccountResetTables(testInfo.title, resets);
  if (!tables.length) return null;
  if (testInfo.config.workers !== 1) {
    throw new Error(`Worker-account reset needs one worker; this run has ${testInfo.config.workers}.`);
  }
  if (open) throw new Error(`Worker-account reset is already open for "${open}".`);
  const captureStartedAt = performance.now();
  const snapshot = run('capture', tables.map((table) => `--table=${table}`), undefined, env);
  const captureMs = Math.round(performance.now() - captureStartedAt);
  open = testInfo.title;
  return {
    // What the restore put back, and what capture and restore cost, for the job log.
    restore() {
      const restoreStartedAt = performance.now();
      try {
        const restored = run('restore', [], snapshot, env);
        return { case: testInfo.title, captureMs, restoreMs: Math.round(performance.now() - restoreStartedAt), restored };
      } finally {
        open = null;
      }
    },
  };
}
