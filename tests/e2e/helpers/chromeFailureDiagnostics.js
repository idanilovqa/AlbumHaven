import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const {
  chromeEvidenceDir,
  extractBrowserProcess,
  isBrowserClosedFailure,
  listCrashDumps,
  markerLine,
  readLogTail,
  removeEvidenceDir,
} = createRequire(import.meta.url)('./chromeEvidence.cjs');

// DIAGNOSTICS ONLY, no fix. Chrome has gone away in the middle of a test in CI (FTC-ANCHOR-JOIN-001 and -002:
// "page.screenshot: Target page, context or browser has been closed"), and the failure said nothing about why.
// playwright.config.js starts every functional browser with --enable-logging and a log file in this worker's
// evidence folder. When a test fails because its browser, context or page closed, the shared fixture keeps
// that folder, attaches the log tail, any crash dumps and the browser process's exit record to the test
// result, and prints one marked line. A passing test costs two event listeners. Chrome for Testing (CI) writes
// the log; the headless shell of a default local run may write none, and the attachment then says so.
const evidenceDir = chromeEvidenceDir();
const chromeLog = path.join(evidenceDir, 'chrome.log');
const crashDumpsDir = path.join(evidenceDir, 'crash-dumps');
// Application Error (1000), Windows Error Reporting (1001), Application Hang (1002), low memory (2004).
const WINDOWS_EVENT_IDS = '1000,1001,1002,2004';

// Set once a worker kept evidence, so its teardown leaves the folder in place.
let evidenceKept = false;

function runPowerShell(script) {
  try {
    return execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], {
      encoding: 'utf8',
      timeout: 60000,
    });
  } catch (error) {
    return `unavailable: ${String(error?.message || error).slice(0, 300)}`;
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

async function attachEvidence(testInfo, { startedAt, lifecycle }) {
  const dumps = listCrashDumps(crashDumpsDir, startedAt);
  const processRecord = extractBrowserProcess(testInfo.errors);
  const logTail = readLogTail(chromeLog);
  const body = [
    `--- page lifecycle (test started ${new Date(startedAt).toISOString()}) ---`,
    JSON.stringify(lifecycle, null, 2),
    `--- browser process (from Playwright's error text) --- ${JSON.stringify(processRecord)}`,
    `--- crash dumps (${crashDumpsDir}) --- ${JSON.stringify(dumps)}`,
    windowsEvidence(startedAt),
    `--- chrome log tail (${chromeLog}) ---`,
    logTail,
  ].join('\n');
  await testInfo.attach('chrome-failure-diagnostics.txt', { body: Buffer.from(body), contentType: 'text/plain' });
  for (const dump of dumps.filter((file) => file.attachable)) {
    await testInfo.attach(`chrome-crash-dump-${path.basename(dump.path)}`, { path: dump.path, contentType: 'application/octet-stream' });
  }
  evidenceKept = true;
  process.stdout.write(`${markerLine({
    test: testInfo.titlePath.slice(1).join(' > ').slice(0, 200),
    events: lifecycle.map((entry) => entry.event),
    browserPid: processRecord.pid,
    browserExit: processRecord.exit,
    crashDumps: dumps.length,
    logLines: logTail.startsWith('unreadable:') ? 0 : logTail.split('\n').length,
    logTailLast: logTail.split('\n').filter(Boolean).slice(-1)[0]?.slice(0, 240) ?? null,
  })}\n`);
}

export const chromeFailureDiagnosticsFixtures = {
  // Every test: record when its page, context or browser closes, and on a closed-browser failure keep the evidence.
  chromeFailureDiagnostics: [async ({ browser, page }, use, testInfo) => {
    const startedAt = Date.now();
    const lifecycle = [];
    let disconnected = false;
    const note = (event) => lifecycle.push({ event, atMs: Date.now() - startedAt, wall: new Date().toISOString() });
    const onCrash = () => note('page-crash');
    const onPageClose = () => note('page-close');
    const onContextClose = () => note('context-close');
    const onDisconnected = () => { disconnected = true; note('browser-disconnected'); };
    page.on('crash', onCrash);
    page.on('close', onPageClose);
    page.context().on('close', onContextClose);
    browser.on('disconnected', onDisconnected);
    await use();
    browser.off('disconnected', onDisconnected);
    if (testInfo.status === testInfo.expectedStatus) return;
    if (!isBrowserClosedFailure(testInfo.errors, disconnected || lifecycle.some((entry) => entry.event === 'page-crash'))) return;
    await attachEvidence(testInfo, { startedAt, lifecycle });
  }, { auto: true }],
  // Worker teardown, after its browser has closed: removes the evidence folder unless a failure kept it. A file
  // Chrome still holds open is reported on stderr and never fails the run.
  chromeEvidenceCleanup: [async ({}, use) => {
    await use();
    if (!evidenceKept && fs.existsSync(evidenceDir)) removeEvidenceDir(evidenceDir);
  }, { scope: 'worker', auto: true }],
};
