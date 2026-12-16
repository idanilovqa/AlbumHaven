import { expect } from '@playwright/test';
import { isProblematicIndexReady } from '../../../scripts/problematic-index-readiness.cjs';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';

export function isRetryableStatusProbeError(error) {
  const message = String(error?.message || error || '');
  return /(?:\b(?:ECONNRESET|ECONNREFUSED|ECONNABORTED|EPIPE)\b|socket hang up)/iu.test(message);
}

// expect.poll prints `message` as given: a function's source took the place of the last status it was
// meant to show (FTC-ALBUM-DETAILS-023). The status is read when the poll fails and added to its error.
async function pollUntilFalseWithLastStatus(poll, options, describeLastState) {
  try {
    await expect.poll(poll, options).toBe(false);
  } catch (error) {
    throw new Error(`${error.message}\n${describeLastState()}`, { cause: error });
  }
}

export class AppBarActions {
  constructor(appBar) {
    this.appBar = appBar;
  }

  async waitForVisible(options = {}) {
    await this.appBar.waitForVisible(this.appBar.toolbar, { timeout: options.timeout || 30000 });
  }

  async openLibraryHome() {
    await this.appBar.brand.click({ noWaitAfter: true });
  }

  async openStatusMenu(options = {}) {
    const timeout = options.timeout || 10000;
    await expect.poll(async () => {
      if (await this.appBar.statusContextMenu.isVisible()) return true;
      await this.appBar.scanIndicator.click({ button: 'right' });
      return this.appBar.statusContextMenu.isVisible();
    }, {
      timeout,
      intervals: [100, 250, 500],
      message: 'Expected the scan status context menu to open',
    }).toBe(true);
  }

  async waitForScanActionLabel(expectedLabel, options = {}) {
    await this.appBar.waitForPageCondition((selectors) => {
      const button = document.querySelector(selectors.scanActionButtonSelector);
      if (!(button instanceof HTMLElement)) return false;
      return (button.textContent || '').trim() === selectors.expectedLabel;
    }, {
      timeout: options.timeout || 10000,
    }, {
      scanActionButtonSelector: this.appBar.scanActionButtonSelector,
      expectedLabel,
    });
  }

  async readScanActionLabel() {
    return this.appBar.scanActionButton.textContent();
  }

  async triggerFullRescan() {
    // While relations or covers are still busy the menu offers "Go to Library Status Page" instead;
    // clicking that sends no rescan, and the caller then waited for one until the test timed out.
    await expect.poll(async () => {
      await this.openStatusMenu();
      return this.appBar.scanActionButton.getAttribute('data-status-action');
    }, {
      timeout: 120000,
      intervals: [250, 500, 1000],
      message: 'Expected the scan status menu to offer Full Rescan',
    }).toBe('full-rescan');
    await this.appBar.scanActionButton.click();
  }

  async triggerIncrementalScan() {
    await this.appBar.scanIndicator.click();
  }

  async expectActiveCoverScanAction(options = {}) {
    await this.appBar.waitForPageCondition((selectors) => {
      const button = document.querySelector(selectors.coverActionButtonSelector);
      if (!(button instanceof HTMLButtonElement)) return false;
      const bounds = button.getBoundingClientRect();
      return !button.hidden
        && bounds.width > 0
        && bounds.height > 0
        && !button.disabled
        && (button.textContent || '').trim() === selectors.expectedLabel
        && button.getAttribute('data-status-action') === selectors.expectedAction;
    }, {
      timeout: options.timeout || 10000,
    }, {
      coverActionButtonSelector: this.appBar.coverActionButtonSelector,
      expectedLabel: 'Cancel Album Cover Scan',
      expectedAction: 'cancel-cover-scan',
    });
  }

  async triggerRepeatedIncrementalScanAndExpectAlreadyRunning(options = {}) {
    let refreshRequestCount = 0;
    const observeRefreshRequest = (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/refresh-api'
      ) {
        refreshRequestCount += 1;
      }
    };
    this.appBar.page.on('request', observeRefreshRequest);
    try {
      await this.triggerIncrementalScan();
      await expect(this.appBar.scanAlreadyRunningToast.filter({
        hasText: 'Library scan is already running.',
      })).toBeVisible({ timeout: options.timeout || 10000 });
      expect(refreshRequestCount).toBe(0);
      return { refreshRequestCount };
    } finally {
      this.appBar.page.off('request', observeRefreshRequest);
    }
  }

  async triggerBusyIncrementalScanAndExpectInert() {
    let refreshRequestCount = 0;
    const observeRefreshRequest = (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/refresh-api'
      ) {
        refreshRequestCount += 1;
      }
    };
    this.appBar.page.on('request', observeRefreshRequest);
    try {
      await this.triggerIncrementalScan();
      await expect(this.appBar.scanIndicator).toHaveClass(/(?:^|\s)is-busy(?:\s|$)/);
      expect(refreshRequestCount).toBe(0);
      await expect(this.appBar.scanAlreadyRunningToast.filter({
        hasText: 'Library scan is already running.',
      })).toBeHidden();
      return { refreshRequestCount };
    } finally {
      this.appBar.page.off('request', observeRefreshRequest);
    }
  }

  async waitForIncrementalScanBusy() {
    await this.appBar.waitForPageCondition((selector) => {
      const indicator = document.querySelector(selector);
      return indicator instanceof HTMLElement && indicator.classList.contains('is-busy');
    }, { timeout: 10000 }, this.appBar.scanIndicatorSelector);
  }

  // What the user sees: the scan indicator spins while a scan runs.
  async isScanIndicatorBusy() {
    return /(?:^|\s)is-busy(?:\s|$)/u.test(String(await this.appBar.scanIndicator.getAttribute('class') || ''));
  }

  async waitForIncrementalScanComplete(options = {}) {
    const timeout = options.timeout || 120000;
    let lastStatus = null;
    await pollUntilFalseWithLastStatus(async () => {
      let response;
      try {
        response = await authenticatedPageGet(this.appBar.page, '/status');
      } catch (error) {
        if (!isRetryableStatusProbeError(error)) throw error;
        lastStatus = { transport_error: String(error?.message || error) };
        return true;
      }
      if (!response.ok()) {
        throw new Error(`Status request failed with HTTP ${response.status()}.`);
      }
      lastStatus = await response.json();
      // A root change's Save and index reconciles only the changed roots, without a scan (owner, 2026-12-01).
      const scanBusy = Boolean(
        lastStatus.scan_in_progress || lastStatus.relations_in_progress || lastStatus.roots_reconciling
      );
      if (!scanBusy) {
        const scanOutcome = String(lastStatus.scan_outcome || '').trim().toLowerCase();
        const lastError = String(lastStatus.last_error || '').trim();
        if (lastError || scanOutcome === 'failed' || scanOutcome === 'error') {
          throw new Error(
            `Incremental scan failed: ${lastError || `scan outcome was ${scanOutcome}`}.`
          );
        }
      }
      return scanBusy;
    }, {
      message: 'Expected the production incremental scan and relation projection to complete.',
      timeout,
      intervals: [250, 500, 1000],
    }, () => `Last status: ${JSON.stringify(lastStatus)}`);
    return lastStatus;
  }

  async waitForIncrementalScanUiSettled(options = {}) {
    await this.appBar.waitForPageCondition((scanIndicatorSelector) => {
      const indicator = document.querySelector(scanIndicatorSelector);
      if (!(indicator instanceof HTMLElement) || indicator.classList.contains('is-busy')) {
        return false;
      }
      if (typeof state === 'undefined') return false;
      const ui = state.ui || {};
      return !state.busy
        && !String(ui.activeViewRequestUrl || '').trim()
        && !ui.pendingScanCompletionViewRefresh
        && !ui.pendingScanCompletionViewRefreshRetryScheduled
        && !Number(ui.pendingScanCompletionViewRefreshEligibleRequestId || 0);
    }, {
      timeout: options.timeout || 120000,
    }, this.appBar.scanIndicatorSelector);
  }

  async triggerIncrementalScanAndWaitForBusy() {
    const refreshResponsePromise = this.appBar.page.waitForResponse((response) => {
      if (response.request().method() !== 'POST') return false;
      return new URL(response.url()).pathname === '/refresh-api';
    });
    await this.triggerIncrementalScan();
    const [refreshResponse] = await Promise.all([
      refreshResponsePromise,
      this.waitForIncrementalScanBusy(),
    ]);
    if (!refreshResponse.ok()) {
      throw new Error(`Incremental scan request failed with HTTP ${refreshResponse.status()}.`);
    }
  }

  async triggerIncrementalScanAndWait(options = {}) {
    await this.triggerIncrementalScanAndWaitForBusy();
    await this.waitForIncrementalScanComplete(options);
    await this.waitForIncrementalScanUiSettled(options);
  }

  // `includeStartupAndLookups` also waits for the post-start relation check, relation
  // publication, and every Cover Lookup task to finish, so a timing starts on a quiet server.
  async waitForScanAndCoverRefreshIdle(options = {}) {
    const { page } = this.appBar;
    let lastStatus = null;
    let activeLookups = null;
    await pollUntilFalseWithLastStatus(async () => {
      let response;
      try {
        response = await authenticatedPageGet(page, '/status');
      } catch (error) {
        if (!isRetryableStatusProbeError(error)) throw error;
        lastStatus = { transport_error: String(error?.message || error) };
        return true;
      }
      if (!response.ok()) {
        throw new Error(`Status request failed with HTTP ${response.status()}.`);
      }
      lastStatus = await response.json();
      if (
        lastStatus.scan_in_progress
        || lastStatus.covers_in_progress
        || lastStatus.pending_cover_refresh_after_scan
        // A full scan's missing files are marked after it reports done: the library is still changing.
        || lastStatus.missing_marks_in_progress
        // The scan's albums reach Problematic Files only once its index has caught up.
        || !isProblematicIndexReady(lastStatus)
      ) return true;
      if (!options.includeStartupAndLookups) return false;
      if (
        lastStatus.relations_in_progress
        || lastStatus.relation_projection?.rebuild_reason === 'not_checked'
      ) return true;
      const lookups = await authenticatedPageGet(
        page,
        '/utilities/cover-lookup/tasks?active_only=true&limit=1',
      );
      if (!lookups.ok()) {
        throw new Error(`Cover Lookup task request failed with HTTP ${lookups.status()}.`);
      }
      activeLookups = Number((await lookups.json()).active_count);
      return activeLookups !== 0;
    }, {
      message: 'Expected the production scan and automatic cover refresh to become idle.',
      timeout: options.timeout || 120000,
      intervals: [500, 1000, 2000],
    }, () => `Last status: ${JSON.stringify(lastStatus)}; active Cover Lookup tasks: ${activeLookups}`);
    return lastStatus;
  }

  async triggerFullRescanAndWait(options = {}) {
    await this.triggerFullRescanAndWaitForBusy();
    if (typeof options.onScanBusy === 'function') {
      await options.onScanBusy();
    }
    await this.waitForIncrementalScanComplete(options);
  }

  async triggerFullRescanAndWaitForBusy() {
    const refreshResponsePromise = this.appBar.page.waitForResponse((response) => {
      if (response.request().method() !== 'POST') return false;
      if (new URL(response.url()).pathname !== '/refresh-api') return false;
      return response.request().postDataJSON()?.full_rescan === true;
    }, { timeout: 180000 });
    await this.triggerFullRescan();
    const [refreshResponse] = await Promise.all([
      refreshResponsePromise,
      this.waitForIncrementalScanBusy(),
    ]);
    if (!refreshResponse.ok()) {
      throw new Error(`Full rescan request failed with HTTP ${refreshResponse.status()}.`);
    }
  }

  async dismissStatusMenu() {
    await this.appBar.page.keyboard.press('Escape');
    await expect(this.appBar.statusContextMenu).toBeHidden();
  }

  async readIncrementalScanBusyState() {
    const className = String(await this.appBar.scanIndicator.getAttribute('class') || '');
    return className.split(/\s+/).includes('is-busy');
  }

  async goToScanPage(options = {}) {
    if (!options.menuAlreadyOpen) await this.openStatusMenu();
    await this.appBar.scanActionButton.click();
  }

  async readStatusTitle() {
    return this.appBar.scanIndicator.getAttribute('title');
  }
}
