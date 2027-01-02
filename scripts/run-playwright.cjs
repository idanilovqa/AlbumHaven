const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const http = require('node:http');
const { randomBytes } = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');
const { PROCESS_CLEANUP_FAILURE_EXIT_CODE } = require('./playwright-exit-codes.cjs');
const { markInvocation, markProcessStart } = require('./ci/invocation-marks.cjs');
const { resolveRuntimeFlags } = require('./playwright-runtime-flags.cjs');
const { assertNoStructuredStoreFiles } = require('./playwright-data-dir-check.cjs');
const { isProblematicIndexReady } = require('./problematic-index-readiness.cjs');
const {
  DEFAULT_PLAYWRIGHT_PYTHON,
  resolvePlaywrightPython,
} = require('./playwright-python.cjs');
const {
  assertProviderWriteSafeEnv,
  buildAndAssertProviderWriteSafeEnv,
} = require('./playwright-provider-safety.cjs');
const {
  assertManagedRealDataDatabaseEnv,
  assertManagedSyntheticLargeFixtureEnv,
} = require('./playwright-real-data-safety.cjs');
const {
  PLAYWRIGHT_PERFORMANCE_REPORTER_FLUSH_MARKER,
} = require('./playwright-performance-constants.cjs');
const {
  FINAL_RESULT_MARKER: PLAYWRIGHT_FINAL_RESULT_MARKER,
  FINAL_RESULT_NONCE_ENV: PLAYWRIGHT_FINAL_RESULT_NONCE_ENV,
} = require('./playwright-final-result-reporter.cjs');
const {
  _private: terminalSummary,
} = require('./playwright-terminal-summary.cjs');

const runtimeFlags = resolveRuntimeFlags();
const playwrightCliPath = path.join(__dirname, '..', 'node_modules', 'playwright', 'cli.js');
const playwrightFinalResultControlPath = path.join(
  __dirname,
  'playwright-final-result-control.cjs',
);
const repoRoot = path.join(__dirname, '..');
const DEFAULT_PLAYWRIGHT_BROWSERS_PATH = path.join(
  repoRoot,
  'node_modules',
  '.cache',
  'ms-playwright',
);

function resolvePlaywrightBrowsersPath(environment = {}, options = {}) {
  const explicitBrowsersPath = environment.PLAYWRIGHT_BROWSERS_PATH;
  if (
    explicitBrowsersPath !== undefined
    && explicitBrowsersPath !== null
    && String(explicitBrowsersPath).trim()
  ) {
    return String(explicitBrowsersPath);
  }

  const defaultBrowsersPath = options.defaultBrowsersPath
    || DEFAULT_PLAYWRIGHT_BROWSERS_PATH;
  const existsSyncFn = options.existsSyncFn || fs.existsSync;
  return existsSyncFn(defaultBrowsersPath) ? defaultBrowsersPath : undefined;
}

const ISOLATED_E2E_TEMP_PREFIX = 'album-haven-e2e-';
const ISOLATED_E2E_TEMP_LEASE = '.album-haven-run-lease.json';
const REAL_APP_DATA_ROOT = path.join(repoRoot, '.tmp', 'playwright-real-appdata');
const DEFAULT_RUN_TIMEOUT_MS = 3000000;
const PLAYWRIGHT_COMPLETION_GRACE_MS = 15000;
const PLAYWRIGHT_FINALIZATION_GRACE_MS = 45000;
const PLAYWRIGHT_TERMINAL_COLLECTION_FAILURE_GRACE_MS = 1000;
// Normal tests-complete to run-final gaps are about 0.5 s; this check runs only when the child is still open.
const CRASHPAD_ORPHAN_RELEASE_DELAY_MS = 5000;
const MANAGED_REAL_APP_COMPLETION_GRACE_MS = 30000;
const MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS = 15000;
const RECLAIMED_PROCESS_EXIT_TIMEOUT_MS = 15000;
const PROCESS_TREE_STOP_TIMEOUT_MS = 15000;
const WINDOWS_PROCESS_TREE_MAX_DEPTH = 32;
const WINDOWS_PROCESS_TREE_MAX_PROCESSES = 256;
// Never stopped by any process-tree walk, whatever its links say: Windows' own session, service and
// security processes, and the service hosts under them (run 50511889567).
const PROTECTED_PROCESS_IMAGES = new Set(['smss', 'csrss', 'wininit', 'winlogon', 'services', 'lsass', 'svchost']);
const ISOLATED_LIBRARY_CLEANUP_TIMEOUT_MS = 135000;
const DEFAULT_FAKE_E2E_SETUP_DATABASE_URL = 'postgresql://album_haven_migrator@localhost:5432/album_haven_fake_e2e';
const DEFAULT_FAKE_E2E_RUNTIME_DATABASE_URL = 'postgresql://album_haven_app@localhost:5432/album_haven_fake_e2e';
const ISOLATED_LIBRARY_APP_PATH = path.join(repoRoot, 'tests', 'e2e', 'support', 'isolatedLibraryApp.py');
const SCAN_PERFORMANCE_APP_PATH = path.join(repoRoot, 'tests', 'e2e', 'support', 'scanPerformanceApp.py');
const MANAGED_SCAN_APP_ENV = 'PLAYWRIGHT_MANAGED_SCAN_APP';
const MANAGED_ISOLATED_APP_ENV = 'PLAYWRIGHT_MANAGED_APP';
// Set by the functional shard runner only: start the managed app exactly as a test run would (sign-in,
// prewarm, background idle), run no tests, then stop it. The golden image freezes the settled result.
const SETTLE_ONLY_ENV = 'ALBUM_HAVEN_E2E_SETTLE_ONLY';
// Set with it, to `full`, by the shard runner's once-per-run proving start (P9-CI-033): once background work
// is idle, a Full Rescan through the app's own route, so the run reports what a rescan writes on top.
const SETTLE_SCAN_ENV = 'ALBUM_HAVEN_E2E_SETTLE_SCAN';
const SETTLE_SCAN_MODES = Object.freeze(['full']);
const MANAGED_SETTLE_SCAN_TIMEOUT_MS = 10 * 60 * 1000;
const MANAGED_ISOLATED_RESTART_CONTROL_DIR_ENV = 'ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR';
const MANAGED_ISOLATED_PRESERVE_ON_SHUTDOWN_ENV = 'ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN';
const MANAGED_ISOLATED_REUSE_STATE_ENV = 'ALBUM_HAVEN_E2E_REUSE_STATE';
// Read by the E2E launcher (isolatedLibraryApp.py) only, never by the app.
const MANAGED_ISOLATED_DEPLOY_STEP_ENV = 'ALBUM_HAVEN_E2E_DEPLOY_STEP';
const MANAGED_ISOLATED_DEPLOY_STEPS = Object.freeze(['complete', 'without-loose-tracks']);
const MANAGED_ISOLATED_RESTART_REQUEST_FILE = 'restart-request.json';
const MANAGED_ISOLATED_RESTART_ACK_FILE = 'restart-ack.json';
const MANAGED_ISOLATED_RESTART_POLL_INTERVAL_MS = 100;
// Windows briefly refuses a control file that another process (the test, an indexer or a virus
// scanner) has open. Such a refusal is retried for this long; a refusal that persists still fails.
const CONTROL_FILE_TRANSIENT_CODES = new Set(['EPERM', 'EBUSY']);
const CONTROL_FILE_RETRY_LIMIT_MS = 2000;
const CONTROL_FILE_RETRY_INTERVAL_MS = 50;
const SCAN_STATUS_SAMPLES_ENV = 'ALBUM_HAVEN_SCAN_STATUS_SAMPLES_PATH';
const MANAGED_SCAN_APP_STARTUP_TIMEOUT_MS = 120000;
const MANAGED_ISOLATED_APP_STARTUP_TIMEOUT_MS = 120000;
const MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS = 120000;
const MANAGED_REAL_APP_PORT_CONFLICT_PATTERNS = [
  /already used, make sure that nothing is running on the port\/url/i,
  /attempt was made to access a socket in a way forbidden by its access permissions/i,
  /winerror\s*10013/i,
  /\[(?:errno|winerror)\s*10048\]/i,
];
function createPlaywrightResultNonce() {
  return randomBytes(32).toString('hex');
}

const ownedCleanupDiagnostics = new WeakMap();

function safeErrorSummary(error) {
  if (!error) {
    return null;
  }
  const safeTokenPattern = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;
  const name = String(error.name || '');
  const code = String(error.code || '');
  const summary = {};
  if (safeTokenPattern.test(name)) {
    summary.name = name;
  }
  if (safeTokenPattern.test(code)) {
    summary.code = code;
  }
  const cleanup = ownedCleanupDiagnostics.get(error);
  if (cleanup) {
    summary.cleanup = cleanup;
    ownedCleanupDiagnostics.set(summary, cleanup);
  }
  return Object.keys(summary).length > 0 ? summary : null;
}

// The wrapper's own failure messages ("Timed out after 120000 ms waiting for managed scan app on port 4325.")
// say why a target failed before any test ran. A message that could quote a URL, a credential or a path is left out.
function safeWrapperErrorMessage(error) {
  const message = String(error?.message || '');
  return /^[A-Za-z0-9 .,:;()_-]{1,200}$/.test(message) ? { message } : {};
}

// A cleanup failure's own message and where it was thrown, so a hosted failure says what failed
// (#472: a clean stop's cleanup once failed with only its error name logged). URLs, paths, credential
// assignments and anything outside printable ASCII are replaced before it is written.
function safeCleanupFailureDetail(error) {
  const message = String(error?.message || '')
    .replace(/[a-z][a-z0-9+.-]*:\/\/[^\s"']*/gi, '<url>')
    .replace(/(?:[A-Za-z]:)?[\\/][^\s"',;]*[\\/][^\s"',;]*/g, '<path>')
    .replace(/\b(password|passwd|secret|token|key|pgpassword|authorization)(\s*[=:]\s*)[^\s,;]+/gi, '$1$2<redacted>')
    .replace(/[^\x20-\x7e]/g, '?')
    .slice(0, 400);
  const frames = [...String(error?.stack || '').matchAll(/^\s*at (?:async )?([A-Za-z_$][\w$.]*) \(/gm)]
    .map((match) => match[1])
    .slice(0, 6);
  return { ...(safeErrorSummary(error) || {}), message, frames };
}

const SAFE_LIFECYCLE_STAGE_STATUSES = new Set([
  'not-required',
  'pending',
  'running',
  'completed',
  'failed',
  'unknown',
]);
const SAFE_LIFECYCLE_EXIT_REASONS = new Set([
  'authoritative-pass',
  'settled-start',
  'wrapper-child-lifecycle-mismatch',
  'child-close-result-mismatch',
  'fake-database-cleanup-error',
  'managed-scan-cleanup-error',
  'managed-isolated-app-cleanup-error',
  'owned-process-cleanup-error',
  'owned-temp-cleanup-error',
  'data-dir-store-error',
  'unknown',
]);
const SAFE_FINAL_RESULT_PHASES = new Set(['tests-complete', 'run-error', 'run-final', 'unknown']);
const SAFE_FINAL_RESULT_STATUSES = new Set([
  'passed',
  'failed',
  'timedout',
  'interrupted',
  'unknown',
]);

function safeClosedValue(value, allowedValues) {
  const normalized = String(value || '');
  return allowedValues.has(normalized) ? normalized : 'unknown';
}

function safeNonnegativeInteger(value, fallback = 0) {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : fallback;
}

function safeAttemptReturn(attemptReturn) {
  if (!attemptReturn || typeof attemptReturn !== 'object') {
    return null;
  }
  return {
    exitCode: typeof attemptReturn.exitCode === 'number' && Number.isInteger(attemptReturn.exitCode)
      ? attemptReturn.exitCode
      : 1,
    exitReason: safeClosedValue(attemptReturn.exitReason, SAFE_LIFECYCLE_EXIT_REASONS),
  };
}

function safeLifecycleStage(stage, extraFields = []) {
  if (!stage || typeof stage !== 'object') {
    return null;
  }
  const safeStage = {
    status: safeClosedValue(stage.status, SAFE_LIFECYCLE_STAGE_STATUSES),
    error: safeErrorSummary(stage.error),
  };
  if (stage.mode === 'lock-only') safeStage.mode = 'lock-only';
  for (const field of extraFields) {
    safeStage[field] = safeNonnegativeInteger(stage[field]);
  }
  return safeStage;
}

function buildAuthoritativePassFinalDecisionDiagnostic(result) {
  const exitCode = typeof result?.exitCode === 'number' && Number.isInteger(result.exitCode)
    ? result.exitCode
    : 1;
  const lifecycle = result?.lifecycle || {};
  const finalResult = lifecycle.authoritativeResult;
  const finalCounts = ['total', 'completed', 'failed', 'skipped', 'errors']
    .map((field) => safeNonnegativeInteger(finalResult?.[field]));
  const managedAttempt = lifecycle.managedAttempt || {};
  return {
    wrapperExitCode: exitCode,
    attemptReturn: safeAttemptReturn(managedAttempt.attemptReturn),
    fakeDatabaseCleanup: safeLifecycleStage(lifecycle.fakeDatabaseCleanup),
    scanAppCleanup: safeLifecycleStage(managedAttempt.scanAppCleanup),
    isolatedAppCleanup: safeLifecycleStage(managedAttempt.isolatedAppCleanup),
    tempCleanup: safeLifecycleStage(managedAttempt.tempCleanup, ['removedCount']),
    passivePortDiagnostics: (managedAttempt.passivePortDiagnostics || []).map((diagnostic) => ({
      port: safeNonnegativeInteger(diagnostic?.port),
      ...safeLifecycleStage(diagnostic, ['ownerCount']),
    })),
    finalSummary: {
      phase: safeClosedValue(finalResult?.phase, SAFE_FINAL_RESULT_PHASES),
      status: safeClosedValue(finalResult?.status, SAFE_FINAL_RESULT_STATUSES),
      total: finalCounts[0],
      completed: finalCounts[1],
      failed: finalCounts[2],
      skipped: finalCounts[3],
      errors: finalCounts[4],
      listOnly: lifecycle.listOnly === true,
    },
    exitReason: safeClosedValue(lifecycle.exitReason, SAFE_LIFECYCLE_EXIT_REASONS),
  };
}

function hasCompletedAuthoritativePassLifecycle(result) {
  const lifecycle = result?.lifecycle || {};
  const finalResult = lifecycle.authoritativeResult;
  const fakeDatabaseCleanupStatus = String(lifecycle.fakeDatabaseCleanup?.status || 'unknown');
  const tempCleanupStatus = lifecycle.managedAttempt?.tempCleanup?.status;
  const completionCountsAreValid = finalResult?.completed === finalResult?.total
    || (
      lifecycle.listOnly === true
      && finalResult?.total > 0
      && finalResult?.completed === 0
    );
  return (
    result?.exitCode === 0
    && lifecycle.exitReason === 'authoritative-pass'
    && finalResult?.phase === 'run-final'
    && finalResult?.status === 'passed'
    && Number.isInteger(finalResult?.total)
    && Number.isInteger(finalResult?.completed)
    && completionCountsAreValid
    && finalResult.failed === 0
    && finalResult.errors === 0
    && ['not-required', 'completed'].includes(fakeDatabaseCleanupStatus)
    && (
      tempCleanupStatus === undefined
      || ['not-required', 'completed'].includes(String(tempCleanupStatus))
    )
  );
}

// A settle-only start: the managed app started, settled and stopped with every cleanup proven.
function hasCompletedSettledStart(result) {
  const lifecycle = result?.lifecycle || {};
  return result?.exitCode === 0
    && lifecycle.exitReason === 'settled-start'
    && lifecycle.managedAttempt?.isolatedAppCleanup?.status === 'completed'
    && ['not-required', 'completed'].includes(String(lifecycle.fakeDatabaseCleanup?.status || 'unknown'))
    && ['not-required', 'completed', undefined].includes(lifecycle.managedAttempt?.tempCleanup?.status);
}

function finalizeMainResult(result, options = {}) {
  const processObject = options.processObject || process;
  const stderr = options.stderr || process.stderr;
  const requestedExitCode = hasCompletedAuthoritativePassLifecycle(result) || hasCompletedSettledStart(result)
    ? 0
    : 1;
  const priorExitCode = Number(processObject.exitCode || 0);
  const lifecycle = result?.lifecycle || {};
  const managedAttempt = lifecycle.managedAttempt || {};
  const processCleanupUnproven = [
    managedAttempt.scanAppCleanup,
    managedAttempt.isolatedAppCleanup,
  ].some((stage) => stage && !['completed', 'not-required'].includes(stage.status))
    || [
      'managed-scan-cleanup-error',
      'managed-isolated-app-cleanup-error',
      'owned-process-cleanup-error',
      'fake-database-cleanup-error',
    ].includes(lifecycle.exitReason);
  const exitCode = processCleanupUnproven
    || result?.exitCode === PROCESS_CLEANUP_FAILURE_EXIT_CODE
    || priorExitCode === PROCESS_CLEANUP_FAILURE_EXIT_CODE
    ? PROCESS_CLEANUP_FAILURE_EXIT_CODE
    : requestedExitCode === 0 && priorExitCode === 0 ? 0 : 1;
  const diagnostic = buildAuthoritativePassFinalDecisionDiagnostic({
    ...result,
    exitCode,
  });
  stderr.write(`[playwright-wrapper-final-decision] ${JSON.stringify(diagnostic)}\n`);
  markInvocation('wrapper-final-decision');
  processObject.exitCode = exitCode;
  return exitCode;
}
function parseEnvValue(rawValue) {
  const value = String(rawValue || '').trim();
  if (value.length >= 2 && value[0] === value[value.length - 1] && ['"', "'"].includes(value[0])) {
    return value.slice(1, -1);
  }
  return value;
}

function loadDotEnvFile(env, dotenvPath = path.join(repoRoot, '.env')) {
  if (!fs.existsSync(dotenvPath)) {
    return env;
  }
  const nextEnv = { ...env };
  const lines = fs.readFileSync(dotenvPath, 'utf8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = String(rawLine || '').trim();
    if (!line || line.startsWith('#') || !line.includes('=')) {
      continue;
    }
    const separatorIndex = line.indexOf('=');
    const key = String(line.slice(0, separatorIndex) || '').trim();
    if (!key || Object.prototype.hasOwnProperty.call(nextEnv, key)) {
      continue;
    }
    nextEnv[key] = parseEnvValue(line.slice(separatorIndex + 1));
  }
  return nextEnv;
}

function isListOnlyCommand(argv) {
  return argv.includes('--list');
}

function hasTerminalPlaywrightCollectionFailure(output) {
  const text = String(output || '');
  return (
    /(?:^|\r?\n)Error: No tests found\.(?:\r?\n|$)/m.test(text)
    && !/(?:^|\r?\n)Running\s+\d+\s+tests?\s+using\s+\d+\s+workers?(?:\r?\n|$)/m.test(text)
  );
}

function writeIsolatedE2ETempRootLease(entryPath, owner, options = {}) {
  const writeFileSyncFn = options.writeFileSyncFn || fs.writeFileSync;
  const lease = {
    version: 1,
    pid: Number(owner?.pid),
    creationIdentity: String(owner?.creationIdentity || '').trim(),
  };
  if (!Number.isInteger(lease.pid) || lease.pid <= 0 || !lease.creationIdentity) {
    throw new Error('Isolated Playwright temp-root lease requires a PID and creation identity.');
  }
  writeFileSyncFn(
    path.join(entryPath, ISOLATED_E2E_TEMP_LEASE),
    `${JSON.stringify(lease)}\n`,
    'utf8',
  );
  return lease;
}

function createOwnedIsolatedE2ETempRoot(options = {}) {
  const tempRoot = options.tempRoot || os.tmpdir();
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn
    || readProcessCreationIdentity;
  const entryPath = fs.mkdtempSync(path.join(tempRoot, ISOLATED_E2E_TEMP_PREFIX));
  try {
    writeIsolatedE2ETempRootLease(entryPath, {
      pid: process.pid,
      creationIdentity: readProcessCreationIdentityFn(process.pid),
    });
    return entryPath;
  } catch (error) {
    fs.rmSync(entryPath, { recursive: true, force: true });
    throw error;
  }
}

function cleanupIsolatedE2ETempRoots(tempRoot = os.tmpdir(), ownedRoots = [], options = {}) {
  const resolvedTempRoot = path.resolve(tempRoot);
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn
    || readProcessCreationIdentity;
  const rmSyncFn = options.rmSyncFn || fs.rmSync;
  const existsSyncFn = options.existsSyncFn || fs.existsSync;
  const explicitRoots = new Set(ownedRoots.map((entry) => path.resolve(String(entry || ''))));
  const removedRoots = [];
  let candidates = [...explicitRoots];
  if (options.reclaimOrphans === true) {
    try {
      candidates = candidates.concat(fs.readdirSync(resolvedTempRoot, { withFileTypes: true })
        .filter((entry) => entry.isDirectory() && entry.name.startsWith(ISOLATED_E2E_TEMP_PREFIX))
        .map((entry) => path.join(resolvedTempRoot, entry.name)));
    } catch (_error) {
      // Best-effort orphan discovery only.
    }
  }
  for (const entryPath of new Set(candidates)) {
    if (
      path.dirname(entryPath) !== resolvedTempRoot
      || !path.basename(entryPath).startsWith(ISOLATED_E2E_TEMP_PREFIX)
    ) {
      continue;
    }
    const isExplicitRoot = explicitRoots.has(entryPath);
    try {
      if (!isExplicitRoot) {
        const leasePath = path.join(entryPath, ISOLATED_E2E_TEMP_LEASE);
        if (!fs.existsSync(leasePath)) {
          continue;
        }
        const lease = JSON.parse(fs.readFileSync(leasePath, 'utf8'));
        if (
          Number.isInteger(lease?.pid)
          && lease.pid > 0
          && String(lease?.creationIdentity || '').trim()
          && readProcessCreationIdentityFn(lease.pid) === String(lease.creationIdentity)
        ) {
          continue;
        }
      }
      rmSyncFn(entryPath, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 100,
      });
      if (existsSyncFn(entryPath)) {
        throw new Error(
          `Runner-owned isolated Playwright temp root still exists after cleanup: ${entryPath}`,
        );
      }
      removedRoots.push(entryPath);
    } catch (error) {
      if (isExplicitRoot) {
        throw error;
      }
      // Best-effort orphan temp cleanup only.
    }
  }
  return removedRoots;
}

function runCommand(command, args, options = {}) {
  return spawnSync(command, args, {
    encoding: 'utf8',
    windowsHide: true,
    ...options,
  });
}

// runCommand's result shape, without blocking the event loop while the command runs.
function runCommandAsync(command, args, options = {}) {
  const { timeout: timeoutMs, ...spawnOptions } = options;
  return new Promise((resolve) => {
    let child;
    try {
      child = spawn(command, args, { windowsHide: true, ...spawnOptions, stdio: ['ignore', 'pipe', 'pipe'] });
    } catch (error) {
      resolve({ status: null, signal: null, stdout: '', stderr: '', error });
      return;
    }
    let stdout = '';
    let stderr = '';
    let error = null;
    let timer = null;
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk) => { stdout += chunk; });
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    child.on('error', (spawnError) => { error = error || spawnError; });
    if (timeoutMs) {
      timer = setTimeout(() => {
        error = error || Object.assign(new Error(`${path.basename(command)} timed out after ${timeoutMs} ms`), { code: 'ETIMEDOUT' });
        child.kill();
      }, timeoutMs);
    }
    child.on('close', (status, signal) => {
      if (timer) clearTimeout(timer);
      resolve({ status, signal, stdout, stderr, error });
    });
  });
}

function resolvePlaywrightSummaryExitCode(outputText) {
  const normalized = String(outputText || '');
  const lines = normalized.split(/\r?\n/);
  let inferredExitCode = null;

  for (const rawLine of lines) {
    const line = String(rawLine || '')
      .replace(/\u001b\[[0-9;]*m/g, '')
      .trim();
    if (!line) {
      continue;
    }
    if (/^\d+\s+failed\b/i.test(line)) {
      inferredExitCode = 1;
      continue;
    }
    if (/^\d+\s+passed\b/i.test(line)) {
      if (inferredExitCode === null) {
        inferredExitCode = 0;
      }
    }
  }

  return inferredExitCode;
}

function stripAnsiAndTrim(line) {
  return String(line || '')
    .replace(/\u001b\[[0-9;]*m/g, '')
    .trim();
}

function maybeWritePlaywrightTerminalSummary(outputText, stdout = process.stdout) {
  const summaryText = terminalSummary.formatPlaywrightTerminalSummary(
    terminalSummary.parsePlaywrightListResults(outputText),
  );
  if (!summaryText) {
    return '';
  }
  stdout.write(`\n${summaryText}`);
  return summaryText;
}

function resolvePlaywrightListReporterExitCode(outputText) {
  const normalized = String(outputText || '');
  const lines = normalized.split(/\r?\n/).map(stripAnsiAndTrim);
  let announcedTestCount = null;
  let passedCount = 0;
  let failedCount = 0;

  for (const line of lines) {
    if (!line) {
      continue;
    }
    const runningMatch = line.match(/^Running\s+(\d+)\s+tests?\b/i);
    if (runningMatch) {
      announcedTestCount = Number(runningMatch[1]);
      continue;
    }
    if (/^ok\s+\d+\b/i.test(line)) {
      passedCount += 1;
      continue;
    }
    if (/^(not ok|x)\s+\d+\b/i.test(line)) {
      failedCount += 1;
    }
  }

  if (!Number.isInteger(announcedTestCount) || announcedTestCount <= 0) {
    return null;
  }

  const completedCount = passedCount + failedCount;
  if (completedCount < announcedTestCount) {
    return null;
  }

  return failedCount > 0 ? 1 : 0;
}

function hasIncompletePlaywrightListRun(outputText) {
  const normalized = String(outputText || '');
  const lines = normalized.split(/\r?\n/).map(stripAnsiAndTrim);
  let announcedTestCount = null;
  let completedCount = 0;

  for (const line of lines) {
    if (!line) {
      continue;
    }
    const runningMatch = line.match(/^Running\s+(\d+)\s+tests?\b/i);
    if (runningMatch) {
      announcedTestCount = Number(runningMatch[1]);
      continue;
    }
    if (/^(ok|not ok|x)\s+\d+\b/i.test(line)) {
      completedCount += 1;
    }
  }

  return Number.isInteger(announcedTestCount)
    && announcedTestCount > 0
    && completedCount < announcedTestCount;
}

function parsePlaywrightFinalResult(outputText, options = {}) {
  const lines = String(outputText || '').split(/\r?\n/);
  let finalResult = null;

  for (const rawLine of lines) {
    const line = stripAnsiAndTrim(rawLine);
    if (!line.startsWith(`${PLAYWRIGHT_FINAL_RESULT_MARKER} `)) {
      continue;
    }
    const serialized = line.slice(PLAYWRIGHT_FINAL_RESULT_MARKER.length).trim();
    try {
      const parsed = JSON.parse(serialized);
      const integerFields = ['total', 'completed', 'failed', 'skipped', 'errors'];
      if (
        parsed?.version !== 1
        || !['tests-complete', 'run-error', 'run-final'].includes(parsed?.phase)
        || typeof parsed?.nonce !== 'string'
        || (
          String(options.expectedNonce || '')
          && parsed.nonce !== String(options.expectedNonce)
        )
        || !['passed', 'failed', 'timedout', 'interrupted'].includes(parsed?.status)
        || integerFields.some((field) => !Number.isInteger(parsed?.[field]) || parsed[field] < 0)
        || parsed.completed > parsed.total
        || parsed.failed > parsed.completed
        || parsed.skipped > parsed.completed
        || parsed.failed + parsed.skipped > parsed.completed
      ) {
        continue;
      }
      finalResult = parsed;
    } catch (_error) {
      // The reporter line can arrive across multiple chunks. Wait for a complete valid line.
    }
  }

  return finalResult;
}

function resolvePlaywrightFinalResultExitCode(outputText, options = {}) {
  const result = parsePlaywrightFinalResult(outputText, options);
  if (!result) {
    return null;
  }
  if (result.status !== 'passed') {
    return 1;
  }
  if (result.phase !== 'run-final') {
    return null;
  }
  if (options.listOnly === true) {
    return result.failed === 0 && result.errors === 0 ? 0 : 1;
  }
  if (
    result.completed !== result.total
    || result.failed !== 0
    || result.errors !== 0
    || (result.total > 0 && result.skipped === result.completed)
  ) {
    return 1;
  }
  return 0;
}

function resolvePlaywrightCompletionSignal(outputText, options = {}) {
  const result = parsePlaywrightFinalResult(outputText, options);
  if (!result) {
    return null;
  }
  if (
    String(options.childEnv?.PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID || '').trim()
    && !String(outputText || '').includes(PLAYWRIGHT_PERFORMANCE_REPORTER_FLUSH_MARKER)
  ) {
    return null;
  }
  return result;
}

function resolvePlaywrightCompletionExitCode(outputText, options = {}) {
  const completionExitCode = resolvePlaywrightFinalResultExitCode(outputText, options);

  if (completionExitCode === null) {
    return null;
  }

  if (
    String(options.childEnv?.PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID || '').trim()
    && !String(outputText || '').includes(PLAYWRIGHT_PERFORMANCE_REPORTER_FLUSH_MARKER)
  ) {
    return null;
  }

  return completionExitCode;
}

function shouldUseReporterDrivenCompletion(options = {}) {
  return options.listOnly !== true
    && (options.servesRealApp === true || options.servesRealApp === false);
}

function resolveReporterDrivenCompletionGraceMs(options = {}) {
  return options.servesRealApp === true
    ? MANAGED_REAL_APP_COMPLETION_GRACE_MS
    : PLAYWRIGHT_COMPLETION_GRACE_MS;
}

function resolveManagedPortReuseTimeoutMs(options = {}) {
  return options.servesRealApp === true
    ? 15000
    : MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS;
}

function resolveManagedWebServerPorts(options = {}) {
  if (options.isListOnlyCommand === true) {
    return [];
  }

  if (options.servesRealApp === true) {
    const realAppPort = Number(options.realAppPort || 5001);
    return [Number.isFinite(realAppPort) ? realAppPort : 5001];
  }

  if (options.managesSupportAppPort !== true) {
    return [];
  }

  const supportAppPort = Number(options.supportAppPort || 4173);
  const resolvedSupportAppPort = Number.isFinite(supportAppPort) ? supportAppPort : 4173;
  const providerPort = Number(options.providerPort || resolvedSupportAppPort + 2);
  if (options.managesProviderPort === false) {
    return [resolvedSupportAppPort];
  }
  return [resolvedSupportAppPort, Number.isFinite(providerPort) ? providerPort : resolvedSupportAppPort + 2];
}

function resolveRunTimeoutMs(overrideTimeoutMs) {
  const parsedTimeoutMs = Number(overrideTimeoutMs);
  return Number.isFinite(parsedTimeoutMs) && parsedTimeoutMs > 0
    ? parsedTimeoutMs
    : DEFAULT_RUN_TIMEOUT_MS;
}

function usesManagedSupportAppPort(passthroughArgv = []) {
  const explicitConfig = resolveExplicitPlaywrightConfig(passthroughArgv);
  if (!explicitConfig) {
    return true;
  }

  return isManagedIsolatedLibraryConfig(passthroughArgv)
    || /playwright\.(?:performance|scan-performance)\.config\.cjs$/i.test(explicitConfig);
}

function resolveExplicitPlaywrightConfig(passthroughArgv = []) {
  const args = Array.isArray(passthroughArgv) ? passthroughArgv : [];
  const configFlagIndex = args.findIndex((arg) => arg === '-c' || arg === '--config');
  let explicitConfig = '';

  if (configFlagIndex >= 0 && configFlagIndex + 1 < args.length) {
    explicitConfig = String(args[configFlagIndex + 1] || '');
  } else {
    const inlineConfigArg = args.find((arg) => String(arg || '').startsWith('--config='));
    if (inlineConfigArg) {
      explicitConfig = inlineConfigArg.slice('--config='.length);
    }
  }

  if (!explicitConfig) {
    return '';
  }

  return explicitConfig;
}

function isDefaultIsolatedLibraryConfig(passthroughArgv = []) {
  const explicitConfig = resolveExplicitPlaywrightConfig(passthroughArgv);
  if (!explicitConfig) {
    return true;
  }
  return path.resolve(repoRoot, explicitConfig) === path.join(repoRoot, 'playwright.config.js');
}

function isManagedIsolatedLibraryConfig(passthroughArgv = []) {
  if (isDefaultIsolatedLibraryConfig(passthroughArgv)) {
    return true;
  }
  return /playwright\.(?:lastfm-auto-timezone|cover-rescan|non-album-rescan)\.config\.js$/i.test(
    resolveExplicitPlaywrightConfig(passthroughArgv),
  ) || Boolean(resolveManagedFixtureProfile(passthroughArgv));
}

function isScanPerformanceConfig(passthroughArgv = []) {
  return /playwright\.scan-performance\.config\.cjs$/i.test(
    resolveExplicitPlaywrightConfig(passthroughArgv),
  );
}

function resolveManagedIsolatedAppPorts(passthroughArgv = [], options = {}) {
  const realAppPort = Number(options.realAppPort || 5001);
  if (resolveManagedFixtureProfile(passthroughArgv)) {
    const appPort = Number.isFinite(realAppPort) ? realAppPort : 5001;
    return { appPort, providerPort: appPort + 2 };
  }
  const supportAppPort = Number(options.supportAppPort || 4173);
  const appPort = Number.isFinite(supportAppPort) ? supportAppPort : 4173;
  const providerPort = Number(options.providerPort || appPort + 2);
  return {
    appPort,
    providerPort: Number.isFinite(providerPort) ? providerPort : appPort + 2,
  };
}

function buildIsolatedLibraryCleanupEnv(childEnv = {}) {
  return {
    ...childEnv,
    ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
      childEnv.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || DEFAULT_FAKE_E2E_SETUP_DATABASE_URL,
    ALBUM_HAVEN_FAKE_E2E_DATABASE_URL:
      childEnv.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL || DEFAULT_FAKE_E2E_RUNTIME_DATABASE_URL,
  };
}

function sanitizeOwnedCleanupText(value, childEnv = {}) {
  let text = String(value || '');
  for (const [key, secret] of Object.entries({ ...process.env, ...childEnv })) {
    if (secret && /password|passwd|token|secret|credential|database.*url|dsn/i.test(key)) {
      text = text.split(String(secret)).join('[redacted secret]');
    }
  }
  return text
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '')
    .replace(/[a-z][a-z0-9+.-]*:\/\/[^\s"'<>]+/gi, '[redacted URL]')
    .replace(/\b(?:password|passwd|pwd|token|secret|credential|PGPASSWORD)["']?\s*[=:]\s*(?:"[^"]*"|'[^']*'|[^\s,;}]+)/gi, '[redacted secret]')
    .replace(/\bAuthorization["']?\s*[=:]\s*["']?(?:Bearer|Basic)\s+[^\s"',;}]+/gi, '[redacted authorization]')
    .replace(/[A-Za-z]:[\\/][^\r\n]*/g, '[redacted path]')
    .replace(/\\\\[^\r\n]*/g, '[redacted path]')
    .replace(/\/(?:[^\s/"'<>]+\/)*[^\s"'<>]+/g, '[redacted path]')
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
    .trim().slice(0, 2048);
}

function cleanupIsolatedLibraryDatabase(childEnv = {}, options = {}) {
  const runCommandFn = options.runCommandFn || runCommand;
  const timeoutMs = Number(options.timeoutMs || ISOLATED_LIBRARY_CLEANUP_TIMEOUT_MS);
  const result = runCommandFn(
    resolvePlaywrightPython(childEnv),
    [ISOLATED_LIBRARY_APP_PATH, options.lockOnly ? '--cleanup-lock-only' : '--cleanup-only'],
    {
      cwd: repoRoot,
      env: buildIsolatedLibraryCleanupEnv(childEnv),
      stdio: 'pipe',
      windowsHide: true,
      timeout: timeoutMs,
    },
  );
  if (result.error || result.status !== 0) {
    const error = new Error('Isolated library database cleanup failed.');
    ownedCleanupDiagnostics.set(error, {
      exitCode: Number.isInteger(result.status) ? result.status : null,
      signal: /^[A-Z][A-Z0-9]{0,31}$/.test(result.signal || '') ? result.signal : null,
      spawnError: safeErrorSummary(result.error),
      message: sanitizeOwnedCleanupText(result.error?.message, childEnv),
      stderr: sanitizeOwnedCleanupText(result.stderr, childEnv),
      stdout: sanitizeOwnedCleanupText(result.stdout, childEnv),
    });
    throw error;
  }
}

function isSyntheticLargeLibraryConfig(passthroughArgv = []) {
  return /playwright\.synthetic-large-library\.config\.cjs$/i.test(resolveExplicitPlaywrightConfig(passthroughArgv));
}

function shouldSeedAllFunctionalCoverMisses(passthroughArgv = []) {
  return /playwright\.non-album-rescan\.config\.js$/i.test(
    resolveExplicitPlaywrightConfig(passthroughArgv),
  ) || passthroughArgv.some((argument) => (
    /(?:^|[\\/])sparseTagEditReconciliation\.spec\.js$/i.test(String(argument || ''))
  ));
}

function resolveManagedFixtureProfile(passthroughArgv = []) {
  const config = resolveExplicitPlaywrightConfig(passthroughArgv);
  if (/playwright\.synthetic-large-library\.config\.cjs$/i.test(config)) {
    return 'synthetic-large-library';
  }
  if (/playwright\.utility-problematic-files\.config\.cjs$/i.test(config)) {
    return 'utility-problematic-files';
  }
  if (
    String(process.env.ALBUM_HAVEN_FIXTURE_PROFILE || '').trim() === 'functional-core'
    && /(?:playwright\.config\.js|playwright\.autoplay-allowed\.config\.js|playwright\.cover-rescan\.config\.js|playwright\.lastfm-auto-timezone\.config\.js|playwright\.non-album-rescan\.config\.js)$/i.test(config)
  ) {
    return 'functional-core';
  }
  return '';
}

function shouldRetryManagedRealAppPortConflict(result, options = {}) {
  const attemptsRemaining = Number(options.attemptsRemaining || 0);
  const managedPorts = Array.isArray(options.managedPorts) ? options.managedPorts : [];
  if (attemptsRemaining <= 0 || managedPorts.length === 0) {
    return false;
  }
  if (!result || Number(result.exitCode || 0) === 0) {
    return false;
  }
  const combinedOutput = String(result.combinedOutput || '');
  return MANAGED_REAL_APP_PORT_CONFLICT_PATTERNS.some((pattern) => pattern.test(combinedOutput));
}

function usesRunnerOwnedIsolatedTempRoot(passthroughArgv = [], childEnv = {}) {
  if (String(childEnv.ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION || '').trim() === '1') {
    return false;
  }
  return isManagedIsolatedLibraryConfig(passthroughArgv)
    || /playwright\.performance\.config\.cjs$/i.test(
      resolveExplicitPlaywrightConfig(passthroughArgv),
    )
    || /playwright\.scan-performance\.config\.cjs$/i.test(
      resolveExplicitPlaywrightConfig(passthroughArgv),
    );
}

function probePortListening(port, options = {}) {
  const host = String(options.host || '127.0.0.1');
  return new Promise((resolve) => {
    const socket = net.createConnection({ host, port });
    let settled = false;
    const finish = (result) => {
      if (settled) {
        return;
      }
      settled = true;
      socket.destroy();
      resolve(result);
    };
    socket.once('connect', () => finish(true));
    socket.once('error', () => finish(false));
    socket.setTimeout(Number(options.socketTimeoutMs || 1000), () => finish(false));
  });
}

async function waitForManagedScanAppReady(child, port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || MANAGED_SCAN_APP_STARTUP_TIMEOUT_MS);
  const pollIntervalMs = Number(options.pollIntervalMs || 100);
  const probeHttpStatusReadyFn = options.probeHttpStatusReadyFn || probeHttpStatusReady;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const getLaunchErrorFn = options.getLaunchErrorFn || (() => null);
  const healthUrl = `http://127.0.0.1:${port}/health`;
  const deadline = nowFn() + timeoutMs;

  while (nowFn() <= deadline) {
    const launchError = getLaunchErrorFn();
    if (launchError) {
      throw new Error(`Managed scan app failed before readiness: ${launchError.message || launchError}`);
    }
    if (child.exitCode !== null && child.exitCode !== undefined) {
      throw new Error(`Managed scan app exited before readiness with code ${String(child.exitCode)}.`);
    }
    if (await probeHttpStatusReadyFn(healthUrl, options)) {
      return;
    }
    await sleepFn(pollIntervalMs);
  }
  throw new Error(`Timed out after ${timeoutMs} ms waiting for managed scan app on port ${port}.`);
}

async function startManagedScanApp(childEnv, options = {}) {
  const spawnFn = options.spawnFn || spawn;
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn || readProcessCreationIdentity;
  const port = Number(options.port || childEnv.PLAYWRIGHT_PORT || 4174);
  const stdout = options.stdout || process.stdout;
  const stderr = options.stderr || process.stderr;
  const managedEnv = {
    ...childEnv,
    [MANAGED_SCAN_APP_ENV]: '1',
    [SCAN_STATUS_SAMPLES_ENV]: childEnv[SCAN_STATUS_SAMPLES_ENV]
      || path.join(repoRoot, '.tmp', 'playwright-scan-status', `direct-port-${port}.jsonl`),
  };
  const child = spawnFn(
    resolvePlaywrightPython(managedEnv),
    [SCAN_PERFORMANCE_APP_PATH, '--port', String(port)],
    {
      cwd: repoRoot,
      env: managedEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
      shell: false,
      windowsHide: true,
    },
  );
  // A copy of the app's log for the case to read (ALBUM_HAVEN_SCAN_APP_LOG_PATH), when the runner names one.
  const appLogPath = String(managedEnv.ALBUM_HAVEN_SCAN_APP_LOG_PATH || '').trim();
  const appendAppLog = appLogPath ? (chunk) => fs.appendFileSync(appLogPath, chunk) : () => {};
  child.stdout?.on('data', (chunk) => { stdout.write(chunk); appendAppLog(chunk); });
  child.stderr?.on('data', (chunk) => { stderr.write(chunk); appendAppLog(chunk); });
  let launchError = null;
  child.once('error', (error) => {
    launchError = error;
  });
  let spawnHandedOff = false;
  try {
    if (options.onSpawnFn) { options.onSpawnFn(child); spawnHandedOff = true; }
    child.albumHavenCreationIdentity = readProcessCreationIdentityFn(child.pid);
    if (!child.albumHavenCreationIdentity) {
      throw new Error('Managed scan app process had no creation identity after launch.');
    }
    await waitForManagedScanAppReady(child, port, {
      ...options,
      getLaunchErrorFn: () => launchError,
    });
    return child;
  } catch (error) {
    if (!spawnHandedOff) {
      try {
        await stopManagedScanApp(child, port, options);
      } catch (cleanupError) {
        const failure = new AggregateError([error, cleanupError], 'Managed scan startup failed and shutdown was not proven.');
        failure.lifecycle = { exitReason: 'managed-scan-cleanup-error' };
        throw failure;
      }
    }
    throw error;
  }
}

async function stopManagedScanApp(child, port, options = {}) {
  if (!child) return;
  const expectedCreationIdentity = String(child.albumHavenCreationIdentity || '');
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn || readProcessCreationIdentity;
  const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
  const waitForReclaimedProcessesExitedFn = options.waitForReclaimedProcessesExitedFn
    || waitForReclaimedProcessesExited;
  const waitForPortReleasedFn = options.waitForPortReleasedFn || waitForPortReleased;
  if (!expectedCreationIdentity) {
    await (options.abortManagedIsolatedAppStartupFn || abortManagedIsolatedAppStartup)(child, options);
  } else {
    const currentIdentity = readProcessCreationIdentityFn(child.pid);
    if (currentIdentity && currentIdentity !== expectedCreationIdentity) {
      throw new Error(`Managed scan app PID ${child.pid} changed creation identity before teardown.`);
    }
    if (currentIdentity === expectedCreationIdentity) {
      stopProcessTreeFn(child.pid, { expectedCreationIdentity });
      await waitForReclaimedProcessesExitedFn([
        { pid: child.pid, creationIdentity: expectedCreationIdentity },
      ], {
        timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
        pollIntervalMs: 250,
      });
    }
  }
  const released = await waitForPortReleasedFn(port, {
    timeoutMs: Number(options.timeoutMs || MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS),
    pollIntervalMs: Number(options.pollIntervalMs || 250),
    readPortOwningProcessesFn: () => [],
  });
  if (!released) {
    throw new Error(`Managed scan app port ${port} was not reusable after teardown.`);
  }
}

function probeHttpStatusReady(url, options = {}) {
  const requestTimeoutMs = Number(options.requestTimeoutMs || 1000);
  return new Promise((resolve) => {
    const request = http.get(url, (response) => {
      response.resume();
      resolve(Number(response.statusCode || 0) >= 200 && Number(response.statusCode || 0) < 300);
    });
    request.once('error', () => resolve(false));
    request.setTimeout(requestTimeoutMs, () => {
      request.destroy();
      resolve(false);
    });
  });
}

function probeHttpResponseComplete(url, options = {}) {
  return fetchHttpResponseComplete(url, options).then((response) => response.ok);
}

function fetchHttpResponseComplete(url, options = {}) {
  const requestTimeoutMs = Number(
    options.requestTimeoutMs || MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
  );
  const maximumBodyBytes = Number(options.maximumBodyBytes || (64 * 1024 * 1024));
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const requestBody = options.body === undefined ? null : String(options.body);
    const headers = { ...(options.headers || {}) };
    if (requestBody !== null && headers['Content-Length'] === undefined) {
      headers['Content-Length'] = Buffer.byteLength(requestBody);
    }
    const request = http.request(url, {
      method: String(options.method || 'GET').toUpperCase(),
      headers,
    }, (response) => {
      const successful = Number(response.statusCode || 0) >= 200
        && Number(response.statusCode || 0) < 300;
      const chunks = [];
      let bodyBytes = 0;
      response.on('data', (chunk) => {
        bodyBytes += chunk.length;
        if (bodyBytes > maximumBodyBytes) {
          response.destroy();
          finish({ ok: false, statusCode: Number(response.statusCode || 0), body: '' });
          return;
        }
        chunks.push(chunk);
      });
      response.once('end', () => finish({
        ok: successful,
        statusCode: Number(response.statusCode || 0),
        body: Buffer.concat(chunks).toString('utf8'),
        setCookieHeaders: Array.isArray(response.headers['set-cookie'])
          ? response.headers['set-cookie']
          : [],
      }));
      response.once('error', () => finish({
        ok: false,
        statusCode: Number(response.statusCode || 0),
        body: '',
      }));
    });
    request.once('error', () => finish({ ok: false, statusCode: 0, body: '' }));
    request.setTimeout(requestTimeoutMs, () => {
      request.destroy();
      finish({ ok: false, statusCode: 0, body: '' });
    });
    request.end(requestBody);
  });
}

function cookiePair(setCookieHeaders, name) {
  const prefix = `${name}=`;
  const matching = (setCookieHeaders || []).find((header) => String(header).startsWith(prefix));
  return matching ? String(matching).split(';', 1)[0] : '';
}

function hiddenFormValue(body, name) {
  const escapedName = String(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = String(body || '').match(
    new RegExp(`<input[^>]*name=["']${escapedName}["'][^>]*value=["']([^"']+)["']`, 'i'),
  );
  return match ? match[1] : '';
}

// Set by the functional shard runner only: a file in its temp work root holding the synthetic worker
// account's session on the started golden image. A start reuses it while the app accepts it (an
// authenticated /status), so a start on a settled image does not sign in again (P9-CI-033); the
// Playwright workers read the same file (playwright-worker-authentication.mjs). It never goes to an
// artifact, upload or log.
const WORKER_SESSION_FILE_ENV = 'ALBUM_HAVEN_E2E_WORKER_SESSION_FILE';
const WORKER_SESSION_COOKIE_NAMES = ['__Host-album_haven_session', '__Host-album_haven_csrf'];

// Playwright storage-state cookies for the session cookies a login response set.
function workerSessionCookies(setCookieHeaders, host, nowSeconds = Date.now() / 1000) {
  return WORKER_SESSION_COOKIE_NAMES.map((name) => {
    const header = (setCookieHeaders || []).map(String).find((candidate) => candidate.startsWith(`${name}=`));
    if (!header) return null;
    const [pair, ...attributes] = header.split(';').map((part) => part.trim());
    const flag = (attribute) => attributes.some((part) => part.toLowerCase() === attribute);
    const maxAge = Number((attributes.find((part) => /^max-age=/i.test(part)) || '').split('=')[1]);
    const sameSite = (attributes.find((part) => /^samesite=/i.test(part)) || 'samesite=Lax').split('=')[1];
    return {
      name,
      value: pair.slice(name.length + 1),
      domain: host,
      path: '/',
      expires: Number.isFinite(maxAge) ? Math.floor(nowSeconds + maxAge) : -1,
      httpOnly: flag('httponly'),
      secure: flag('secure'),
      sameSite: `${sameSite[0].toUpperCase()}${sameSite.slice(1).toLowerCase()}`,
    };
  });
}

function readWorkerSession(sessionFile) {
  try {
    const cookies = JSON.parse(fs.readFileSync(sessionFile, 'utf8'))?.cookies;
    return WORKER_SESSION_COOKIE_NAMES.every((name) => cookies?.some((cookie) => cookie.name === name && cookie.value))
      ? cookies
      : null;
  } catch {
    return null;
  }
}

function writeWorkerSession(sessionFile, cookies) {
  fs.mkdirSync(path.dirname(sessionFile), { recursive: true });
  const staged = `${sessionFile}.${process.pid}.tmp`;
  fs.writeFileSync(staged, JSON.stringify({ cookies, origins: [] }), { mode: 0o600 });
  fs.renameSync(staged, sessionFile);
}

async function authenticateFunctionalFixture(port, options = {}) {
  const baseUrl = `http://127.0.0.1:${port}`;
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn
    || fetchHttpResponseComplete;
  const sessionFile = String(options.sessionFile || '').trim();
  // Only whether the session was reused, and why not: never a cookie value.
  const reportSession = (outcome) => sessionFile && (options.diagnosticWriteFn || ((line) => process.stderr.write(line)))(
    `[functional-worker-session] ${JSON.stringify(outcome)}\n`,
  );
  let reason = '';
  if (sessionFile) {
    const stored = readWorkerSession(sessionFile);
    reason = 'missing';
    if (stored) {
      const sessionCookie = stored.find((cookie) => cookie.name === WORKER_SESSION_COOKIE_NAMES[0]);
      const headers = { Cookie: `${sessionCookie.name}=${sessionCookie.value}` };
      const probe = await fetchHttpResponseCompleteFn(`${baseUrl}/status`, {
        method: 'GET',
        requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
        headers,
      });
      if (probe?.ok) {
        reportSession({ reused: true });
        return headers;
      }
      // Expired, revoked, or from another image: sign in again, and say so.
      reason = `rejected-${Number(probe?.statusCode || 0)}`;
    }
  }
  const loginPage = await fetchHttpResponseCompleteFn(
    `${baseUrl}/login?return_to=%2Fhealth`,
    {
      method: 'GET',
      requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
    },
  );
  const csrfToken = hiddenFormValue(loginPage?.body, 'csrf_token');
  const preauthCookie = cookiePair(
    loginPage?.setCookieHeaders,
    '__Host-album_haven_login_csrf',
  );
  if (!loginPage?.ok || !csrfToken || !preauthCookie) {
    throw new Error('Managed functional fixture could not start a login session.');
  }

  const body = new URLSearchParams({
    username: 'rendref',
    password: 'Phase Seven Performance Passphrase 2026!',
    csrf_token: csrfToken,
    return_to: '/health',
  }).toString();
  const loginResponse = await fetchHttpResponseCompleteFn(`${baseUrl}/login`, {
    method: 'POST',
    requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      Cookie: preauthCookie,
      Origin: baseUrl,
    },
    body,
  });
  const sessionCookie = cookiePair(
    loginResponse?.setCookieHeaders,
    '__Host-album_haven_session',
  );
  if (Number(loginResponse?.statusCode || 0) !== 303 || !sessionCookie) {
    throw new Error('Managed functional fixture login was not accepted.');
  }
  if (sessionFile) {
    const cookies = workerSessionCookies(loginResponse.setCookieHeaders, '127.0.0.1');
    if (cookies.some((cookie) => !cookie)) throw new Error('Managed functional fixture login set no session cookies.');
    writeWorkerSession(sessionFile, cookies);
  }
  reportSession({ reused: false, reason });
  return { Cookie: sessionCookie };
}

// Every local cover the fixture page names: the server names only its own library's covers.
function collectLocalCoverPreviewUrls(value, baseUrl, found = new Set()) {
  if (typeof value === 'string') {
    if (!value.startsWith('/cover/')) return found;
    try {
      const candidate = new URL(value, baseUrl);
      if (candidate.origin === new URL(baseUrl).origin && candidate.pathname.startsWith('/cover/')) {
        found.add(candidate.toString());
      }
    } catch {
      // Ignore malformed values from a response that will fail its owning contract elsewhere.
    }
    return found;
  }
  if (Array.isArray(value)) {
    for (const item of value) collectLocalCoverPreviewUrls(item, baseUrl, found);
    return found;
  }
  if (value && typeof value === 'object') {
    const coverRef = String(value.cover_ref || '').trim();
    if (coverRef) {
      const candidate = new URL(`/cover/${encodeURIComponent(coverRef)}`, baseUrl);
      candidate.searchParams.set('size', '480');
      found.add(candidate.toString());
    }
    for (const item of Object.values(value)) {
      collectLocalCoverPreviewUrls(item, baseUrl, found);
    }
  }
  return found;
}

async function prewarmFunctionalFixture(port, options = {}) {
  const baseUrl = `http://127.0.0.1:${port}`;
  const indexUrl = `${baseUrl}/albums`;
  const viewUrl = `${baseUrl}/view-data?surface=albums&omit_sidebar=1`;
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn
    || fetchHttpResponseComplete;
  const timeoutMs = Number(options.timeoutMs || MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS);
  const pollIntervalMs = Number(options.pollIntervalMs || 1000);
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const reportFailure = (stage, response = null) => {
    if (typeof options.diagnosticWriteFn !== 'function') return;
    const rawStatusCode = Number(response?.statusCode);
    options.diagnosticWriteFn(`[functional-warmup-failure] ${JSON.stringify({
      stage,
      statusCode: Number.isInteger(rawStatusCode) ? rawStatusCode : null,
    })}\n`);
  };
  const requestHeaders = { ...(options.requestHeaders || {}) };
  const indexResponse = await fetchHttpResponseCompleteFn(indexUrl, {
    requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
    headers: requestHeaders,
  });
  if (!indexResponse?.ok) {
    reportFailure('index', indexResponse);
    return false;
  }
  const deadline = nowFn() + timeoutMs;
  let viewResponse;
  while (true) {
    const remainingMs = deadline - nowFn();
    if (remainingMs <= 0) {
      reportFailure('view-data', viewResponse);
      return false;
    }
    viewResponse = await fetchHttpResponseCompleteFn(viewUrl, {
      requestTimeoutMs: remainingMs,
      headers: requestHeaders,
    });
    if (viewResponse?.ok) break;
    let pendingBody = {};
    try {
      pendingBody = JSON.parse(String(viewResponse?.body || ''));
    } catch {
      // Non-JSON errors are terminal warmup failures.
    }
    const statusCode = Number(viewResponse?.statusCode);
    const projectionPending = statusCode === 503
      && ['search_projection_pending', 'gallery_projection_pending'].includes(pendingBody?.code);
    // The library changed during this read; a fresh read is the requested restart.
    const browseRestartRequired = statusCode === 409 && pendingBody?.restart_required === true;
    if ((!projectionPending && !browseRestartRequired) || nowFn() >= deadline) {
      reportFailure('view-data', viewResponse);
      return false;
    }
    await sleepFn(Math.min(pollIntervalMs, Math.max(0, deadline - nowFn())));
  }

  let payload;
  try {
    payload = JSON.parse(String(viewResponse.body || ''));
  } catch {
    reportFailure('view-data-json', viewResponse);
    return false;
  }
  const coverUrls = [...collectLocalCoverPreviewUrls(payload, baseUrl)].sort();
  if (coverUrls.length === 0) {
    reportFailure('cover-discovery');
    return false;
  }
  for (let offset = 0; offset < coverUrls.length; offset += 4) {
    const responses = await Promise.all(
      coverUrls.slice(offset, offset + 4).map((coverUrl) => fetchHttpResponseCompleteFn(
        coverUrl,
        {
          requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
          headers: requestHeaders,
        },
      )),
    );
    // A cover the library names but whose file a fixture left dangling has nothing to warm (the app
    // shows its placeholder); every other failure still stops the run.
    const failedResponse = responses.find((response) => !response?.ok && Number(response?.statusCode) !== 404);
    if (failedResponse) {
      reportFailure('cover-preview', failedResponse);
      return false;
    }
  }
  for (const pathname of ['/utilities/problematic-files', '/utilities/rules']) {
    const response = await fetchHttpResponseCompleteFn(`${baseUrl}${pathname}`, {
      requestTimeoutMs: MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
      headers: requestHeaders,
    });
    if (!response?.ok) {
      reportFailure(pathname === '/utilities/problematic-files'
        ? 'problematic-files' : 'rules', response);
      return false;
    }
  }
  return true;
}

// Starts a Full Rescan as the app bar does (POST /refresh-api, the session's CSRF token from a read) and waits
// until it has finished and every background owner is idle again.
async function settleScanFunctionalFixture(child, port, options = {}) {
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn || fetchHttpResponseComplete;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const timeoutMs = Number(options.timeoutMs || MANAGED_SETTLE_SCAN_TIMEOUT_MS);
  const scanName = 'Full Rescan';
  const baseUrl = `http://127.0.0.1:${port}`;
  const requestHeaders = options.requestHeaders || {};
  const readStatus = async () => {
    const response = await fetchHttpResponseCompleteFn(`${baseUrl}/status`, {
      requestTimeoutMs: 5000, headers: requestHeaders,
    });
    let status = null;
    try {
      status = response?.ok ? JSON.parse(String(response.body || '')) : null;
    } catch {
      status = null;
    }
    return { response, status };
  };
  const before = await readStatus();
  const csrfPair = cookiePair(before.response?.setCookieHeaders, '__Host-album_haven_csrf');
  if (!before.status || !csrfPair) {
    throw new Error(`Managed functional fixture could not read its status and CSRF token before its ${scanName}.`);
  }
  const startedGeneration = Number(before.status.scan_generation || 0);
  const refresh = await fetchHttpResponseCompleteFn(`${baseUrl}/refresh-api`, {
    method: 'POST',
    requestTimeoutMs: 30000,
    headers: {
      ...requestHeaders,
      Cookie: [requestHeaders.Cookie, csrfPair].filter(Boolean).join('; '),
      'Content-Type': 'application/json',
      Origin: baseUrl,
      'x-album-haven-csrf': csrfPair.slice(csrfPair.indexOf('=') + 1),
    },
    body: JSON.stringify({ full_rescan: true }),
  });
  if (!refresh?.ok) {
    throw new Error(`Managed functional fixture ${scanName} was refused with HTTP ${Number(refresh?.statusCode || 0)}.`);
  }
  const deadline = nowFn() + timeoutMs;
  let last = before.status;
  while (nowFn() <= deadline) {
    if (child.exitCode !== null && child.exitCode !== undefined) {
      throw new Error(`Managed functional fixture app exited during its ${scanName} with code ${String(child.exitCode)}.`);
    }
    last = (await readStatus()).status || last;
    if (Number(last?.scan_generation || 0) > startedGeneration && last?.scan_in_progress === false) {
      if (last.scan_outcome !== 'completed') {
        throw new Error(`Managed functional fixture ${scanName} ended ${String(last.scan_outcome)}.`);
      }
      return (options.waitForFunctionalFixtureBackgroundIdleFn || waitForFunctionalFixtureBackgroundIdle)(child, port, {
        fetchHttpResponseCompleteFn,
        requestHeaders,
        sleepFn,
        nowFn,
        timeoutMs,
      });
    }
    await sleepFn(500);
  }
  throw new Error(`Timed out after ${timeoutMs} ms waiting for the managed functional fixture ${scanName}. `
    + `Last status: ${JSON.stringify(last)}`);
}

async function waitForFunctionalFixtureBackgroundIdle(child, port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS);
  const pollIntervalMs = Number(options.pollIntervalMs || 250);
  const stablePollCount = Math.max(1, Number(options.stablePollCount || 2));
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn
    || fetchHttpResponseComplete;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const statusUrl = `http://127.0.0.1:${port}/status`;
  const deadline = nowFn() + timeoutMs;
  let consecutiveIdlePolls = 0;
  let lastStatus = null;

  while (nowFn() <= deadline) {
    if (child.exitCode !== null && child.exitCode !== undefined) {
      throw new Error(
        `Managed functional fixture app exited before background readiness with code ${String(child.exitCode)}.`,
      );
    }
    const response = await fetchHttpResponseCompleteFn(statusUrl, {
      requestTimeoutMs: Math.min(timeoutMs, 5000),
      headers: { ...(options.requestHeaders || {}) },
    });
    try {
      lastStatus = response?.ok ? JSON.parse(String(response.body || '')) : null;
    } catch {
      lastStatus = null;
    }
    const idle = Boolean(
      lastStatus
      && lastStatus.scan_in_progress === false
      && lastStatus.relations_in_progress === false
      && lastStatus.covers_in_progress === false
      && lastStatus.pending_cover_refresh_after_scan === false
      // Absent on an app without the Problematic Files index (older fixtures).
      && lastStatus.problematic_index_in_progress !== true
      // The one-time file identity backfill (migration 0358) stats every file after start-up, and the folder
      // file count backfill (migration 0362) walks every root, and the empty album retirement (migration 0431)
      // walks every album and artist; the started image keeps their completions, so
      // no case pays for them. Absent on an app without them; the shard runner checks their persisted
      // completion (functional-golden-image.py backfills), so a backfill not yet started never reads as done.
      && lastStatus.file_identity_backfill_in_progress !== true
      && (lastStatus.folder_file_counts_backfill === null || lastStatus.folder_file_counts_backfill === undefined)
      && (lastStatus.empty_album_retirement_backfill ?? null) === null
      // The one-time read of stored files without a length (migration 0954).
      && (lastStatus.audio_read_check_backfill ?? null) === null
      // The one-time grouping passes (migration 0464): regroup, carry and copy labels after start-up.
      && (lastStatus.grouping_passes ?? null) === null
    );
    consecutiveIdlePolls = idle ? consecutiveIdlePolls + 1 : 0;
    if (consecutiveIdlePolls >= stablePollCount) return;
    await sleepFn(pollIntervalMs);
  }
  throw new Error(
    `Timed out after ${timeoutMs} ms waiting for functional fixture background work to become idle at `
    + `${statusUrl}. Last status: ${JSON.stringify(lastStatus)}`,
  );
}

// A restored fixture database fills the Problematic Files index once after startup (about
// 3.5 min on a real library); tests start once it is ready, outside their own time limits.
const MANAGED_PROBLEMATIC_INDEX_TIMEOUT_MS = 15 * 60 * 1000;

async function waitForProblematicIndexReady(child, port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || MANAGED_PROBLEMATIC_INDEX_TIMEOUT_MS);
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn || fetchHttpResponseComplete;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const statusUrl = `http://127.0.0.1:${port}/status`;
  const deadline = nowFn() + timeoutMs;
  let lastStatus = null;
  while (nowFn() <= deadline) {
    if (child.exitCode !== null && child.exitCode !== undefined) {
      throw new Error(`Managed app exited before its Problematic Files index was ready (code ${String(child.exitCode)}).`);
    }
    const response = await fetchHttpResponseCompleteFn(statusUrl, {
      requestTimeoutMs: 5000,
      headers: { ...(options.requestHeaders || {}) },
    });
    try {
      lastStatus = response?.ok ? JSON.parse(String(response.body || '')) : null;
    } catch {
      lastStatus = null;
    }
    if (isProblematicIndexReady(lastStatus)) return;
    await sleepFn(1000);
  }
  throw new Error(
    `Timed out after ${timeoutMs} ms waiting for the Problematic Files index at ${statusUrl}. `
    + `Last status: ${JSON.stringify(lastStatus?.problematic_index_in_progress)}`,
  );
}

async function waitForManagedIsolatedAppReady(child, port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || MANAGED_ISOLATED_APP_STARTUP_TIMEOUT_MS);
  const pollIntervalMs = Number(options.pollIntervalMs || 100);
  const probeHttpStatusReadyFn = options.probeHttpStatusReadyFn || probeHttpStatusReady;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const getLaunchErrorFn = options.getLaunchErrorFn || (() => null);
  const healthUrl = `http://127.0.0.1:${port}/health`;
  const deadline = nowFn() + timeoutMs;
  while (nowFn() <= deadline) {
    const launchError = getLaunchErrorFn();
    if (launchError) {
      throw new Error(`Managed isolated app failed before readiness: ${launchError.message || launchError}`);
    }
    if (child.exitCode !== null && child.exitCode !== undefined) {
      throw new Error(`Managed isolated app exited before readiness with code ${String(child.exitCode)}.`);
    }
    if (await probeHttpStatusReadyFn(healthUrl, options)) {
      return;
    }
    await sleepFn(pollIntervalMs);
  }
  throw new Error(`Timed out after ${timeoutMs} ms waiting for managed isolated app at ${healthUrl}.`);
}

function waitForDirectChildExit(child, options = {}) {
  const timeoutMs = Number(options.timeoutMs || RECLAIMED_PROCESS_EXIT_TIMEOUT_MS);
  const setTimeoutFn = options.setTimeoutFn || setTimeout;
  const clearTimeoutFn = options.clearTimeoutFn || clearTimeout;
  if (child.exitCode !== null && child.exitCode !== undefined) {
    return Promise.resolve();
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    let timer = null;
    const finish = (error) => {
      if (settled) return;
      settled = true;
      clearTimeoutFn(timer);
      child.removeListener('exit', onExit);
      child.removeListener('close', onExit);
      if (error) reject(error);
      else resolve();
    };
    const onExit = () => finish();
    timer = setTimeoutFn(() => {
      finish(new Error(`Timed out after ${timeoutMs} ms aborting managed isolated app PID ${child.pid}.`));
    }, timeoutMs);
    child.once('exit', onExit);
    child.once('close', onExit);
  });
}

async function abortManagedIsolatedAppStartup(child, options = {}) {
  const waitForDirectChildExitFn = options.waitForDirectChildExitFn || waitForDirectChildExit;
  const exitPromise = waitForDirectChildExitFn(child, {
    timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
  });
  child.kill('SIGKILL');
  await exitPromise;
}

async function startManagedIsolatedApp(childEnv, options = {}) {
  const spawnFn = options.spawnFn || spawn;
  const port = Number(options.port || childEnv.PLAYWRIGHT_PORT || 4173);
  const providerPort = Number(options.providerPort || childEnv.PLAYWRIGHT_PROVIDER_PORT || port + 2);
  const stdout = options.stdout || process.stdout;
  const stderr = options.stderr || process.stderr;
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn || readProcessCreationIdentity;
  const managedEnv = buildAndAssertProviderWriteSafeEnv(buildIsolatedLibraryCleanupEnv({
    ...childEnv,
    [MANAGED_ISOLATED_APP_ENV]: '1',
    PLAYWRIGHT_PORT: String(port),
    PLAYWRIGHT_PROVIDER_PORT: String(providerPort),
    ALBUM_HAVEN_FAKE_E2E_PROVIDER_BASE_URL: `http://127.0.0.1:${providerPort}`,
  }));
  const child = spawnFn(
    resolvePlaywrightPython(managedEnv),
    [
      ISOLATED_LIBRARY_APP_PATH,
      '--port',
      String(port),
      '--provider-port',
      String(providerPort),
      ...(options.seedAllFunctionalCoverMisses
        ? ['--seed-all-functional-cover-misses']
        : []),
    ],
    {
      cwd: repoRoot,
      env: managedEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
      shell: false,
      windowsHide: true,
    },
  );
  let spawnHandedOff = false;
  if (typeof options.onSpawnFn === 'function') {
    options.onSpawnFn(child);
    spawnHandedOff = true;
  }
  // A copy of the app's log for the case to read (ALBUM_HAVEN_SCAN_APP_LOG_PATH), when the runner names one.
  const appLogPath = String(managedEnv.ALBUM_HAVEN_SCAN_APP_LOG_PATH || '').trim();
  const appendAppLog = appLogPath ? (chunk) => fs.appendFileSync(appLogPath, chunk) : () => {};
  child.stdout?.on('data', (chunk) => { stdout.write(chunk); appendAppLog(chunk); });
  child.stderr?.on('data', (chunk) => { stderr.write(chunk); appendAppLog(chunk); });
  let launchError = null;
  child.once('error', (error) => {
    launchError = error;
  });
  try {
    child.albumHavenCreationIdentity = readProcessCreationIdentityFn(child.pid);
    if (!child.albumHavenCreationIdentity) {
      throw new Error('Managed isolated app process had no creation identity after launch.');
    }
    await waitForManagedIsolatedAppReady(child, port, {
      ...options,
      getLaunchErrorFn: () => launchError,
    });
    markInvocation('app-healthy', { env: childEnv });
    if (String(childEnv.ALBUM_HAVEN_FIXTURE_PROFILE || '').trim() === 'functional-core') {
      const authenticateFunctionalFixtureFn = options.authenticateFunctionalFixtureFn
        || authenticateFunctionalFixture;
      const requestHeaders = await authenticateFunctionalFixtureFn(port, {
        fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
        sessionFile: childEnv[WORKER_SESSION_FILE_ENV],
      });
      markInvocation('session-ready', { env: childEnv });
      const prewarmFunctionalFixtureFn = options.prewarmFunctionalFixtureFn
        || prewarmFunctionalFixture;
      const warmed = await prewarmFunctionalFixtureFn(port, {
        fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
        requestHeaders,
        diagnosticWriteFn: (line) => stderr.write(line),
      });
      if (!warmed) {
        throw new Error(
          `Managed functional fixture did not complete its gallery and cover warmup on port ${port}.`,
        );
      }
      markInvocation('app-prewarmed', { env: childEnv });
      const waitForFunctionalFixtureBackgroundIdleFn = (
        options.waitForFunctionalFixtureBackgroundIdleFn
        || waitForFunctionalFixtureBackgroundIdle
      );
      await waitForFunctionalFixtureBackgroundIdleFn(child, port, {
        fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
        requestHeaders,
      });
      markInvocation('app-background-idle', { env: childEnv });
      const settleScan = String(childEnv[SETTLE_SCAN_ENV] || '').trim();
      if (settleScan && !SETTLE_SCAN_MODES.includes(settleScan)) {
        throw new Error(`${SETTLE_SCAN_ENV} must be one of ${SETTLE_SCAN_MODES.join(', ')}, not ${settleScan}.`);
      }
      if (String(childEnv[SETTLE_ONLY_ENV] || '').trim() === '1' && settleScan) {
        await (options.settleScanFunctionalFixtureFn || settleScanFunctionalFixture)(child, port, {
          fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
          waitForFunctionalFixtureBackgroundIdleFn,
          requestHeaders,
        });
      }
    } else if (options.waitForProblematicIndex !== false && childEnv.ALBUM_HAVEN_FIXTURE_PROFILE) {
      // Every fixture profile provisions the fixture login (isolatedLibraryApp.py) and has a Problematic Files
      // index, so a failed sign-in fails startup instead of skipping the wait.
      const authenticateFn = options.authenticateFunctionalFixtureFn || authenticateFunctionalFixture;
      let requestHeaders;
      try {
        requestHeaders = await authenticateFn(port, {
          fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
        });
      } catch (error) {
        throw new Error(
          `Fixture profile ${childEnv.ALBUM_HAVEN_FIXTURE_PROFILE} could not sign in to wait for its `
          + `Problematic Files index on port ${port}: ${error.message}`,
          { cause: error },
        );
      }
      await (options.waitForProblematicIndexReadyFn || waitForProblematicIndexReady)(child, port, {
        fetchHttpResponseCompleteFn: options.fetchHttpResponseCompleteFn,
        requestHeaders,
      });
    }
    return child;
  } catch (error) {
    if (!spawnHandedOff) {
      try {
        await stopManagedIsolatedApp(child, [port, providerPort], options);
      } catch (_cleanupError) {
        // Preserve the startup/readiness error for direct callers.
      }
    }
    throw error;
  }
}

// The app's .NET creation ticks (readProcessCreationIdentity) at a Date.now() time, to compare a process's
// creation with the app's exit.
function creationTicksAt(epochMs) {
  return BigInt(Math.floor(epochMs)) * 10000n + 621355968000000000n;
}

// Asks a started app to stop cleanly (isolatedLibraryApp.py /app-fixture/control shutdown: uvicorn's graceful
// shutdown, then the app's own cleanup) and waits for its direct child process to exit. True once it has exited;
// false when the request is refused or it does not exit within RECLAIMED_PROCESS_EXIT_TIMEOUT_MS.
async function requestManagedIsolatedAppShutdown(child, providerPort, options = {}) {
  if (child.exitCode !== null && child.exitCode !== undefined) return true;
  if (!Number.isInteger(providerPort) || providerPort <= 0) return false;
  const fetchHttpResponseCompleteFn = options.fetchHttpResponseCompleteFn || fetchHttpResponseComplete;
  const waitForDirectChildExitFn = options.waitForDirectChildExitFn || waitForDirectChildExit;
  const answer = await fetchHttpResponseCompleteFn(`http://127.0.0.1:${providerPort}/app-fixture/control`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'shutdown' }),
    requestTimeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
  });
  // An app that exits as it answers may close the connection first: its exit is the answer.
  const exitedAlready = child.exitCode !== null && child.exitCode !== undefined;
  if (!answer.ok && !exitedAlready) return false;
  return waitForDirectChildExitFn(child, { timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS })
    .then(() => true, () => false);
}

// One snapshot after a clean exit: the app's descendants created before it exited that are still running. A
// process that took the app's PID afterwards, and its children, were created after the exit and are not counted.
// A survivor is a descendant created while the app ran: not before it, and not after it exited. The walk,
// measured from the app's own start, already drops an older process that lists the app's reused PID as its
// parent; this window also drops a later process that took a dead child's PID.
// The snapshot does not block the wrapper: the stop checks its ports while PowerShell lists the processes. It has
// no time limit of its own, as when it blocked.
async function survivingManagedIsolatedAppProcesses(child, exitedAtMs, options = {}) {
  const readProcessTreeIdentitiesFn = options.readProcessTreeIdentitiesFn
    || ((pid, snapshotOptions) => readProcessTreeIdentitiesAsync(pid, { ...snapshotOptions, timeoutMs: 0 }));
  const ticks = (value) => (/^\d+$/.test(String(value || '')) ? BigInt(value) : null);
  const startTicks = ticks(child.albumHavenCreationIdentity);
  if (startTicks === null) return [];
  const exitTicks = creationTicksAt(exitedAtMs);
  const tree = await readProcessTreeIdentitiesFn(child.pid, { rootCreationIdentity: child.albumHavenCreationIdentity });
  const imageByPid = new Map(tree.map((identity) => [identity.pid, identity.processName]));
  return tree.filter((identity) => {
    const created = ticks(identity.creationIdentity);
    return identity.depth > 0 && created !== null && created >= startTicks && created <= exitTicks;
  }).map((identity) => ({ ...identity, parentProcessName: imageByPid.get(identity.parentPid) }));
}

// Which survivor was stopped or refused its kill, and under what parent: image names only, never a command line or path.
function survivorDetail(survivor) {
  const image = (value) => (/^[\w.-]{1,64}$/.test(String(value || '')) ? String(value) : 'unknown');
  return {
    pid: survivor.pid,
    image: image(survivor.processName),
    parentPid: survivor.parentPid,
    parentImage: image(survivor.parentProcessName),
  };
}

// The isolated app's exit code when it had to kill its background worker (WORKER_KILLED_EXIT_CODE in
// tests/e2e/support/isolatedLibraryApp.py).
const ISOLATED_APP_WORKER_KILLED_EXIT_CODE = 87;

async function stopManagedIsolatedApp(child, ports, options = {}) {
  if (!child) return;
  const startedAt = Date.now();
  const expectedCreationIdentity = String(child.albumHavenCreationIdentity || '');
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn || readProcessCreationIdentity;
  const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
  const waitForReclaimedProcessesExitedFn = options.waitForReclaimedProcessesExitedFn
    || waitForReclaimedProcessesExited;
  const waitForPortReleasedFn = options.waitForPortReleasedFn || waitForPortReleased;
  const timingWriteFn = options.timingWriteFn || ((line) => process.stdout.write(line));
  const stopLogFn = options.stopLogFn || ((line) => process.stderr.write(line));
  const uniquePorts = [...new Set(Array.isArray(ports) ? ports : [])];
  // Both ports at once, each under the same stability rule.
  const waitForPortsReleased = () => Promise.all(uniquePorts.map((port) => waitForPortReleasedFn(port, {
    timeoutMs: MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS,
    pollIntervalMs: 250,
    // The owned process tree has already exited with its creation identity
    // verified. A stable exclusive bind proves that each loopback port is
    // reusable, including when an unrelated process races to claim it,
    // without repeatedly launching the expensive Windows TCP-owner probe.
    readPortOwningProcessesFn: () => [],
  })));
  let stop = 'aborted-startup';
  let workerKilled = false;
  let exitedAt = null;
  let portsReleased = null;
  if (!expectedCreationIdentity) {
    await (options.abortManagedIsolatedAppStartupFn || abortManagedIsolatedAppStartup)(child, options);
  } else if (await (options.requestManagedIsolatedAppShutdownFn || requestManagedIsolatedAppShutdown)(
    child, Number(uniquePorts[1]), options,
  )) {
    stop = 'clean';
    exitedAt = Date.now();
    workerKilled = child.exitCode === ISOLATED_APP_WORKER_KILLED_EXIT_CODE;
    // The app has exited, so its ports are checked while the one process snapshot is taken: run 51516459140
    // spent 0.5 s on the snapshot and then 0.77 s on the ports, at every stop. The check and its rule are the
    // same. Two checks never probe one port at once, so every path below waits for this one to end; a survivor
    // may have held a port, so after one the ports are checked again once it has gone.
    const firstPortsCheck = waitForPortsReleased();
    const firstPortsCheckEnded = firstPortsCheck.then(() => {}, () => {});
    const survivors = await survivingManagedIsolatedAppProcesses(child, exitedAt, options).catch(async (error) => {
      await firstPortsCheckEnded;
      throw error;
    });
    if (!survivors.length) {
      portsReleased = firstPortsCheck;
    } else {
      try {
        stop = 'clean-with-survivors';
        // A refused kill is not a failure yet: the bounded wait below decides, by the survivor's own identity.
        const refused = [];
        for (const survivor of survivors) {
          try {
            const killedPids = stopProcessTreeFn(survivor.pid, { expectedCreationIdentity: survivor.creationIdentity });
            // The PIDs this lane really killed for each survivor (none when its PID was reused), so a kill reaching
            // another lane's process can be proven or ruled out.
            stopLogFn(`[managed-app-stop-killed] ${JSON.stringify({
              ...survivorDetail(survivor),
              killedPids: killedPids ?? [],
            })}\n`);
          } catch (error) {
            if (error?.code !== 'EPERM') throw error;
            const detail = survivorDetail(survivor);
            refused.push(detail);
            stopLogFn(`[managed-app-stop-refused] ${JSON.stringify(detail)}\n`);
          }
        }
        try {
          await waitForReclaimedProcessesExitedFn(survivors, {
            timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
            pollIntervalMs: 250,
          });
        } catch (error) {
          if (!refused.length) throw error;
          const named = refused.map(({ pid, image, parentPid, parentImage }) => (
            `pid=${pid} image=${image} parentPid=${parentPid} parentImage=${parentImage}`));
          throw new Error(`A survivor refused its kill and was still running after ${RECLAIMED_PROCESS_EXIT_TIMEOUT_MS} ms: `
            + `${named.join('; ')}. ${error.message}`);
        }
      } finally {
        await firstPortsCheckEnded;
      }
    }
  } else {
    // Not stopped cleanly: the identity-checked forced stop of the whole tree.
    stop = 'forced';
    const currentIdentity = readProcessCreationIdentityFn(child.pid);
    if (currentIdentity && currentIdentity !== expectedCreationIdentity) {
      throw new Error(`Managed isolated app PID ${child.pid} changed creation identity before teardown.`);
    }
    if (currentIdentity === expectedCreationIdentity) {
      stopProcessTreeFn(child.pid, { expectedCreationIdentity });
      await waitForReclaimedProcessesExitedFn([
        { pid: child.pid, creationIdentity: expectedCreationIdentity },
      ], {
        timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
        pollIntervalMs: 250,
      });
    }
  }
  const processesStoppedAt = Date.now();
  // portsMs is what the ports still took once the processes were known to be gone.
  const released = await (portsReleased || waitForPortsReleased());
  const unreleased = uniquePorts.find((_port, index) => !released[index]);
  timingWriteFn(`[managed-app-stop-timing] ${JSON.stringify({
    stop,
    processesMs: processesStoppedAt - startedAt,
    ...(exitedAt === null ? {} : { exitMs: exitedAt - startedAt, snapshotMs: processesStoppedAt - exitedAt }),
    portsMs: Date.now() - processesStoppedAt,
  })}\n`);
  if (unreleased !== undefined) {
    throw new Error(`Managed isolated app port ${unreleased} was not reusable after teardown.`);
  }
  if (workerKilled) {
    // Thrown last, so the processes and ports above are already settled for the next start.
    throw new Error('The background worker did not exit by itself when the app stopped, and was killed; its log tail is above.');
  }
  return stop;
}

function retryTransientControlFileOperation(operation, options = {}) {
  const nowFn = options.nowFn || Date.now;
  const sleepSyncFn = options.sleepSyncFn
    || ((ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms));
  const deadline = nowFn() + CONTROL_FILE_RETRY_LIMIT_MS;
  for (;;) {
    try {
      return operation();
    } catch (error) {
      if (!CONTROL_FILE_TRANSIENT_CODES.has(error?.code) || nowFn() >= deadline) throw error;
      sleepSyncFn(CONTROL_FILE_RETRY_INTERVAL_MS);
    }
  }
}

function writeJsonAtomically(targetPath, value, options = {}) {
  const temporaryPath = `${targetPath}.${process.pid}.${randomBytes(8).toString('hex')}.tmp`;
  fs.writeFileSync(temporaryPath, `${JSON.stringify(value)}\n`, 'utf8');
  try {
    retryTransientControlFileOperation(() => {
      fs.rmSync(targetPath, { force: true });
      fs.renameSync(temporaryPath, targetPath);
    }, options);
  } finally {
    fs.rmSync(temporaryPath, { force: true });
  }
}

// A raw file or process error keeps its code, and gains a message naming the control step and
// system call, so the wrapper's error line says where it happened without quoting a path.
function describeControlStepFailure(error, phase) {
  if (!error?.syscall || error.lifecycle || error.exitCode !== undefined) return error;
  const described = new Error(`Managed app control step ${phase} failed: ${error.syscall} ${error.code}`);
  described.code = error.code;
  described.cause = error;
  return described;
}

async function cleanupManagedWatcherFixture(childEnv, options = {}) {
  const { resolveWritableFixtureMediaRoot } = await import('../tests/e2e/helpers/fixtureMediaRoot.js');
  const ownedDirectoryName = String(options.ownedDirectoryName || 'watcher-reconciliation').trim();
  if (!['watcher-reconciliation', 'watcher-artist-collation-curly', 'watcher-grouped-feature-credit', 'gallery-native-response-overlap', 'generated-preview-storage', 'disc-part-folder-duplicates', 'problematic-files-missing-album', 'watcher-problematic-live', 'watcher-rule-gone', 'auto-apply-first-cover', 'problematic-files-owner-defects', 'cue-structure-boundary', 'missing-track-playback', 'watcher-cover-shuffle', 'watcher-full-size-art', 'watcher-saved-covers', 'watcher-release-save', 'cue-sheet-without-album', 'lossless-formats-playback', 'lossy-formats-playback', 'watcher-viewer-arrows', 'watcher-viewer-steps', 'damaged-audio-files', 'files-missing', 'problematic-gone-entry', 'loose-entry-supposed-artist'].includes(ownedDirectoryName)) {
    throw new Error('Watcher cleanup requires a runner-owned directory identity.');
  }
  const mediaRoot = resolveWritableFixtureMediaRoot(childEnv, {
    allowedProfiles: ['functional-core', 'synthetic-large-library', 'utility-problematic-files'],
  });
  const ownedRoot = path.join(mediaRoot, 'cases', ownedDirectoryName);
  const result = (options.runCommandFn || runCommand)(resolvePlaywrightPython(childEnv), [
    '-m', 'tests.e2e.support.watcherFixture', '--owned-root', ownedRoot,
  ], { cwd: repoRoot, env: childEnv, timeout: ISOLATED_LIBRARY_CLEANUP_TIMEOUT_MS });
  if (result.error || result.signal || result.status !== 0) {
    console.error(`[watcher-inventory-cleanup] ${JSON.stringify(watcherCleanupFailureKind(result))}`);
    throw new Error('Runner-owned watcher inventory cleanup failed; evidence retained.');
  }
}

// The cleanup module's last stderr line names the failure's kind; its messages can carry fixture paths.
function watcherCleanupFailureKind(result) {
  const lastLine = String(result.stderr || '').trim().split(/\r?\n/u).pop() || '';
  let reported = {};
  try { reported = JSON.parse(lastLine); } catch (_error) { /* not the module's own report */ }
  const counts = watcherCleanupCounts(reported?.counts);
  return {
    status: Number.isInteger(result.status) ? result.status : null,
    signal: result.signal ? String(result.signal) : null,
    spawnError: result.error?.code ? String(result.error.code) : null,
    error: /^\w{1,64}$/u.test(String(reported?.error || '')) ? reported.error : null,
    sqlstate: /^\w{5}$/u.test(String(reported?.sqlstate || '')) ? reported.sqlstate : null,
    // A refused check's counts (watcherFixture.WatcherCleanupRefused): short names and integers only.
    ...(counts ? { counts } : {}),
  };
}

function watcherCleanupCounts(counts) {
  if (!counts || typeof counts !== 'object' || Array.isArray(counts)) return null;
  const entries = Object.entries(counts)
    .filter(([name, value]) => /^[a-z_]{1,40}$/u.test(name) && (value === null || Number.isInteger(value)))
    .slice(0, 8);
  return entries.length ? Object.fromEntries(entries) : null;
}

function createManagedIsolatedAppRestartController(options = {}) {
  const {
    childEnv,
    ownedIsolatedTempRoot,
    initialChild,
    ports = [],
  } = options;
  if (!childEnv || typeof childEnv !== 'object') {
    throw new Error('Managed isolated restart controller requires a child environment.');
  }
  if (!ownedIsolatedTempRoot) {
    throw new Error('Managed isolated restart controller requires a runner-owned temp root.');
  }

  const resolvedOwnedRoot = path.resolve(ownedIsolatedTempRoot);
  const controlDirectory = path.resolve(resolvedOwnedRoot, 'restart-control');
  if (path.dirname(controlDirectory) !== resolvedOwnedRoot) {
    throw new Error('Managed isolated restart control directory escaped its runner-owned temp root.');
  }
  fs.mkdirSync(controlDirectory, { recursive: true });
  childEnv[MANAGED_ISOLATED_RESTART_CONTROL_DIR_ENV] = controlDirectory;

  const requestPath = path.join(controlDirectory, MANAGED_ISOLATED_RESTART_REQUEST_FILE);
  const ackPath = path.join(controlDirectory, MANAGED_ISOLATED_RESTART_ACK_FILE);
  fs.rmSync(requestPath, { force: true });
  fs.rmSync(ackPath, { force: true });
  const startManagedIsolatedAppFn = options.startManagedIsolatedAppFn || startManagedIsolatedApp;
  const stopManagedIsolatedAppFn = options.stopManagedIsolatedAppFn || stopManagedIsolatedApp;
  const cleanupWatchedInventoryFn = options.cleanupWatchedInventoryFn || cleanupManagedWatcherFixture;
  const onCurrentChildChanged = options.onCurrentChildChanged || (() => {});
  const resolvedAppPort = Number(options.port || ports[0] || childEnv.PLAYWRIGHT_PORT || 4173);
  const resolvedProviderPort = Number(
    options.providerPort || ports[1] || childEnv.PLAYWRIGHT_PROVIDER_PORT || resolvedAppPort + 2,
  );
  const seedAllFunctionalCoverMisses = options.seedAllFunctionalCoverMisses === true;
  const managedPorts = [resolvedAppPort, resolvedProviderPort];
  const pollIntervalMs = Number(
    options.pollIntervalMs || MANAGED_ISOLATED_RESTART_POLL_INTERVAL_MS,
  );
  const setTimeoutFn = options.setTimeoutFn || setTimeout;
  const clearTimeoutFn = options.clearTimeoutFn || clearTimeout;
  const controlFileRetryOptions = { nowFn: options.nowFn, sleepSyncFn: options.sleepSyncFn };

  let currentChild = initialChild || null;
  let currentChildRecord = null;
  let childGeneration = 0;
  let failure = null;
  let closed = false;
  let pollTimer = null;
  let activeRequestPromise = null;
  let lastProcessedNonce = '';
  let resolveFailureSignal;
  const failureSignal = new Promise((resolve) => {
    resolveFailureSignal = resolve;
  });

  const recordFailure = (error) => {
    if (failure) return failure;
    failure = error instanceof Error ? error : new Error(String(error));
    resolveFailureSignal(failure);
    return failure;
  };

  const observeCurrentChild = (child, phase) => {
    if (!child) {
      currentChildRecord = null;
      return;
    }
    const record = {
      child,
      generation: ++childGeneration,
      intentionalStop: false,
      phase: String(phase || 'playwright-run'),
      terminated: false,
    };
    currentChildRecord = record;
    const observeTermination = (event, exitCode, signal) => {
      if (record.terminated) return;
      record.terminated = true;
      if (record.intentionalStop || record !== currentChildRecord || failure) return;
      const termination = {
        generation: record.generation,
        pid: Number.isInteger(Number(child.pid)) ? Number(child.pid) : null,
        creationIdentity: String(child.albumHavenCreationIdentity || '') || null,
        event,
        exitCode: Number.isInteger(exitCode) ? exitCode : null,
        signal: signal ? String(signal) : null,
        phase: record.phase,
        timestamp: new Date().toISOString(),
      };
      const error = new Error(
        `Managed isolated app generation ${record.generation} PID ${String(termination.pid)} unexpectedly exited.`,
      );
      error.code = 'MANAGED_ISOLATED_APP_UNEXPECTED_EXIT';
      error.lifecycle = {
        exitReason: 'managed-isolated-app-unexpected-exit',
        managedIsolatedAppExit: termination,
      };
      recordFailure(error);
    };
    child.once('exit', (exitCode, signal) => observeTermination('exit', exitCode, signal));
    child.once('close', (exitCode, signal) => observeTermination('close', exitCode, signal));
    if (child.exitCode !== null && child.exitCode !== undefined) {
      observeTermination('exit', child.exitCode, child.signalCode || null);
    }
  };

  const markCurrentChildStopIntentional = (phase) => {
    if (!currentChildRecord || currentChildRecord.child !== currentChild) return;
    currentChildRecord.intentionalStop = true;
    currentChildRecord.phase = String(phase || currentChildRecord.phase);
  };

  const updateCurrentChild = (child, phase = 'playwright-run') => {
    if (currentChild === child && currentChildRecord?.child === child) {
      currentChildRecord.phase = String(phase || currentChildRecord.phase);
      return;
    }
    currentChild = child || null;
    observeCurrentChild(currentChild, phase);
    onCurrentChildChanged(currentChild);
  };

  if (currentChild) observeCurrentChild(currentChild, 'playwright-run');

  const readPendingRequest = () => {
    if (!fs.existsSync(requestPath)) return null;
    let request;
    try {
      request = JSON.parse(retryTransientControlFileOperation(
        () => fs.readFileSync(requestPath, 'utf8'),
        controlFileRetryOptions,
      ));
    } catch (error) {
      if (error?.code === 'ENOENT') return null;
      throw error;
    }
    const nonce = String(request?.nonce || '').trim();
    if (!nonce || nonce.length > 256) {
      throw new Error('Managed isolated restart request requires a valid nonce.');
    }
    const operation = request.operation ?? request.action ?? 'restart';
    if (!['restart', 'stop', 'report-failure', 'watcher-cleanup'].includes(operation)) throw new Error('Unknown managed app lifecycle operation.');
    if (operation === 'watcher-cleanup'
        && Object.keys(request).some((key) => !['nonce', 'operation', 'ownedDirectoryName'].includes(key))) {
      throw new Error('Watcher cleanup accepts only a runner-owned directory identity.');
    }
    // A restart may skip the Loose Tracks part of the deploy step: the production path where that step was
    // skipped or interrupted, so the app starts on an outdated store and rebuilds it while serving.
    const deployStep = request.deployStep === undefined ? 'complete' : String(request.deployStep);
    if (!MANAGED_ISOLATED_DEPLOY_STEPS.includes(deployStep) || (deployStep !== 'complete' && operation !== 'restart')) {
      throw new Error('Managed app restart has an unknown deploy step.');
    }
    const ownedDirectoryName = operation === 'watcher-cleanup'
      ? String(request.ownedDirectoryName || 'watcher-reconciliation').trim()
      : null;
    if (operation === 'watcher-cleanup'
        && !['watcher-reconciliation', 'watcher-artist-collation-curly', 'watcher-grouped-feature-credit', 'gallery-native-response-overlap', 'generated-preview-storage', 'disc-part-folder-duplicates', 'problematic-files-missing-album', 'watcher-problematic-live', 'watcher-rule-gone', 'auto-apply-first-cover', 'problematic-files-owner-defects', 'cue-structure-boundary', 'missing-track-playback', 'watcher-cover-shuffle', 'watcher-full-size-art', 'watcher-saved-covers', 'watcher-release-save', 'cue-sheet-without-album', 'lossless-formats-playback', 'lossy-formats-playback', 'watcher-viewer-arrows', 'watcher-viewer-steps', 'damaged-audio-files', 'files-missing', 'problematic-gone-entry', 'loose-entry-supposed-artist'].includes(ownedDirectoryName)) {
      throw new Error('Watcher cleanup requires a runner-owned directory identity.');
    }
    // A restart may start the app with its device copy switched off (ALBUM_HAVEN_APP_COPY=off).
    const appCopy = request.appCopy ?? null;
    if (appCopy !== null && (operation !== 'restart' || appCopy !== 'off')) {
      throw new Error('A managed restart may only switch the device copy off.');
    }
    // A restart may pace the gallery's catch-up after a restore so its progress can be watched (test-only pacing).
    const galleryCatchUpPacing = request.galleryCatchUpPacing ?? null;
    if (galleryCatchUpPacing !== null && (operation !== 'restart' || galleryCatchUpPacing !== 'observable')) {
      throw new Error('A managed restart may only make the gallery catch-up observable.');
    }
    // A restart may run the library change catch-up that preloaded fixtures leave off.
    const changeCatchUp = request.changeCatchUp ?? null;
    if (changeCatchUp !== null && (operation !== 'restart' || changeCatchUp !== 'on')) {
      throw new Error('A managed restart may only switch the change catch-up on.');
    }
    return { nonce, operation, ownedDirectoryName, deployStep, appCopy, galleryCatchUpPacing, changeCatchUp };
  };

  const processPendingRequest = async () => {
    if (activeRequestPromise) return activeRequestPromise;
    activeRequestPromise = (async () => {
      let request = null;
      let phase = 'read-request';
      try {
        if (failure) throw failure;
        if (closed) return false;
        request = readPendingRequest();
        if (!request || request.nonce === lastProcessedNonce) return false;
        lastProcessedNonce = request.nonce;
        phase = 'clear-acknowledgment';
        retryTransientControlFileOperation(() => fs.rmSync(ackPath, { force: true }), controlFileRetryOptions);

        if (request.operation === 'report-failure') {
          phase = 'fixture-cleanup';
          const error = new Error('Managed fixture cleanup failed; database and fixture evidence retained.');
          error.exitCode = PROCESS_CLEANUP_FAILURE_EXIT_CODE;
          error.lifecycle = { exitReason: 'fake-database-cleanup-error',
            fakeDatabaseCleanup: { status: 'failed', error: safeErrorSummary(error) } };
          // The catch records the terminal failure before publishing its acknowledgment.
          throw error;
        }

        if (currentChild) {
          phase = 'stop-current';
          const childToStop = currentChild;
          markCurrentChildStopIntentional(phase);
          await stopManagedIsolatedAppFn(childToStop, managedPorts);
          if (currentChild === childToStop) updateCurrentChild(null);
        }

        if (request.operation === 'watcher-cleanup') {
          phase = 'fixture-cleanup';
          try {
            await cleanupWatchedInventoryFn(childEnv, {
              ownedDirectoryName: request.ownedDirectoryName,
            });
          } catch (error) {
            error.exitCode = PROCESS_CLEANUP_FAILURE_EXIT_CODE;
            error.lifecycle = { exitReason: 'fake-database-cleanup-error',
              fakeDatabaseCleanup: { status: 'failed', error: safeErrorSummary(error) } };
            throw error;
          }
        }
        if (request.operation === 'stop') {
          phase = 'publish-stopped';
          writeJsonAtomically(ackPath, { nonce: request.nonce, status: 'stopped' }, controlFileRetryOptions);
          return true;
        }
        // The replacement after a fixture's cleanup is the next case's app; an invocation's only case has none.
        if (request.operation === 'watcher-cleanup' && childEnv.ALBUM_HAVEN_E2E_LAST_CASE === '1') {
          phase = 'publish-ready';
          writeJsonAtomically(ackPath, { nonce: request.nonce, status: 'ready' }, controlFileRetryOptions);
          return true;
        }

        phase = 'start-replacement';
        const replacementEnv = {
          ...childEnv,
          [MANAGED_ISOLATED_PRESERVE_ON_SHUTDOWN_ENV]: '1',
          [MANAGED_ISOLATED_REUSE_STATE_ENV]: '1',
          [MANAGED_ISOLATED_DEPLOY_STEP_ENV]: request.deployStep,
          ...(request.appCopy === 'off' ? { ALBUM_HAVEN_APP_COPY: 'off' } : {}),
          ...(request.galleryCatchUpPacing === 'observable' ? {
            ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_ALBUMS: '1',
            ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_PAUSE_MS: '100',
          } : {}),
          ...(request.changeCatchUp === 'on' ? { ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP: 'on' } : {}),
        };
        const replacementChild = await startManagedIsolatedAppFn(replacementEnv, {
          port: resolvedAppPort,
          providerPort: resolvedProviderPort,
          seedAllFunctionalCoverMisses,
          onSpawnFn(child) {
            updateCurrentChild(child, 'start-replacement');
          },
        });
        if (currentChild !== replacementChild) updateCurrentChild(replacementChild, 'start-replacement');
        else if (currentChildRecord) currentChildRecord.phase = 'playwright-run';
        phase = 'publish-ready';
        writeJsonAtomically(ackPath, { nonce: request.nonce, status: 'ready' }, controlFileRetryOptions);
        return true;
      } catch (error) {
        const recordedFailure = recordFailure(describeControlStepFailure(error, phase));
        if (request?.nonce) {
          const safeMessage = String(recordedFailure.message || 'managed app restart failed')
            .replace(/\s+/g, ' ')
            .trim()
            .slice(0, 256);
          writeJsonAtomically(ackPath, {
            nonce: request.nonce,
            status: 'failed',
            phase,
            error: safeMessage || 'managed app restart failed',
          }, controlFileRetryOptions);
        } else {
          fs.rmSync(ackPath, { force: true });
        }
        throw recordedFailure;
      }
    })();

    try {
      return await activeRequestPromise;
    } finally {
      activeRequestPromise = null;
    }
  };

  const schedulePoll = () => {
    if (closed || failure || pollTimer) return;
    pollTimer = setTimeoutFn(async () => {
      pollTimer = null;
      try {
        await processPendingRequest();
      } catch (_error) {
        // The attempt observes getFailure() and fails closed after Playwright returns.
      }
      schedulePoll();
    }, pollIntervalMs);
    pollTimer.unref?.();
  };

  const close = async () => {
    if (closed) return;
    closed = true;
    markCurrentChildStopIntentional('final-cleanup');
    if (pollTimer) {
      clearTimeoutFn(pollTimer);
      pollTimer = null;
    }
    if (activeRequestPromise) {
      try {
        await activeRequestPromise;
      } catch (_error) {
        // The recorded failure remains available through getFailure().
      }
    }
  };

  if (options.autoStart !== false) schedulePoll();

  return {
    controlDirectory,
    requestPath,
    ackPath,
    processPendingRequest,
    getCurrentChild: () => currentChild,
    getFailure: () => failure,
    getFailureSignal: () => failureSignal,
    close,
  };
}

function forceAutomatedPerformanceReportClosedEnv(env = {}) {
  return {
    ...env,
    PLAYWRIGHT_OPEN_PERFORMANCE_REPORT: '0',
  };
}

function runPlaywrightProcess(passthroughArgv, childEnv, runTimeoutMs, options = {}) {
  return new Promise((resolve, reject) => {
    assertProviderWriteSafeEnv(childEnv);
    assertManagedRealDataDatabaseEnv(childEnv, {
      managedGenericRealData: childEnv.PLAYWRIGHT_SERVE_REAL_APP === '1'
        && Boolean(resolveManagedFixtureProfile(passthroughArgv))
        && childEnv.PLAYWRIGHT_ISOLATED_LIBRARY_APP !== '1',
    });
    const expectedFixtureProfile = resolveManagedFixtureProfile(passthroughArgv);
    assertManagedSyntheticLargeFixtureEnv(childEnv, {
      managedSyntheticLarge: Boolean(expectedFixtureProfile),
      expectedFixtureProfile,
    });
    const spawnFn = options.spawnFn || spawn;
    const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
    const reclaimPortFn = options.reclaimPortFn || reclaimPort;
    const waitForPortReleasedFn = options.waitForPortReleasedFn || waitForPortReleased;
    const waitForReclaimedProcessesExitedFn = options.waitForReclaimedProcessesExitedFn
      || waitForReclaimedProcessesExited;
    const readPortOwningProcessesFn = options.readPortOwningProcessesFn || readPortOwningProcesses;
    const readPortOwningProcessIdentitiesFn = options.readPortOwningProcessIdentitiesFn
      || (options.spawnFn ? (() => []) : readPortOwningProcessIdentities);
    const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn
      || (options.spawnFn ? (() => null) : readProcessCreationIdentity);
    const readProcessTreeIdentitiesFn = options.readProcessTreeIdentitiesFn
      || (options.spawnFn ? (() => []) : readProcessTreeIdentities);
    const readCompletionProcessTreeIdentitiesFn = options.readProcessTreeIdentitiesFn
      || (options.spawnFn ? (() => []) : readProcessTreeIdentitiesAsync);
    const setTimeoutFn = options.setTimeoutFn || setTimeout;
    const clearTimeoutFn = options.clearTimeoutFn || clearTimeout;
    const nowFn = options.nowFn || Date.now;
    const cleanupIsolatedLibraryDatabaseFn = options.cleanupIsolatedLibraryDatabaseFn
      || (options.spawnFn ? null : cleanupIsolatedLibraryDatabase);
    const stdout = options.stdout || process.stdout;
    const stderr = options.stderr || process.stderr;
    const processObject = options.processObject || process;
    const servesRealApp = childEnv.PLAYWRIGHT_SERVE_REAL_APP === '1';
    const realAppPort = Number(childEnv.PLAYWRIGHT_REAL_APP_PORT || 5001);
    const supportAppPort = Number(childEnv.PLAYWRIGHT_PORT || 4173);
    const providerPort = Number(childEnv.PLAYWRIGHT_PROVIDER_PORT || supportAppPort + 2);
    const managesSupportAppPort = usesManagedSupportAppPort(passthroughArgv);
    const wrapperOwnsIsolatedApp = childEnv[MANAGED_ISOLATED_APP_ENV] === '1';
    const managedPorts = wrapperOwnsIsolatedApp ? [] : resolveManagedWebServerPorts({
      servesRealApp,
      realAppPort,
      supportAppPort,
      providerPort,
      managesSupportAppPort,
      managesProviderPort: !isScanPerformanceConfig(passthroughArgv),
    });
    const resultNonce = String(options.resultNonce || createPlaywrightResultNonce());
    const finalResultControlRequire = `--require=${JSON.stringify(
      playwrightFinalResultControlPath.replace(/\\/g, '/'),
    )}`;
    const inheritedNodeOptions = String(childEnv.NODE_OPTIONS || '').trim();
    // A run-owned TEMP puts Chrome profiles, and so their crashpad handlers' arguments, under this run's root.
    const ownedTempRoot = options.ownedTempRoot ? path.resolve(options.ownedTempRoot) : '';
    const releaseOrphanedCrashpadHandlersFn = options.releaseOrphanedCrashpadHandlersFn
      || releaseOrphanedCrashpadHandlers;
    const automatedChildEnv = {
      ...forceAutomatedPerformanceReportClosedEnv(childEnv),
      ...(ownedTempRoot ? { TEMP: ownedTempRoot, TMP: ownedTempRoot } : {}),
      [PLAYWRIGHT_FINAL_RESULT_NONCE_ENV]: resultNonce,
      NODE_OPTIONS: inheritedNodeOptions
        ? `${finalResultControlRequire} ${inheritedNodeOptions}`
        : finalResultControlRequire,
    };
    const child = spawnFn(process.execPath, [playwrightCliPath, ...passthroughArgv], {
      cwd: repoRoot,
      env: automatedChildEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    let settlementState = 'running';
    let completionGraceTimer = null;
    let finalizationTimer = null;
    let hardTimeoutTimer = null;
    let crashpadReleaseTimer = null;
    let combinedOutput = '';
    let stdoutOutput = '';
    let terminalSummaryWritten = false;
    let childExitCode = null;
    let childExitRawCode = null;
    let childExitSignal = null;
    let childClosed = false;
    let childCloseCode = null;
    let childCloseSignal = null;
    let childStopRequested = false;
    let stopReason = 'none';
    let childProcessError = null;
    let portCleanupCompleted = false;
    let cleanupOutcome = 'not-started';
    let reporterFinalizing = false;
    let reporterFailureLatched = false;
    let processFailureLatchWritten = false;
    let terminalCollectionFailureObserved = false;
    let testsCompleteObserved = false;
    let completionPhaseStartedAt = null;
    let authoritativeFinalObserved = false;
    let hardTimeoutExpired = false;
    let mismatchDiagnosticWritten = false;
    const abortSignal = options.signal;
    let abortReason = null;
    let abortHandler = null;
    let managedRunProcessOwners = [];
    const managedLaunchRootsByPid = new Map();
    const reclaimedProcessOwners = [];
    const portReclaimErrors = [];
    const completionSnapshotAbort = new AbortController();
    let completionSnapshotUnavailable = false;
    const recordPortReclaimError = (error, phase, port, pid = null) => {
      ownedCleanupDiagnostics.set(error, {
        phase, port, pid,
        error: safeErrorSummary(error),
        message: sanitizeOwnedCleanupText(error?.message, childEnv),
      });
      portReclaimErrors.push(error);
    };
    const lifecycle = {
      authoritativeResult: null,
      listOnly: isListOnlyCommand(passthroughArgv),
      fakeDatabaseCleanup: {
        status: 'not-required',
        error: null,
      },
      exitReason: 'running',
    };

    const refreshAuthoritativeResult = () => {
      lifecycle.authoritativeResult = parsePlaywrightFinalResult(stdoutOutput, {
        expectedNonce: resultNonce,
      });
      return lifecycle.authoritativeResult;
    };

    const latchAuthenticatedReporterFailure = (completionSignal) => {
      processObject.exitCode = 1;
      if (processFailureLatchWritten) {
        return;
      }
      processFailureLatchWritten = true;
      const diagnostic = {
        phase: safeClosedValue(completionSignal?.phase, SAFE_FINAL_RESULT_PHASES),
        status: safeClosedValue(completionSignal?.status, SAFE_FINAL_RESULT_STATUSES),
        total: safeNonnegativeInteger(completionSignal?.total),
        completed: safeNonnegativeInteger(completionSignal?.completed),
        failed: safeNonnegativeInteger(completionSignal?.failed),
        skipped: safeNonnegativeInteger(completionSignal?.skipped),
        errors: safeNonnegativeInteger(completionSignal?.errors),
      };
      stderr.write(`[playwright-wrapper-failure-latched] ${JSON.stringify(diagnostic)}\n`);
    };

    const attachLifecycle = (error, exitReason) => {
      lifecycle.exitReason = String(exitReason || 'wrapper-error');
      refreshAuthoritativeResult();
      const nextError = error instanceof Error ? error : new Error(String(error));
      nextError.lifecycle = lifecycle;
      return nextError;
    };

    const emitTerminalSummary = () => {
      if (terminalSummaryWritten) {
        return;
      }
      const summaryText = maybeWritePlaywrightTerminalSummary(combinedOutput, stdout);
      if (summaryText) {
        terminalSummaryWritten = true;
      }
    };

    const clearTimers = () => {
      if (completionGraceTimer) {
        clearTimeoutFn(completionGraceTimer);
        completionGraceTimer = null;
      }
      if (hardTimeoutTimer) {
        clearTimeoutFn(hardTimeoutTimer);
        hardTimeoutTimer = null;
      }
      if (finalizationTimer) {
        clearTimeoutFn(finalizationTimer);
        finalizationTimer = null;
      }
      if (crashpadReleaseTimer) {
        clearTimeoutFn(crashpadReleaseTimer);
        crashpadReleaseTimer = null;
      }
    };

    const finish = (callback) => {
      if (settlementState === 'settled') {
        return;
      }
      settlementState = 'settled';
      clearTimers();
      completionSnapshotAbort.abort();
      if (abortHandler) abortSignal?.removeEventListener('abort', abortHandler);
      callback();
    };

    const stopChildProcess = (reason = 'unspecified') => {
      if (childClosed || childStopRequested) {
        return;
      }
      childStopRequested = true;
      stopReason = String(reason || 'unspecified');
      try {
        stopProcessTreeFn(child.pid);
      } catch (_error) {
        try {
          child.kill();
        } catch (_innerError) {
          // Best-effort cleanup only.
        }
      }
    };

    abortHandler = () => {
      abortReason = abortSignal.reason instanceof Error
        ? abortSignal.reason
        : new Error(String(abortSignal.reason || 'Playwright run aborted.'));
      childProcessError = abortReason;
      stopChildProcess('abort-signal');
      if (childClosed) finish(() => reject(abortReason));
    };
    if (abortSignal?.aborted) abortHandler();
    else abortSignal?.addEventListener('abort', abortHandler, { once: true });

    const emitAuthoritativePassMismatchDiagnostic = (reason) => {
      if (mismatchDiagnosticWritten) {
        return;
      }
      mismatchDiagnosticWritten = true;
      const processError = safeErrorSummary(childProcessError);
      const diagnostic = `[playwright-wrapper-diagnostic] ${JSON.stringify({
        reason: String(reason || 'authoritative-pass-mismatch'),
        childExitCode: childExitRawCode,
        childExitSignal,
        childCloseCode,
        childCloseSignal,
        processError,
        stopReason,
        cleanupOutcome,
      })}\n`;
      combinedOutput += diagnostic;
      stderr.write(diagnostic);
    };

    const emitFinalizationTimeoutDiagnostic = () => {
      let currentOwners = [];
      let snapshotError = null;
      try {
        currentOwners = readProcessTreeIdentitiesFn(child.pid, { timeoutMs: 5000 });
      } catch (error) {
        snapshotError = safeErrorSummary(error);
      }
      const priorOwners = new Map(managedRunProcessOwners.map(owner => [owner.pid, owner]));
      const currentByPid = new Map(currentOwners.map(owner => [owner.pid, owner]));
      const root = priorOwners.get(child.pid);
      const currentRoot = currentByPid.get(child.pid);
      const rootMatches = root && currentRoot?.creationIdentity === root.creationIdentity;
      const owned = new Map(priorOwners);
      if (rootMatches) {
        for (const owner of currentOwners) {
          if (!owned.has(owner.pid)) owned.set(owner.pid, owner);
        }
      }
      if (!owned.has(child.pid)) {
        owned.set(child.pid, { pid: child.pid, parentPid: processObject.pid });
      }
      const processes = [...owned.values()].slice(0, WINDOWS_PROCESS_TREE_MAX_PROCESSES).map(owner => {
        const current = currentByPid.get(owner.pid);
        const executable = String(owner.processName || '').toLowerCase().replace(/\.exe$/, '');
        const safeExecutable = ['node', 'python', 'pythonw', 'chrome', 'chromium', 'msedge', 'firefox', 'pwsh', 'powershell', 'cmd'].includes(executable)
          ? executable : 'other';
        return {
          pid: owner.pid,
          parentPid: owner.pid === child.pid ? processObject.pid : owner.parentPid,
          executable: owner.pid === child.pid ? 'node' : safeExecutable,
          role: owner.pid === child.pid ? 'playwright-cli'
            : ['chrome', 'chromium', 'msedge', 'firefox'].includes(safeExecutable) ? 'browser'
              : safeExecutable === 'node' ? 'node-descendant'
                : ['python', 'pythonw'].includes(safeExecutable) ? 'python-descendant'
                  : ['pwsh', 'powershell', 'cmd'].includes(safeExecutable) ? 'shell' : 'other',
          liveness: snapshotError ? 'unknown'
            : !current ? 'not-observed'
              : current.creationIdentity === owner.creationIdentity && owner.creationIdentity ? 'alive' : 'identity-changed',
        };
      });
      const diagnostic = `[playwright-wrapper-finalization-diagnostic] ${JSON.stringify({
        reason: authoritativeFinalObserved ? 'child-not-closed' : testsCompleteObserved ? 'missing-run-final' : 'collection-finalization-incomplete',
        phase: authoritativeFinalObserved ? 'run-final' : testsCompleteObserved ? 'tests-complete' : 'collection-failure',
        elapsedMs: completionPhaseStartedAt === null ? null : Math.max(0, nowFn() - completionPhaseStartedAt),
        childClosed,
        childExitCode: childExitRawCode,
        snapshotError,
        processes,
      })}\n`;
      combinedOutput += diagnostic;
      stderr.write(diagnostic);
    };

    const completeReporterRun = async (exitCode) => {
      if (reporterFinalizing || settlementState === 'settled') {
        return;
      }
      reporterFinalizing = true;
      settlementState = 'reporter-finalizing';
      // A pending port-owner capture can still record a reclaim error checked below.
      if (managedPorts.length > 0 && pendingCompletionSnapshots > 0) await completionSnapshots;
      if (
        !servesRealApp
        && isDefaultIsolatedLibraryConfig(passthroughArgv)
        && !wrapperOwnsIsolatedApp
        && cleanupIsolatedLibraryDatabaseFn
      ) {
        if (portReclaimErrors.length > 0) {
          const cleanupError = new Error(
            'Could not safely snapshot and reclaim all isolated Playwright port owners: '
            + portReclaimErrors.map((error) => sanitizeOwnedCleanupText(error?.message, childEnv)).join('; '),
          );
          ownedCleanupDiagnostics.set(cleanupError, {
            phase: 'port-reclaim',
            failures: portReclaimErrors.slice(0, 16).map((error) => safeErrorSummary(error)),
          });
          throw attachLifecycle(cleanupError, 'owned-process-cleanup-error');
        }
        lifecycle.fakeDatabaseCleanup.status = 'running';
        try {
          cleanupIsolatedLibraryDatabaseFn(childEnv);
          lifecycle.fakeDatabaseCleanup.status = 'completed';
        } catch (error) {
          lifecycle.fakeDatabaseCleanup.status = 'failed';
          lifecycle.fakeDatabaseCleanup.error = safeErrorSummary(error);
          throw attachLifecycle(error, 'fake-database-cleanup-error');
        }
      }
      emitTerminalSummary();
      const combinedExitCode = (
        exitCode === 0
        && childProcessError === null
        && childClosed
        && childExitCode === 0
      ) ? 0 : 1;
      if (combinedExitCode !== 0) {
        emitAuthoritativePassMismatchDiagnostic('wrapper-child-lifecycle-mismatch');
      }
      lifecycle.exitReason = combinedExitCode === 0
        ? 'authoritative-pass'
        : 'wrapper-child-lifecycle-mismatch';
      refreshAuthoritativeResult();
      finish(() => resolve({ exitCode: combinedExitCode, combinedOutput, lifecycle }));
    };

    const tryFinalizeReporterRun = async () => {
      if (!portCleanupCompleted || reporterFinalizing || settlementState === 'settled') {
        return false;
      }
      const reporterExitCode = resolvePlaywrightCompletionExitCode(stdoutOutput, {
        childEnv,
        listOnly: isListOnlyCommand(passthroughArgv),
        expectedNonce: resultNonce,
      });
      const processFailed = reporterFailureLatched
        || childProcessError !== null
        || (childExitCode !== null && childExitCode !== 0);
      if (processFailed) {
        if (!childClosed) {
          stopChildProcess();
          return false;
        }
        await completeReporterRun(1);
        return true;
      }
      if (reporterExitCode === 1) {
        if (!childClosed) {
          stopChildProcess();
          return false;
        }
        await completeReporterRun(1);
        return true;
      }
      if (reporterExitCode === 0 && childClosed && childExitCode === 0) {
        await completeReporterRun(0);
        return true;
      }
      return false;
    };

    const scheduleFinalizationTimeout = () => {
      if (
        runTimeoutMs <= PLAYWRIGHT_FINALIZATION_GRACE_MS
        || finalizationTimer
        || reporterFinalizing
        || settlementState === 'settled'
      ) {
        return;
      }
      finalizationTimer = setTimeoutFn(() => {
        void (async () => {
          if (reporterFinalizing || settlementState === 'settled') {
            return;
          }
          if (pendingCompletionSnapshots > 0) await completionSnapshots;
          if (reporterFinalizing || settlementState === 'settled') {
            return;
          }
          childProcessError = childProcessError
            || new Error(
              authoritativeFinalObserved
                ? 'Playwright did not close naturally after producing an authoritative final result.'
                : testsCompleteObserved
                  ? 'Playwright did not produce an authoritative final result after tests completed.'
                  : 'Playwright did not close naturally after a terminal collection failure.',
            );
          emitFinalizationTimeoutDiagnostic();
          stopChildProcess('finalization-timeout');
          if (!portCleanupCompleted) {
            settlementState = 'reporter-grace';
            await beginReporterCleanup();
          }
          await completeReporterRun(1);
        })().catch((error) => {
          stopChildProcess();
          finish(() => reject(error));
        });
      }, PLAYWRIGHT_FINALIZATION_GRACE_MS);
    };

    const beginReporterCleanup = async () => {
      if (settlementState !== 'reporter-grace') {
        return;
      }
      settlementState = 'reporter-cleanup';
      cleanupOutcome = 'in-progress';
      try {
        // Only managed ports and the launch roots found on them need the snapshots here. Without managed
        // ports a clean exit has nothing left to stop, and must not wait for PowerShell.
        if (managedPorts.length > 0 && pendingCompletionSnapshots > 0) await completionSnapshots;
        for (const launchRoot of managedLaunchRootsByPid.values()) {
          if (launchRoot.pid === child.pid) {
            continue;
          }
          if (readProcessCreationIdentityFn(launchRoot.pid) !== launchRoot.creationIdentity) {
            continue;
          }
          stopProcessTreeFn(launchRoot.pid, {
            expectedCreationIdentity: launchRoot.creationIdentity,
          });
          reclaimedProcessOwners.push(...launchRoot.capturedSubtree);
        }
        for (const managedPort of managedPorts) {
          try {
            const reclaimedOwners = reclaimPortFn(managedPort, {
              allowedOwners: managedRunProcessOwners,
              onUnownedFn: (owner) => {
                // Without any snapshot this run cannot tell its own process from a stranger's: name it, never stop it.
                if (!completionSnapshotUnavailable || managedRunProcessOwners.length > 0) return;
                writeSnapshotDiagnostic('port-owner-unidentified', { port: managedPort, pid: owner.pid });
              },
            });
            if (Array.isArray(reclaimedOwners)) {
              reclaimedProcessOwners.push(...reclaimedOwners);
            }
          } catch (portCleanupError) {
            recordPortReclaimError(portCleanupError, 'reclaim-port', managedPort);
          }
        }
        if (reclaimedProcessOwners.length > 0) {
          await waitForReclaimedProcessesExitedFn(reclaimedProcessOwners, {
            timeoutMs: RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
            pollIntervalMs: 250,
          });
        }
        portCleanupCompleted = true;
        cleanupOutcome = portReclaimErrors.length > 0 ? 'completed-with-reclaim-errors' : 'completed';
        settlementState = authoritativeFinalObserved ? 'awaiting-child-close' : 'awaiting-final';
        if (hardTimeoutExpired) {
          await completeReporterRun(1);
          return;
        }
        const finalized = await tryFinalizeReporterRun();
        if (!finalized && (
          authoritativeFinalObserved
          || testsCompleteObserved
          || terminalCollectionFailureObserved
        )) {
          scheduleFinalizationTimeout();
        }
      } catch (error) {
        cleanupOutcome = 'failed';
        if (!portCleanupCompleted) {
          throw attachLifecycle(error, 'owned-process-cleanup-error');
        }
        throw error;
      }
    };

    // Completion snapshots start at once but never block the output relay: the real
    // snapshot is asynchronous. Owners are applied in the order the snapshots started, and
    // whatever reads them (cleanup, the finalization diagnostic, the final decision) waits
    // for pending ones first. A run that finishes without needing them ends their processes.
    let completionSnapshots = Promise.resolve();
    let pendingCompletionSnapshots = 0;
    const applyCompletionSnapshot = (processOwners, captureServiceOwners) => {
      // An empty or failed snapshot keeps the earlier one: the child may already be exiting.
      if (Array.isArray(processOwners) && processOwners.length > 0) {
        managedRunProcessOwners = processOwners;
      }
      if (captureServiceOwners) {
        snapshotManagedServiceOwners();
      }
    };
    const writeSnapshotDiagnostic = (name, detail) => {
      const line = `[playwright-wrapper-${name}] ${JSON.stringify(detail)}\n`;
      combinedOutput += line;
      stderr.write(line);
    };
    const recordUnavailableSnapshot = (error, startedAt) => {
      if (completionSnapshotAbort.signal.aborted) return null;
      completionSnapshotUnavailable = true;
      writeSnapshotDiagnostic('snapshot-unavailable', {
        elapsedMs: Math.max(0, Date.now() - startedAt), error: safeErrorSummary(error),
      });
      return null;
    };
    const queueCompletionSnapshot = ({ captureServiceOwners = false } = {}) => {
      const startedAt = Date.now();
      let processOwners = null;
      try {
        processOwners = readCompletionProcessTreeIdentitiesFn(child.pid, { signal: completionSnapshotAbort.signal });
      } catch (error) {
        processOwners = recordUnavailableSnapshot(error, startedAt);
      }
      if (pendingCompletionSnapshots === 0 && typeof processOwners?.then !== 'function') {
        applyCompletionSnapshot(processOwners, captureServiceOwners);
        return;
      }
      pendingCompletionSnapshots += 1;
      const previousSnapshots = completionSnapshots;
      // Handled from the start: this snapshot can fail while the previous one is still running.
      const settledOwners = Promise.resolve(processOwners)
        .catch((error) => recordUnavailableSnapshot(error, startedAt));
      completionSnapshots = (async () => {
        await previousSnapshots;
        applyCompletionSnapshot(await settledOwners, captureServiceOwners);
      })().finally(() => {
        pendingCompletionSnapshots -= 1;
      });
      // A failure reaches whatever awaits the snapshots; unawaited, it must not end the wrapper.
      completionSnapshots.catch(() => {});
    };
    const snapshotManagedServiceOwners = () => {
      const managedRunOwnersByPid = new Map(managedRunProcessOwners.map((owner) => [owner.pid, owner]));
      const resolveLaunchRoot = (portOwner) => {
        let current = managedRunOwnersByPid.get(portOwner.pid);
        const visited = new Set();
        while (current && current.pid !== child.pid && !visited.has(current.pid)) {
          visited.add(current.pid);
          if (current.parentPid === child.pid) {
            return current;
          }
          current = managedRunOwnersByPid.get(current.parentPid);
        }
        return null;
      };
      const belongsToLaunchRoot = (processOwner, launchRootPid) => {
        let current = processOwner;
        const visited = new Set();
        while (current && current.pid !== child.pid && !visited.has(current.pid)) {
          if (current.pid === launchRootPid) {
            return true;
          }
          visited.add(current.pid);
          current = managedRunOwnersByPid.get(current.parentPid);
        }
        return false;
      };
      for (const managedPort of managedPorts) {
        let portOwners;
        try {
          portOwners = readPortOwningProcessIdentitiesFn(managedPort);
        } catch (error) {
          recordPortReclaimError(error, 'capture-port-owner', managedPort);
          continue;
        }
        for (const owner of Array.isArray(portOwners) ? portOwners : []) {
          const pid = Number(owner?.pid);
          const creationIdentity = String(owner?.creationIdentity || '').trim();
          if (
            !Number.isInteger(pid)
            || pid <= 0
            || !creationIdentity
            || pid === child.pid
            || managedRunOwnersByPid.get(pid)?.creationIdentity !== creationIdentity
          ) {
            continue;
          }
          const launchRoot = resolveLaunchRoot({ pid, creationIdentity });
          if (!launchRoot || launchRoot.pid === child.pid) {
            continue;
          }
          const existingRoot = managedLaunchRootsByPid.get(launchRoot.pid);
          if (existingRoot && existingRoot.creationIdentity !== launchRoot.creationIdentity) {
            managedLaunchRootsByPid.delete(launchRoot.pid);
            recordPortReclaimError(new Error(
              `Managed launch-root PID ${launchRoot.pid} changed identity while port ownership was captured.`,
            ), 'launch-root-identity', managedPort, launchRoot.pid);
            continue;
          }
          managedLaunchRootsByPid.set(launchRoot.pid, {
            pid: launchRoot.pid,
            creationIdentity: launchRoot.creationIdentity,
            capturedSubtree: managedRunProcessOwners
              .filter((processOwner) => belongsToLaunchRoot(processOwner, launchRoot.pid))
              .map((processOwner) => ({
                pid: processOwner.pid,
                creationIdentity: processOwner.creationIdentity,
              })),
          });
        }
      }
    };

    const scheduleTerminalCollectionFailureCleanup = () => {
      if (
        settlementState !== 'running'
        || completionGraceTimer
        || !shouldUseReporterDrivenCompletion({
          servesRealApp,
          childEnv,
          listOnly: isListOnlyCommand(passthroughArgv),
        })
      ) {
        return;
      }
      reporterFailureLatched = true;
      terminalCollectionFailureObserved = true;
      queueCompletionSnapshot();
      if (hardTimeoutTimer) {
        clearTimeoutFn(hardTimeoutTimer);
        hardTimeoutTimer = null;
      }
      settlementState = 'reporter-grace';
      completionGraceTimer = setTimeoutFn(() => {
        void beginReporterCleanup().catch((error) => {
          stopChildProcess();
          finish(() => reject(error));
        });
      }, PLAYWRIGHT_TERMINAL_COLLECTION_FAILURE_GRACE_MS);
    };

    // An orphaned crashpad handler keeps Playwright's inherited stdio open, so worker
    // teardown never ends. Release only this run's orphans; a failure leaves the
    // finalization timeout to fail the run as before.
    const scheduleCrashpadOrphanRelease = () => {
      if (!ownedTempRoot || processObject.platform !== 'win32') return;
      crashpadReleaseTimer = setTimeoutFn(() => {
        crashpadReleaseTimer = null;
        if (childClosed) return;
        let diagnostic;
        try {
          const releasedPids = releaseOrphanedCrashpadHandlersFn(ownedTempRoot);
          if (releasedPids.length === 0) return;
          diagnostic = { released: releasedPids.length, pids: releasedPids };
        } catch (error) {
          diagnostic = { released: 0, error: safeErrorSummary(error) };
        }
        const line = `[playwright-wrapper-crashpad-release] ${JSON.stringify(diagnostic)}\n`;
        combinedOutput += line;
        stderr.write(line);
      }, CRASHPAD_ORPHAN_RELEASE_DELAY_MS);
    };

    const relayChunk = (stream, chunk, source) => {
      const text = chunk.toString();
      combinedOutput += text;
      if (source === 'stdout') {
        stdoutOutput += text;
      }
      stream.write(text);

      if (hasTerminalPlaywrightCollectionFailure(combinedOutput)) {
        scheduleTerminalCollectionFailureCleanup();
      }

      const authenticatedSignal = parsePlaywrightFinalResult(stdoutOutput, {
        expectedNonce: resultNonce,
      });
      if (authenticatedSignal && authenticatedSignal.status !== 'passed') {
        latchAuthenticatedReporterFailure(authenticatedSignal);
      }

      const nextSummaryExitCode = resolvePlaywrightCompletionExitCode(stdoutOutput, {
        childEnv,
        listOnly: isListOnlyCommand(passthroughArgv),
        expectedNonce: resultNonce,
      });
      const completionSignal = resolvePlaywrightCompletionSignal(stdoutOutput, {
        childEnv,
        expectedNonce: resultNonce,
      });
      if (completionSignal === null) {
        return;
      }
      if (completionSignal.phase === 'run-error') {
        reporterFailureLatched = true;
        return;
      }
      if (!['tests-complete', 'run-final'].includes(completionSignal.phase)) {
        return;
      }
      if (!shouldUseReporterDrivenCompletion({
        servesRealApp,
        childEnv,
        listOnly: isListOnlyCommand(passthroughArgv),
      })) {
        return;
      }
      // Output chunks replay the last authenticated signal. Enumerate process
      // owners and arm deadlines only for a new phase, not for every late
      // provider log (Windows process snapshots synchronously block this loop).
      const completionAlreadyObserved = completionSignal.phase === 'run-final'
        ? authoritativeFinalObserved
        : testsCompleteObserved || authoritativeFinalObserved;
      if (completionAlreadyObserved) return;
      completionPhaseStartedAt = nowFn();
      const firstTestsComplete = completionSignal.phase === 'tests-complete' && !testsCompleteObserved;
      queueCompletionSnapshot({ captureServiceOwners: firstTestsComplete });
      if (firstTestsComplete) {
        testsCompleteObserved = true;
        scheduleCrashpadOrphanRelease();
      }
      if (!completionGraceTimer) {
        completionGraceTimer = setTimeoutFn(() => {
          void beginReporterCleanup().catch((error) => {
            stopChildProcess();
            finish(() => reject(error));
          });
        }, resolveReporterDrivenCompletionGraceMs({ servesRealApp, childEnv }));
      }
      if (completionSignal.phase === 'run-final') {
        authoritativeFinalObserved = true;
        if (completionGraceTimer) {
          clearTimeoutFn(completionGraceTimer);
          completionGraceTimer = null;
        }
        if (finalizationTimer) {
          clearTimeoutFn(finalizationTimer);
          finalizationTimer = null;
        }
        if (settlementState === 'reporter-cleanup') {
          return;
        }
        if (settlementState !== 'reporter-finalizing' && settlementState !== 'settled') {
          settlementState = 'awaiting-child-close';
          void (async () => {
            const finalized = await tryFinalizeReporterRun();
            if (!finalized) {
              scheduleFinalizationTimeout();
            }
          })().catch((error) => finish(() => reject(error)));
        }
        return;
      }
      if (settlementState !== 'running' && settlementState !== 'reporter-grace') {
        return;
      }
      settlementState = 'reporter-grace';
      if (completionGraceTimer) {
        return;
      }
    };

    child.stdout.on('data', (chunk) => relayChunk(stdout, chunk, 'stdout'));
    child.stderr.on('data', (chunk) => relayChunk(stderr, chunk, 'stderr'));
    child.on('error', (error) => {
      childProcessError = error;
      if (settlementState === 'running') {
        finish(() => reject(error));
        return;
      }
      if (settlementState === 'reporter-grace') {
        void beginReporterCleanup().catch((cleanupError) => {
          stopChildProcess();
          finish(() => reject(cleanupError));
        });
        return;
      }
      void tryFinalizeReporterRun().catch((finalizeError) => finish(() => reject(finalizeError)));
    });
    child.on('exit', (code, signal) => {
      childExitRawCode = code;
      childExitCode = code === null ? 1 : code;
      childExitSignal = signal || null;
    });
    child.on('close', (code, signal) => {
      childClosed = true;
      childCloseCode = code;
      childCloseSignal = signal || null;
      if (childExitCode === null) {
        childExitCode = code === null ? 1 : code;
      }
      if (abortReason) {
        finish(() => reject(abortReason));
        return;
      }
      if (settlementState !== 'running') {
        if (settlementState === 'awaiting-child-close') {
          settlementState = 'reporter-grace';
          void beginReporterCleanup().catch((cleanupError) => {
            stopChildProcess();
            finish(() => reject(cleanupError));
          });
          return;
        }
        if (settlementState === 'reporter-grace') {
          void beginReporterCleanup().catch((cleanupError) => {
            stopChildProcess();
            finish(() => reject(cleanupError));
          });
          return;
        }
        void tryFinalizeReporterRun().catch((error) => finish(() => reject(error)));
        return;
      }
      emitTerminalSummary();
      const finalResultExitCode = resolvePlaywrightFinalResultExitCode(stdoutOutput, {
        listOnly: isListOnlyCommand(passthroughArgv),
        expectedNonce: resultNonce,
      });
      const combinedExitCode = childExitCode === 0 && finalResultExitCode === 0 ? 0 : 1;
      if (combinedExitCode !== 0) {
        emitAuthoritativePassMismatchDiagnostic('child-close-result-mismatch');
      }
      finish(() => resolve({
        exitCode: combinedExitCode,
        combinedOutput,
        lifecycle: {
          ...lifecycle,
          authoritativeResult: parsePlaywrightFinalResult(stdoutOutput, {
            expectedNonce: resultNonce,
          }),
          exitReason: combinedExitCode === 0
            ? 'authoritative-pass'
            : 'child-close-result-mismatch',
        },
      }));
    });

    hardTimeoutTimer = setTimeoutFn(() => {
      if (settlementState !== 'running') {
        if (reporterFinalizing || settlementState === 'settled') {
          return;
        }
        hardTimeoutExpired = true;
        childProcessError = childProcessError
          || new Error(authoritativeFinalObserved
            ? 'Playwright exceeded the run timeout while closing after an authoritative final result.'
            : 'Playwright exceeded the run timeout while waiting for an authoritative final result.');
        stopChildProcess(authoritativeFinalObserved
          ? 'run-timeout-after-authoritative-final'
          : 'run-timeout-awaiting-authoritative-final');
        if (settlementState === 'reporter-cleanup') {
          return;
        }
        void (async () => {
          if (!portCleanupCompleted) {
            settlementState = 'reporter-grace';
            await beginReporterCleanup();
          }
          await completeReporterRun(1);
        })().catch((error) => {
          emitAuthoritativePassMismatchDiagnostic('authoritative-pass-cleanup-error');
          finish(() => reject(error));
        });
        return;
      }
      stopChildProcess('run-timeout');
      finish(() => reject(new Error(`Timed out after ${runTimeoutMs} ms while running Playwright.`)));
    }, runTimeoutMs);
  });
}

// Stops a process and the descendants the creation-order walk proves are its own, leaves first, each only
// while it still has the creation identity its snapshot read. Never taskkill /T: that walks
// ParentProcessId itself, following a dead parent's reused PID into unrelated processes (run 50511889567).
function stopProcessTree(pid, options = {}) {
  const processKillFn = options.processKillFn || process.kill.bind(process);
  const readProcessTreeIdentitiesFn = options.readProcessTreeIdentitiesFn
    || readProcessTreeIdentities;
  const readProcessCreationIdentitiesFn = options.readProcessCreationIdentitiesFn
    || readProcessCreationIdentities;
  const expectedCreationIdentity = options.expectedCreationIdentity == null
    ? null
    : String(options.expectedCreationIdentity);
  let processTree;
  try {
    processTree = readProcessTreeIdentitiesFn(pid, {
      timeoutMs: PROCESS_TREE_STOP_TIMEOUT_MS,
      ...(expectedCreationIdentity === null ? {} : { rootCreationIdentity: expectedCreationIdentity }),
    });
  } catch (discoveryError) {
    throw new Error(
      `Failed to stop process tree ${String(pid)}. discovery error=${String(discoveryError?.stack || discoveryError)}`,
    );
  }
  if (expectedCreationIdentity !== null) {
    const rootIdentity = processTree.find((processIdentity) => (
      processIdentity.pid === pid && processIdentity.depth === 0
    ));
    if (rootIdentity?.creationIdentity !== expectedCreationIdentity) {
      return [];
    }
  }

  const orderedProcessTree = [...processTree].sort((left, right) => right.depth - left.depth);
  const errors = [];
  const killedPids = [];
  let refusedKills = 0;
  let currentIdentities;
  try {
    currentIdentities = readProcessCreationIdentitiesFn(orderedProcessTree.map(({ pid: treePid }) => treePid));
  } catch (identityError) {
    throw new Error(
      `Failed to stop process tree ${String(pid)}. identity error=${String(identityError?.stack || identityError)}`,
    );
  }
  for (const processIdentity of orderedProcessTree) {
    if (currentIdentities.get(processIdentity.pid) !== processIdentity.creationIdentity) {
      continue;
    }
    try {
      processKillFn(processIdentity.pid, 'SIGKILL');
      killedPids.push(processIdentity.pid);
    } catch (killError) {
      if (killError?.code === 'EPERM') refusedKills += 1;
      if (killError?.code !== 'ESRCH') {
        errors.push(`pid=${processIdentity.pid} kill error=${String(killError?.stack || killError)}`);
      }
    }
  }

  if (errors.length > 0) {
    const error = new Error(`Failed to stop process tree ${String(pid)}. kill errors=${errors.join('; ')}`);
    // Windows refuses to terminate a process that is already exiting (ERROR_ACCESS_DENIED, EPERM in Node).
    if (refusedKills === errors.length) error.code = 'EPERM';
    throw error;
  }
  return killedPids;
}

function parseProcessIdentityRecords(stdout) {
  const normalized = String(stdout || '').trim();
  if (!normalized) {
    return [];
  }
  const parsed = JSON.parse(normalized);
  const records = Array.isArray(parsed) ? parsed : [parsed];
  return records
    .map((record) => ({
      pid: Number(record?.pid),
      creationIdentity: String(record?.creationIdentity || '').trim(),
    }))
    .filter((record) => Number.isInteger(record.pid) && record.pid > 0 && record.creationIdentity);
}

function parseProcessListRecords(stdout) {
  const normalized = String(stdout || '').trim();
  if (!normalized) {
    return [];
  }
  const parsed = JSON.parse(normalized);
  const records = Array.isArray(parsed) ? parsed : [parsed];
  return records
    .map((record) => ({
      pid: Number(record?.pid),
      parentPid: Number(record?.parentPid),
      ...(record?.processName ? { processName: String(record.processName) } : {}),
      creationIdentity: record?.creationIdentity == null ? null : String(record.creationIdentity).trim() || null,
    }))
    .filter((record) => (
      Number.isInteger(record.pid)
      && record.pid > 0
      && Number.isInteger(record.parentPid)
      && record.parentPid >= 0
    ));
}

// A listening socket is the only netstat TCP row whose foreign address has port 0; matching that
// instead of the state column keeps the parse independent of the Windows display language.
function parseListeningPortOwners(stdout, port) {
  const owners = new Set();
  for (const line of String(stdout || '').split(/\r?\n/)) {
    const fields = line.trim().split(/\s+/);
    if (fields.length !== 5 || fields[0] !== 'TCP' || !/:0$/.test(fields[2])) continue;
    const localPort = Number(fields[1].slice(fields[1].lastIndexOf(':') + 1));
    const pid = Number(fields[4]);
    if (localPort === port && Number.isInteger(pid) && pid > 0) owners.add(pid);
  }
  return [...owners];
}

// The port polls run several times around every managed app start; native netstat answers in a
// fraction of the time a PowerShell Get-NetTCPConnection spawn takes.
function readPortOwningProcesses(port, options = {}) {
  const runCommandFn = options.runCommandFn || runCommand;
  const result = runCommandFn('C:\\Windows\\System32\\NETSTAT.EXE', ['-ano'], {
    stdio: 'pipe',
    maxBuffer: 64 * 1024 * 1024, // a test's closed connections stay listed for minutes, by the thousand
    windowsHide: true,
  });
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`Failed to list owners of port ${port}: netstat exited ${String(result.status)}`);
  }
  return parseListeningPortOwners(result.stdout, port);
}

// The owners come from netstat; PowerShell runs only to capture their creation identities, so an
// idle port (most polls) costs no PowerShell spawn.
function readPortOwningProcessIdentities(port, options = {}) {
  const runCommandFn = options.runCommandFn || runCommand;
  const ownerPids = readPortOwningProcesses(port, { runCommandFn });
  if (!ownerPids.length) return [];
  const powershellCommand = [
    `$ownerPids = @(${ownerPids.join(',')});`,
    '$records = @();',
    'foreach ($ownerPid in $ownerPids) {',
    'try {',
    '$ownerProcess = Get-Process -Id $ownerPid -ErrorAction Stop;',
    '$ownerStartTime = $ownerProcess.StartTime;',
    'if ($null -eq $ownerStartTime) { throw "Process $ownerPid has no creation identity." }',
    '$records += [PSCustomObject]@{ pid = [int]$ownerPid; creationIdentity = $ownerStartTime.ToUniversalTime().Ticks.ToString() };',
    '} catch {',
    '$snapshotError = $_;',
    'if (Get-Process -Id $ownerPid -ErrorAction SilentlyContinue) { Write-Error $snapshotError; exit 1 }',
    '}',
    '}',
    'ConvertTo-Json -InputObject $records -Compress',
  ].join(' ');
  const result = runCommandFn(
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    ['-Command', powershellCommand],
    { stdio: 'pipe', windowsHide: true },
  );
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`Failed to snapshot owners of port ${port}: ${String(result.stderr || '').trim()}`);
  }
  return parseProcessIdentityRecords(result.stdout);
}

function readProcessCreationIdentity(pid, options = {}) {
  const runCommandFn = options.runCommandFn || runCommand;
  const powershellCommand = [
    `try { $ownerProcess = Get-Process -Id ${pid} -ErrorAction Stop;`,
    '$ownerProcess.StartTime.ToUniversalTime().Ticks.ToString()',
    '} catch {',
    `if (Get-Process -Id ${pid} -ErrorAction SilentlyContinue) { Write-Error $_; exit 1 }`,
    '}',
  ].join(' ');
  const result = runCommandFn(
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    ['-Command', powershellCommand],
    { stdio: 'pipe', windowsHide: true },
  );
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`Failed to read creation identity for process ${pid}: ${String(result.stderr || '').trim()}`);
  }
  return String(result.stdout || '').trim() || null;
}

// The current creation identity of each PID still running, by PID, in one PowerShell call.
function readProcessCreationIdentities(pids, options = {}) {
  const ownerPids = [...new Set(pids)].filter((pid) => Number.isInteger(pid) && pid > 0);
  if (!ownerPids.length) return new Map();
  const runCommandFn = options.runCommandFn || runCommand;
  const powershellCommand = [
    `$ownerPids = @(${ownerPids.join(',')});`,
    '$records = @();',
    'foreach ($ownerPid in $ownerPids) {',
    'try {',
    '$ownerStartTime = (Get-Process -Id $ownerPid -ErrorAction Stop).StartTime;',
    'if ($null -ne $ownerStartTime) {',
    '$records += [PSCustomObject]@{ pid = [int]$ownerPid; creationIdentity = $ownerStartTime.ToUniversalTime().Ticks.ToString() };',
    '}',
    '} catch {}',
    '}',
    'ConvertTo-Json -InputObject $records -Compress',
  ].join(' ');
  const result = runCommandFn(
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    ['-Command', powershellCommand],
    { stdio: 'pipe', windowsHide: true, timeout: PROCESS_TREE_STOP_TIMEOUT_MS },
  );
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`Failed to read creation identities: ${String(result.stderr || '').trim()}`);
  }
  return new Map(parseProcessIdentityRecords(result.stdout).map(({ pid, creationIdentity }) => [pid, creationIdentity]));
}

// A process's descendants by ParentProcessId, following a link only when the child was created no earlier
// than its parent: Windows keeps a dead parent's PID, so a link to an older process is a reused PID, never a
// child. The root's own creation time is the app's start when given (the root may have exited). A process
// whose start time can't be read is not proven a child and is neither listed nor walked; neither is a
// protected system image (PROTECTED_PROCESS_IMAGES), which is reported to onProtectedFn instead.
function descendantsByCreationOrder(rootPid, processes, options = {}) {
  const maxDepth = Number(options.maxDepth || WINDOWS_PROCESS_TREE_MAX_DEPTH);
  const maxProcesses = Number(options.maxProcesses || WINDOWS_PROCESS_TREE_MAX_PROCESSES);
  const onProtectedFn = options.onProtectedFn || (() => {});
  const ticks = (value) => (/^\d+$/.test(String(value ?? '')) ? BigInt(value) : null);
  const isProtected = (entry) => PROTECTED_PROCESS_IMAGES.has(String(entry.processName || '').toLowerCase());
  const record = (entry, parentPid, depth) => ({
    pid: entry.pid,
    parentPid,
    ...(entry.processName ? { processName: entry.processName } : {}),
    creationIdentity: entry.creationIdentity,
    depth,
  });
  const childrenByParent = new Map();
  let root = null;
  for (const entry of processes) {
    if (entry.pid === rootPid) root = entry;
    if (!childrenByParent.has(entry.parentPid)) childrenByParent.set(entry.parentPid, []);
    childrenByParent.get(entry.parentPid).push(entry);
  }
  const records = [];
  if (root && ticks(root.creationIdentity) !== null) {
    if (isProtected(root)) onProtectedFn(record(root, 0, 0));
    else records.push(record(root, 0, 0));
  }
  const rootTicks = ticks(options.rootCreationIdentity) ?? ticks(root?.creationIdentity);
  if (rootTicks === null || (root && isProtected(root))) return records;
  const seen = new Set([rootPid]);
  const queue = [{ pid: rootPid, created: rootTicks, depth: 0 }];
  while (queue.length) {
    const parent = queue.shift();
    for (const entry of childrenByParent.get(parent.pid) || []) {
      const created = ticks(entry.creationIdentity);
      if (seen.has(entry.pid) || created === null || created < parent.created) continue;
      seen.add(entry.pid);
      if (isProtected(entry)) {
        onProtectedFn(record(entry, parent.pid, parent.depth + 1));
        continue;
      }
      if (parent.depth >= maxDepth) {
        throw new Error(`Process tree exceeds maximum depth ${maxDepth} at PID ${parent.pid}.`);
      }
      records.push(record(entry, parent.pid, parent.depth + 1));
      if (records.length > maxProcesses) throw new Error(`Process tree exceeds ${maxProcesses} processes.`);
      queue.push({ pid: entry.pid, created, depth: parent.depth + 1 });
    }
  }
  return records;
}

// Every process with its parent PID, image name and creation identity (null when unreadable): no walk here.
function processListCommand(options = {}) {
  const powershellCommand = [
    "$toolhelpSource = @'",
    'using System;',
    'using System.Collections.Generic;',
    'using System.ComponentModel;',
    'using System.Runtime.InteropServices;',
    'public static class AlbumHavenProcessSnapshot {',
    '  public sealed class Entry {',
    '    public int ProcessId { get; set; }',
    '    public int ParentProcessId { get; set; }',
    '  }',
    '  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]',
    '  private struct PROCESSENTRY32 {',
    '    public uint dwSize;',
    '    public uint cntUsage;',
    '    public uint th32ProcessID;',
    '    public UIntPtr th32DefaultHeapID;',
    '    public uint th32ModuleID;',
    '    public uint cntThreads;',
    '    public uint th32ParentProcessID;',
    '    public int pcPriClassBase;',
    '    public uint dwFlags;',
    '    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]',
    '    public string szExeFile;',
    '  }',
    '  [DllImport("kernel32.dll", SetLastError = true)]',
    '  public static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint processId);',
    '  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]',
    '  private static extern bool Process32First(IntPtr snapshot, ref PROCESSENTRY32 entry);',
    '  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]',
    '  private static extern bool Process32Next(IntPtr snapshot, ref PROCESSENTRY32 entry);',
    '  [DllImport("kernel32.dll", SetLastError = true)]',
    '  private static extern bool CloseHandle(IntPtr handle);',
    '  public static Entry[] Read() {',
    '    var snapshot = CreateToolhelp32Snapshot(2, 0);',
    '    if (snapshot == new IntPtr(-1)) throw new Win32Exception();',
    '    try {',
    '      var entries = new List<Entry>();',
    '      var entry = new PROCESSENTRY32();',
    '      entry.dwSize = (uint)Marshal.SizeOf(entry);',
    '      if (Process32First(snapshot, ref entry)) {',
    '        do {',
    '          entries.Add(new Entry {',
    '            ProcessId = (int)entry.th32ProcessID,',
    '            ParentProcessId = (int)entry.th32ParentProcessID',
    '          });',
    '        } while (Process32Next(snapshot, ref entry));',
    '      }',
    '      return entries.ToArray();',
    '    } finally {',
    '      CloseHandle(snapshot);',
    '    }',
    '  }',
    '}',
    "'@;",
    'if (-not ("AlbumHavenProcessSnapshot" -as [type])) { Add-Type -TypeDefinition $toolhelpSource }',
    // Start times first: a process created after this read has none and is never walked, and a PID reused
    // between the two reads keeps the old holder's identity, which the kill's own identity check rejects.
    '$starts = @{}; $names = @{};',
    'foreach ($candidate in Get-Process) {',
    '$names[[int]$candidate.Id] = [string]$candidate.ProcessName;',
    'try { $startTime = $candidate.StartTime; if ($null -ne $startTime) { $starts[[int]$candidate.Id] = $startTime.ToUniversalTime().Ticks.ToString() } } catch {}',
    '}',
    '$records = @(foreach ($entry in [AlbumHavenProcessSnapshot]::Read()) {',
    '$entryPid = [int]$entry.ProcessId;',
    '[PSCustomObject]@{ pid = $entryPid; parentPid = [int]$entry.ParentProcessId; processName = $names[$entryPid]; creationIdentity = $starts[$entryPid] }',
    '});',
    'ConvertTo-Json -InputObject $records -Compress',
  ].join('\n');
  return [
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    ['-Command', powershellCommand],
    { stdio: 'pipe', windowsHide: true, ...(options.timeoutMs ? { timeout: options.timeoutMs } : {}) },
  ];
}

function parseProcessListResult(rootPid, result) {
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`Failed to snapshot process tree ${rootPid}: ${String(result.stderr || '').trim()}`);
  }
  return parseProcessListRecords(result.stdout);
}

function processTreeFromList(rootPid, processes, options) {
  const onProtectedFn = options.onProtectedFn || ((detail) => process.stderr.write(
    `[process-tree-protected] ${JSON.stringify({ pid: detail.pid, image: detail.processName, parentPid: detail.parentPid })}\n`,
  ));
  return descendantsByCreationOrder(rootPid, processes, { ...options, onProtectedFn });
}

function readProcessTreeIdentities(rootPid, options = {}) {
  const listProcessesFn = options.listProcessesFn || (() => {
    const runCommandFn = options.runCommandFn || runCommand;
    return parseProcessListResult(rootPid, runCommandFn(...processListCommand(options)));
  });
  return processTreeFromList(rootPid, listProcessesFn(), options);
}

// For the run's completion snapshots: PowerShell can take seconds to start on a busy
// Windows host, and a synchronous snapshot there stops the wrapper relaying Playwright's
// output and firing its own deadlines.
async function readProcessTreeIdentitiesAsync(rootPid, options = {}) {
  const runCommandFn = options.runCommandFn || runCommandAsync;
  const [command, args, commandOptions] = processListCommand({ timeoutMs: PROCESS_TREE_STOP_TIMEOUT_MS, ...options });
  const result = await runCommandFn(command, args, { ...commandOptions, signal: options.signal });
  return processTreeFromList(rootPid, parseProcessListResult(rootPid, result), options);
}

// Every Chrome crashpad handler with its command line, creation identity, and whether
// its parent is still the process that launched it (alive and created no later).
function readCrashpadHandlers(options = {}) {
  const runCommandFn = options.runCommandFn || runCommand;
  const powershellCommand = [
    '$all = @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,CreationDate,CommandLine);',
    '$created = @{}; foreach ($p in $all) { $created[[int]$p.ProcessId] = $p.CreationDate }',
    '$records = @();',
    'foreach ($p in $all) {',
    "if ([string]$p.CommandLine -notlike '*--type=crashpad-handler*') { continue }",
    'try { $startTime = (Get-Process -Id $p.ProcessId -ErrorAction Stop).StartTime } catch { continue }',
    '$parentPid = [int]$p.ParentProcessId;',
    '$parentCreated = $created[$parentPid];',
    '$records += [PSCustomObject]@{',
    'pid = [int]$p.ProcessId;',
    'creationIdentity = $startTime.ToUniversalTime().Ticks.ToString();',
    // An unknown creation time counts as alive, so only a proven orphan is released.
    'parentAlive = [bool]($created.ContainsKey($parentPid) -and ($null -eq $parentCreated -or $null -eq $p.CreationDate -or $parentCreated -le $p.CreationDate));',
    'commandLine = [string]$p.CommandLine',
    '};',
    '}',
    'ConvertTo-Json -InputObject $records -Compress',
  ].join('\n');
  const result = runCommandFn(
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    ['-Command', powershellCommand],
    { stdio: 'pipe', windowsHide: true, timeout: PROCESS_TREE_STOP_TIMEOUT_MS },
  );
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error('Failed to snapshot crashpad handlers.');
  const normalized = String(result.stdout || '').trim();
  const parsed = normalized ? JSON.parse(normalized) : [];
  return Array.isArray(parsed) ? parsed : [parsed];
}

// Stops crashpad handlers whose browser parent is gone and whose arguments name a
// path under this run's owned temp root. Returns the PIDs it stopped.
function releaseOrphanedCrashpadHandlers(ownedTempRoot, options = {}) {
  const readCrashpadHandlersFn = options.readCrashpadHandlersFn || readCrashpadHandlers;
  const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
  const realpathFn = options.realpathFn || fs.realpathSync.native;
  const normalize = (value) => String(value || '').replace(/\//g, '\\').toLowerCase();
  const resolvedRoot = path.resolve(ownedTempRoot);
  // Chrome may print the 8.3 short or the long spelling of the same root.
  const rootMarkers = [...new Set([resolvedRoot, realpathFn(resolvedRoot)])]
    .map((root) => `${normalize(root)}\\`);
  const releasedPids = [];
  for (const handler of readCrashpadHandlersFn()) {
    const pid = Number(handler?.pid);
    const creationIdentity = String(handler?.creationIdentity || '').trim();
    const commandLine = normalize(handler?.commandLine);
    if (
      !Number.isInteger(pid) || pid <= 0 || !creationIdentity
      || handler.parentAlive !== false
      || !commandLine.includes('--type=crashpad-handler')
      || !rootMarkers.some((marker) => commandLine.includes(marker))
    ) {
      continue;
    }
    stopProcessTreeFn(pid, { expectedCreationIdentity: creationIdentity });
    releasedPids.push(pid);
  }
  return releasedPids;
}

function reclaimPort(port, options = {}) {
  const readPortOwningProcessIdentitiesFn = options.readPortOwningProcessIdentitiesFn
    || readPortOwningProcessIdentities;
  const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn
    || readProcessCreationIdentity;
  const owningProcesses = readPortOwningProcessIdentitiesFn(port);
  const allowedOwnerKeys = options.allowedOwners == null
    ? null
    : new Set((Array.isArray(options.allowedOwners) ? options.allowedOwners : [])
      .filter((owner) => Number.isInteger(owner?.pid) && owner.pid > 0 && owner.creationIdentity)
      .map((owner) => `${owner.pid}:${String(owner.creationIdentity)}`));
  const reclaimedOwners = [];

  for (const owner of owningProcesses) {
    if (allowedOwnerKeys !== null && !allowedOwnerKeys.has(`${owner.pid}:${owner.creationIdentity}`)) {
      options.onUnownedFn?.(owner);
      continue;
    }
    if (readProcessCreationIdentityFn(owner.pid) === owner.creationIdentity) {
      stopProcessTreeFn(owner.pid, {
        expectedCreationIdentity: owner.creationIdentity,
      });
      reclaimedOwners.push(owner);
    }
  }

  return reclaimedOwners;
}

function sleep(delayMs) {
  return new Promise((resolve) => {
    setTimeout(resolve, delayMs);
  });
}

async function waitForReclaimedProcessesExited(processOwners, options = {}) {
  const timeoutMs = Number(options.timeoutMs || RECLAIMED_PROCESS_EXIT_TIMEOUT_MS);
  const pollIntervalMs = Number(options.pollIntervalMs || 250);
  const readProcessCreationIdentityFn = options.readProcessCreationIdentityFn
    || readProcessCreationIdentity;
  const sleepFn = options.sleepFn || sleep;
  const nowFn = options.nowFn || Date.now;
  const owners = [...new Map(
    (Array.isArray(processOwners) ? processOwners : [])
      .filter((owner) => Number.isInteger(owner?.pid) && owner.pid > 0 && owner.creationIdentity)
      .map((owner) => {
        const normalizedOwner = {
          pid: owner.pid,
          creationIdentity: String(owner.creationIdentity),
        };
        return [`${normalizedOwner.pid}:${normalizedOwner.creationIdentity}`, normalizedOwner];
      }),
  ).values()];
  const deadline = nowFn() + timeoutMs;

  while (owners.length > 0) {
    const stillRunning = owners.filter((owner) => (
      readProcessCreationIdentityFn(owner.pid) === owner.creationIdentity
    ));
    if (stillRunning.length === 0) {
      return;
    }
    if (nowFn() >= deadline) {
      const details = stillRunning
        .map((owner) => `pid=${owner.pid} creationIdentity=${owner.creationIdentity}`)
        .join(', ');
      throw new Error(`Timed out after ${timeoutMs} ms waiting for reclaimed process owners to exit: ${details}`);
    }
    await sleepFn(pollIntervalMs);
  }
}

async function waitForPortReleased(port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || 15000);
  const pollIntervalMs = Number(options.pollIntervalMs || 250);
  const stablePollCount = Number(options.stablePollCount || 4);
  const readPortOwningProcessesFn = options.readPortOwningProcessesFn || readPortOwningProcesses;
  const probePortBindableFn = options.probePortBindableFn || probePortBindable;
  const sleepFn = options.sleepFn || sleep;
  const deadline = Date.now() + timeoutMs;
  let consecutiveBindablePolls = 0;

  while (Date.now() <= deadline) {
    const owningProcesses = readPortOwningProcessesFn(port);
    if (owningProcesses.length === 0 && await probePortBindableFn(port, options)) {
      consecutiveBindablePolls += 1;
      if (consecutiveBindablePolls >= stablePollCount) {
        return true;
      }
      await sleepFn(pollIntervalMs);
      continue;
    }

    consecutiveBindablePolls = 0;
    await sleepFn(pollIntervalMs);
  }

  return readPortOwningProcessesFn(port).length === 0 && await probePortBindableFn(port, options);
}

function probePortBindable(port, options = {}) {
  const host = String(options.host || '127.0.0.1');

  return new Promise((resolve) => {
    const server = net.createServer();
    let settled = false;

    const finish = (result) => {
      if (settled) {
        return;
      }
      settled = true;
      try {
        server.close(() => resolve(result));
      } catch (_error) {
        resolve(result);
      }
    };

    server.once('error', () => {
      finish(false);
    });

    server.once('listening', () => {
      finish(true);
    });

    server.listen({
      host,
      port,
      exclusive: true,
    });
  });
}

async function ensurePortReleased(port, options = {}) {
  const timeoutMs = Number(options.timeoutMs || 15000);
  const pollIntervalMs = Number(options.pollIntervalMs || 250);
  const stablePollCount = Number(options.stablePollCount || 4);
  const readPortOwningProcessesFn = options.readPortOwningProcessesFn || readPortOwningProcesses;
  const probePortBindableFn = options.probePortBindableFn || probePortBindable;
  const stopProcessTreeFn = options.stopProcessTreeFn || stopProcessTree;
  const sleepFn = options.sleepFn || sleep;
  const deadline = Date.now() + timeoutMs;
  let consecutiveBindablePolls = 0;

  while (Date.now() <= deadline) {
    const owningProcesses = readPortOwningProcessesFn(port);
    if (owningProcesses.length === 0 && await probePortBindableFn(port, options)) {
      consecutiveBindablePolls += 1;
      if (consecutiveBindablePolls >= stablePollCount) {
        return true;
      }
      await sleepFn(pollIntervalMs);
      continue;
    }

    consecutiveBindablePolls = 0;
    for (const pid of owningProcesses) {
      stopProcessTreeFn(pid);
    }
    await sleepFn(pollIntervalMs);
  }

  if (readPortOwningProcessesFn(port).length === 0 && await probePortBindableFn(port, options)) {
    return true;
  }

  throw new Error(
    `Managed port ${port} was not reusable before startup after ${timeoutMs} ms.`,
  );
}

// Every managed port at once, each under ensurePortReleased's own rule, so the wait before a start is the slowest
// port's, not the sum (P9-CI-031: two ports one after the other took a steady 2 s per invocation). Waits for every
// port before it fails, and the failure names each port that stayed busy.
async function ensurePortsReleased(ports, options = {}) {
  const ensurePortReleasedFn = options.ensurePortReleasedFn || ensurePortReleased;
  const results = await Promise.allSettled([...new Set(ports)].map((port) => ensurePortReleasedFn(port, options)));
  const failures = results.filter((result) => result.status === 'rejected').map((result) => result.reason);
  if (failures.length === 1) throw failures[0];
  if (failures.length > 1) throw new AggregateError(failures, failures.map((error) => error.message).join(' '));
}

function reportManagedPortOwners(port, options = {}) {
  const readPortOwningProcessesFn = options.readPortOwningProcessesFn || readPortOwningProcesses;
  const stderr = options.stderr || process.stderr;
  try {
    const owners = readPortOwningProcessesFn(port);
    if (owners.length > 0) {
      stderr.write(
        `[playwright-runner] managed port ${port} was rebound after current-run cleanup; `
        + `leaving post-settlement owner PIDs untouched: ${owners.join(', ')}\n`,
      );
    }
    return owners;
  } catch (error) {
    stderr.write(
      `[playwright-runner] could not inspect managed port ${port} after current-run cleanup: `
      + `${String(error?.message || error)}\n`,
    );
    return [];
  }
}

function resolveManagedRestartControlRoot(childEnv = {}, ownedIsolatedTempRoot = null) {
  if (ownedIsolatedTempRoot) return path.resolve(ownedIsolatedTempRoot);

  const preparedProfileSession = (
    String(childEnv.ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION || '').trim() === '1'
  );
  if (!preparedProfileSession) return null;

  const runnerTemp = String(childEnv.RUNNER_TEMP || '').trim();
  const profileRoot = String(childEnv.ALBUM_HAVEN_E2E_TEMP_ROOT || '').trim();
  const resolvedRunnerTemp = runnerTemp ? path.resolve(runnerTemp) : '';
  const resolvedProfileRoot = profileRoot ? path.resolve(profileRoot) : '';
  const relativeProfileRoot = resolvedRunnerTemp && resolvedProfileRoot
    ? path.relative(resolvedRunnerTemp, resolvedProfileRoot)
    : '';
  const profileParent = resolvedProfileRoot ? path.basename(path.dirname(resolvedProfileRoot)) : '';
  const isRunnerOwnedProfile = Boolean(
    relativeProfileRoot
    && !relativeProfileRoot.startsWith(`..${path.sep}`)
    && relativeProfileRoot !== '..'
    && !path.isAbsolute(relativeProfileRoot)
    && path.basename(resolvedProfileRoot) === 'prepared-profile'
    && profileParent.startsWith('album-haven-performance-shard-')
    && fs.existsSync(resolvedProfileRoot)
    && fs.statSync(resolvedProfileRoot).isDirectory()
  );
  if (!isRunnerOwnedProfile) {
    throw new Error('Managed restart control requires a runner-owned performance profile directory.');
  }
  return resolvedProfileRoot;
}

async function runManagedPlaywrightAttempt(options = {}) {
  const {
    passthroughArgv,
    childEnv,
    runTimeoutMs,
    managesScanApp,
    managesIsolatedApp,
    preservesPreloadedDatabase = false,
    servesRealApp,
    supportAppPort,
    realAppPort,
    isolatedAppPort,
    isolatedProviderPort,
    managedPorts = [],
    ownedIsolatedTempRoot,
    checksDataDirStores = false,
    isHeadless,
    browserName,
  } = options;
  const startManagedScanAppFn = options.startManagedScanAppFn || startManagedScanApp;
  const stopManagedScanAppFn = options.stopManagedScanAppFn || stopManagedScanApp;
  const startManagedIsolatedAppFn = options.startManagedIsolatedAppFn || startManagedIsolatedApp;
  const stopManagedIsolatedAppFn = options.stopManagedIsolatedAppFn || stopManagedIsolatedApp;
  const createManagedIsolatedAppRestartControllerFn = (
    options.createManagedIsolatedAppRestartControllerFn
    || createManagedIsolatedAppRestartController
  );
  const cleanupIsolatedLibraryDatabaseFn = options.cleanupIsolatedLibraryDatabaseFn
    || cleanupIsolatedLibraryDatabase;
  const settleOnly = managesIsolatedApp && String(childEnv[SETTLE_ONLY_ENV] || '').trim() === '1';
  const runPlaywrightProcessFn = settleOnly
    ? async () => ({ exitCode: 0, lifecycle: { exitReason: 'settled-start' } })
    : options.runPlaywrightProcessFn || runPlaywrightProcess;
  const cleanupIsolatedE2ETempRootsFn = (
    options.cleanupIsolatedE2ETempRootsFn || cleanupIsolatedE2ETempRoots
  );
  const reportManagedPortOwnersFn = options.reportManagedPortOwnersFn || reportManagedPortOwners;
  let managedScanChild = null;
  let managedIsolatedChild = null;
  let managedIsolatedAppStarted = false;
  let managedIsolatedRestartController = null;
  let result = null;
  let attemptError = null;
  const managedAttempt = {
    attemptReturn: null,
    scanAppCleanup: { status: managesScanApp ? 'pending' : 'not-required', error: null },
    isolatedAppCleanup: { status: managesIsolatedApp ? 'pending' : 'not-required', error: null },
    tempCleanup: { status: 'pending', removedCount: 0, error: null },
    passivePortDiagnostics: [],
  };

  try {
    const expectedFixtureProfile = resolveManagedFixtureProfile(passthroughArgv);
    const seedAllFunctionalCoverMisses = shouldSeedAllFunctionalCoverMisses(passthroughArgv);
    assertManagedSyntheticLargeFixtureEnv(childEnv, {
      managedSyntheticLarge: Boolean(expectedFixtureProfile),
      expectedFixtureProfile,
    });
    if (managesScanApp) {
      managedScanChild = await startManagedScanAppFn(childEnv, {
        port: supportAppPort,
        onSpawnFn: child => { managedScanChild = child; },
      });
    }
    if (managesIsolatedApp) {
      const isolatedDatabaseEnv = buildIsolatedLibraryCleanupEnv(childEnv);
      childEnv.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL = (
        isolatedDatabaseEnv.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL
      );
      childEnv.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL = (
        isolatedDatabaseEnv.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL
      );
      childEnv[MANAGED_ISOLATED_APP_ENV] = '1';
      const preparedProfileSession = (
        String(childEnv.ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION || '').trim() === '1'
      );
      if (!preparedProfileSession) {
        delete childEnv[MANAGED_ISOLATED_REUSE_STATE_ENV];
      }
      if (ownedIsolatedTempRoot) {
        childEnv[MANAGED_ISOLATED_PRESERVE_ON_SHUTDOWN_ENV] = '1';
      } else if (preparedProfileSession) {
        childEnv[MANAGED_ISOLATED_PRESERVE_ON_SHUTDOWN_ENV] = '1';
        childEnv[MANAGED_ISOLATED_REUSE_STATE_ENV] = '1';
      }
      const resolvedIsolatedAppPort = Number(isolatedAppPort || supportAppPort);
      const resolvedIsolatedProviderPort = Number(
        isolatedProviderPort || childEnv.PLAYWRIGHT_PROVIDER_PORT || resolvedIsolatedAppPort + 2,
      );
      markInvocation('app-start-begin', { env: childEnv });
      managedIsolatedChild = await startManagedIsolatedAppFn(childEnv, {
        port: resolvedIsolatedAppPort,
        providerPort: resolvedIsolatedProviderPort,
        seedAllFunctionalCoverMisses,
        onSpawnFn(child) {
          managedIsolatedChild = child;
          managedIsolatedAppStarted = true;
        },
      });
      managedIsolatedAppStarted = true;
      markInvocation('app-ready', { env: childEnv });
      const managedRestartControlRoot = resolveManagedRestartControlRoot(
        childEnv,
        ownedIsolatedTempRoot,
      );
      if (managedRestartControlRoot || options.createManagedIsolatedAppRestartControllerFn) {
        managedIsolatedRestartController = createManagedIsolatedAppRestartControllerFn({
          childEnv,
          ownedIsolatedTempRoot: managedRestartControlRoot,
          initialChild: managedIsolatedChild,
          ports: [resolvedIsolatedAppPort, resolvedIsolatedProviderPort],
          seedAllFunctionalCoverMisses,
          startManagedIsolatedAppFn,
          stopManagedIsolatedAppFn,
          onCurrentChildChanged(child) {
            managedIsolatedChild = child;
          },
        });
        if (typeof managedIsolatedRestartController.getCurrentChild === 'function') {
          managedIsolatedChild = managedIsolatedRestartController.getCurrentChild();
        }
      }
    }
    if (servesRealApp) {
      const modeLabel = isHeadless ? 'headless' : 'headed';
      console.log(
        `[playwright-runner] launching managed real-app session | mode=${modeLabel} | browser=${browserName} | `
        + `port=${realAppPort} | note=each_performance_target_uses_a_fresh_browser_session`
      );
      if (!isHeadless) {
        console.log('[playwright-runner] headed mode note | a fresh browser may briefly show about:blank before the spec navigates to /.');
      }
    }
    const playwrightAbortController = new AbortController();
    markInvocation('playwright-spawn', { env: childEnv });
    const playwrightRunPromise = Promise.resolve().then(
      () => runPlaywrightProcessFn(
        passthroughArgv,
        childEnv,
        runTimeoutMs,
        { signal: playwrightAbortController.signal, ownedTempRoot: ownedIsolatedTempRoot },
      ),
    );
    const managedIsolatedAppFailureSignal = managedIsolatedRestartController
      ?.getFailureSignal?.();
    let managedAppFailure = null;
    const preserveManagedAppFailure = (runnerOutcome) => {
      if (runnerOutcome?.exitCode === PROCESS_CLEANUP_FAILURE_EXIT_CODE
        || runnerOutcome?.lifecycle?.exitReason === 'owned-process-cleanup-error') {
        managedAppFailure.exitCode = PROCESS_CLEANUP_FAILURE_EXIT_CODE;
        managedAppFailure.lifecycle = {
          ...(managedAppFailure.lifecycle || {}),
          ...(runnerOutcome.lifecycle || {}),
          exitReason: 'owned-process-cleanup-error',
        };
      }
      if (runnerOutcome instanceof Error && runnerOutcome !== managedAppFailure) {
        managedAppFailure.cause = runnerOutcome;
      }
      return managedAppFailure;
    };
    try {
      result = managedIsolatedAppFailureSignal
        ? await Promise.race([
          playwrightRunPromise,
          managedIsolatedAppFailureSignal.then(async (failureError) => {
            managedAppFailure = failureError;
            playwrightAbortController.abort(failureError);
            let runnerOutcome;
            try {
              runnerOutcome = await playwrightRunPromise;
            } catch (error) {
              runnerOutcome = error;
            }
            throw preserveManagedAppFailure(runnerOutcome);
          }),
        ])
        : await playwrightRunPromise;
      markInvocation('playwright-exit-seen', { env: childEnv });
    } catch (error) {
      if (managedAppFailure) throw preserveManagedAppFailure(error);
      throw error;
    }
    // Both race branches await the same child. Its settlement may win after the
    // failure signal; retain the primary app failure and the child's cleanup proof.
    if (managedAppFailure) throw preserveManagedAppFailure(result);
    if (managedIsolatedRestartController) {
      await managedIsolatedRestartController.close();
      const restartFailure = managedIsolatedRestartController.getFailure?.();
      if (restartFailure) throw restartFailure;
      if (typeof managedIsolatedRestartController.getCurrentChild === 'function') {
        managedIsolatedChild = managedIsolatedRestartController.getCurrentChild();
      }
    }
    managedAttempt.attemptReturn = {
      exitCode: Number(result?.exitCode ?? 1),
      exitReason: String(result?.lifecycle?.exitReason || ''),
    };
    if (!result.lifecycle) {
      result.lifecycle = {};
    }
    result.lifecycle.managedAttempt = managedAttempt;
    return result;
  } catch (error) {
    const nextError = error instanceof Error ? error : new Error(String(error));
    if (!nextError.lifecycle) {
      nextError.lifecycle = {};
    }
    nextError.lifecycle.managedAttempt = managedAttempt;
    attemptError = nextError;
    throw nextError;
  } finally {
    let scanCleanupError = null;
    let isolatedCleanupError = null;
    let cleanAppExit = false;
    let restartControllerCleanupError = null;
    let databaseCleanupError = null;
    if (managedIsolatedRestartController) {
      try {
        await managedIsolatedRestartController.close();
      } catch (error) {
        restartControllerCleanupError = error instanceof Error ? error : new Error(String(error));
      }
      if (typeof managedIsolatedRestartController.getCurrentChild === 'function') {
        managedIsolatedChild = managedIsolatedRestartController.getCurrentChild();
      }
    }
    if (managedScanChild) {
      try {
        await stopManagedScanAppFn(managedScanChild, supportAppPort);
        managedAttempt.scanAppCleanup.status = 'completed';
      } catch (error) {
        managedAttempt.scanAppCleanup.status = 'failed';
        managedAttempt.scanAppCleanup.error = safeErrorSummary(error);
        scanCleanupError = error instanceof Error ? error : new Error(String(error));
      }
    }
    if (managedIsolatedChild) {
      try {
        // An app that stopped cleanly and exited 0 has released its database lock and closed its sessions itself.
        cleanAppExit = await stopManagedIsolatedAppFn(managedIsolatedChild, managedPorts) === 'clean'
          && managedIsolatedChild.exitCode === 0;
        markInvocation('app-stopped', { env: childEnv });
        managedAttempt.isolatedAppCleanup.status = 'completed';
      } catch (error) {
        managedAttempt.isolatedAppCleanup.status = 'failed';
        managedAttempt.isolatedAppCleanup.error = safeErrorSummary(error);
        console.error(`[managed-app-stop-error] ${JSON.stringify(safeCleanupFailureDetail(error))}`);
        isolatedCleanupError = error instanceof Error ? error : new Error(String(error));
      }
    }
    if (managedIsolatedAppStarted && !managedIsolatedChild && !isolatedCleanupError) {
      managedAttempt.isolatedAppCleanup.status = 'completed';
    }
    if (restartControllerCleanupError && !isolatedCleanupError) {
      managedAttempt.isolatedAppCleanup.status = 'failed';
      managedAttempt.isolatedAppCleanup.error = safeErrorSummary(restartControllerCleanupError);
      isolatedCleanupError = restartControllerCleanupError;
    }
    const processCleanupUnproven = Boolean(
      scanCleanupError || isolatedCleanupError
      || result?.exitCode === PROCESS_CLEANUP_FAILURE_EXIT_CODE
      || attemptError?.exitCode === PROCESS_CLEANUP_FAILURE_EXIT_CODE
      || (result?.lifecycle || attemptError?.lifecycle)?.exitReason === 'owned-process-cleanup-error',
    );
    if (managedIsolatedAppStarted && !processCleanupUnproven && preservesPreloadedDatabase && cleanAppExit) {
      // The lock-only cleanup only releases the lock and ends the sessions of an app that did not stop itself.
      const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
      console.log(`[managed-app-cleanup-timing] ${JSON.stringify({ mode: 'lock-only', skipped: 'clean-exit' })}`);
      lifecycle.fakeDatabaseCleanup = { status: 'not-required', error: null, mode: 'lock-only' };
    } else if (managedIsolatedAppStarted && !processCleanupUnproven) {
      const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
      const cleanupMode = preservesPreloadedDatabase ? { mode: 'lock-only' } : {};
      const cleanupStartedAt = Date.now();
      try {
        if (preservesPreloadedDatabase) cleanupIsolatedLibraryDatabaseFn(childEnv, { lockOnly: true });
        else cleanupIsolatedLibraryDatabaseFn(childEnv);
        console.log(`[managed-app-cleanup-timing] ${JSON.stringify({
          mode: cleanupMode.mode || 'full', ms: Date.now() - cleanupStartedAt,
        })}`);
        lifecycle.fakeDatabaseCleanup = { status: 'completed', error: null, ...cleanupMode };
      } catch (error) {
        lifecycle.fakeDatabaseCleanup = { status: 'failed', error: safeErrorSummary(error), ...cleanupMode };
        databaseCleanupError = error instanceof Error ? error : new Error(String(error));
      }
    }
    // The app has stopped and the runner still holds its data folder, so a store file left
    // there fails this attempt before the folder is removed. A thrown attempt already fails.
    if (checksDataDirStores && ownedIsolatedTempRoot && !processCleanupUnproven) {
      try {
        assertNoStructuredStoreFiles(path.join(ownedIsolatedTempRoot, 'app-data'));
        console.log('[playwright-runner] DATA_DIR check: 0 structured data files');
      } catch (error) {
        console.error(`[playwright-runner] ${error.message}`);
        if (result && !attemptError) {
          result.exitCode = 1;
          result.lifecycle.exitReason = 'data-dir-store-error';
        }
      }
    }
    // No retained/skipped lifecycle status exists: pending means intentionally
    // unperformed here, with the cleanup exit reason preserving the cause.
    if (!processCleanupUnproven && !databaseCleanupError) {
      try {
        const removedRoots = cleanupIsolatedE2ETempRootsFn(
          os.tmpdir(),
          ownedIsolatedTempRoot ? [ownedIsolatedTempRoot] : [],
        );
        managedAttempt.tempCleanup.status = 'completed';
        managedAttempt.tempCleanup.removedCount = Array.isArray(removedRoots) ? removedRoots.length : 0;
      } catch (error) {
        managedAttempt.tempCleanup.status = 'failed';
        managedAttempt.tempCleanup.error = safeErrorSummary(error);
        if (ownedIsolatedTempRoot) {
          const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
          lifecycle.exitReason = 'owned-temp-cleanup-error';
          if (result) {
            result.exitCode = 1;
            result.lifecycle = lifecycle;
          }
        }
      }
    }
    for (const managedPort of managedPorts) {
      const portDiagnostic = {
        port: managedPort,
        status: 'pending',
        ownerCount: 0,
        error: null,
      };
      managedAttempt.passivePortDiagnostics.push(portDiagnostic);
      try {
        const owners = await reportManagedPortOwnersFn(managedPort);
        portDiagnostic.status = 'completed';
        portDiagnostic.ownerCount = Array.isArray(owners) ? owners.length : 0;
      } catch (error) {
        portDiagnostic.status = 'failed';
        portDiagnostic.error = safeErrorSummary(error);
      }
    }
    if (scanCleanupError) {
      const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
      lifecycle.managedAttempt = managedAttempt;
      lifecycle.exitReason = 'managed-scan-cleanup-error';
      const failure = attemptError && attemptError !== scanCleanupError
        ? new AggregateError([attemptError, scanCleanupError], 'Managed scan attempt failed and shutdown was not proven.')
        : scanCleanupError;
      failure.lifecycle = lifecycle;
      throw failure;
    }
    if (isolatedCleanupError) {
      const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
      lifecycle.managedAttempt = managedAttempt;
      lifecycle.exitReason = 'managed-isolated-app-cleanup-error';
      isolatedCleanupError.lifecycle = lifecycle;
      throw isolatedCleanupError;
    }
    if (databaseCleanupError) {
      const lifecycle = result?.lifecycle || attemptError?.lifecycle || {};
      lifecycle.managedAttempt = managedAttempt;
      lifecycle.exitReason = 'fake-database-cleanup-error';
      databaseCleanupError.lifecycle = lifecycle;
      throw databaseCleanupError;
    }
  }
}

// First line of every wrapper run: a wrapper that ends before its final decision is still placed in time.
function wrapperStartedLine(pid = process.pid, now = new Date()) {
  return `[playwright-wrapper-started] ${JSON.stringify({ pid, startedAt: now.toISOString() })}\n`;
}

async function main() {
  process.stdout.write(wrapperStartedLine());
  markProcessStart('wrapper-process-start');
  markInvocation('wrapper-main');
  let childEnv = loadDotEnvFile({
    ...process.env,
  });

  if (runtimeFlags.isRealApp) {
    childEnv.PLAYWRIGHT_REAL_APP = '1';
  }
  if (runtimeFlags.serveRealApp) {
    childEnv.PLAYWRIGHT_SERVE_REAL_APP = '1';
    childEnv.MUSIC_APP_PORT = String(runtimeFlags.realAppPort || 5001);
    childEnv.MUSIC_APP_DEBUG = '0';
    childEnv.MUSIC_APP_RELOADER = '0';
  }
  if (runtimeFlags.browser) {
    childEnv.PLAYWRIGHT_BROWSER = runtimeFlags.browser;
  }
  const playwrightBrowsersPath = resolvePlaywrightBrowsersPath(childEnv);
  if (playwrightBrowsersPath === undefined) {
    delete childEnv.PLAYWRIGHT_BROWSERS_PATH;
  } else {
    childEnv.PLAYWRIGHT_BROWSERS_PATH = playwrightBrowsersPath;
  }
  childEnv.PLAYWRIGHT_HEADLESS = runtimeFlags.headlessOverride === false ? 'false' : 'true';
  if (runtimeFlags.realAppPort) {
    childEnv.PLAYWRIGHT_REAL_APP_PORT = String(runtimeFlags.realAppPort);
  }
  if (runtimeFlags.supportAppPort) {
    childEnv.PLAYWRIGHT_PORT = String(runtimeFlags.supportAppPort);
  }
  if (runtimeFlags.providerPort) {
    childEnv.PLAYWRIGHT_PROVIDER_PORT = String(runtimeFlags.providerPort);
    childEnv.ALBUM_HAVEN_FAKE_E2E_PROVIDER_BASE_URL = `http://127.0.0.1:${runtimeFlags.providerPort}`;
  }
  if (runtimeFlags.runTimeoutMs) {
    childEnv.PLAYWRIGHT_RUN_TIMEOUT_MS = String(runtimeFlags.runTimeoutMs);
  }
  childEnv = buildAndAssertProviderWriteSafeEnv(childEnv);
  const runPlaywright = async (
    runTimeoutMs = resolveRunTimeoutMs(runtimeFlags.runTimeoutMs),
    passthroughArgv = runtimeFlags.passthroughArgv,
  ) => {
    cleanupIsolatedE2ETempRoots(os.tmpdir(), [], { reclaimOrphans: true });
    const needsOwnedIsolatedTempRoot = usesRunnerOwnedIsolatedTempRoot(
      passthroughArgv,
      childEnv,
    ) && !isListOnlyCommand(passthroughArgv);
    const managesScanApp = isScanPerformanceConfig(passthroughArgv)
      && !isListOnlyCommand(passthroughArgv);
    if (managesScanApp) {
      childEnv[MANAGED_SCAN_APP_ENV] = '1';
    }
    const servesRealApp = childEnv.PLAYWRIGHT_SERVE_REAL_APP === '1' && !isListOnlyCommand(passthroughArgv);
    const explicitConfig = resolveExplicitPlaywrightConfig(passthroughArgv);
    const managesIsolatedApp = !isListOnlyCommand(passthroughArgv) && (
      isManagedIsolatedLibraryConfig(passthroughArgv)
      || /playwright\.performance\.config\.cjs$/i.test(explicitConfig)
        || Boolean(resolveManagedFixtureProfile(passthroughArgv))
    );
    if (managesIsolatedApp) {
      childEnv[MANAGED_ISOLATED_APP_ENV] = '1';
    }
    const realAppPort = Number(childEnv.PLAYWRIGHT_REAL_APP_PORT || runtimeFlags.realAppPort || 5001);
    const supportAppPort = Number(childEnv.PLAYWRIGHT_PORT || runtimeFlags.supportAppPort || 4173);
    const providerPort = Number(childEnv.PLAYWRIGHT_PROVIDER_PORT || runtimeFlags.providerPort || supportAppPort + 2);
    const isolatedPorts = resolveManagedIsolatedAppPorts(passthroughArgv, {
      realAppPort,
      supportAppPort,
      providerPort,
    });
    const managesSupportAppPort = usesManagedSupportAppPort(passthroughArgv);
    const managedPorts = managesIsolatedApp
      ? [isolatedPorts.appPort, isolatedPorts.providerPort]
      : resolveManagedWebServerPorts({
      servesRealApp,
      realAppPort,
      supportAppPort,
      providerPort,
      managesSupportAppPort,
      managesProviderPort: !managesScanApp,
      isListOnlyCommand: isListOnlyCommand(passthroughArgv),
      });
    const isHeadless = String(childEnv.PLAYWRIGHT_HEADLESS || '').trim().toLowerCase() !== 'false';
    const browserName = String(childEnv.PLAYWRIGHT_BROWSER || 'chromium').trim() || 'chromium';
    let attemptsRemaining = managedPorts.length > 0 ? 1 : 0;

    while (true) {
      const ownedIsolatedTempRoot = needsOwnedIsolatedTempRoot
        ? createOwnedIsolatedE2ETempRoot()
        : '';
      if (ownedIsolatedTempRoot) {
        childEnv.ALBUM_HAVEN_E2E_TEMP_ROOT = ownedIsolatedTempRoot;
      }
      let attemptStarted = false;
      try {
        await ensurePortsReleased(managedPorts);
        attemptStarted = true;
      } finally {
        if (!attemptStarted && ownedIsolatedTempRoot) {
          cleanupIsolatedE2ETempRoots(os.tmpdir(), [ownedIsolatedTempRoot]);
        }
      }
      const result = await runManagedPlaywrightAttempt({
        passthroughArgv,
        childEnv,
        runTimeoutMs,
        managesScanApp,
        managesIsolatedApp,
        preservesPreloadedDatabase: Boolean(resolveManagedFixtureProfile(passthroughArgv))
          || String(childEnv.ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION || '').trim() === '1',
        servesRealApp,
        supportAppPort,
        realAppPort,
        isolatedAppPort: isolatedPorts.appPort,
        isolatedProviderPort: isolatedPorts.providerPort,
        managedPorts,
        ownedIsolatedTempRoot,
        checksDataDirStores: resolveManagedFixtureProfile(passthroughArgv) === 'functional-core',
        isHeadless,
        browserName,
      });
      if (!shouldRetryManagedRealAppPortConflict(result, { managedPorts, attemptsRemaining })) {
        return result;
      }
      attemptsRemaining -= 1;
      console.warn(
        `Managed Playwright startup hit a port conflict in ${managedPorts.join(', ')}. `
        + 'Reclaiming the managed ports and retrying once.'
      );
    }
  };

  return runPlaywright();
}

module.exports = {
  _private: {
    wrapperStartedLine,
    safeCleanupFailureDetail,
    ISOLATED_E2E_TEMP_PREFIX,
    ISOLATED_E2E_TEMP_LEASE,
    writeIsolatedE2ETempRootLease,
    createOwnedIsolatedE2ETempRoot,
    cleanupIsolatedE2ETempRoots,
    resolveManagedRestartControlRoot,
    readPortOwningProcesses,
    resolvePlaywrightCompletionExitCode,
    resolvePlaywrightFinalResultExitCode,
    resolvePlaywrightCompletionSignal,
    parsePlaywrightFinalResult,
    resolvePlaywrightListReporterExitCode,
    resolvePlaywrightSummaryExitCode,
    hasIncompletePlaywrightListRun,
    parsePlaywrightListResults: terminalSummary.parsePlaywrightListResults,
    formatPlaywrightTerminalSummary: terminalSummary.formatPlaywrightTerminalSummary,
    stripAnsi: terminalSummary.stripAnsi,
    maybeWritePlaywrightTerminalSummary,
    forceAutomatedPerformanceReportClosedEnv,
    loadDotEnvFile,
    buildAndAssertProviderWriteSafeEnv,
    assertManagedRealDataDatabaseEnv,
    buildIsolatedLibraryCleanupEnv,
    cleanupIsolatedLibraryDatabase,
    cleanupManagedWatcherFixture,
    DEFAULT_FAKE_E2E_RUNTIME_DATABASE_URL,
    DEFAULT_FAKE_E2E_SETUP_DATABASE_URL,
    DEFAULT_PLAYWRIGHT_PYTHON,
    ISOLATED_LIBRARY_APP_PATH,
    SCAN_PERFORMANCE_APP_PATH,
    MANAGED_SCAN_APP_ENV,
    SCAN_STATUS_SAMPLES_ENV,
    MANAGED_SCAN_APP_STARTUP_TIMEOUT_MS,
    ISOLATED_LIBRARY_CLEANUP_TIMEOUT_MS,
    PLAYWRIGHT_PERFORMANCE_REPORTER_FLUSH_MARKER,
    PLAYWRIGHT_FINAL_RESULT_NONCE_ENV,
    PLAYWRIGHT_FINALIZATION_GRACE_MS,
    PLAYWRIGHT_TERMINAL_COLLECTION_FAILURE_GRACE_MS,
    hasTerminalPlaywrightCollectionFailure,
    createPlaywrightResultNonce,
    isSyntheticLargeLibraryConfig,
    resolveManagedFixtureProfile,
    usesRunnerOwnedIsolatedTempRoot,
    isDefaultIsolatedLibraryConfig,
    isManagedIsolatedLibraryConfig,
    shouldSeedAllFunctionalCoverMisses,
    isScanPerformanceConfig,
    resolvePlaywrightBrowsersPath,
    resolveManagedIsolatedAppPorts,
    resolvePlaywrightPython,
    resolveExplicitPlaywrightConfig,
    resolveManagedWebServerPorts,
    resolveRunTimeoutMs,
    shouldRetryManagedRealAppPortConflict,
    shouldUseReporterDrivenCompletion,
    MANAGED_REAL_APP_COMPLETION_GRACE_MS,
    MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS,
    RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
    MANAGED_ISOLATED_APP_ENV,
    ISOLATED_LIBRARY_APP_PATH,
    resolveReporterDrivenCompletionGraceMs,
    resolveManagedPortReuseTimeoutMs,
    usesManagedSupportAppPort,
    ensurePortReleased,
    ensurePortsReleased,
    reportManagedPortOwners,
    waitForPortReleased,
    waitForReclaimedProcessesExited,
    readPortOwningProcessIdentities,
    readProcessCreationIdentity,
    readProcessTreeIdentities,
    descendantsByCreationOrder,
    parseProcessListRecords,
    readProcessCreationIdentities,
    readProcessTreeIdentitiesAsync,
    runCommandAsync,
    readCrashpadHandlers,
    releaseOrphanedCrashpadHandlers,
    reclaimPort,
    probePortBindable,
    probePortListening,
    waitForManagedScanAppReady,
    startManagedScanApp,
    stopManagedScanApp,
    probeHttpStatusReady,
    probeHttpResponseComplete,
    fetchHttpResponseComplete,
    authenticateFunctionalFixture,
    workerSessionCookies,
    WORKER_SESSION_FILE_ENV,
    collectLocalCoverPreviewUrls,
    prewarmFunctionalFixture,
    waitForFunctionalFixtureBackgroundIdle,
    settleScanFunctionalFixture,
    MANAGED_FUNCTIONAL_FIXTURE_WARMUP_TIMEOUT_MS,
    waitForManagedIsolatedAppReady,
    waitForDirectChildExit,
    abortManagedIsolatedAppStartup,
    startManagedIsolatedApp,
    waitForProblematicIndexReady,
    stopManagedIsolatedApp,
    requestManagedIsolatedAppShutdown,
    survivingManagedIsolatedAppProcesses,
    creationTicksAt,
    createManagedIsolatedAppRestartController,
    runManagedPlaywrightAttempt,
    buildAuthoritativePassFinalDecisionDiagnostic,
    hasCompletedAuthoritativePassLifecycle,
    hasCompletedSettledStart,
    finalizeMainResult,
    runPlaywrightProcess,
    stopProcessTree,
  },
};

if (require.main === module) {
  main().then(
    (result) => {
      const exitCode = finalizeMainResult(result);
      process.exit(exitCode);
    },
    (error) => {
      const lifecycle = error?.lifecycle || {};
      console.error(
        `[playwright-wrapper-error] ${JSON.stringify({
          ...(safeErrorSummary(error) || { name: 'Error' }),
          ...safeWrapperErrorMessage(error),
        })}`,
      );
      const exitCode = finalizeMainResult({ exitCode: 1, lifecycle });
      process.exit(exitCode);
    },
  );
}
