#!/usr/bin/env node
'use strict';

// What a run of Heavy Regression Gates takes over from the PR Gates run of the same commit (its proof_run input), and
// what is left for it to run. The workflow runs this script from its own trusted checkout; the tested ref is read as
// data, so a tested commit cannot choose what it skips. Whatever fails here takes nothing over: the gates run whole.
//
//   remainder --gates <json array> --run <PR Gates run> --ref <commit> --tested <checkout> --out <dir> --github-output <file>
//     waits for that run's jobs that hold the gates' cases and contract tests, then writes for each gate that takes
//     something over <dir>/<gate>/proof.json (every case or test by name, with its job or the reason it runs) and
//     <dir>/<gate>/ci-plan.json (the lanes of the cases left)
//   accept --proof <file> --versions <manifest> --out <file> --github-env <file>
//     in the bounded-interactions job: keeps the contract tests whose PR Gates job had this job's PostgreSQL and image
//   check --gate <gate> --run <PR Gates run> --ref <commit> --tested <checkout> --dir <dir> --checks <result> --lanes <result>
//     in a gate's verdict: each case was planned here or taken over, once, and the proof still holds
//
// Reads GitHub through `gh` (GH_TOKEN, GITHUB_REPOSITORY); its token needs to read Actions and contents, nothing more.

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const { SPLIT_GATES, laneMatrix, outputKey, planGate } = require('./heavy-gate-parts.cjs');
const { functionalUnit } = require('./plan-functional-suite.cjs');
const { checkRun, collectProof, gateCases, jobRefusal, openRun, splitCases } = require('./proven-cases.cjs');
const { PYTHON_JOB, collectContracts, sameMachine } = require('./proven-contracts.cjs');
const { zipEntries } = require('./playwright-blob-timings.cjs');

const CONTRACT_GATE = 'bounded-interactions';
// The gates that can take something over.
const PROOF_GATES = Object.freeze([...Object.keys(SPLIT_GATES), CONTRACT_GATE]);
const ARTIFACT = 'heavy-gate-remainder';
const CHECK_MINUTES = 5;
const WAIT_MINUTES = 45;

const functionalUnits = (plan) => plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.units);
const registryCases = (tested) => JSON.parse(tested.readSource('tests/ci/functional-shards.json'));

// Whether every job the gates need results from has ended in every attempt it has.
function jobsEnded({ jobs, plan, units, contracts }) {
  const ended = (name) => {
    const executions = jobs.filter((job) => job.name === name);
    return executions.length > 0 && executions.every((job) => job.status === 'completed');
  };
  const python = jobs.find((job) => PYTHON_JOB.test(job.name))?.name.split('/')[1];
  if (contracts && !(python && Array.from({ length: Number(python) }, (_, index) => `Python Tests: ${index + 1}/${python}`).every(ended))) return false;
  return plan.jobs.filter((job) => job.suite === 'functional' && job.units.some((unit) => units.includes(unit))).every((job) => ended(`E2E: ${job.name}`));
}

/** Waits until the run's jobs that matter ended. It gives up at once on a run that can prove nothing any more. */
function awaitRun({ api, runId, tested, units, contracts, sleep, log }) {
  for (let waited = 0; ; waited += CHECK_MINUTES) {
    try {
      const run = api.run(runId);
      checkRun(run, runId, tested);
      if (run.status === 'completed') return;
      const plan = api.plan(runId);
      if (plan && jobsEnded({ jobs: api.jobs(runId), plan, units, contracts })) return;
    } catch (error) {
      log(`Not waiting for run ${runId}: ${error.message}`);
      return;
    }
    if (waited >= WAIT_MINUTES) {
      log(`Run ${runId} still had jobs to finish after ${WAIT_MINUTES} minutes; what they hold runs here.`);
      return;
    }
    log(`Run ${runId} still has jobs to finish; asking again in ${CHECK_MINUTES} minutes.`);
    sleep(CHECK_MINUTES);
  }
}

const takenLine = (entry) => `  taken over from ${entry.job}: ${entry.unit}`;

/** Writes each gate's proof and the plan of what is left; returns the outputs that replace the plan job's matrices. */
function remainder({ gates, tested, proof, contracts, out, log, plan = (gate, file, titles) => planGate(gate, file, titles.flatMap((title) => ['--case', title])) }) {
  const outputs = {};
  const write = (gate, content) => {
    fs.mkdirSync(path.join(out, gate), { recursive: true });
    fs.writeFileSync(path.join(out, gate, 'proof.json'), `${JSON.stringify(content, null, 2)}\n`, 'utf8');
  };
  for (const gate of gates.filter((name) => Object.hasOwn(SPLIT_GATES, name))) {
    const cases = gateCases(gate, registryCases(tested));
    const { taken, run: left } = splitCases(cases, proof);
    log(`${gate}: ${taken.length} of ${cases.length} functional cases taken over from PR Gates run ${proof.runId}, ${left.length} to run`);
    for (const entry of taken) log(takenLine(entry));
    for (const entry of left) log(`  runs here (${entry.reason}): ${entry.unit}`);
    if (!taken.length) continue;
    let lanes = [];
    if (left.length) {
      const units = left.map((entry) => entry.unit);
      const file = path.join(out, gate, 'ci-plan.json');
      try {
        const planned = plan(gate, file, cases.filter((owned) => units.includes(functionalUnit(owned))).map((owned) => owned.case));
        const held = functionalUnits(JSON.parse(fs.readFileSync(file, 'utf8')));
        if (JSON.stringify([...held].sort()) !== JSON.stringify([...units].sort())) throw new Error('its plan does not hold exactly the cases left');
        lanes = laneMatrix(gate, planned).map((lane) => ({ ...lane, plan: ARTIFACT }));
      } catch (error) {
        log(`::warning::${gate}: nothing is taken over, the whole gate runs: ${error.message}`);
        continue;
      }
    } else {
      log(`${gate}: every one of its ${cases.length} functional cases is taken over; this run plans no lane for it`);
    }
    write(gate, { gate, run: proof.runId, taken, left });
    outputs[outputKey(gate)] = lanes;
  }
  if (gates.includes(CONTRACT_GATE)) {
    log(`${CONTRACT_GATE}: ${contracts.tests.length} of ${contracts.tests.length + contracts.run.length} Python contract tests proven by PR Gates run ${contracts.runId}`
      + `${contracts.error ? ` (${contracts.error})` : ''}`);
    for (const reason of contracts.unusable) log(`  proves nothing: ${reason}`);
    for (const { test, reason } of contracts.run) log(`  runs here (${reason}): ${test}`);
    if (contracts.tests.length) {
      write(CONTRACT_GATE, contracts);
      outputs.bounded = true;
    }
  }
  return outputs;
}

function accept({ proof, versions, out, env, log }) {
  const manifest = fs.existsSync(versions) ? JSON.parse(fs.readFileSync(versions, 'utf8')) : null;
  const { runId, tests, files, evidence, run: left, versions: machines } = sameMachine(JSON.parse(fs.readFileSync(proof, 'utf8')), manifest);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, `${JSON.stringify({ run: runId, tests, files, evidence, left, machines }, null, 2)}\n`, 'utf8');
  log(`${tests.length} Python contract tests taken over from PR Gates run ${runId}, ${left.length} run here`);
  for (const { test, jobs } of tests) log(`  taken over from ${jobs.join(' and ')}: ${test}`);
  for (const { test, reason } of left) log(`  runs here (${reason}): ${test}`);
  if (tests.length) fs.appendFileSync(env, `BOUNDED_INTERACTION_TAKEN_OVER=${path.resolve(out)}\n`, 'utf8');
}

/** Why a gate that took cases over did not pass; its lanes' own exactly-once proof is heavy-gate-parts.cjs verdict. */
function check({ gate, directory, tested, checks, lanes, log, open }) {
  const read = (file) => JSON.parse(fs.readFileSync(path.join(directory, gate, file), 'utf8'));
  const { run, taken } = read('proof.json');
  const planned = fs.existsSync(path.join(directory, gate, 'ci-plan.json')) ? functionalUnits(read('ci-plan.json')) : [];
  const cases = gateCases(gate, registryCases(tested)).map(functionalUnit);
  const units = taken.map((entry) => entry.unit);
  const errors = [];
  if (checks !== 'success') errors.push(`its checks job ended as ${checks}, not success`);
  const wanted = planned.length ? 'success' : 'skipped';
  if (lanes !== wanted) errors.push(`its lanes ended as ${lanes}, not ${wanted}`);
  for (const unit of cases) {
    const times = [...planned, ...units].filter((entry) => entry === unit).length;
    if (times === 0) errors.push(`${unit} was neither planned nor taken over`);
    if (times > 1) errors.push(`${unit} was ${planned.includes(unit) && units.includes(unit) ? 'planned and taken over' : `named ${times} times`}`);
  }
  for (const unit of [...planned, ...units].filter((entry) => !cases.includes(entry))) errors.push(`${unit} is not a case of this gate`);
  try {
    const { jobs } = open(run);
    for (const name of new Set(taken.map((entry) => entry.job))) {
      const refusal = jobRefusal(jobs.filter((job) => job.name === `E2E: ${name}`));
      if (refusal) errors.push(`${name} ${refusal}, so its cases are not proven any more`);
    }
  } catch (error) {
    errors.push(`PR Gates run ${run} proves nothing any more: ${error.message}`);
  }
  if (!errors.length) {
    log(planned.length
      ? `${gate}: ${planned.length} of its ${cases.length} functional cases ran here and ${taken.length} ${taken.length === 1 ? 'was' : 'were'} taken over from PR Gates run ${run}.`
      : `${gate}: this run ran none of its ${cases.length} functional cases: every one was taken over from PR Gates run ${run}. Its other stages and measured targets ran here.`);
    for (const entry of taken) log(takenLine(entry));
  }
  return errors;
}

function githubApi(repository, gh = (args) => execFileSync('gh', args, { maxBuffer: 512 * 1024 * 1024 })) {
  // One failed answer of GitHub is asked for once more.
  const ask = (args) => {
    try {
      return gh(args);
    } catch {
      return gh(args);
    }
  };
  const get = (endpoint) => JSON.parse(ask(['api', `repos/${repository}/${endpoint}`]));
  const pages = (endpoint, key) => JSON.parse(ask(['api', '--paginate', '--slurp', `repos/${repository}/${endpoint}`])).flatMap((page) => page[key]);
  const api = {
    run: (id) => get(`actions/runs/${id}`),
    jobs: (id) => pages(`actions/runs/${id}/jobs?filter=all&per_page=100`, 'jobs'),
    artifacts: (id) => pages(`actions/runs/${id}/artifacts?per_page=100`, 'artifacts'),
    commit: (sha) => get(`git/commits/${sha}`),
    archive: (artifact) => ask(['api', `repos/${repository}/actions/artifacts/${artifact.id}/zip`]),
  };
  let plan;
  // The run's plan as soon as it is published; it never changes after.
  api.plan = (id) => {
    const artifact = plan ? null : get(`actions/runs/${id}/artifacts?name=ci-plan`).artifacts[0];
    if (artifact) plan = JSON.parse(zipEntries(api.archive(artifact)).get('ci-plan.json'));
    return plan;
  };
  return api;
}

// The tested ref's checkout, read as data.
function testedCheckout(directory, ref) {
  const git = (...args) => execFileSync('git', ['-C', directory, ...args], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'ignore'] });
  const sha = git('rev-parse', 'HEAD').trim();
  if (sha !== ref) throw new Error(`the checkout holds ${sha}, not ${ref}`);
  const sources = new Map();
  return {
    repository: process.env.GITHUB_REPOSITORY,
    sha,
    tree: git('rev-parse', 'HEAD^{tree}').trim(),
    readSource: (file) => {
      if (!sources.has(file)) sources.set(file, git('show', `HEAD:${file}`));
      return sources.get(file);
    },
    clockReads: (tests) => JSON.parse(execFileSync(process.env.PYTHON || 'python', ['-I', path.join(__dirname, 'python_clock_reads.py'), directory],
      { encoding: 'utf8', input: JSON.stringify(tests), maxBuffer: 64 * 1024 * 1024 })),
  };
}

function main(argv = process.argv.slice(2)) {
  const [command, ...rest] = argv;
  const argument = (name) => (rest.includes(name) ? rest[rest.indexOf(name) + 1] : undefined);
  const lines = [];
  const log = (line) => { lines.push(line); process.stdout.write(`${line}\n`); };
  const summarize = () => {
    // The lines without a name in them; the job log and the stored proof name every case.
    const counts = lines.filter((line) => !/^ |^::/.test(line));
    if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${counts.map((line) => `- ${line}`).join('\n')}\n`, 'utf8');
  };
  if (command === 'accept') {
    accept({ proof: argument('--proof'), versions: argument('--versions'), out: argument('--out'), env: argument('--github-env'), log });
    summarize();
    return 0;
  }
  const runId = Number(argument('--run'));
  const api = githubApi(process.env.GITHUB_REPOSITORY);
  const tested = testedCheckout(argument('--tested'), argument('--ref'));
  if (command === 'remainder') {
    const gates = JSON.parse(argument('--gates')).filter((gate) => PROOF_GATES.includes(gate));
    const split = gates.filter((gate) => Object.hasOwn(SPLIT_GATES, gate));
    const units = split.flatMap((gate) => gateCases(gate, registryCases(tested))).map(functionalUnit);
    const contracts = gates.includes(CONTRACT_GATE);
    awaitRun({ api, runId, tested, units, contracts, log, sleep: (minutes) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, minutes * 60_000) });
    const outputs = remainder({
      gates, tested, out: argument('--out'), log,
      proof: split.length ? collectProof(api, runId, tested) : null,
      contracts: contracts ? collectContracts(api, runId, tested) : null,
    });
    fs.appendFileSync(argument('--github-output'), Object.entries(outputs).map(([key, value]) => `${key}=${JSON.stringify(value)}\n`).join(''), 'utf8');
    summarize();
    return 0;
  }
  if (command === 'check') {
    const gate = argument('--gate');
    const errors = check({ gate, directory: argument('--dir'), tested, checks: argument('--checks'), lanes: argument('--lanes'), log,
      open: (id) => {
        if (id !== runId) throw new Error(`the proof names run ${id}, not ${runId}`);
        return openRun(api, id, tested);
      } });
    for (const error of errors) process.stderr.write(`::error::${gate}: ${error}\n`);
    if (errors.length) process.stderr.write('Dispatch the gate again with --no-proof to run every case.\n');
    summarize();
    return errors.length ? 1 : 0;
  }
  throw new Error(`Unknown command: ${command}`);
}

module.exports = { ARTIFACT, CHECK_MINUTES, PROOF_GATES, WAIT_MINUTES, accept, awaitRun, check, githubApi, remainder };

if (require.main === module) process.exitCode = main();
