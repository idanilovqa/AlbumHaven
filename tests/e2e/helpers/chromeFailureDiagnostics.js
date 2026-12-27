import { execFileSync } from 'node:child_process';
import diagnosticsChannel from 'node:diagnostics_channel';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import errorLabels from './errorLabel.cjs';
import minidumpSummary from './minidumpSummary.cjs';

const { errorLabel } = errorLabels;

// Evidence for a browser that goes away in the middle of a test (FTC-ANCHOR-JOIN-001: Chrome closed during
// page.screenshot twice in CI). The project launches Chrome with crash reporting off, so without this a failure
// says only that the target closed. Everything here is collected after a failed test; a passing test only
// records the page's close events in memory. Chrome for Testing (CI) writes the log; the headless shell that a
// default local run uses writes none, and the attachment then says the log is unreadable.
const chromeLogFile = path.join(os.tmpdir(), `album-haven-chrome-${process.pid}.log`);
// Where this worker's Chrome writes a minidump when it crashes (Chrome reads BREAKPAD_DUMP_LOCATION; it ignores
// --crash-dumps-dir and would otherwise write into the profile Playwright deletes). A dump holds process memory and
// the repository is public: it is summarized (exception, module, offset) and deleted, never attached.
const chromeDumpFolder = path.join(os.tmpdir(), `album-haven-chrome-dumps-${process.pid}`);

const CHROME_LOG_TAIL_LINES = 200;
// How each Chrome of this worker started and ended. The exit code tells a crash (0xC0000005 and the like) from a
// process someone stopped (1) or a Chrome that quit by itself (0): run 50942190901 had no Windows event and no error
// in Chrome's log, and nothing said which it was.
const browserProcessLines = [];
// Node announces every child process it creates, Playwright's Chrome included.
diagnosticsChannel.subscribe('child_process', ({ process: child }) => {
  const note = (event) => browserProcessLines.push(`${new Date().toISOString()} ${event}`);
  child.once('spawn', () => {
    if (!/chrom/iu.test(path.basename(String(child.spawnfile || '')))) return;
    note(`<launched> pid=${child.pid}`);
    child.once('exit', (code, signal) => note(`<exited> pid=${child.pid} exitCode=${code} signal=${signal}`));
  });
});
const BROWSER_EXIT_WAIT_MS = 15000;

// The exit can come after the page saw its browser go; a Chrome with no exit line here was still running.
export async function browserProcessLog({ browserGone }) {
  const launches = browserProcessLines.filter((line) => line.includes('<launched>')).length;
  const exits = () => browserProcessLines.filter((line) => line.includes('<exited>')).length;
  const deadline = Date.now() + (browserGone ? BROWSER_EXIT_WAIT_MS : 0);
  while (exits() < launches && Date.now() < deadline) await new Promise((resolve) => { setTimeout(resolve, 50); });
  return browserProcessLines.join('\n') || 'none logged';
}

// Application Error (1000), Windows Error Reporting (1001), Application Hang (1002), low memory (2004).
const WINDOWS_EVENT_IDS = '1000,1001,1002,2004';

// A query that finds nothing still sets $? to false under -ErrorAction SilentlyContinue, and
// powershell -Command then exits 1; `exit 0` keeps "none found" apart from a query that failed.
function runPowerShell(script) {
  try {
    const output = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', `${script}; exit 0`], {
      encoding: 'utf8',
      timeout: 60000,
    });
    return output.trim() ? output : 'none found';
  } catch (error) {
    return `unavailable: ${errorLabel(error)}`;
  }
}

function chromeLogTail() {
  try {
    return fs.readFileSync(chromeLogFile, 'utf8').split(/\r?\n/).slice(-CHROME_LOG_TAIL_LINES).join('\n');
  } catch (error) {
    return `unreadable: ${errorLabel(error)}`;
  }
}

function windowsEvidence(since) {
  if (process.platform !== 'win32') return 'not collected: not Windows';
  const start = new Date(since - 60000).toISOString();
  return [
    '--- Windows events ---',
    runPowerShell(`Get-WinEvent -FilterHashtable @{LogName='Application','System'; Id=${WINDOWS_EVENT_IDS}; StartTime=[datetime]'${start}'} -ErrorAction SilentlyContinue | Select-Object -First 20 | Format-List TimeCreated,Id,ProviderName,Message | Out-String -Width 400`),
    '--- memory ---',
    runPowerShell('Get-CimInstance Win32_OperatingSystem | Format-List FreePhysicalMemory,TotalVisibleMemorySize,FreeVirtualMemory | Out-String'),
    '--- chrome processes ---',
    runPowerShell('Get-Process chrome -ErrorAction SilentlyContinue | Format-Table Id,StartTime,WorkingSet64,PrivateMemorySize64 | Out-String -Width 200'),
  ].join('\n');
}

function crashSummaryLines() {
  let summaries;
  try {
    summaries = minidumpSummary.summarizeAndRemoveDumps(chromeDumpFolder);
  } catch (error) {
    // Thrown on, it would reach the test's own report with the dump's path in its message.
    return `unavailable: ${errorLabel(error)}`;
  }
  // One line per dump in the job log too, so the crash is findable without the report.
  for (const summary of summaries) process.stderr.write(`[chrome-crash-dump] ${JSON.stringify(summary)}\n`);
  return summaries.length ? summaries.map((summary) => JSON.stringify(summary)).join('\n') : 'none written';
}

function createChromeFailureDiagnostics() {
  const startedAt = Date.now();
  const lifecycle = [];
  const note = (event) => lifecycle.push({ event, atMs: Date.now() - startedAt, wall: new Date().toISOString() });
  return {
    // The page the test drives: when its renderer, context or browser goes away, relative to the test start.
    watch(page) {
      page.on('crash', () => note('page-crash'));
      page.on('close', () => note('page-close'));
      page.context().on('close', () => note('context-close'));
      page.context().browser()?.on('disconnected', () => note('browser-disconnected'));
    },
    async attachOnFailure(testInfo) {
      if (testInfo.status === testInfo.expectedStatus) return;
      const body = [
        `--- page lifecycle (test started ${new Date(startedAt).toISOString()}) ---`,
        JSON.stringify(lifecycle, null, 2),
        '--- browser processes ---',
        await browserProcessLog({ browserGone: lifecycle.some(({ event }) => event === 'browser-disconnected') }),
        windowsEvidence(startedAt),
        // Chrome's log and the Windows events are copied as they are, and both can hold paths (Chrome logs its own
        // command line). On a hosted runner those are the runner's generic paths, and a local run uploads nothing:
        // never upload or publish this attachment from a local run.
        `--- chrome log tail (${path.basename(chromeLogFile)}) ---`,
        chromeLogTail(),
        '--- crash dumps (summary only; each dump is deleted) ---',
        crashSummaryLines(),
      ].join('\n');
      await testInfo.attach('chrome-failure-diagnostics.txt', { body: Buffer.from(body), contentType: 'text/plain' });
    },
  };
}

// The same evidence for the component and phone suites (ownedBrowserTest.cjs), whose tests share one browser: only
// when that browser went away before or during the test, which no test asks for. Chrome's log is not repeated here:
// the component config uploads it.
export function watchForLostBrowser(browser) {
  const startedAt = Date.now();
  let lostAt = browser.isConnected() ? null : 'before the test';
  const onDisconnected = () => { lostAt = new Date().toISOString(); };
  browser.once('disconnected', onDisconnected);
  return {
    async attachIfLost(testInfo) {
      browser.off('disconnected', onDisconnected);
      if (!lostAt) return;
      const body = [
        `Chrome went away: ${lostAt} (test started ${new Date(startedAt).toISOString()})`,
        '--- browser processes ---',
        await browserProcessLog({ browserGone: true }),
        windowsEvidence(startedAt),
        '--- crash dumps (summary only; each dump is deleted) ---',
        crashSummaryLines(),
      ].join('\n');
      await testInfo.attach('chrome-lost.txt', { body: Buffer.from(body), contentType: 'text/plain' });
    },
  };
}

// Playwright turns Chrome's crash handler off with --disable-breakpad. With that argument gone and this folder in
// Chrome's environment, a crash leaves a dump here. Every suite that wants one launches Chrome with these options and
// calls removeCrashDumps when its worker ends.
export function crashDumpLaunchOptions(launchOptions = {}) {
  fs.mkdirSync(chromeDumpFolder, { recursive: true });
  return {
    ...launchOptions,
    ignoreDefaultArgs: launchOptions.ignoreDefaultArgs === true
      ? true
      : [...(launchOptions.ignoreDefaultArgs || []), '--disable-breakpad'],
    env: { ...(launchOptions.env || process.env), BREAKPAD_DUMP_LOCATION: chromeDumpFolder },
  };
}

// A dump no failed test read (a crash after its test passed) is summarized here and goes too.
export function removeCrashDumps() {
  try {
    crashSummaryLines();
    if (fs.existsSync(chromeDumpFolder)) fs.rmSync(chromeDumpFolder, { recursive: true, maxRetries: 10, retryDelay: 200 });
  } catch (error) {
    process.stderr.write(`[chrome-dump-cleanup] ${path.basename(chromeDumpFolder)} kept: ${errorLabel(error)}\n`);
  }
}

// A spec opts in with test.use({ launchOptions: chromeLoggingLaunchOptions }), so its browsers log to
// chromeLogFile in a worker of their own and no other spec's browser pays for it (only test.use may replace an
// option the project config sets), and with base.extend(chromeFailureDiagnosticsFixtures) to watch its page.
export const chromeLoggingLaunchOptions = [async ({ launchOptions }, use) => {
  await use({
    ...crashDumpLaunchOptions(launchOptions),
    args: [...(launchOptions?.args || []), '--enable-logging', '--v=0', `--log-file=${chromeLogFile}`],
  });
  // After a browser that went away mid-test, its child processes can still hold the log for a moment.
  // Removing a temp file is best effort: it must never add an error on top of the test's own.
  try {
    if (fs.existsSync(chromeLogFile)) fs.rmSync(chromeLogFile, { maxRetries: 10, retryDelay: 200 });
  } catch (error) {
    if (error.code !== 'ENOENT') {
      process.stderr.write(`[chrome-log-cleanup] ${path.basename(chromeLogFile)} kept: ${errorLabel(error)}\n`);
    }
  }
  removeCrashDumps();
}, { scope: 'worker' }];

export const chromeFailureDiagnosticsFixtures = {
  chromeFailureDiagnostics: async ({}, use, testInfo) => {
    const diagnostics = createChromeFailureDiagnostics();
    await use(diagnostics);
    await diagnostics.attachOnFailure(testInfo);
  },
};
