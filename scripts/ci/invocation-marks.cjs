'use strict';

// Wall-clock marks of one functional invocation, written as they happen by every process it runs (the shard
// runner, the Playwright wrapper, Playwright's main process and its workers), so the time an invocation spends
// outside its tests can be placed without the buffered test output (P9-CI-031). Diagnostics only: a process
// whose environment names no marks file writes nothing, and a failed write never changes the run.
const fs = require('node:fs');

const MARKS_FILE_ENV = 'ALBUM_HAVEN_INVOCATION_MARKS_FILE';

function markInvocation(name, { at = Date.now(), env = process.env } = {}) {
  const file = env[MARKS_FILE_ENV];
  if (!file) return;
  try {
    fs.appendFileSync(file, `${JSON.stringify({ name, at, pid: process.pid })}\n`);
  } catch {
    // A diagnostic never fails the invocation it measures.
  }
}

// When this process started, read from its own uptime: Node is up before any of its modules load.
function markProcessStart(name, options = {}) {
  markInvocation(name, { ...options, at: Math.round(Date.now() - process.uptime() * 1000) });
}

// The marks file as one timing record in the [functional-shard-timing] form: its span from the first mark to the
// last, and each mark's milliseconds after the first, in time order. A mark seen again (a worker started after a
// failure, a second app start) keeps its first time and counts the repeats.
function readInvocationMarks(file) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch {
    return null;
  }
  const marks = text.split('\n').filter(Boolean).flatMap((line) => {
    try {
      const mark = JSON.parse(line);
      return typeof mark?.name === 'string' && Number.isFinite(mark.at) ? [mark] : [];
    } catch {
      return [];
    }
  }).sort((left, right) => left.at - right.at);
  if (!marks.length) return null;
  const origin = marks[0].at;
  const offsets = {};
  const repeats = {};
  for (const mark of marks) {
    if (mark.name in offsets) repeats[mark.name] = (repeats[mark.name] || 1) + 1;
    else offsets[mark.name] = mark.at - origin;
  }
  const ms = marks.at(-1).at - origin;
  return {
    ms, startedAt: new Date(origin).toISOString(), endedAt: new Date(origin + ms).toISOString(), marks: offsets,
    ...(Object.keys(repeats).length ? { repeats } : {}),
  };
}

module.exports = { MARKS_FILE_ENV, markInvocation, markProcessStart, readInvocationMarks };
