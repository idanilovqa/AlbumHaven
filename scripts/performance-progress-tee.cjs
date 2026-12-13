'use strict';

// Runs one performance attempt (node <script> <args...>) for run-performance-playwright.cjs.
// The attempt's stdout and stderr pass through unchanged, so the runner still parses the
// complete captured output after the attempt. Every line is also written to file descriptor 3
// as it arrives, with a wall-clock timestamp and the time since the attempt started, and a
// silence of HEARTBEAT_MS writes a heartbeat naming the last line, so a hosted log shows
// where a slow or hung attempt is while it runs. Without descriptor 3 nothing is mirrored.
const childProcess = require('node:child_process');
const fs = require('node:fs');

const PROGRESS_FD = 3;
const HEARTBEAT_MS = 60000;

function openProgress(fd = PROGRESS_FD) {
  try {
    fs.fstatSync(fd);
    return (text) => {
      try {
        fs.writeSync(fd, text);
      } catch (_error) {
        // A closed progress stream never fails the attempt.
      }
    };
  } catch (_error) {
    return null;
  }
}

function formatProgressLine(line, startedAt, now = Date.now()) {
  const elapsedSeconds = ((now - startedAt) / 1000).toFixed(1);
  return `[performance-progress ${new Date(now).toISOString()} +${elapsedSeconds}s] ${line}\n`;
}

function createLineMirror(writeProgress, startedAt, onLine) {
  let pending = '';
  const emit = (line) => {
    const clean = line.replace(/\r$/, '');
    onLine(clean);
    writeProgress(formatProgressLine(clean, startedAt));
  };
  return {
    push(chunk) {
      pending += chunk;
      const lines = pending.split('\n');
      pending = lines.pop();
      lines.forEach(emit);
    },
    flush() {
      if (pending) emit(pending);
      pending = '';
    },
  };
}

function runWithProgress(argv, {
  writeProgress = openProgress(),
  spawn = childProcess.spawn,
  stdout = process.stdout,
  stderr = process.stderr,
  heartbeatMs = HEARTBEAT_MS,
} = {}) {
  return new Promise((resolve) => {
    const startedAt = Date.now();
    const child = spawn(process.execPath, argv, {
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    let lastLine = '';
    let lastOutputAt = startedAt;
    const noteLine = (line) => {
      if (line.trim()) lastLine = line;
      lastOutputAt = Date.now();
    };
    const mirrors = writeProgress
      ? [createLineMirror(writeProgress, startedAt, noteLine), createLineMirror(writeProgress, startedAt, noteLine)]
      : null;
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdout.write(chunk);
      mirrors?.[0].push(chunk);
    });
    child.stderr.on('data', (chunk) => {
      stderr.write(chunk);
      mirrors?.[1].push(chunk);
    });
    const heartbeat = writeProgress
      ? setInterval(() => {
        const silentMs = Date.now() - lastOutputAt;
        if (silentMs < heartbeatMs) return;
        writeProgress(formatProgressLine(
          `no output for ${Math.round(silentMs / 1000)}s; last line: ${lastLine || '(none)'}`,
          startedAt,
        ));
      }, heartbeatMs)
      : null;
    heartbeat?.unref?.();
    let settled = false;
    const finish = (code, reason) => {
      if (settled) return;
      settled = true;
      if (heartbeat) clearInterval(heartbeat);
      mirrors?.forEach((mirror) => mirror.flush());
      writeProgress?.(formatProgressLine(`attempt process ended: ${reason}`, startedAt));
      resolve(code);
    };
    child.on('error', (error) => {
      stderr.write(`performance-progress-tee: ${error.message}\n`);
      finish(1, `spawn error ${error.code || error.message}`);
    });
    child.on('close', (code, signal) => {
      finish(typeof code === 'number' ? code : 1, signal ? `signal ${signal}` : `exit ${code}`);
    });
  });
}

if (require.main === module) {
  runWithProgress(process.argv.slice(2)).then((code) => {
    process.exitCode = code;
  });
}

module.exports = { formatProgressLine, runWithProgress, HEARTBEAT_MS };
