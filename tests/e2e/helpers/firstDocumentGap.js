// How long a page's document waited inside Chrome before its request left for the server, and, when that was
// long, how much Chrome's processes had computed and moved to and from disk by then. A slow start whose time
// lies before the server saw anything (the first use of a fresh profile is the known case) then says in the
// run's own log whether Chrome was computing or waiting.
//
// Nothing here runs inside a measured time: the wait is read from the timing Chrome already reported for the
// request, by a listener in the test's own process, and the processes are read once, after the test, and only
// when a wait was long.
import { execFile } from 'node:child_process';

export const LONG_WAIT_MS = 1000;
const READ_TIMEOUT_MS = 20000;

const whole = (value) => (Number.isFinite(value) && value >= 0 ? Math.round(value) : null);

export function documentWait(request) {
  const timing = request.timing();
  const sent = whole(timing.requestStart);
  const answered = whole(timing.responseStart);
  let path = '';
  try {
    path = new URL(request.url()).pathname;
  } catch {
    path = '';
  }
  return {
    path,
    startedAt: new Date(timing.startTime).toISOString(),
    beforeSendMs: sent,
    connectMs: timing.connectStart >= 0 && timing.connectEnd >= 0 ? Math.round(timing.connectEnd - timing.connectStart) : null,
    answerMs: sent !== null && answered !== null ? answered - sent : null,
  };
}

const seen = [];

// Every document of the page's own frame; the listener costs the page nothing.
export function observeDocumentWaits(page) {
  const onFinished = (request) => {
    if (!request.isNavigationRequest() || request.frame() !== page.mainFrame()) return;
    try {
      seen.push(documentWait(request));
    } catch {
      // A request without a timing has nothing to say.
    }
    if (seen.length > 50) seen.shift();
  };
  page.on('requestfinished', onFinished);
  return () => page.off('requestfinished', onFinished);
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
          resolve({ read: true, kinds: totalsByKind(JSON.parse(stdout || '[]')) });
        } catch {
          resolve({ read: false, why: 'the read answered nothing readable' });
        }
      });
  });
}

export function waitLine(wait, totals) {
  const head = `[first-document-wait] ${wait.path} waited ${wait.beforeSendMs} ms in Chrome before its request left`
    + ` (connecting ${wait.connectMs ?? '-'} ms, answer after ${wait.answerMs ?? '-'} ms)`;
  if (!totals.read) return `${head}; Chrome's processes: ${totals.why}`;
  if (!totals.kinds.length) return `${head}; Chrome's processes had ended`;
  return `${head}; Chrome since each process started: ${totals.kinds.map((kind) => (
    `${kind.kind} x${kind.processes} alive ${kind.aliveMs} ms, processor ${kind.processorMs} ms, `
    + `read ${kind.readBytes} bytes in ${kind.reads}, written ${kind.writtenBytes} bytes in ${kind.writes}`)).join('; ')}`;
}

// After a test: nothing for ordinary waits; for a long one, one line in the log and the numbers as a file.
export async function reportLongDocumentWaits(testInfo, { read = chromeTotals, log = console.log } = {}) {
  const long = takeDocumentWaits().filter((wait) => wait.beforeSendMs !== null && wait.beforeSendMs >= LONG_WAIT_MS);
  if (!long.length) return [];
  const totals = await read();
  for (const wait of long) log(waitLine(wait, totals));
  await testInfo.attach('first-document-wait', { body: JSON.stringify({ waits: long, chrome: totals }, null, 1), contentType: 'application/json' });
  return long;
}
