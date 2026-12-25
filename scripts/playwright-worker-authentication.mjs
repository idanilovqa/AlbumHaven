import fs from 'node:fs';
import invocationMarks from './ci/invocation-marks.cjs';
import { authenticateProductionContext } from '../tests/e2e/support/performanceAuthentication.js';

const SESSION_COOKIE_NAMES = [
  '__Host-album_haven_session',
  '__Host-album_haven_csrf',
];

// The session the managed start already holds for this image (run-playwright.cjs
// ALBUM_HAVEN_E2E_WORKER_SESSION_FILE, set by the functional shard runner only), or null.
function storedSessionState(sessionFile) {
  if (!sessionFile) return null;
  try {
    const cookies = JSON.parse(fs.readFileSync(sessionFile, 'utf8'))?.cookies || [];
    const session = cookies.filter((cookie) => SESSION_COOKIE_NAMES.includes(cookie.name) && cookie.value);
    return session.length === SESSION_COOKIE_NAMES.length ? { cookies: session, origins: [] } : null;
  } catch {
    return null;
  }
}

// Keep genuine login state in worker memory only. Each consumer receives a copy
// containing authentication cookies, never the login context's application caches.
export function createWorkerAuthentication({
  browser,
  baseURL,
  viewport,
  authenticate = authenticateProductionContext,
  sessionFile = process.env.ALBUM_HAVEN_E2E_WORKER_SESSION_FILE,
  // Diagnostics only (scripts/ci/invocation-marks.cjs): what one browser sign-in costs an invocation.
  mark = invocationMarks.markInvocation,
}) {
  let storageStatePromise;

  async function captureStorageState() {
    // The managed start checked this session against the app moments ago (or signed in and wrote it).
    const stored = storedSessionState(sessionFile);
    if (stored) return stored;
    mark('worker-login-begin');
    const context = await browser.newContext({
      baseURL,
      viewport: viewport || { width: 1440, height: 960 },
      storageState: { cookies: [], origins: [] },
    });
    try {
      const page = await context.newPage();
      try {
        await authenticate(page);
      } catch (error) {
        throw new Error(
          `Production E2E worker authentication failed: ${String(error?.message || error)}`,
          { cause: error },
        );
      }
      const state = await context.storageState();
      const cookies = state.cookies.filter((cookie) => SESSION_COOKIE_NAMES.includes(cookie.name));
      if (!SESSION_COOKIE_NAMES.every((name) => cookies.some((cookie) => cookie.name === name && cookie.value))) {
        throw new Error('Production E2E authentication did not issue the required session cookies.');
      }
      return { cookies, origins: [] };
    } finally {
      await context.close();
      mark('worker-login-end');
    }
  }

  return {
    async getStorageState() {
      // Cache rejection as well as success: a failed prerequisite must surface,
      // rather than repeatedly submitting login for subsequent consumers.
      storageStatePromise ??= captureStorageState();
      return structuredClone(await storageStatePromise);
    },
  };
}
