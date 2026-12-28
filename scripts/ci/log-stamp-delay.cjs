'use strict';

// How late GitHub's runner stamped the log while a time was taken. Each line of a performance attempt carries the time
// at which it was written (scripts/performance-progress-tee.cjs), and the runner, a program apart from app, browser and
// test, puts its own time before it. Usually 1 to 4 ms lie between them; many more mean that the whole machine was held
// up. A note beside a value: it judges nothing and excuses nothing.
//   node scripts/ci/log-stamp-delay.cjs --log <job.log> --metrics <metrics.json>
// lists every time of the report with the median delay around it. <job.log> is the job's complete log (gh api
// repos/<owner>/<repo>/actions/jobs/<id>/logs).
const fs = require('node:fs');

const LINE = /^\uFEFF?(\S+Z) \[performance-progress (\S+Z) /u;
// The lines a value is read from: written while its clock ran, or this long before or after it.
const AROUND_MS = 500;

// The runner's stamp has seven decimals; a date holds three.
const parse = (stamp) => Date.parse(`${stamp.slice(0, 19)}Z`) + Number(`0${stamp.slice(19, -1)}`) * 1000;

function stampDelays(logText) {
  return logText.split(/\r?\n/u).flatMap((line) => {
    const found = LINE.exec(line);
    return found ? [{ at: parse(found[2]), delayMs: parse(found[1]) - parse(found[2]) }] : [];
  });
}

// { delayMs, lines } around a clock that ended at endedAt (ms since the epoch), or null without a line there.
function delayAround(delays, endedAt, timingMs) {
  const near = delays.filter(({ at }) => at >= endedAt - timingMs - AROUND_MS && at <= endedAt + AROUND_MS)
    .map(({ delayMs }) => delayMs).sort((a, b) => a - b);
  return near.length ? { delayMs: Math.round(near[Math.floor((near.length - 1) / 2)] * 10) / 10, lines: near.length } : null;
}

// Each time of a report with its delay: [{ key, timingMs, delay }].
function delaysOfReport(delays, metrics) {
  return (metrics.timingCheckpoints || []).filter(({ timingMs, recordedAt }) => Number.isFinite(timingMs) && recordedAt)
    .map(({ key, timingMs, recordedAt }) => ({ key, timingMs, delay: delayAround(delays, Date.parse(recordedAt), timingMs) }));
}

function main(argv) {
  const option = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : undefined);
  if (!option('--log') || !option('--metrics')) throw new Error('usage: log-stamp-delay.cjs --log <job.log> --metrics <metrics.json>');
  const rows = delaysOfReport(stampDelays(fs.readFileSync(option('--log'), 'utf8')), JSON.parse(fs.readFileSync(option('--metrics'), 'utf8')));
  for (const { key, timingMs, delay } of rows) {
    process.stdout.write(`${key}: ${timingMs} ms; log stamps ${delay ? `${delay.delayMs} ms late (median of ${delay.lines} lines)` : 'unknown (no line)'}\n`);
  }
}

if (require.main === module) main(process.argv.slice(2));

module.exports = { delayAround, delaysOfReport, stampDelays };
