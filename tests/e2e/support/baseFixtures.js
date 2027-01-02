import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { getProductionViewObserver } from '../helpers/productionViewObserver.js';
import { observeDocumentWaits, reportLongDocumentWaits, takeDocumentWaits } from '../helpers/firstDocumentGap.js';
import { expect, test as base } from '@playwright/test';
import invocationMarks from '../../../scripts/ci/invocation-marks.cjs';
import {
  readAuthenticatedStartupRelationProjectionReadiness,
  warmFunctionalBrowser,
} from '../../../scripts/playwright-functional-browser-warmup.mjs';
import {
  ArtistFamilyActions,
  ArtistPageSettingsActions,
  AppBarActions,
  CoverLookupActions,
  GalleryActions,
  GlobalPlayerActions,
  LibrarySettingsActions,
  LibraryFilesystemWatcherActions,
  NavigationPanelActions,
  ScanPageActions,
  SettingsModalAppBarActions,
  SearchToolbarActions,
  TagEditorActions,
  TrackModalActions,
  UtilityAppearanceActions,
  UtilityIntegrationsActions,
  UtilityLogHistoryActions,
  UtilityLoopsActions,
  UtilityEditsQueueActions,
  MusicBrainzInfoActions,
  UtilityProblematicFilesActions,
  UtilityRulesActions,
  UtilityTabBarActions,
} from '../actions/index.js';
import {
  ArtistFamily,
  ArtistPageSettings,
  AppBar,
  CoverLookup,
  GalleryPage,
  GlobalPlayer,
  LibrarySettings,
  LibraryWatchStatus,
  NavigationPanel,
  ScanPage,
  SettingsModalAppBar,
  SearchToolbar,
  TagEditor,
  TrackModal,
  UtilityAppearanceTab,
  UtilityIntegrationsTab,
  UtilityLogHistoryTab,
  UtilityLoopsTab,
  UtilityEditsQueueTab,
  MusicBrainzInfoDialog,
  UtilityProblematicFilesTab,
  UtilityRulesTab,
  UtilityTabBar,
} from '../poms/index.js';
import { installContextRequestInterceptionGuard } from './requestInterceptionGuard.js';
import { createManagedAppLifecycle } from '../helpers/managedAppLifecycle.js';
import { launchOwnedChrome } from '../helpers/ownedChromeLaunch.cjs';
import { LibraryRootsActions } from '../actions/libraryRootsActions.js';
import { observeNonLoopbackHttpRequests } from '../helpers/thirdPartyRequestEvidence.js';
import { observePlaybackPcmTraffic } from '../helpers/gaplessPlaybackHelpers.js';
import { observeLastfmJourneyRequests } from '../actions/trackModalActions.js';
import { controlLastfmProvider, readLastfmProviderState } from '../helpers/lastfmProviderHelpers.js';
import { createWorkerAuthentication } from '../../../scripts/playwright-worker-authentication.mjs';
import { createAppearancePreferenceIsolation } from '../helpers/appearancePreferenceIsolation.js';
import { withArtistTreePreference } from './artistTreeStorageState.js';
import { createLayoutPreferenceIsolation, restoreLayoutPreferencesAfterTest } from '../helpers/layoutPreferenceIsolation.js';
import { isLastCaseOnThisLibrary } from '../helpers/libraryForNextCase.js';
import { openWorkerAccountReset } from '../helpers/workerAccountReset.js';

export const PHONE_USER_AGENT = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36';


// What a playback ownership case drives and observes on one page.
function playbackPageActions(page, testInfo) {
  return {
    galleryActions: new GalleryActions(new GalleryPage(page, testInfo)),
    trackModalActions: new TrackModalActions(new TrackModal(page, testInfo)),
    navigationPanelActions: new NavigationPanelActions(new NavigationPanel(page, testInfo)),
    globalPlayerActions: new GlobalPlayerActions(new GlobalPlayer(page, testInfo)),
    settingsModalAppBarActions: new SettingsModalAppBarActions(new SettingsModalAppBar(page, testInfo)),
    utilityTabBarActions: new UtilityTabBarActions(new UtilityTabBar(page, testInfo)),
    utilityIntegrationsActions: new UtilityIntegrationsActions(new UtilityIntegrationsTab(page, testInfo)),
    utilityAppearanceActions: new UtilityAppearanceActions(new UtilityAppearanceTab(page, testInfo)),
    playbackEvidence: observePlaybackPcmTraffic(page),
    listenJourney: observeLastfmJourneyRequests(page),
  };
}

// The browser and every process it started end at once, as in a crash or a killed task.
function killProcessTree(pid) {
  return new Promise((resolve, reject) => {
    if (process.platform !== 'win32') {
      try {
        process.kill(-pid, 'SIGKILL');
      } catch (_error) {
        process.kill(pid, 'SIGKILL');
      }
      resolve();
      return;
    }
    execFile('taskkill', ['/PID', String(pid), '/T', '/F'], (error) => (error ? reject(error) : resolve()));
  });
}

const ANSI = {
  cyan: '\u001b[36m',
  dim: '\u001b[2m',
  green: '\u001b[32m',
  red: '\u001b[31m',
  yellow: '\u001b[33m',
  reset: '\u001b[0m',
};

function colorize(color, text) {
  return `${ANSI[color]}${text}${ANSI.reset}`;
}

function formatStepLine(level, marker, label) {
  return `${'  '.repeat(level)}${marker} ${label}`;
}

function createAttachmentCollector(testInfo) {
  const attachments = [];
  let stepLoggerState = null;

  return {
    queueAttachment(attachment) {
      attachments.push(attachment);
    },
    queueJsonAttachment(name, value) {
      this.queueAttachment({
        name,
        body: JSON.stringify(value, null, 2),
        contentType: 'application/json',
      });
    },
    queueTextAttachment(name, text) {
      this.queueAttachment({
        name,
        body: text,
        contentType: 'text/plain',
      });
    },
    queuePathAttachment(name, path, contentType) {
      this.queueAttachment({
        name,
        path,
        contentType,
      });
    },
    outputPath(name) {
      return testInfo.outputPath(name);
    },
    setStepLoggerState(logger) {
      stepLoggerState = logger;
    },
    getStepLoggerState() {
      return stepLoggerState;
    },
    async flush() {
      for (const attachment of attachments) {
        if (attachment.path) {
          await testInfo.attach(attachment.name, {
            path: attachment.path,
            contentType: attachment.contentType,
          });
          continue;
        }
        await testInfo.attach(attachment.name, {
          body: attachment.body,
          contentType: attachment.contentType,
        });
      }
    },
  };
}

function createStepLogger(testInfo, onFirstFailure = null) {
  let failedBefore = false;
  const testHeader = `[TEST] ${testInfo.title}`;
  const transcript = [testHeader];
  const events = [];
  console.log(colorize('cyan', testHeader));

  async function runStep(label, fn, level) {
    const startLine = formatStepLine(level, '[STEP]', label);
    console.log(colorize('dim', startLine));
    transcript.push(startLine);

    const startedAt = Date.now();
    try {
      const result = await fn();
      const durationMs = Date.now() - startedAt;
      const successLine = formatStepLine(level, '[PASS]', `${label} (${durationMs} ms)`);
      console.log(colorize('green', successLine));
      transcript.push(successLine);
      events.push({
        type: 'step',
        level,
        label,
        status: 'passed',
        durationMs,
        recordedAt: new Date().toISOString(),
      });
      return result;
    } catch (error) {
      const durationMs = Date.now() - startedAt;
      const message = error?.message || String(error);
      const failureLine = formatStepLine(level, '[FAIL]', `${label} :: ${message} (${durationMs} ms)`);
      console.log(colorize('red', failureLine));
      transcript.push(failureLine);
      events.push({
        type: 'step',
        level,
        label,
        status: 'failed',
        durationMs,
        message,
        recordedAt: new Date().toISOString(),
      });
      // The first step to fail, innermost first, and only that one: the pages as they are now, before the error
      // reaches any cleanup of the test's own. The capture never throws; the step fails with its own error.
      if (!failedBefore && onFirstFailure) {
        failedBefore = true;
        const captureStartedAt = Date.now();
        const outcome = await onFirstFailure({ label, recordedAt: new Date().toISOString() });
        transcript.push(formatStepLine(level, '[NOTE]', `first-error evidence ${outcome} (${Date.now() - captureStartedAt} ms)`));
      }
      throw error;
    }
  }

  return {
    title: testInfo.title,
    transcript,
    events,
    step(label, fn) {
      return runStep(label, fn, 1);
    },
    substep(label, fn) {
      return runStep(label, fn, 2);
    },
    note(label, level = 1) {
      const line = formatStepLine(level, '[NOTE]', label);
      console.log(colorize('yellow', line));
      transcript.push(line);
      events.push({
        type: 'note',
        level,
        label,
        status: 'note',
        durationMs: null,
        recordedAt: new Date().toISOString(),
      });
    },
  };
}

function didTestFail(testInfo) {
  return testInfo.status !== testInfo.expectedStatus;
}

function formatRuntimeLogEntry(entry) {
  const location = entry.location
    ? ` @ ${entry.location.url || 'unknown'}:${entry.location.lineNumber ?? 0}:${entry.location.columnNumber ?? 0}`
    : '';
  return `[${entry.timestamp}] ${entry.kind}/${entry.type}: ${entry.text}${location}`;
}

// An attached log is read outside this machine (a CI artifact): every query keeps its parameters' names and loses
// their values, so no session, download or stream token and no searched name is written. Only the text attached is
// cut; the entries a spec reads keep their full addresses. A stack frame's line and column after an address stay.
function withoutQueryValues(text) {
  return text.replace(/([?&][^=&#\s"'<>]+)=[^&#\s"'<>)]*?(?=(?::\d+){1,2}(?:[\s)"']|$)|[&#\s"'<>)]|$)/gm, '$1');
}

function formatRuntimeLogs(entries) {
  if (!entries.length) {
    return 'No runtime logs captured.';
  }
  return withoutQueryValues(entries.map(formatRuntimeLogEntry).join('\n'));
}

// State-changing routes whose path carries an album key, a path of names: everything between the prefix and the
// last segment is cut. tests/js/e2e-failure-evidence.test.js holds this list against the app's route table.
const NAME_PATH_PREFIXES = ['/api/library/albums/'];

// A state-changing request's path for the attached log: its route words, never a query, and a short hash in place
// of each segment that is not a plain lower-case word (an id, a reference) or that sits where a route carries names.
// The same target hashes the same, so a repeated action on it shows.
function stateChangePath(url) {
  const { pathname } = new URL(url);
  const segments = pathname.split('/');
  const prefix = NAME_PATH_PREFIXES.find((candidate) => pathname.startsWith(candidate));
  const namesFrom = prefix ? prefix.split('/').length - 1 : segments.length;
  return segments.map((segment, index) => {
    const named = index >= namesFrom && index < segments.length - 1;
    if (!segment || (!named && /^[a-z][a-z-]*$/.test(segment))) return segment;
    return `~${createHash('sha256').update(segment).digest('hex').slice(0, 8)}`;
  }).join('/');
}

function formatStateChanges(changes) {
  if (!changes.length) return 'No state-changing requests recorded.';
  return changes.map((change) => `[${change.timestamp}] ${change.method} ${change.status} ${change.path}`).join('\n');
}

const LONG_TASK_LIMIT = 100;
const LONG_TASK_DOCUMENT_LIMIT = 10;
const LONG_TASK_READ_MS = 2000;

function within(ms, promise) {
  let timer = null;
  const late = new Promise((_resolve, reject) => {
    timer = setTimeout(() => reject(new RangeError(`no answer in ${ms} ms`)), ms);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

// One tab's long main-thread tasks (50 ms or more, as the browser reports them), for a failing attempt's evidence:
// a page that does not answer an action shows the task that held it. Each document gets an observer once its DOM is
// parsed, held by a handle, so nothing is written to the page's window; the record is read only when the test fails.
// The install is fired and never awaited, so it cannot slow or fail a test: one that loses to a navigation or a
// closed page is a line in the evidence. The observer asks for buffered entries; what the browser then delivers
// from before the install shows in the record itself, each document's install time beside it. Measured performance
// targets run without it (longTaskEvidence): an observer in a measured page is a changed measurement.
function observeLongTasks(page) {
  const documents = [];
  let earlier = 0;
  const described = (error) => {
    const message = withoutQueryValues(String(error?.message || '').split('\n')[0]).slice(0, 160);
    return `${error?.name || 'Error'}${message ? ` (${message})` : ''}`;
  };
  const onDocument = () => {
    const record = { held: null, failure: '' };
    documents.push(record);
    if (documents.length > LONG_TASK_DOCUMENT_LIMIT) {
      documents.shift();
      earlier += 1;
    }
    Promise.resolve()
      // parity-check: allow-read-only-measurement-evaluate -- observe long tasks without changing application or window state
      .then(() => page.evaluateHandle((limit) => {
        const tasks = [];
        const installedAt = performance.timeOrigin + performance.now();
        if (typeof PerformanceObserver !== 'function' || !PerformanceObserver.supportedEntryTypes?.includes('longtask')) {
          return { tasks, installedAt, observer: null };
        }
        const observer = new PerformanceObserver((list) => {
          for (const entry of list.getEntries()) {
            tasks.push({
              startedAt: performance.timeOrigin + entry.startTime,
              durationMs: Math.round(entry.duration),
              attribution: String(entry.attribution?.[0]?.name || ''),
            });
            if (tasks.length > limit) tasks.shift();
          }
        });
        observer.observe({ type: 'longtask', buffered: true });
        return { tasks, installedAt, observer };
      }, LONG_TASK_LIMIT))
      .then((held) => { record.held = held; }, (error) => { record.failure = described(error); });
  };
  page.on('domcontentloaded', onDocument);
  const at = (epochMs) => new Date(epochMs).toISOString();
  return {
    stop() {
      page.off('domcontentloaded', onDocument);
    },
    async text() {
      const lines = [
        `Main-thread tasks of 50 ms or more, the last ${LONG_TASK_LIMIT} a document, on the step timeline's clock. A document's`
          + ' record is valid from its install time; a task dated before it came from the browser\'s buffer.',
      ];
      if (!documents.length) lines.push('No document finished parsing while this tab was observed.');
      if (earlier) lines.push(`${earlier} earlier documents are not kept: only the last ${LONG_TASK_DOCUMENT_LIMIT} are.`);
      for (const [index, record] of documents.entries()) {
        let failure = record.failure || (record.held ? '' : 'the install had not answered');
        let read = null;
        if (!failure) {
          try {
            // parity-check: allow-read-only-measurement-evaluate -- read the recorded long tasks without changing application or window state
            read = await within(LONG_TASK_READ_MS, record.held.evaluate((held) => ({
              installedAt: held.installedAt, tasks: held.tasks, reported: Boolean(held.observer),
            })));
          } catch (error) {
            failure = described(error);
          }
        }
        const name = `Document ${earlier + index + 1}`;
        if (failure) {
          lines.push(`${name}: no long-task record for this document: ${failure}`);
          continue;
        }
        lines.push(`${name}: observer installed at ${at(read.installedAt)}`);
        if (!read.reported) lines.push('  this browser does not report long tasks');
        else if (!read.tasks.length) lines.push('  no long task recorded');
        for (const task of read.tasks) {
          lines.push(`  [${at(task.startedAt)}] ${task.durationMs} ms${task.attribution ? ` ${task.attribution}` : ''}`);
        }
      }
      return lines.join('\n');
    },
  };
}

async function queueLongTasks(collector, observer, name) {
  const text = await observer.longTasks();
  if (text) collector.queueTextAttachment(name, text);
}

function observePageRuntimeLogs(page, configuredOrigin = '', longTaskEvidence = false) {
  const longTasks = longTaskEvidence ? observeLongTasks(page) : null;
  const stopDocumentWaits = observeDocumentWaits(page);
  const entries = [];
  // Every same-origin response to a request that is not a read, successful ones too: a second start of an action
  // answers 200 and is in no error log. A ring of its own, so console lines cannot push a request out.
  const stateChanges = [];
  const push = (entry) => {
    entries.push({
      ...entry,
      timestamp: new Date().toISOString(),
    });
    if (entries.length > 200) entries.shift();
  };
  const onConsole = (message) => {
    push({
      kind: 'console',
      type: message.type(),
      text: message.text(),
      location: message.location(),
    });
  };
  const onPageError = (error) => {
    push({
      kind: 'pageerror',
      type: 'error',
      text: error?.stack || error?.message || String(error),
    });
  };
  const onRequestFailed = (request) => {
    const headers = request.headers();
    push({
      kind: 'requestfailed',
      type: request.failure()?.errorText || 'requestfailed',
      method: request.method(),
      url: request.url(),
      coverRequestId: String(headers['x-album-haven-cover-request-id'] || ''),
      text: `${request.method()} ${request.url()}`,
    });
  };
  const onResponse = (response) => {
    const method = response.request().method();
    const changesState = !['GET', 'HEAD', 'OPTIONS'].includes(method);
    if (response.status() < 400 && !changesState) return;
    const responseUrl = new URL(response.url());
    const pageUrl = page.url();
    const currentOrigin = pageUrl.startsWith('http') ? new URL(pageUrl).origin : configuredOrigin;
    if (!currentOrigin || responseUrl.origin !== currentOrigin) return;
    if (changesState) {
      stateChanges.push({
        timestamp: new Date().toISOString(), method, status: response.status(), path: stateChangePath(response.url()),
      });
      if (stateChanges.length > 200) stateChanges.shift();
    }
    if (response.status() < 400) return;
    push({
      kind: 'httpresponse',
      type: String(response.status()),
      text: `${response.request().method()} ${response.status()} ${response.url()}`,
    });
  };

  page.on('console', onConsole);
  page.on('pageerror', onPageError);
  page.on('requestfailed', onRequestFailed);
  page.on('response', onResponse);

  return {
    snapshot() {
      return [...entries];
    },
    stateChanges() {
      return [...stateChanges];
    },
    // Null when the tab is not observed for long tasks.
    longTasks() {
      return longTasks ? longTasks.text() : null;
    },
    stop() {
      longTasks?.stop();
      stopDocumentWaits();
      page.off('console', onConsole);
      page.off('pageerror', onPageError);
      page.off('requestfailed', onRequestFailed);
      page.off('response', onResponse);
    },
  };
}

const OTHER_TAB_LIMIT = 4;

// The other tabs a test opens in its context (a second tab, a popup), each with the page log above. Tabs past the
// limit are counted, not recorded.
function observeOtherTabs(context, ownPage, configuredOrigin, longTaskEvidence) {
  const observed = {
    tabs: [],
    notRecorded: 0,
    stop() {
      context.off('page', onPage);
      for (const tab of observed.tabs) tab.observer.stop();
    },
  };
  const onPage = (page) => {
    if (page === ownPage) return;
    if (observed.tabs.length >= OTHER_TAB_LIMIT) {
      observed.notRecorded += 1;
      return;
    }
    observed.tabs.push({ page, observer: observePageRuntimeLogs(page, configuredOrigin, longTaskEvidence) });
  };
  context.on('page', onPage);
  return observed;
}

async function queueFailureScreenshot(collector, page, prefix = '') {
  try {
    collector.queueAttachment({
      name: `${prefix}failure-screenshot.png`,
      body: await page.screenshot({ fullPage: true }),
      contentType: 'image/png',
    });
  } catch (error) {
    collector.queueTextAttachment(`${prefix}screenshot-error.txt`, `Failed to capture screenshot: ${error?.message || error}`);
  }
}

const FIRST_ERROR_CAPTURE_MS = 5000;

// One page at the first failed step: its screenshot and its accessibility tree as text (what the late page snapshot
// would have shown, had the test not cleaned up first). Each is bounded and a failure of either is a text file.
async function firstErrorPage(page, prefix = '') {
  const [screenshot, tree] = await Promise.allSettled([
    page.screenshot({ fullPage: true, timeout: FIRST_ERROR_CAPTURE_MS }),
    Promise.resolve().then(() => page.locator('body').ariaSnapshot({ timeout: FIRST_ERROR_CAPTURE_MS })),
  ]);
  const failed = (name, result) => ({
    name: `${prefix}first-error-${name}-error.txt`, contentType: 'text/plain',
    body: `Failed to capture: ${result.reason?.message || result.reason}`,
  });
  return [
    screenshot.status === 'fulfilled'
      ? { name: `${prefix}first-error-screenshot.png`, body: screenshot.value, contentType: 'image/png' }
      : failed('screenshot', screenshot),
    tree.status === 'fulfilled'
      ? { name: `${prefix}first-error-page.txt`, body: withoutQueryValues(tree.value), contentType: 'text/plain' }
      : failed('page', tree),
  ];
}

function formatStacktrace(errors) {
  if (!errors.length) {
    return 'No stacktrace captured.';
  }
  return errors
    .map((error, index) => {
      const heading = `Error ${index + 1}`;
      const stack = error.stack || error.message || String(error.value || error);
      return `${heading}\n${stack}`;
    })
    .join('\n\n');
}

const functionalBrowserWarmupFixtures = (
  process.env.ALBUM_HAVEN_FUNCTIONAL_BROWSER_WARMUP === '1'
    ? {
      functionalBrowserWarmup: [async ({ browser, startupRelationProjectionReadiness, reuseAuthentication, workerAuthentication }, use, workerInfo) => {
        if (!reuseAuthentication) {
          await use();
          return;
        }
        await warmFunctionalBrowser({
          browser,
          baseURL: String(workerInfo.project.use?.baseURL || ''),
          viewport: workerInfo.project.use?.viewport,
          storageState: await workerAuthentication.getStorageState(),
        });
        await use();
      }, { scope: 'worker', auto: true }],
    }
    : {}
);

// A functional invocation's diagnostic marks (scripts/ci/invocation-marks.cjs): the worker loads this module with
// its first spec, and the worker's exit comes after its browser has closed.
if (process.env.TEST_WORKER_INDEX !== undefined) {
  invocationMarks.markInvocation('worker-spec-loaded');
  process.once('exit', () => invocationMarks.markInvocation('worker-exit'));
}

export const test = base.extend({
  // First, and with no dependencies, so it captures before anything acts and restores after every
  // page and context of the test has closed (P9-CI-033 fix d; helpers/workerAccountReset.js).
  workerAccountReset: [async ({}, use, testInfo) => {
    const reset = openWorkerAccountReset(testInfo);
    try {
      await use();
    } finally {
      if (reset) process.stdout.write(`[worker-account-reset] ${JSON.stringify(reset.restore())}\n`);
    }
  }, { auto: true }],
  // Diagnostics only: when the worker's fixtures start and end. A worker fixture is set up before any test
  // fixture, wherever it is declared.
  invocationWorkerMarks: [async ({}, use) => {
    invocationMarks.markInvocation('worker-fixtures-begin');
    await use();
    invocationMarks.markInvocation('worker-fixtures-end');
  }, { scope: 'worker', auto: true }],
  // The built-in browser, marked when it is launched (at worker start: the auto readiness fixture below needs it)
  // and when its last user releases it (Playwright closes it next). The override changes nothing about either.
  browser: [async ({ browser }, use) => {
    invocationMarks.markInvocation('browser-launched');
    await use(browser);
    invocationMarks.markInvocation('browser-released');
  }, { scope: 'worker' }],
  layoutPreferenceIsolation: async ({ page }, use, testInfo) => {
    const isolation = createLayoutPreferenceIsolation(page);
    try { await use(isolation); } finally {
      await restoreLayoutPreferencesAfterTest(isolation, testInfo.errors);
    }
  },
  appearancePreferenceIsolation: async ({ page }, use) => {
    const isolation = createAppearancePreferenceIsolation(page);
    try { await use(isolation); } finally { await isolation.restore(); }
  },
  // Login/alternate-user suites opt out at file scope with test.use().
  reuseAuthentication: [true, { scope: 'worker', option: true }],
  authenticateFreshBrowserSession: [true, { option: true }],
  // Authenticated layout belongs to account bootstrap. Anonymous contexts may
  // explicitly seed their disposable browser preference; null leaves it untouched.
  initialArtistTreeFolded: [null, { option: true }],
  // A failing attempt keeps each tab's long main-thread tasks (observeLongTasks). Off wherever time is measured.
  longTaskEvidence: [true, { option: true }],
  readsCoverBytes: [true, { option: true }],

  workerAuthentication: [async ({ browser }, use, workerInfo) => {
    await use(createWorkerAuthentication({
      browser,
      baseURL: String(workerInfo.project.use?.baseURL || ''),
      viewport: workerInfo.project.use?.viewport,
    }));
  }, { scope: 'worker' }],

  storageState: async ({ reuseAuthentication, workerAuthentication, baseURL, initialArtistTreeFolded }, use) => {
    const authentication = reuseAuthentication
      ? await workerAuthentication.getStorageState()
      : { cookies: [], origins: [] };
    await use(reuseAuthentication
      ? authentication
      : withArtistTreePreference(authentication, baseURL, initialArtistTreeFolded));
  },

  managedAppLifecycle: [async ({}, use) => {
    await use(createManagedAppLifecycle());
  }, { scope: 'worker' }],

  freshBrowserSession: async ({
    browser,
    testArtifacts,
    authenticateFreshBrowserSession,
    storageState,
    initialArtistTreeFolded,
    longTaskEvidence,
    readsCoverBytes,
  }, use, testInfo) => {
    const sessions = [];
    const fixtureBrowser = browser;
    try {
      await use({
        // [browser]: a browser the case launched itself (one it can kill); [tabOf]: a session whose browser
        // context, already guarded, gets another tab. [phone] emulates a real phone browser: phone user agent,
        // touch and a phone-sized screen. [deviceScaleFactor] sets the context's ratio, for a browser launched at
        // that real device scale.
        async create({ userAgent, browser = fixtureBrowser, tabOf = null, phone = false, deviceScaleFactor = null } = {}) {
          const configuredBaseUrl = String(testInfo.project.use?.baseURL || '');
          const context = tabOf ? tabOf.context : await browser.newContext({
            baseURL: configuredBaseUrl,
            ...(userAgent ? { userAgent } : {}),
            ...(phone ? { userAgent: PHONE_USER_AGENT, isMobile: true, hasTouch: true, deviceScaleFactor: 3 } : {}),
            ...(deviceScaleFactor ? { deviceScaleFactor } : {}),
            viewport: phone ? { width: 390, height: 844 } : testInfo.project.use?.viewport || { width: 1440, height: 960 },
            storageState: authenticateFreshBrowserSession ? storageState : withArtistTreePreference(
              { cookies: [], origins: [] }, configuredBaseUrl, initialArtistTreeFolded,
            ),
          });
          // The context's guard covers every page it opens; its own session restores it.
          const restoreInterceptionGuard = tabOf ? () => {} : installContextRequestInterceptionGuard(context);
          let page = null;
          let productionViewObserver = null;
          try {
            page = await context.newPage();
            productionViewObserver = getProductionViewObserver(page);
            await productionViewObserver.initialize();
            const configuredOrigin = configuredBaseUrl ? new URL(configuredBaseUrl).origin : '';
            const runtimeLogObserver = observePageRuntimeLogs(page, configuredOrigin, longTaskEvidence);
            const session = {
              context,
              ownsContext: !tabOf,
              page,
              runtimeLogObserver,
              productionViewObserver,
              restoreInterceptionGuard,
              galleryActions: new GalleryActions(new GalleryPage(page, testInfo)),
              artistPageSettingsActions: new ArtistPageSettingsActions(new ArtistPageSettings(page, testInfo)),
              coverLookupActions: new CoverLookupActions(new CoverLookup(page, testInfo), { readsCoverBytes }),
              searchToolbarActions: new SearchToolbarActions(new SearchToolbar(page, testInfo)),
              tagEditorActions: new TagEditorActions(new TagEditor(page, testInfo)),
              trackModalActions: new TrackModalActions(new TrackModal(page, testInfo)),
            };
            sessions.push(session);
            return session;
          } catch (error) {
            try {
              await productionViewObserver?.dispose();
            } finally {
              try { restoreInterceptionGuard(); }
              finally { await (tabOf ? page?.close() : context.close()); }
            }
            throw error;
          }
        },
      });
    } finally {
      const results = await Promise.allSettled(sessions.map(async (session, index) => {
        const artifactPrefix = index === 0 ? 'fresh-browser-session' : `fresh-browser-session-${index + 1}`;
        try {
          session.runtimeLogObserver.stop();
          if (didTestFail(testInfo)) {
            testArtifacts.queueTextAttachment(
              `${artifactPrefix}-runtime-log.txt`,
              formatRuntimeLogs(session.runtimeLogObserver.snapshot()),
            );
            testArtifacts.queueTextAttachment(
              `${artifactPrefix}-requests.txt`,
              formatStateChanges(session.runtimeLogObserver.stateChanges()),
            );
            await queueLongTasks(testArtifacts, session.runtimeLogObserver, `${artifactPrefix}-long-tasks.txt`);
            try {
              const screenshot = await session.page.screenshot({ fullPage: true });
              testArtifacts.queueAttachment({
                name: `${artifactPrefix}-failure-screenshot.png`,
                body: screenshot,
                contentType: 'image/png',
              });
            } catch (error) {
              testArtifacts.queueTextAttachment(
                `${artifactPrefix}-screenshot-error.txt`,
                `Failed to capture screenshot: ${error?.message || error}`,
              );
            }
          }
        } finally {
          try {
            await session.productionViewObserver.dispose();
          } finally {
            try { session.restoreInterceptionGuard(); }
            finally { await (session.ownsContext ? session.context.close() : session.page.close()); }
          }
        }
      }));
      const errors = results.filter((result) => result.status === 'rejected').map((result) => result.reason);
      if (errors.length) throw new AggregateError(errors, 'Failed to clean up fresh browser sessions');
    }
  },

  startupRelationProjectionReadiness: [async ({ browser, reuseAuthentication, workerAuthentication }, use, workerInfo) => {
    if (!reuseAuthentication) {
      await use(null);
      return;
    }
    const baseURL = String(workerInfo.project.use?.baseURL || '');
    await use(await readAuthenticatedStartupRelationProjectionReadiness({
      browser,
      baseURL,
      viewport: workerInfo.project.use?.viewport,
      storageState: await workerAuthentication.getStorageState(),
    }));
  }, { scope: 'worker', auto: true }],

  ...functionalBrowserWarmupFixtures,

  productionViewObservation: [async ({ page }, use) => {
    const observer = getProductionViewObserver(page);
    try {
      await observer.initialize();
      await use(observer);
    } finally {
      await observer.dispose();
    }
  }, { auto: true }],

  requestInterceptionGuardEnabled: [true, { option: true }],
  requestInterceptionGuard: [async ({
    page,
    context,
    requestInterceptionGuardEnabled,
  }, use) => {
    if (!requestInterceptionGuardEnabled) {
      await use();
      return;
    }
    const restoreInterceptionGuard = installContextRequestInterceptionGuard(context);
    try {
      await use();
    } finally {
      restoreInterceptionGuard();
    }
  }, { auto: true }],

  // A worker's tests share one account, and unload deliberately leaves a playing tab's claim to
  // expire, so a claim left live would refuse the next test's Play for the rest of its lease.
  playbackClaimRelease: [async ({ globalPlayerActions }, use) => {
    await use();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
  }, { auto: true }],

  thirdPartyRequestEvidence: async ({ page }, use) => {
    const observer = observeNonLoopbackHttpRequests(page);
    try {
      await use(observer);
    } finally {
      observer.stop();
    }
  },

  playbackEvidence: async ({ page }, use) => {
    const observer = observePlaybackPcmTraffic(page);
    try {
      await use(observer);
    } finally {
      observer.stop();
    }
  },
  playbackOwnershipSessions: async ({ freshBrowserSession }, use, testInfo) => {
    const sessions = [];
    const observed = [];
    const withPlaybackActions = (session) => {
      const decorated = { ...session, ...playbackPageActions(session.page, testInfo),
        // Another tab of the same browser: its context, its own page.
        openTab: async () => withPlaybackActions(await freshBrowserSession.create({ tabOf: session })),
      };
      observed.push(decorated);
      return decorated;
    };
    try {
      for (let index = 0; index < 2; index += 1) {
        sessions.push(withPlaybackActions(await freshBrowserSession.create()));
      }
      await use(sessions);
    } finally {
      for (const session of observed) {
        session.playbackEvidence.stop();
        await session.listenJourney.stop();
      }
    }
  },

  // A browser in a process of its own, signed in as the other sessions are, which a case kills as a crash
  // does: no page lifecycle event, no beacon, its sockets closed by the operating system.
  crashablePlaybackSession: async ({ playwright, browserName, channel, launchOptions, headless, freshBrowserSession }, use, testInfo) => {
    const browserType = playwright[browserName];
    const server = await browserType.launchServer({ ...launchOptions, channel, headless });
    let session = null;
    let crashed = false;
    try {
      const browser = await browserType.connect(server.wsEndpoint());
      const fresh = await freshBrowserSession.create({ browser });
      session = { ...fresh, ...playbackPageActions(fresh.page, testInfo) };
      await use({
        ...session,
        async crash() {
          crashed = true;
          await killProcessTree(server.process().pid);
        },
      });
      if (!crashed) await browser.close();
    } finally {
      session?.playbackEvidence.stop();
      await session?.listenJourney.stop();
      await server.kill();
    }
  },

  // A browser launched at a real device scale (Chrome's --force-device-scale-factor), signed in as the other
  // sessions are, as the component seam fixture does. An emulated fractional deviceScaleFactor lays boxes out on
  // whole CSS pixels and then scales them, so no line can sit on whole device pixels; a real scale lays them out
  // on device pixels, as a 125% display does.
  nativeDeviceScaleSession: async ({ playwright, browserName, channel, launchOptions, headless, freshBrowserSession }, use, testInfo) => {
    const closers = [];
    try {
      await use({
        async create(deviceScaleFactor) {
          const { browser, close } = await launchOwnedChrome(playwright[browserName], {
            ...launchOptions, channel, headless,
            args: [...(launchOptions?.args || []), `--force-device-scale-factor=${deviceScaleFactor}`],
          });
          closers.push(close);
          const session = await freshBrowserSession.create({ browser, deviceScaleFactor });
          return {
            ...session,
            settingsModalAppBarActions: new SettingsModalAppBarActions(new SettingsModalAppBar(session.page, testInfo)),
            utilityTabBarActions: new UtilityTabBarActions(new UtilityTabBar(session.page, testInfo)),
            utilityProblematicFilesActions: new UtilityProblematicFilesActions(new UtilityProblematicFilesTab(session.page, testInfo)),
            utilityLogHistoryActions: new UtilityLogHistoryActions(new UtilityLogHistoryTab(session.page, testInfo)),
            utilityIntegrationsActions: new UtilityIntegrationsActions(new UtilityIntegrationsTab(session.page, testInfo)),
          };
        },
      });
    } finally {
      await Promise.allSettled(closers.map(close => close()));
    }
  },

  lastfmProviderFixture: async ({}, use, testInfo) => {
    await controlLastfmProvider(testInfo, 'reset');
    try {
      await use({
        readState: () => readLastfmProviderState(testInfo),
        reset: () => controlLastfmProvider(testInfo, 'reset'),
        setScrobbleMode: (mode) => controlLastfmProvider(
          testInfo,
          'set-scrobble-mode',
          { mode: String(mode) },
        ),
      });
    } finally {
      try {
        await controlLastfmProvider(testInfo, 'reset');
      } catch (error) {
        if (!didTestFail(testInfo)) throw error;
        await testInfo.attach('lastfm-provider-cleanup-error.txt', {
          body: Buffer.from(error?.stack || error?.message || String(error)),
          contentType: 'text/plain',
        });
      }
    }
  },

  galleryActions: async ({ page }, use, testInfo) => {
    await use(new GalleryActions(new GalleryPage(page, testInfo)));
  },

  appBarActions: async ({ page }, use, testInfo) => {
    await use(new AppBarActions(new AppBar(page, testInfo)));
  },

  coverLookupActions: async ({ page, readsCoverBytes }, use, testInfo) => {
    const actions = new CoverLookupActions(new CoverLookup(page, testInfo), { readsCoverBytes });
    try {
      await use(actions);
    } finally {
      const cleanupErrors = [];
      try {
        await actions.releaseLaterProviderFixture();
      } catch (error) {
        cleanupErrors.push({ stage: 'release', error });
      }
      // The provider runs in the case's app: an only case has no next one to reset it for, and has stopped it already.
      if (!isLastCaseOnThisLibrary()) {
        try {
          await actions.resetProviderFixture();
        } catch (error) {
          cleanupErrors.push({ stage: 'reset', error });
        }
      }
      if (cleanupErrors.length) {
        const stagedErrors = cleanupErrors.map(({ stage, error }) => {
          const detail = error?.stack || error?.message || String(error);
          const stagedError = new Error(`Cover lookup provider cleanup failed during ${stage}: ${detail}`);
          stagedError.cause = error;
          return stagedError;
        });
        if (!didTestFail(testInfo)) {
          if (stagedErrors.length === 1) throw stagedErrors[0];
          throw new AggregateError(stagedErrors, 'Cover lookup provider cleanup failed.');
        }
        const cleanupMessage = stagedErrors
          .map((error) => error.stack || error.message)
          .join('\n\n');
        try {
          await testInfo.attach('cover-lookup-provider-gate-cleanup-error.txt', {
            body: Buffer.from(cleanupMessage),
            contentType: 'text/plain',
          });
        } catch (attachmentError) {
          console.error(
            `Failed to attach the cover lookup provider gate cleanup error: ${attachmentError?.message || attachmentError}`,
          );
        }
      }
    }
  },

  globalPlayerActions: async ({ page }, use, testInfo) => {
    await use(new GlobalPlayerActions(new GlobalPlayer(page, testInfo)));
  },

  librarySettingsActions: async ({ page }, use, testInfo) => {
    await use(new LibrarySettingsActions(new LibrarySettings(page, testInfo)));
  },

  libraryFilesystemWatcherActions: async ({ page }, use, testInfo) => {
    await use(new LibraryFilesystemWatcherActions(new LibraryWatchStatus(page, testInfo)));
  },

  libraryRootsActions: async ({
    page, appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions,
  }, use) => {
    await use(new LibraryRootsActions(page, {
      appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions,
    }));
  },

  navigationPanelActions: async ({ page }, use, testInfo) => {
    await use(new NavigationPanelActions(new NavigationPanel(page, testInfo)));
  },

  scanPageActions: async ({ page }, use, testInfo) => {
    await use(new ScanPageActions(new ScanPage(page, testInfo)));
  },

  searchToolbarActions: async ({ page }, use, testInfo) => {
    await use(new SearchToolbarActions(new SearchToolbar(page, testInfo)));
  },

  tagEditorActions: async ({ page }, use, testInfo) => {
    await use(new TagEditorActions(new TagEditor(page, testInfo)));
  },

  settingsModalAppBarActions: async ({ page }, use, testInfo) => {
    await use(new SettingsModalAppBarActions(new SettingsModalAppBar(page, testInfo)));
  },

  utilityTabBarActions: async ({ page }, use, testInfo) => {
    await use(new UtilityTabBarActions(new UtilityTabBar(page, testInfo)));
  },

  utilityProblematicFilesActions: async ({ page }, use, testInfo) => {
    await use(new UtilityProblematicFilesActions(new UtilityProblematicFilesTab(page, testInfo)));
  },

  utilityEditsQueueActions: async ({ page }, use, testInfo) => {
    await use(new UtilityEditsQueueActions(new UtilityEditsQueueTab(page, testInfo)));
  },

  musicBrainzInfoActions: async ({ galleryActions, page }, use, testInfo) => {
    await use(new MusicBrainzInfoActions(galleryActions, new MusicBrainzInfoDialog(page, testInfo)));
  },

  utilityRulesActions: async ({ page }, use, testInfo) => {
    await use(new UtilityRulesActions(new UtilityRulesTab(page, testInfo)));
  },

  utilityLoopsActions: async ({ page }, use, testInfo) => {
    await use(new UtilityLoopsActions(new UtilityLoopsTab(page, testInfo)));
  },

  utilityLogHistoryActions: async ({ page }, use, testInfo) => {
    await use(new UtilityLogHistoryActions(new UtilityLogHistoryTab(page, testInfo)));
  },

  utilityIntegrationsActions: async ({ page }, use, testInfo) => {
    const actions = new UtilityIntegrationsActions(new UtilityIntegrationsTab(page, testInfo));
    try {
      await use(actions);
    } finally {
      actions.stopLastfmTimeZoneSaveObservation();
    }
  },

  utilityAppearanceActions: async ({ page }, use, testInfo) => {
    await use(new UtilityAppearanceActions(new UtilityAppearanceTab(page, testInfo)));
  },

  artistFamilyActions: async ({ page }, use, testInfo) => {
    await use(new ArtistFamilyActions(new ArtistFamily(page, testInfo)));
  },

  artistPageSettingsActions: async ({ page }, use, testInfo) => {
    await use(new ArtistPageSettingsActions(new ArtistPageSettings(page, testInfo)));
  },

  trackModalActions: async ({ page }, use, testInfo) => {
    await use(new TrackModalActions(new TrackModal(page, testInfo)));
  },

  // For every test, asked for or not: a failing first attempt is never traced, so this is what it keeps. The page's
  // own log is the one specs read (getRuntimeLogs); another tab of the test's context keeps a log of its own.
  // Evidence written on a developer's machine can hold that machine's folder paths: never paste or upload it into a
  // pull request or an issue.
  testArtifacts: [async ({ context, page, longTaskEvidence }, use, testInfo) => {
    const collector = createAttachmentCollector(testInfo);
    // Documents of an earlier test's pages that ended late belong to no test.
    takeDocumentWaits();
    const configuredBaseUrl = String(testInfo.project.use?.baseURL || '');
    const configuredOrigin = configuredBaseUrl ? new URL(configuredBaseUrl).origin : '';
    const runtimeLogObserver = observePageRuntimeLogs(page, configuredOrigin, longTaskEvidence);
    const otherTabs = observeOtherTabs(context, page, configuredOrigin, longTaskEvidence);
    collector.getRuntimeLogs = () => runtimeLogObserver.snapshot();
    // What the step logger captures at the first failed step; attached only if the test then fails. The capture
    // spends the failing test's own time, so with little of it left there is none: a failure must not turn into
    // a timeout.
    const startedAt = Date.now();
    const firstError = [];
    collector.captureFirstError = async ({ label, recordedAt }) => {
      const note = (text) => firstError.push({
        name: 'first-error.txt', contentType: 'text/plain', body: `First failed step: ${label}\nAt: ${recordedAt}\n${text}`,
      });
      if (testInfo.timeout && testInfo.timeout - (Date.now() - startedAt) < 8000) {
        note("The pages were not captured: less than 8000 ms of the test's time was left.");
        return 'not captured';
      }
      note('The first-error files show the pages at this moment. The failure-screenshot files were taken after the '
        + 'test ended, after any cleanup of its own.\nThe failing action\'s own start and duration are in the run\'s '
        + 'report (the step that ended with an error), and each tab\'s long-tasks file shows what held its page.');
      const pages = [[page, ''], ...otherTabs.tabs.map((tab, index) => [tab.page, `tab-${index + 2}-`])]
        .filter(([candidate]) => !candidate.isClosed());
      try {
        const captured = await Promise.all(pages.map(([candidate, prefix]) => firstErrorPage(candidate, prefix)));
        firstError.push(...captured.flat());
        return 'captured';
      } catch (error) {
        // Kept as a file: the step still fails with its own error, never with the capture's.
        firstError.push({
          name: 'first-error-capture-error.txt', contentType: 'text/plain', body: `Failed to capture: ${error?.message || error}`,
        });
        return 'not captured';
      }
    };

    await use(collector);

    runtimeLogObserver.stop();
    otherTabs.stop();
    // A document whose first byte took long says where the time went, passed or failed (firstDocumentGap.js).
    await reportLongDocumentWaits(testInfo);

    if (didTestFail(testInfo)) {
      const stepLoggerState = collector.getStepLoggerState();
      if (stepLoggerState?.transcript?.length) {
        collector.queueTextAttachment('step-transcript.txt', stepLoggerState.transcript.join('\n'));
      }
      if (stepLoggerState?.events?.length) {
        collector.queueJsonAttachment('step-events', stepLoggerState.events);
      }
      collector.queueTextAttachment('stacktrace.txt', formatStacktrace(testInfo.errors));
      for (const attachment of firstError) collector.queueAttachment(attachment);
      collector.queueTextAttachment('runtime-log.txt', formatRuntimeLogs(runtimeLogObserver.snapshot()));
      collector.queueTextAttachment('requests.txt', formatStateChanges(runtimeLogObserver.stateChanges()));
      await queueLongTasks(collector, runtimeLogObserver, 'long-tasks.txt');
      await queueFailureScreenshot(collector, page);
      for (const [index, tab] of otherTabs.tabs.entries()) {
        const prefix = `tab-${index + 2}-`;
        const closed = tab.page.isClosed();
        collector.queueTextAttachment(
          `${prefix}runtime-log.txt`,
          `Tab${closed ? ' (closed)' : ''}: ${withoutQueryValues(tab.page.url())}\n`
            + formatRuntimeLogs(tab.observer.snapshot()),
        );
        collector.queueTextAttachment(`${prefix}requests.txt`, formatStateChanges(tab.observer.stateChanges()));
        await queueLongTasks(collector, tab.observer, `${prefix}long-tasks.txt`);
        if (!closed) await queueFailureScreenshot(collector, tab.page, prefix);
      }
      if (otherTabs.notRecorded) {
        collector.queueTextAttachment(
          'tabs-not-recorded.txt',
          `${otherTabs.notRecorded} more tabs were opened: only the first ${OTHER_TAB_LIMIT} keep a log.`,
        );
      }
    }

    await collector.flush();
  }, { auto: true }],

  stepLogger: async ({ testArtifacts }, use, testInfo) => {
    const logger = createStepLogger(testInfo, (failure) => testArtifacts.captureFirstError(failure));
    await use(logger);
    testArtifacts.setStepLoggerState(logger);
  },
});

export { expect };
