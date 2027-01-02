import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';

const REQUEST_FILE = 'restart-request.json';
const ACK_FILE = 'restart-ack.json';
const DEFAULT_POLL_INTERVAL_MS = 100;
const DEFAULT_TIMEOUT_MS = 120_000;
const FAKE_E2E_DATABASE_NAME = 'album_haven_fake_e2e';
const CI_DATABASE_PATTERN = /^album_haven_ci_([a-z0-9]+(?:_[a-z0-9]+)*)$/;

function requireExistingDirectory(candidate, label) {
  const configuredPath = String(candidate || '').trim();
  if (!configuredPath || !fs.existsSync(configuredPath)) {
    throw new Error(`Managed app ${label} must exist.`);
  }
  if (!fs.statSync(configuredPath).isDirectory()) {
    throw new Error(`Managed app ${label} must be a directory.`);
  }
  return fs.realpathSync(configuredPath);
}

function assertNestedControlDirectory(tempRoot, controlDirectory) {
  const relativePath = path.relative(tempRoot, controlDirectory);
  if (!relativePath || relativePath.startsWith('..') || path.isAbsolute(relativePath)) {
    throw new Error('Managed app control directory must be inside the runner-owned temp root.');
  }
}

function isolatedDatabaseIdentityError(options) {
  if (options.requireCiIdentity === true) {
    const context = String(options.context || 'This operation').trim() || 'This operation';
    return new Error(
      `${context} requires an exact album_haven_ci_<suffix>/album_haven_app_<suffix> `
      + 'identity on loopback.',
    );
  }
  return new Error(
    `Managed app restart requires ${FAKE_E2E_DATABASE_NAME} or an exact `
    + 'album_haven_ci_<suffix>/album_haven_app_<suffix> identity on loopback.',
  );
}

export function assertIsolatedE2EDatabase(databaseUrl, options = {}) {
  let parsedUrl;
  try {
    parsedUrl = new URL(String(databaseUrl || '').trim());
  } catch {
    if (options.requireCiIdentity === true) throw isolatedDatabaseIdentityError(options);
    throw new Error(`Managed app restart requires the ${FAKE_E2E_DATABASE_NAME} database.`);
  }
  const databaseName = decodeURIComponent(parsedUrl.pathname.replace(/^\/+/, ''));
  const roleName = decodeURIComponent(parsedUrl.username);
  const ciDatabaseMatch = CI_DATABASE_PATTERN.exec(databaseName);
  const legacyIdentity = databaseName === FAKE_E2E_DATABASE_NAME
    && roleName === 'album_haven_app';
  const ciIdentity = ciDatabaseMatch !== null
    && roleName === `album_haven_app_${ciDatabaseMatch[1]}`;
  if (!['postgres:', 'postgresql:'].includes(parsedUrl.protocol)
    || parsedUrl.password
    || parsedUrl.search
    || parsedUrl.hash
    || !['localhost', '127.0.0.1', '[::1]'].includes(parsedUrl.hostname)
    || (!legacyIdentity && !ciIdentity)
    || (options.requireCiIdentity === true && !ciIdentity)) {
    throw isolatedDatabaseIdentityError(options);
  }
}

function removeFileIfPresent(targetPath) {
  try {
    fs.unlinkSync(targetPath);
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
  }
}

function writeJsonAtomically(targetPath, value) {
  const temporaryPath = path.join(
    path.dirname(targetPath),
    `.${path.basename(targetPath)}.${process.pid}.${randomUUID()}.tmp`,
  );
  fs.writeFileSync(temporaryPath, JSON.stringify(value), 'utf8');
  try {
    removeFileIfPresent(targetPath);
    fs.renameSync(temporaryPath, targetPath);
  } finally {
    removeFileIfPresent(temporaryPath);
  }
}

function readAcknowledgment(ackPath) {
  if (!fs.existsSync(ackPath)) return null;
  try {
    return JSON.parse(fs.readFileSync(ackPath, 'utf8'));
  } catch (error) {
    if (error?.code === 'ENOENT') return null;
    // Windows briefly refuses a file the runner is replacing; the restart timeout bounds the wait.
    if (error?.code === 'EPERM' || error?.code === 'EBUSY') return null;
    throw new Error(`Managed app restart acknowledgment is invalid: ${error?.message || error}`);
  }
}

function normalizePositiveNumber(value, fallback, label) {
  const result = Number(value ?? fallback);
  if (!Number.isFinite(result) || result <= 0) {
    throw new Error(`Managed app restart ${label} must be a positive number.`);
  }
  return result;
}

export function createManagedAppLifecycle(options = {}) {
  const environment = options.environment || process.env;
  if (String(environment.PLAYWRIGHT_MANAGED_APP || '').trim() !== '1') {
    throw new Error('Managed app lifecycle requires PLAYWRIGHT_MANAGED_APP=1.');
  }

  const tempRoot = requireExistingDirectory(
    environment.ALBUM_HAVEN_E2E_TEMP_ROOT,
    'temp root',
  );
  const controlDirectory = requireExistingDirectory(
    environment.ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR,
    'restart control directory',
  );
  assertNestedControlDirectory(tempRoot, controlDirectory);
  assertIsolatedE2EDatabase(environment.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL);

  const createNonce = options.createNonce || randomUUID;
  const now = options.now || Date.now;
  const sleep = options.sleep || ((milliseconds) => new Promise(
    (resolve) => setTimeout(resolve, milliseconds),
  ));
  const pollIntervalMs = normalizePositiveNumber(
    options.pollIntervalMs,
    DEFAULT_POLL_INTERVAL_MS,
    'poll interval',
  );
  const timeoutMs = normalizePositiveNumber(
    options.timeoutMs,
    DEFAULT_TIMEOUT_MS,
    'timeout',
  );
  const requestPath = path.join(controlDirectory, REQUEST_FILE);
  const ackPath = path.join(controlDirectory, ACK_FILE);
  let activeRestart = null;
  let activeOperation = null;
  let activeRequestIdentity = null;
  let activeFailureReport = null;
  let failureAcknowledgment = null;

  async function performRestart(operation = 'restart', requestFields = {}) {
    if (operation === 'report-failure' && failureAcknowledgment) return failureAcknowledgment;
    const nonce = String(createNonce() || '').trim();
    if (!nonce || nonce.length > 256) {
      throw new Error('Managed app restart requires a valid nonce.');
    }

    removeFileIfPresent(ackPath);
    writeJsonAtomically(requestPath, {
      nonce,
      ...(operation === 'stop' ? { action: 'stop' } : operation !== 'restart' ? { operation } : {}),
      ...requestFields,
    });
    const deadline = now() + timeoutMs;

    while (now() <= deadline) {
      const acknowledgment = readAcknowledgment(ackPath);
      if (String(acknowledgment?.nonce || '') === nonce) {
        if (acknowledgment?.status === (operation === 'stop' ? 'stopped' : 'ready')) {
          if (operation === 'report-failure') throw new Error('Managed fixture failure was not acknowledged as terminal.');
          return acknowledgment;
        }
        if (acknowledgment?.status === 'failed') {
          failureAcknowledgment = acknowledgment;
          if (operation === 'report-failure') return acknowledgment;
          const phase = String(acknowledgment.phase || 'unknown').replace(/\s+/g, ' ').trim();
          const error = String(acknowledgment.error || 'no error detail')
            .replace(/\s+/g, ' ')
            .trim();
          throw new Error(`Managed app restart ${nonce} failed during ${phase}: ${error}`);
        }
      }
      const remainingMs = deadline - now();
      if (remainingMs <= 0) break;
      await sleep(Math.min(pollIntervalMs, remainingMs));
    }

    throw new Error(`Timed out waiting for managed app restart ${nonce}.`);
  }

  function scheduleRestart(operation, requestFields = {}) {
    const requestIdentity = JSON.stringify([operation, requestFields]);
    if (activeRestart && activeOperation === 'stop' && operation !== 'stop') {
      return Promise.reject(new Error('Managed app stop is in progress.'));
    }
    if (activeRestart && activeRequestIdentity === requestIdentity) return activeRestart;
    const previous = activeRestart;
    const pending = (async () => {
      if (previous) await previous;
      return performRestart(operation, requestFields);
    })().finally(() => {
      if (activeRestart === pending) {
        activeRestart = null;
        activeOperation = null;
        activeRequestIdentity = null;
      }
    });
    activeRestart = pending;
    activeOperation = operation;
    activeRequestIdentity = requestIdentity;
    return pending;
  }

  return {
    reportFailure() {
      if (!activeFailureReport) {
        activeFailureReport = (async () => {
          let restartFailure;
          try { await activeRestart; } catch (error) { restartFailure = error; }
          let acknowledgment;
          try {
            acknowledgment = await performRestart('report-failure');
          } catch (reportFailure) {
            if (restartFailure) throw new AggregateError([restartFailure, reportFailure], 'Managed restart and terminal failure reporting failed.');
            throw reportFailure;
          }
          if (restartFailure) throw restartFailure;
          return acknowledgment;
        })();
      }
      return activeFailureReport;
    },
    stop() { return scheduleRestart('stop'); },
    // With `appCopy: 'off'` the app starts as with ALBUM_HAVEN_APP_COPY=off, and with
    // `changeCatchUp: 'on'` it runs the library change catch-up that preloaded fixtures leave off;
    // the next plain restart starts it as configured again.
    restart({ appCopy, changeCatchUp } = {}) {
      return scheduleRestart('restart', {
        ...(appCopy === undefined ? {} : { appCopy }),
        ...(changeCatchUp === undefined ? {} : { changeCatchUp }),
      });
    },
    // The gallery's catch-up after a restore at the test-only pacing (one album per batch, 100 ms apart), so its
    // progress can be watched; the next plain restart runs it at the production pacing again.
    restartWithObservableGalleryCatchUp() {
      return scheduleRestart('restart', { galleryCatchUpPacing: 'observable' });
    },
    // The deploy step skipped or interrupted before its Loose Tracks part: the app rebuilds an outdated store.
    restartWithoutLooseTracksDeployStep() {
      return scheduleRestart('restart', { deployStep: 'without-loose-tracks' });
    },
    cleanupWatcherFixture(ownedDirectoryName = 'watcher-reconciliation') {
      const normalizedName = String(ownedDirectoryName || '').trim();
      if (!['watcher-reconciliation', 'watcher-artist-collation-curly', 'watcher-grouped-feature-credit', 'gallery-native-response-overlap', 'generated-preview-storage', 'disc-part-folder-duplicates', 'problematic-files-missing-album', 'watcher-problematic-live', 'watcher-rule-gone', 'auto-apply-first-cover', 'problematic-files-owner-defects', 'cue-structure-boundary', 'missing-track-playback', 'watcher-cover-shuffle', 'watcher-full-size-art', 'watcher-saved-covers', 'watcher-release-save', 'cue-sheet-without-album', 'lossless-formats-playback', 'lossy-formats-playback', 'watcher-viewer-arrows', 'watcher-viewer-steps', 'damaged-audio-files', 'files-missing', 'problematic-gone-entry', 'loose-entry-supposed-artist'].includes(normalizedName)) {
        return Promise.reject(new Error('Watcher cleanup requires a runner-owned directory identity.'));
      }
      return scheduleRestart('watcher-cleanup', { ownedDirectoryName: normalizedName });
    },
  };
}
