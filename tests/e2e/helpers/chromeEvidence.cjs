'use strict';

// Pure parts of the browser-died diagnostics (helpers/chromeFailureDiagnostics.js, shared fixture in
// support/baseFixtures.js). Diagnostics only: nothing here retries, skips or waits.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const LOG_TAIL_LINES = 200;
const MAX_DUMP_BYTES = 5 * 1024 * 1024;
const MAX_DUMP_FILES = 3;
const MARKER = '[chrome-crash-evidence]';

// What Playwright reports when the browser, context or page went away under a running test.
const BROWSER_CLOSED_PATTERN = /Target page, context or browser has been closed|Target closed|Browser has been closed|browser has been closed|Page crashed|Target crashed|Browser closed unexpectedly/;

// One folder per worker process: Chrome writes its log and crash dumps there, and a worker that sees no
// browser failure removes it again. Worker pids are distinct, so workers never share a log.
function chromeEvidenceDir(pid = process.pid, tmpdir = os.tmpdir()) {
  return path.join(tmpdir, `album-haven-chrome-evidence-${pid}`);
}

function chromeEvidenceArgs(dir) {
  return [
    '--enable-logging',
    '--v=0',
    `--log-file=${path.join(dir, 'chrome.log')}`,
    `--crash-dumps-dir=${path.join(dir, 'crash-dumps')}`,
  ];
}

function isBrowserClosedFailure(errors, disconnected = false) {
  if (disconnected) return true;
  return (errors || []).some((error) => BROWSER_CLOSED_PATTERN.test(`${error?.message || ''}\n${error?.stack || ''}`));
}

// Playwright's error text carries the launch's own record: "<launched> pid=N" and, once Chrome exited
// while the error was built, "<process did exit: exitCode=N, signal=S>".
function extractBrowserProcess(errors) {
  const text = (errors || []).map((error) => `${error?.message || ''}\n${error?.stack || ''}`).join('\n');
  const pid = /<launched> pid=(\d+)/.exec(text);
  const exit = /<process did exit: ([^>]*)>/.exec(text);
  return { pid: pid ? Number(pid[1]) : null, exit: exit ? exit[1].trim() : null };
}

function tailLines(text, count = LOG_TAIL_LINES) {
  return String(text).split(/\r?\n/).slice(-count).join('\n');
}

function readLogTail(logFile, count = LOG_TAIL_LINES) {
  try {
    return tailLines(fs.readFileSync(logFile, 'utf8'), count);
  } catch (error) {
    return `unreadable: ${error.message}`;
  }
}

// Crash dump files Chrome wrote since the test began, newest first, bounded in number and size.
function listCrashDumps(dumpsDir, sinceMs) {
  const found = [];
  const walk = (dir, depth) => {
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (depth < 3) walk(full, depth + 1);
        continue;
      }
      try {
        const stat = fs.statSync(full);
        if (stat.mtimeMs >= sinceMs) found.push({ path: full, bytes: stat.size, mtimeMs: stat.mtimeMs });
      } catch (error) {
        // A file that vanished while listing is not evidence; any other failure is.
        if (error.code !== 'ENOENT') throw error;
      }
    }
  };
  walk(dumpsDir, 0);
  return found.sort((a, b) => b.mtimeMs - a.mtimeMs).slice(0, MAX_DUMP_FILES)
    .map((file) => ({ ...file, attachable: file.bytes <= MAX_DUMP_BYTES }));
}

// One short line for the CI log, so a closed browser is findable without opening artifacts.
function markerLine(summary) {
  return `${MARKER} ${JSON.stringify(summary)}`;
}

// Removes a worker's evidence folder. A file Chrome still holds open (EBUSY on Windows) is reported, never
// thrown: leftover temp files must not fail a test run, and the next run's folder has another pid.
function removeEvidenceDir(dir, warn = (line) => process.stderr.write(`${line}\n`)) {
  try {
    fs.rmSync(dir, { recursive: true, maxRetries: 3, retryDelay: 200 });
    return true;
  } catch (error) {
    warn(`[chrome-evidence-cleanup] could not remove ${path.basename(dir)}: ${error.code || error.message}`);
    return false;
  }
}

module.exports = {
  BROWSER_CLOSED_PATTERN,
  chromeEvidenceArgs,
  chromeEvidenceDir,
  extractBrowserProcess,
  isBrowserClosedFailure,
  listCrashDumps,
  markerLine,
  readLogTail,
  removeEvidenceDir,
  tailLines,
};
