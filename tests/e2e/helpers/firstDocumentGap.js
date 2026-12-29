// Where a page's document waited before its first byte, when that took long: in Chrome before its network part
// took the request, there before it connected, while connecting (TCP, and TLS where there is one), before the
// request was sent, or in the app. With it, how old the browser was and how much Chrome's processes had computed
// and moved to and from disk by then. The app's own log line of the request, by its time, tells how much of the
// app's part lay before its handler.
//
// Nothing here runs inside a measured time: two listeners in the test's own process note when Chrome said it
// wants the document and read the timing Chrome reports for it, and the processes are read once, after the test,
// and only when a wait was long.
import { execFile } from 'node:child_process';

// Ordinary first documents answer within about 140 ms on the hosted runners.
export const LONG_WAIT_MS = 500;
const READ_TIMEOUT_MS = 20000;

const known = (value) => Number.isFinite(value) && value >= 0;
const between = (from, to) => (known(from) && known(to) ? Math.max(0, Math.round(to - from)) : null);

// Chrome's timing counts from the moment its network part took the request; whatever the browser did before that,
// such as opening a fresh profile, is only in the time since it said it wants the document (`askedAt`).
export function documentWait(request, askedAt = NaN) {
  const timing = request.timing();
  let path = '';
  try {
    path = new URL(request.url()).pathname;
  } catch {
    path = '';
  }
  const secure = known(timing.secureConnectionStart);
  const beforeNetworkMs = between(askedAt, timing.startTime);
  return {
    path,
    askedAt: known(askedAt) ? new Date(askedAt).toISOString() : null,
    sentAt: known(timing.requestStart) ? new Date(timing.startTime + timing.requestStart).toISOString() : null,
    firstByteMs: known(timing.responseStart) ? (beforeNetworkMs ?? 0) + Math.round(timing.responseStart) : null,
    parts: {
      beforeNetworkMs,
      // No connection of its own: Chrome used one it had.
      beforeConnectMs: between(0, known(timing.connectStart) ? timing.connectStart : timing.requestStart),
      tcpMs: between(timing.connectStart, secure ? timing.secureConnectionStart : timing.connectEnd),
      tlsMs: secure ? between(timing.secureConnectionStart, timing.connectEnd) : null,
      beforeSendMs: between(timing.connectEnd, timing.requestStart),
      appMs: between(timing.requestStart, timing.responseStart),
    },
  };
}

const seen = [];

// Every document of the page's own frame; the listeners cost the page nothing.
export function observeDocumentWaits(page) {
  const asked = new WeakMap();
  const ownDocument = (request) => request.isNavigationRequest() && request.frame() === page.mainFrame();
  const onRequest = (request) => {
    const now = Date.now();
    if (ownDocument(request)) asked.set(request, now);
  };
  const onFinished = (request) => {
    if (!ownDocument(request)) return;
    try {
      seen.push(documentWait(request, asked.get(request)));
    } catch {
      // A request without a timing has nothing to say.
    }
    if (seen.length > 50) seen.shift();
  };
  page.on('request', onRequest);
  page.on('requestfinished', onFinished);
  return () => {
    page.off('request', onRequest);
    page.off('requestfinished', onFinished);
  };
}

export const takeDocumentWaits = () => seen.splice(0);

// Each chrome.exe with its kind, its processor time and its disk transfer since it started. The kind is cut out
// of the command line inside the reader, and the command line itself never leaves it.
const READER = [
  "$ErrorActionPreference = 'Stop'",
  "$rows = Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | ForEach-Object {",
  "  $kind = if ($_.CommandLine -match '--type=([a-z-]+)') { $Matches[1] } else { 'browser' }",
  '  [pscustomobject]@{',
  '    kind = $kind',
  '    processorMs = [math]::Round(($_.KernelModeTime + $_.UserModeTime) / 10000)',
  '    readBytes = [long]$_.ReadTransferCount; writtenBytes = [long]$_.WriteTransferCount',
  '    reads = [long]$_.ReadOperationCount; writes = [long]$_.WriteOperationCount',
  '    aliveMs = [math]::Round(((Get-Date) - $_.CreationDate).TotalMilliseconds)',
  '  }',
  '}',
  'ConvertTo-Json -Compress -InputObject @($rows)',
].join('\n');

export function totalsByKind(rows) {
  const kinds = new Map();
  for (const row of rows) {
    const kind = kinds.get(row.kind) || { kind: String(row.kind), processes: 0, processorMs: 0, readBytes: 0, writtenBytes: 0, reads: 0, writes: 0, aliveMs: 0 };
    kind.processes += 1;
    for (const key of ['processorMs', 'readBytes', 'writtenBytes', 'reads', 'writes']) kind[key] += Number(row[key]) || 0;
    kind.aliveMs = Math.max(kind.aliveMs, Number(row.aliveMs) || 0);
    kinds.set(kind.kind, kind);
  }
  return [...kinds.values()].sort((a, b) => (a.kind === 'browser' ? -1 : b.kind === 'browser' ? 1 : a.kind.localeCompare(b.kind)));
}

// Only on a hosted Windows runner: anywhere else the processes are somebody's own, and a run's log may be public.
export async function chromeTotals(env = process.env, platform = process.platform) {
  if (platform !== 'win32' || env.GITHUB_ACTIONS !== 'true') return { read: false, why: 'read only on a hosted Windows runner' };
  return new Promise((resolve) => {
    execFile('powershell', ['-NoProfile', '-NonInteractive', '-Command', READER], { timeout: READ_TIMEOUT_MS, windowsHide: true },
      (error, stdout) => {
        if (error) return resolve({ read: false, why: `the read failed: ${String(error.code ?? error.name)}` });
        try {
          resolve({ read: true, readAt: Date.now(), kinds: totalsByKind(JSON.parse(stdout || '[]')) });
        } catch {
          resolve({ read: false, why: 'the read answered nothing readable' });
        }
      });
  });
}

const PART_NAMES = {
  beforeNetworkMs: 'in Chrome before its network part took it', beforeConnectMs: 'there before connecting', tcpMs: 'TCP',
  tlsMs: 'TLS', beforeSendMs: 'connected but not sent', appMs: 'sent, waiting for the app',
};

// How old the browser was when it wanted the document: a young one was still starting.
export function browserAgeMs(wait, totals) {
  const browser = totals.read && totals.kinds.find((kind) => kind.kind === 'browser');
  return browser && wait.askedAt ? Math.round(browser.aliveMs - (totals.readAt - Date.parse(wait.askedAt))) : null;
}

export function waitLine(wait, totals) {
  const age = browserAgeMs(wait, totals);
  const head = `[first-document-wait] ${wait.path} first byte after ${wait.firstByteMs} ms: `
    + Object.entries(PART_NAMES).map(([part, name]) => `${name} ${wait.parts[part] ?? '-'}`).join(', ')
    + `; asked for at ${wait.askedAt ?? '-'}, sent at ${wait.sentAt ?? '-'}; browser ${age === null ? 'of unknown age' : `${age} ms old`}`;
  if (!totals.read) return `${head}; Chrome's processes: ${totals.why}`;
  if (!totals.kinds.length) return `${head}; Chrome's processes had ended`;
  return `${head}; Chrome since each process started: ${totals.kinds.map((kind) => (
    `${kind.kind} x${kind.processes} alive ${kind.aliveMs} ms, processor ${kind.processorMs} ms, `
    + `read ${kind.readBytes} bytes in ${kind.reads}, written ${kind.writtenBytes} bytes in ${kind.writes}`)).join('; ')}`;
}

// After a test: nothing for ordinary waits; for a long one, one line in the log and the numbers as a file.
export async function reportLongDocumentWaits(testInfo, { read = chromeTotals, log = console.log } = {}) {
  const long = takeDocumentWaits().filter((wait) => wait.firstByteMs !== null && wait.firstByteMs >= LONG_WAIT_MS);
  if (!long.length) return [];
  const totals = await read();
  for (const wait of long) log(waitLine(wait, totals));
  await testInfo.attach('first-document-wait', { body: JSON.stringify({ waits: long, chrome: totals }, null, 1), contentType: 'application/json' });
  return long;
}
