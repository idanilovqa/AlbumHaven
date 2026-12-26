'use strict';
// Late wakes: up to three watchers sleep 20 ms at a time during a performance attempt and note, on the wall clock,
// every wake that came more than 30 ms late. A stall that only the page has is the page's own, one the app has too is
// the server's, and one this separate process has too is the machine's. A diagnosis: nothing is judged by it.
// The part "cpu" is no watcher of wakes: processor_time.py lists who had the processors, every 100 ms, from the app's
// start on. It needs the part "app", whose file names the app's process.
//
//   ALBUM_HAVEN_LATE_WAKES       the parts that run, of process,app,page,cpu (unset: none)
//   ALBUM_HAVEN_LATE_WAKES_DIR   set for the attempt: a folder of JSON lines, {"startedAt"} and then {"at","lateMs"}
//
// Run as a program with a file name, this is the separate process. It ends with its parent, which holds its stdin.
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { performance } = require('node:perf_hooks');
const { cpuModel } = require('./cpu-sample.cjs');

const WAKE_PARTS = ['process', 'app', 'page'];
const PARTS = [...WAKE_PARTS, 'cpu'];
const INTERVAL_MS = 20;
const LATE_MS = 30;
const KEPT_WAKES = 200;

const parts = (env) => String(env.ALBUM_HAVEN_LATE_WAKES || '').split(',').map((part) => part.trim())
  .filter((part) => PARTS.includes(part));

function watch(file) {
  fs.writeFileSync(file, `${JSON.stringify({ startedAt: Date.now() })}\n`);
  let slept = performance.now();
  const wake = () => {
    const lateMs = performance.now() - slept - INTERVAL_MS;
    if (lateMs > LATE_MS) {
      fs.appendFileSync(file, `${JSON.stringify({ at: Math.round(Date.now() - lateMs), lateMs: Math.round(lateMs * 10) / 10 })}\n`);
    }
    slept = performance.now();
    setTimeout(wake, INTERVAL_MS);
  };
  setTimeout(wake, INTERVAL_MS);
  process.stdin.on('end', () => process.exit(0)).on('error', () => process.exit(0)).resume();
}

// A watcher stopped in the middle of a line leaves that line out.
const lines = (file) => fs.readFileSync(file, 'utf8').split('\n').flatMap((line) => {
  try { return [JSON.parse(line)]; } catch (_error) { return []; }
});
const filesOf = (folder, part) => fs.readdirSync(folder).filter((name) => name.startsWith(`${part}-`)).sort()
  .map((name) => path.join(folder, name));

function summarize(folder, wanted) {
  return Object.fromEntries(wanted.map((part) => {
    const entries = filesOf(folder, part).flatMap(lines);
    if (!entries.length) return [part, null];
    const wakes = entries.filter((entry) => 'lateMs' in entry);
    return [part, {
      // The page's watcher starts anew with every document, so only these spans were watched.
      spans: entries.filter((entry) => 'startedAt' in entry).map(({ startedAt, endedAt = null }) => ({ startedAt, endedAt })),
      unread: entries.filter((entry) => entry.unread).length,
      count: wakes.length,
      longestMs: wakes.reduce((longest, { lateMs }) => Math.max(longest, lateMs), 0),
      wakes: wakes.slice(0, KEPT_WAKES).map(({ at, lateMs }) => [at, lateMs]),
    }];
  }));
}

const steps = (folder) => filesOf(folder, 'steps').flatMap(lines);

// Starts what one attempt needs. `env` goes to the attempt; `finish` stops the process, reads the folder and removes
// it. The caller waits in spawnSync meanwhile, so the process is stopped by a signal, never by a message.
function start(attemptEnv, { spawn = childProcess.spawn } = {}) {
  const wanted = parts(attemptEnv);
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-late-wakes-'));
  const begin = (command, args, options) => {
    try {
      const child = spawn(command, args, { windowsHide: true, ...options });
      child.on('error', () => {});
      child.stdin?.on('error', () => {});
      return child;
    } catch (_error) {
      return null;
    }
  };
  const child = wanted.includes('process')
    ? begin(process.execPath, [__filename, path.join(folder, 'process-1.jsonl')], { stdio: ['pipe', 'ignore', 'ignore'] })
    : null;
  // It ends by itself once this process is gone, so it needs no pipe.
  const sampler = wanted.includes('cpu')
    ? begin(attemptEnv.PLAYWRIGHT_PYTHON || 'python', [path.join(__dirname, 'processor_time.py'), folder], { stdio: 'ignore', env: attemptEnv })
    : null;
  return {
    env: { ALBUM_HAVEN_LATE_WAKES_DIR: folder },
    finish() {
      const ranToTheEnd = Boolean(child?.kill());
      child?.stdin.destroy();
      child?.unref();
      sampler?.kill();
      sampler?.unref();
      const watched = wanted.filter((part) => WAKE_PARTS.includes(part));
      const wakes = watched.length ? summarize(folder, watched) : null;
      if (wanted.includes('process')) wakes.processRanToTheEnd = ranToTheEnd;
      const seen = { wakes, steps: steps(folder) };
      if (wanted.includes('cpu')) seen.processorTime = filesOf(folder, 'cpu').map((file) => fs.readFileSync(file, 'utf8')).join('');
      try { fs.rmSync(folder, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 }); } catch (_error) { /* temp */ }
      return seen;
    },
  };
}

// One attempt, passing or not: numbers and the test's own step names, no path and no process name.
function attemptRecord({ attempt, startedAt, endedAt, seen, env, cpu = cpuModel() }) {
  const readyAt = Number(env.ALBUM_HAVEN_PERFORMANCE_LIBRARY_READY_AT) || null;
  return {
    version: 1,
    attempt,
    startedAt,
    endedAt,
    cpu,
    library: {
      state: env.ALBUM_HAVEN_PERFORMANCE_LIBRARY || null,
      readySecondsBefore: readyAt && Math.round((startedAt - readyAt) / 100) / 10,
    },
    lateWakes: seen.wakes,
    steps: seen.steps,
  };
}

if (require.main === module) watch(process.argv[2]);

module.exports = { attemptRecord, parts, start, steps, summarize };
