#!/usr/bin/env node
'use strict';

// Measures GitHub Actions throughput for one repository over a date window, so
// every CI change can show before/after evidence. Local only: never run this
// from a workflow, which would itself take one of the account's runner slots.
//
//   node scripts/ci/measure-ci-throughput.cjs --since 2026-12-02T00:00:00Z \
//     --until 2026-12-05T06:30:00Z [--repo owner/name] [--budget-share 0.3]
//     [--checkpoint <file>] [--offline] [--json]
//
// Reads GET /repos/{repo}/actions/runs (created in the window, paginated, split
// so no listing query exceeds the API's 1,000-result cap) and
// GET /runs/{id}/jobs?filter=all for each run, through `gh api`. Transient
// failures are retried with exponential backoff. Progress is checkpointed to a
// file outside the repository (default: the OS temp directory), so an
// interrupted sweep resumes where it stopped (give --until, which otherwise
// defaults to now and names a new checkpoint); --offline reports from the
// checkpoint without any API call. Before calling, it reads `gh api rate_limit`
// (free) and stops with a message before it would spend more than
// --budget-share of the remaining core budget, which every chat shares.
//
// Definitions (the 2026-12-05 fan-out audit's): a job "ran" when it got a
// runner (runner_name is set) for at least one second and was not skipped. A
// job cancelled while queued has no runner, although GitHub still stamps its
// started_at and completed_at, so timestamps alone overcount cancelled runs
// (and count its wait as run time with a zero queue); queue = started_at -
// created_at; run time = completed_at - started_at; runner-hours count only
// jobs that ran. A re-run attempt lists the jobs it did not re-run again, as
// copies with the same name, started_at and completed_at but the re-run's
// created_at; those copies are dropped so their runner time counts once. Busy jobs are sampled at the start of every window minute; the
// count covers this repository only, while the hosted-runner limit is per
// account. A "full" PR Gates run ended in success or failure and ran at least
// --full-min-windows Windows jobs; its wall clock runs from the run's creation
// to the end of its last job, across re-run attempts.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFile } = require('node:child_process');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const DEFAULTS = Object.freeze({
  repo: 'idanilovqa/AlbumHaven',
  budgetShare: 0.3,
  saturationThreshold: 19,
  fullMinWindows: 15,
  fullWorkflow: 'PR Gates',
});
const MAX_LIST_RESULTS = 1000;
const MIN_LIST_SPAN_MS = 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;
const PER_PAGE = 100;
const RETRY_DELAYS_MS = [2000, 4000, 8000, 16000, 32000];
const CHECKPOINT_EVERY_RUNS = 10;
const CHECKPOINT_VERSION = 2;

class StopError extends Error {}

function parseArgs(argv) {
  const options = { ...DEFAULTS, offline: false, json: false, checkpoint: null };
  const take = (index) => {
    if (index + 1 >= argv.length) throw new StopError(`${argv[index]} needs a value`);
    return argv[index + 1];
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--offline') options.offline = true;
    else if (arg === '--json') options.json = true;
    else if (arg === '--since') options.since = take(index++);
    else if (arg === '--until') options.until = take(index++);
    else if (arg === '--repo') options.repo = take(index++);
    else if (arg === '--checkpoint') options.checkpoint = take(index++);
    else if (arg === '--budget-share') options.budgetShare = Number(take(index++));
    else if (arg === '--saturation-threshold') options.saturationThreshold = Number(take(index++));
    else if (arg === '--full-min-windows') options.fullMinWindows = Number(take(index++));
    else if (arg === '--full-workflow') options.fullWorkflow = take(index++);
    else throw new StopError(`unknown argument ${arg}`);
  }
  const since = Date.parse(options.since);
  const until = options.until ? Date.parse(options.until) : Date.now();
  if (!Number.isFinite(since) || !Number.isFinite(until) || until <= since) {
    throw new StopError('--since (and optional --until) must be ISO times with since < until');
  }
  if (!/^[\w.-]+\/[\w.-]+$/u.test(options.repo)) throw new StopError('--repo must be owner/name');
  if (!(options.budgetShare > 0 && options.budgetShare <= 1)) throw new StopError('--budget-share must be in (0, 1]');
  options.sinceMs = since;
  options.untilMs = until;
  options.checkpoint = resolveCheckpointPath(options);
  return options;
}

function isInside(child, parent) {
  const relative = path.relative(path.resolve(parent), path.resolve(child));
  return relative === '' || (!relative.startsWith('..') && !path.isAbsolute(relative));
}

function resolveCheckpointPath(options, env = process.env) {
  const iso = (ms) => new Date(ms).toISOString().replace(/[:.]/gu, '');
  const file = options.checkpoint
    ? path.resolve(options.checkpoint)
    : path.join(os.tmpdir(), 'album-haven-ci-throughput',
      `${options.repo.replace('/', '_')}_${iso(options.sinceMs)}_${iso(options.untilMs)}.json`);
  if (isInside(file, REPO_ROOT)) throw new StopError(`checkpoint ${file} is inside the repository; use a temp path`);
  if (env.DATA_DIR && isInside(file, env.DATA_DIR)) throw new StopError(`checkpoint ${file} is inside DATA_DIR`);
  return file;
}

function loadCheckpoint(file, options) {
  const fresh = { version: CHECKPOINT_VERSION, repo: options.repo, since: options.sinceMs, until: options.untilMs, listedSpans: [], runs: {}, jobs: {} };
  if (!fs.existsSync(file)) return fresh;
  const saved = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (saved.repo !== fresh.repo || saved.since !== fresh.since || saved.until !== fresh.until) {
    throw new StopError(`checkpoint ${file} belongs to another repository or window`);
  }
  if (saved.version !== CHECKPOINT_VERSION) {
    throw new StopError(`checkpoint ${file} was written by another version of this script; delete it to sweep again`);
  }
  return saved;
}

function saveCheckpoint(file, state) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(state));
  fs.renameSync(temporary, file);
}

function ghRequest(apiPath) {
  return new Promise((resolve, reject) => {
    execFile('gh', ['api', '-H', 'Accept: application/vnd.github+json', apiPath],
      { maxBuffer: 64 * 1024 * 1024, windowsHide: true }, (error, stdout, stderr) => {
        if (!error) {
          resolve(JSON.parse(stdout));
          return;
        }
        const failure = new Error(`gh api ${apiPath} failed: ${String(stderr || error.message).trim()}`);
        failure.status = Number((/HTTP (\d{3})/u.exec(String(stderr)) || [])[1]) || null;
        reject(failure);
      });
  });
}

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

// Wraps a raw request with the call budget and retries. Rate-limit answers stop
// at once: retrying them would spend the budget every other chat shares.
function budgetedClient({ request, allowedCalls, delays = RETRY_DELAYS_MS, wait = sleep, log = () => {} }) {
  const client = { calls: 0, allowedCalls };
  client.get = async (apiPath) => {
    for (let attempt = 0; ; attempt += 1) {
      if (client.calls >= client.allowedCalls) {
        throw new StopError(`stopped at the call budget (${client.allowedCalls} calls); rerun later to resume from the checkpoint`);
      }
      client.calls += 1;
      try {
        return await request(apiPath);
      } catch (error) {
        if (error instanceof StopError) throw error;
        const rateLimited = error.status === 429 || (error.status === 403 && /rate limit/iu.test(error.message));
        if (rateLimited) throw new StopError(`GitHub rate limit reached: ${error.message}`);
        const retryable = error.status === null || error.status === undefined || error.status >= 500;
        if (!retryable || attempt >= delays.length) throw error;
        log(`retrying ${apiPath} in ${delays[attempt] / 1000}s: ${error.message}`);
        await wait(delays[attempt]);
      }
    }
  };
  return client;
}

const pickRun = (run) => ({
  id: run.id,
  name: run.name,
  event: run.event,
  status: run.status,
  conclusion: run.conclusion,
  run_attempt: run.run_attempt,
  created_at: run.created_at,
  updated_at: run.updated_at,
});

const pickJob = (job) => ({
  id: job.id,
  name: job.name,
  status: job.status,
  conclusion: job.conclusion,
  labels: job.labels || [],
  runner_name: job.runner_name || null,
  run_attempt: job.run_attempt,
  created_at: job.created_at,
  started_at: job.started_at,
  completed_at: job.completed_at,
});

async function listSpan(client, state, repo, startMs, endMs) {
  const key = `${startMs}-${endMs}`;
  if (state.listedSpans.includes(key)) return;
  // The created filter is inclusive at both ends; end at the last millisecond
  // before the next span so a run on a boundary is listed once.
  const range = `${new Date(startMs).toISOString()}..${new Date(endMs - 1).toISOString()}`;
  const page = (number) => client.get(
    `repos/${repo}/actions/runs?created=${encodeURIComponent(range)}&per_page=${PER_PAGE}&page=${number}`);
  const first = await page(1);
  if (first.total_count > MAX_LIST_RESULTS) {
    if (endMs - startMs <= MIN_LIST_SPAN_MS) {
      throw new StopError(`more than ${MAX_LIST_RESULTS} runs were created in ${range}; the runs API cannot list them all`);
    }
    const middle = startMs + Math.floor((endMs - startMs) / 2);
    await listSpan(client, state, repo, startMs, middle);
    await listSpan(client, state, repo, middle, endMs);
    return;
  }
  const runs = [...first.workflow_runs];
  for (let number = 2; runs.length < Math.min(first.total_count, MAX_LIST_RESULTS); number += 1) {
    const next = await page(number);
    if (next.workflow_runs.length === 0) break;
    runs.push(...next.workflow_runs);
  }
  for (const run of runs) state.runs[run.id] = pickRun(run);
  state.listedSpans.push(key);
}

async function listRuns(client, state, options) {
  for (let start = options.sinceMs; start < options.untilMs; start += DAY_MS) {
    await listSpan(client, state, options.repo, start, Math.min(start + DAY_MS, options.untilMs));
  }
}

async function fetchJobs(client, repo, runId) {
  const jobs = [];
  for (let number = 1; ; number += 1) {
    const page = await client.get(`repos/${repo}/actions/runs/${runId}/jobs?filter=all&per_page=${PER_PAGE}&page=${number}`);
    jobs.push(...page.jobs.map(pickJob));
    if (jobs.length >= page.total_count || page.jobs.length === 0) return jobs;
  }
}

async function sweep({ options, request, rateLimit, log = () => {}, delays, wait }) {
  const state = loadCheckpoint(options.checkpoint, options);
  const limit = await rateLimit();
  const allowedCalls = Math.floor(limit.remaining * options.budgetShare);
  log(`rate limit: ${limit.remaining}/${limit.limit} remaining; this sweep may use ${allowedCalls} calls`);
  const client = budgetedClient({ request, allowedCalls, delays, wait, log });
  try {
    await listRuns(client, state, options);
    // A run not completed when listed is refreshed first; its jobs are kept
    // only once it has completed, so a later sweep fetches it again.
    const pending = Object.values(state.runs).filter((run) => !state.jobs[run.id]);
    const refreshes = pending.filter((run) => run.status !== 'completed').length;
    const needed = client.calls + pending.length + refreshes;
    if (needed > allowedCalls) {
      throw new StopError(`the sweep needs about ${needed} calls but only ${allowedCalls} fit in `
        + `${options.budgetShare} of the remaining ${limit.remaining}; wait for the reset `
        + `(${new Date(limit.reset * 1000).toISOString()}) or raise --budget-share`);
    }
    let sinceSave = 0;
    for (let run of pending) {
      if (run.status !== 'completed') {
        run = pickRun(await client.get(`repos/${options.repo}/actions/runs/${run.id}`));
        state.runs[run.id] = run;
        if (run.status !== 'completed') continue;
      }
      state.jobs[run.id] = await fetchJobs(client, options.repo, run.id);
      sinceSave += 1;
      if (sinceSave >= CHECKPOINT_EVERY_RUNS) {
        saveCheckpoint(options.checkpoint, state);
        sinceSave = 0;
      }
    }
  } finally {
    saveCheckpoint(options.checkpoint, state);
    log(`used ${client.calls} API calls; checkpoint ${options.checkpoint}`);
  }
  return state;
}

// ---- report ----

const ms = (value) => (value ? Date.parse(value) : NaN);

function osOf(labels) {
  const label = (labels || []).find((item) => item !== 'self-hosted') || 'unknown';
  if (/windows/iu.test(label)) return { os: 'windows', label };
  if (/ubuntu|linux/iu.test(label)) return { os: 'ubuntu', label };
  if (/macos/iu.test(label)) return { os: 'macos', label };
  return { os: label, label };
}

function median(values) {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function addTo(map, key, fields) {
  const entry = map.get(key) || Object.fromEntries(Object.keys(fields).map((name) => [name, 0]));
  for (const [name, value] of Object.entries(fields)) entry[name] += value;
  map.set(key, entry);
}

function jobRecords(state) {
  const records = [];
  let carriedOver = 0;
  for (const [runId, jobs] of Object.entries(state.jobs)) {
    const run = state.runs[runId];
    if (!run) continue;
    const seen = new Set();
    for (const job of [...jobs].sort((a, b) => a.run_attempt - b.run_attempt)) {
      if (job.started_at && job.completed_at) {
        const key = `${job.name}|${job.started_at}|${job.completed_at}`;
        if (seen.has(key)) {
          carriedOver += 1;
          continue;
        }
        seen.add(key);
      }
      const created = ms(job.created_at);
      const started = ms(job.started_at);
      const completed = ms(job.completed_at);
      const runMs = completed - started;
      const ran = Boolean(job.runner_name) && job.status === 'completed' && job.conclusion !== 'skipped' && runMs >= 1000;
      records.push({ run, job, ...osOf(job.labels), created, started, completed, runMs, queueMs: started - created, ran });
    }
  }
  return { records, carriedOver };
}

function saturation(ran, options, now) {
  const start = options.sinceMs;
  const end = Math.min(options.untilMs, now);
  const minutes = Math.max(0, Math.ceil((end - start) / MINUTE_MS));
  const delta = new Int32Array(minutes + 1);
  // A job is busy at minute m when started <= m < completed (minute starts).
  const index = (time) => Math.min(minutes, Math.max(0, Math.ceil((time - start) / MINUTE_MS)));
  for (const record of ran) {
    const from = index(record.started);
    const to = index(record.completed);
    if (to > from) {
      delta[from] += 1;
      delta[to] -= 1;
    }
  }
  const byDay = new Map();
  let busy = 0;
  let saturated = 0;
  let idle = 0;
  let peak = 0;
  for (let minute = 0; minute < minutes; minute += 1) {
    busy += delta[minute];
    peak = Math.max(peak, busy);
    const day = new Date(start + minute * MINUTE_MS).toISOString().slice(0, 10);
    const isSaturated = busy >= options.saturationThreshold;
    saturated += isSaturated ? 1 : 0;
    idle += busy === 0 ? 1 : 0;
    addTo(byDay, day, { minutes: 1, saturated: isSaturated ? 1 : 0, idle: busy === 0 ? 1 : 0 });
  }
  const queuedByDay = new Map();
  for (const record of ran) {
    addTo(queuedByDay, `${new Date(record.created).toISOString().slice(0, 10)}|${record.os}`,
      { queuedHours: record.queueMs / 3.6e6 });
  }
  return {
    minutes,
    threshold: options.saturationThreshold,
    saturatedShare: minutes ? saturated / minutes : 0,
    idleShare: minutes ? idle / minutes : 0,
    peak,
    byDay: [...byDay].map(([day, value]) => ({ day, ...value, saturatedShare: value.saturated / value.minutes })),
    queuedHoursByDay: [...queuedByDay].map(([key, value]) => {
      const [day, osName] = key.split('|');
      return { day, os: osName, queuedHours: value.queuedHours };
    }).sort((a, b) => a.day.localeCompare(b.day) || a.os.localeCompare(b.os)),
  };
}

function fullRunCost(ran, state, options) {
  const byRun = new Map();
  for (const record of ran) {
    if (record.run.name !== options.fullWorkflow) continue;
    if (!['success', 'failure'].includes(record.run.conclusion)) continue;
    if (!byRun.has(record.run.id)) byRun.set(record.run.id, []);
    byRun.get(record.run.id).push(record);
  }
  const runs = [];
  for (const [runId, list] of byRun) {
    const windows = list.filter((record) => record.os === 'windows');
    if (windows.length < options.fullMinWindows) continue;
    const created = ms(state.runs[runId].created_at);
    runs.push({
      jobs: list.length,
      windowsJobs: windows.length,
      windowsMinutes: windows.reduce((sum, record) => sum + record.runMs, 0) / MINUTE_MS,
      ubuntuMinutes: list.filter((record) => record.os === 'ubuntu').reduce((sum, record) => sum + record.runMs, 0) / MINUTE_MS,
      wallMinutes: (Math.max(...list.map((record) => record.completed)) - created) / MINUTE_MS,
      maxWindowsQueueMinutes: Math.max(...windows.map((record) => record.queueMs)) / MINUTE_MS,
    });
  }
  const med = (field) => median(runs.map((run) => run[field]));
  return {
    workflow: options.fullWorkflow,
    minWindowsJobs: options.fullMinWindows,
    runs: runs.length,
    medianJobs: med('jobs'),
    medianWindowsJobs: med('windowsJobs'),
    medianWindowsMinutes: med('windowsMinutes'),
    medianUbuntuMinutes: med('ubuntuMinutes'),
    medianWallMinutes: med('wallMinutes'),
    minWallMinutes: runs.length ? Math.min(...runs.map((run) => run.wallMinutes)) : null,
    maxWallMinutes: runs.length ? Math.max(...runs.map((run) => run.wallMinutes)) : null,
    medianMaxWindowsQueueMinutes: med('maxWindowsQueueMinutes'),
  };
}

function summarize(state, options, now = Date.now()) {
  const days = (Math.min(options.untilMs, now) - options.sinceMs) / DAY_MS;
  const { records, carriedOver } = jobRecords(state);
  const ran = records.filter((record) => record.ran);
  const runs = Object.values(state.runs);

  const runsByWorkflow = new Map();
  for (const run of runs) {
    addTo(runsByWorkflow, run.name, {
      runs: 1,
      skipped: run.conclusion === 'skipped' ? 1 : 0,
      success: run.conclusion === 'success' ? 1 : 0,
      failure: run.conclusion === 'failure' ? 1 : 0,
      cancelled: run.conclusion === 'cancelled' ? 1 : 0,
      incomplete: run.status === 'completed' ? 0 : 1,
      reruns: run.run_attempt > 1 ? 1 : 0,
    });
  }
  const demand = new Map();
  const byConclusion = new Map();
  for (const record of ran) {
    const hours = record.runMs / 3.6e6;
    addTo(demand, `${record.run.name}|${record.label}`, { jobs: 1, runnerHours: hours });
    addTo(byConclusion, `${record.run.name}|${record.os}|${record.run.conclusion || record.run.status}`, { jobs: 1, runnerHours: hours });
  }
  const totalHours = ran.reduce((sum, record) => sum + record.runMs, 0) / 3.6e6;
  const timings = new Map();
  for (const record of ran) {
    const key = `${record.run.name}|${record.job.name}`;
    if (!timings.has(key)) timings.set(key, { queue: [], run: [] });
    timings.get(key).queue.push(record.queueMs / MINUTE_MS);
    timings.get(key).run.push(record.runMs / MINUTE_MS);
  }
  const split = (key) => key.split('|');
  return {
    repo: options.repo,
    since: new Date(options.sinceMs).toISOString(),
    until: new Date(Math.min(options.untilMs, now)).toISOString(),
    days,
    totals: {
      runs: runs.length,
      nonSkippedRuns: runs.filter((run) => run.conclusion !== 'skipped').length,
      incompleteRuns: runs.filter((run) => run.status !== 'completed').length,
      jobRecords: records.length,
      carriedOverCopies: carriedOver,
      jobsRan: ran.length,
      runnerHours: totalHours,
      runnerHoursPerDay: totalHours / days,
    },
    runsByWorkflow: [...runsByWorkflow].map(([workflow, value]) => ({ workflow, ...value }))
      .sort((a, b) => b.runs - a.runs),
    demand: [...demand].map(([key, value]) => {
      const [workflow, label] = split(key);
      return { workflow, label, ...value, jobsPerDay: value.jobs / days, runnerHoursPerDay: value.runnerHours / days, share: value.runnerHours / totalHours };
    }).sort((a, b) => b.runnerHours - a.runnerHours),
    byConclusion: [...byConclusion].map(([key, value]) => {
      const [workflow, osName, conclusion] = split(key);
      return { workflow, os: osName, conclusion, ...value, runnerHoursPerDay: value.runnerHours / days };
    }).sort((a, b) => b.runnerHours - a.runnerHours),
    timings: [...timings].map(([key, value]) => {
      const [workflow, job] = split(key);
      return { workflow, job, jobs: value.run.length, medianQueueMinutes: median(value.queue), medianRunMinutes: median(value.run) };
    }).sort((a, b) => a.workflow.localeCompare(b.workflow) || b.jobs - a.jobs || a.job.localeCompare(b.job)),
    saturation: saturation(ran, options, now),
    fullRun: fullRunCost(ran, state, options),
  };
}

function table(headers, rows) {
  const widths = headers.map((header, column) => Math.max(header.length, ...rows.map((row) => String(row[column]).length)));
  const line = (cells) => `| ${cells.map((cell, column) => String(cell).padEnd(widths[column])).join(' | ')} |`;
  return [line(headers), `| ${widths.map((width) => '-'.repeat(width)).join(' | ')} |`, ...rows.map(line)].join('\n');
}

function formatReport(report) {
  const n = (value, digits = 1) => (value === null || value === undefined ? '-' : Number(value).toFixed(digits));
  const pct = (value) => `${(value * 100).toFixed(1)}%`;
  const { totals, saturation: sat, fullRun } = report;
  return [
    `# CI throughput: ${report.repo}, ${report.since} to ${report.until} (${n(report.days, 2)} days)`,
    '',
    `${totals.runs} runs (${totals.nonSkippedRuns} not skipped, ${totals.incompleteRuns} still running), `
      + `${totals.jobRecords} job records (plus ${totals.carriedOverCopies} re-run carry-over copies dropped), ${totals.jobsRan} jobs ran; ${n(totals.runnerHours, 0)} runner-h `
      + `(${n(totals.runnerHoursPerDay, 0)}/day).`,
    '',
    '## Runs by workflow',
    table(['Workflow', 'Runs', 'Skipped', 'Success', 'Failure', 'Cancelled', 'Running', 'Re-run attempts'],
      report.runsByWorkflow.map((row) => [row.workflow, row.runs, row.skipped, row.success, row.failure, row.cancelled, row.incomplete, row.reruns])),
    '',
    '## Demand by workflow and runner label',
    table(['Workflow', 'Label', 'Jobs run', 'Jobs/day', 'Runner-h', 'Runner-h/day', 'Share'],
      report.demand.map((row) => [row.workflow, row.label, row.jobs, n(row.jobsPerDay, 0), n(row.runnerHours), n(row.runnerHoursPerDay), pct(row.share)])),
    '',
    '## Runner time by workflow, OS and run conclusion',
    table(['Workflow', 'OS', 'Run conclusion', 'Jobs run', 'Runner-h', 'Runner-h/day'],
      report.byConclusion.map((row) => [row.workflow, row.os, row.conclusion, row.jobs, n(row.runnerHours), n(row.runnerHoursPerDay)])),
    '',
    `## Saturation (busy jobs sampled each minute; this repository only)`,
    `${sat.minutes} minutes: at or above ${sat.threshold} busy jobs ${pct(sat.saturatedShare)}, idle ${pct(sat.idleShare)}, peak ${sat.peak}.`,
    table(['Day (UTC)', 'Minutes', 'Saturated', 'Idle'],
      sat.byDay.map((row) => [row.day, row.minutes, pct(row.saturatedShare), pct(row.idle / row.minutes)])),
    '',
    table(['Day created (UTC)', 'OS', 'Queued job-h'], sat.queuedHoursByDay.map((row) => [row.day, row.os, n(row.queuedHours, 0)])),
    '',
    `## Full ${fullRun.workflow} run cost (success or failure, at least ${fullRun.minWindowsJobs} Windows jobs)`,
    `${fullRun.runs} runs: median ${n(fullRun.medianJobs, 0)} jobs (${n(fullRun.medianWindowsJobs, 0)} Windows), `
      + `${n(fullRun.medianWindowsMinutes, 0)} Windows runner-min plus ${n(fullRun.medianUbuntuMinutes, 0)} Ubuntu, `
      + `${n(fullRun.medianWallMinutes, 0)} min median wall clock (range ${n(fullRun.minWallMinutes, 0)}-${n(fullRun.maxWallMinutes, 0)}), `
      + `median of the per-run maximum Windows queue ${n(fullRun.medianMaxWindowsQueueMinutes, 0)} min.`,
    '',
    '## Queue and run medians per job (minutes)',
    table(['Workflow', 'Job', 'Jobs', 'Queue', 'Run'],
      report.timings.map((row) => [row.workflow, row.job, row.jobs, n(row.medianQueueMinutes), n(row.medianRunMinutes)])),
    '',
  ].join('\n');
}

async function ghRateLimit() {
  const limit = await ghRequest('rate_limit');
  return limit.resources.core;
}

async function main(argv = process.argv.slice(2)) {
  if (process.env.GITHUB_ACTIONS === 'true') {
    throw new StopError('run this locally; inside a workflow it would take a runner slot itself');
  }
  const options = parseArgs(argv);
  const log = (message) => process.stderr.write(`${message}\n`);
  const state = options.offline
    ? loadCheckpoint(options.checkpoint, options)
    : await sweep({ options, request: ghRequest, rateLimit: ghRateLimit, log });
  const report = summarize(state, options);
  process.stdout.write(options.json ? `${JSON.stringify(report, null, 2)}\n` : formatReport(report));
}

if (require.main === module) {
  main().catch((error) => {
    process.stderr.write(`${error instanceof StopError ? 'stopped' : 'error'}: ${error.message}\n`);
    process.exitCode = error instanceof StopError ? 2 : 1;
  });
}

module.exports = {
  StopError,
  budgetedClient,
  formatReport,
  loadCheckpoint,
  parseArgs,
  resolveCheckpointPath,
  summarize,
  sweep,
};
