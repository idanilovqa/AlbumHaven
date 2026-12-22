#!/usr/bin/env node
'use strict';

// What a functional CI job (run-functional-job.ps1) shows of its lanes, whose logs it holds until they end:
//   --watch    while the lanes run, one line per finished invocation, so a hung lane shows (P9-CI-009);
//   --summary  after them, how much of the job was preparation, not test invocations (P9-CI-022).
// Report only: neither mode changes a lane's result. Both print only shard, invocation, count and time
// fields they checked, never a lane's own log text, which may hold values its masking commands come before.
//
// The manifest names the lanes: { setupMs, stopFile, lanes: [{ lane, shard, log, startedAt, endedAt }] }.

const fs = require('node:fs');

const TIMING_MARKER = '[functional-shard-timing] ';
const NAME = /^[a-z0-9-]{1,80}$/u;
const POLL_MS = 2000;

function parseSpan(line) {
  if (!line.startsWith(TIMING_MARKER)) return null;
  let span;
  try {
    span = JSON.parse(line.slice(TIMING_MARKER.length));
  } catch {
    return null;
  }
  const start = Date.parse(span.startedAt);
  const end = Date.parse(span.endedAt);
  if (!NAME.test(span.phase) || !Number.isFinite(start) || !Number.isFinite(end)) return null;
  return { ...span, start, end };
}

function seconds(ms) {
  return `${(ms / 1000).toFixed(1)} s`;
}

function progressLine(lane, span) {
  if (span?.phase !== 'invocation' || !NAME.test(span.invocation) || !Number.isInteger(span.cases)) return null;
  return `[functional-progress] lane ${lane.lane} (${lane.shard}): ${span.invocation}, ${span.cases} case(s), `
    + `finished after ${seconds(span.end - span.start)}`;
}

// Reads what a lane's log gained since the last call; an unfinished last line waits for the next one.
function readNewLines(lane, state) {
  if (!fs.existsSync(lane.log)) return [];
  const descriptor = fs.openSync(lane.log, 'r');
  try {
    const chunk = Buffer.alloc(Math.max(0, fs.fstatSync(descriptor).size - state.offset));
    const length = fs.readSync(descriptor, chunk, 0, chunk.length, state.offset);
    state.offset += length;
    const lines = Buffer.concat([state.rest, chunk.subarray(0, length)]);
    const end = lines.lastIndexOf(0x0a) + 1;
    state.rest = lines.subarray(end);
    return lines.subarray(0, end).toString('utf8').split(/\r?\n/u);
  } finally {
    fs.closeSync(descriptor);
  }
}

async function watch(manifest, write = (line) => process.stdout.write(`${line}\n`), pollMs = POLL_MS) {
  const states = manifest.lanes.map(() => ({ offset: 0, rest: Buffer.alloc(0) }));
  for (let stopped = false; ;) {
    manifest.lanes.forEach((lane, index) => {
      for (const line of readNewLines(lane, states[index])) {
        const progress = progressLine(lane, parseSpan(line));
        if (progress) write(progress);
      }
    });
    if (stopped) return;
    await new Promise((resolve) => { setTimeout(resolve, pollMs); });
    // One more read after the stop, for what the lanes wrote last.
    stopped = fs.existsSync(manifest.stopFile);
  }
}

// Spans nest (image-prepare holds its settled start), so only the outermost ones count.
function outermost(spans) {
  const kept = [];
  for (const span of [...spans].sort((left, right) => left.start - right.start || right.end - left.end)) {
    if (!kept.length || span.end > kept.at(-1).end) kept.push(span);
  }
  return kept;
}

function summarizeLane(lane) {
  const text = fs.existsSync(lane.log) ? fs.readFileSync(lane.log, 'utf8') : '';
  const spans = outermost(text.split(/\r?\n/u).map(parseSpan).filter(Boolean));
  const wallMs = Date.parse(lane.endedAt) - Date.parse(lane.startedAt);
  const phases = new Map();
  let covered = Date.parse(lane.startedAt);
  let invocationMs = 0;
  for (const span of spans) {
    // Spans that touch or overlap by clock rounding never count a moment twice.
    const ms = Math.max(0, span.end - Math.max(span.start, covered));
    covered = Math.max(covered, span.end);
    if (span.phase === 'invocation') invocationMs += ms;
    else phases.set(span.phase, (phases.get(span.phase) || 0) + ms);
  }
  const preparationMs = Math.max(0, wallMs - invocationMs);
  const named = [...phases.values()].reduce((total, ms) => total + ms, 0);
  phases.set('no span', Math.max(0, preparationMs - named));
  return {
    lane: lane.lane, shard: lane.shard, wallMs, invocationMs, preparationMs,
    phases: [...phases].sort((left, right) => right[1] - left[1]),
  };
}

function summarize(manifest) {
  const lanes = manifest.lanes.map(summarizeLane);
  return {
    setupMs: manifest.setupMs,
    lanes,
    preparationMs: lanes.reduce((total, lane) => total + lane.preparationMs, manifest.setupMs),
  };
}

function summaryMarkdown(summary) {
  return [
    `**Preparation: ${seconds(summary.preparationMs)}** in total: ${seconds(summary.setupMs)} before the lanes, the rest summed over `
      + `${summary.lanes.length} lane(s) that run side by side. Everything outside test invocations counts once. Each invocation's own `
      + 'app start and sign-in are inside it and not counted here.',
    '',
    '| Lane | Wall | Test invocations | Preparation | Made of |',
    '|---|---|---|---|---|',
    ...summary.lanes.map((lane) => `| ${lane.lane}: ${lane.shard} | ${seconds(lane.wallMs)} | ${seconds(lane.invocationMs)} | `
      + `${seconds(lane.preparationMs)} | ${lane.phases.map(([phase, ms]) => `${phase} ${seconds(ms)}`).join(', ')} |`),
    '',
  ].join('\n');
}

async function main(argv) {
  const manifestPath = argv.find((argument) => argument.startsWith('--manifest='))?.slice('--manifest='.length);
  if (!manifestPath) throw new Error('--manifest is required');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8').replace(/^\uFEFF/u, ''));
  if (argv.includes('--watch')) return watch(manifest);
  const markdown = summaryMarkdown(summarize(manifest));
  process.stdout.write(`${markdown}\n`);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${markdown}\n`);
  return undefined;
}

if (require.main === module) {
  main(process.argv.slice(2)).catch((error) => {
    process.stderr.write(`functional-job-report: ${error.message}\n`);
    process.exitCode = 1;
  });
}

module.exports = { summarize, summaryMarkdown, watch };
