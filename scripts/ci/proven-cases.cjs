#!/usr/bin/env node
'use strict';

// The functional cases of a heavy gate that one named PR Gates run has already proven on the same commit, and so
// need no second run. A case is proven only when all of this holds; anything missing, unreadable or unclear means it runs:
//   - the run is this repository's own pull_request run of pr-gates.yml, its head is the tested commit, and the merge
//     commit its jobs checked out has the tested commit's exact tree;
//   - the case's planned job succeeded in attempt 1 and in every later attempt. A lane checks more than its cases
//     (rows and media nobody owns, the restored state) and no result file records that, so a failed job proves nothing;
//   - attempt 1's own result files hold exactly one result of the case, and it passed;
//   - the case checks no time limit. A measured case always runs. (Neither PR Gates' functional lanes nor a heavy gate's
//     set PLAYWRIGHT_PERFORMANCE_CONTRACT, so both run a functional case under the `local` timing contract.)
// The identity of a case is its config, project, spec file and title (plan-functional-suite.cjs functionalUnit).
//
//   node scripts/ci/proven-cases.cjs --run <PR Gates run> --ref <tested commit> --gates search,edit-tags [--json <file>]
//     prints what each gate would take over and run, by name; it changes nothing. Reads GitHub through `gh`.

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const { SPLIT_GATES } = require('./heavy-gate-parts.cjs');
const { functionalUnit } = require('./plan-functional-suite.cjs');
const { zipEntries } = require('./playwright-blob-timings.cjs');
const { functionalCaseAreas } = require('./validate-functional-shards.cjs');

const WORKFLOW = '.github/workflows/pr-gates.yml';
const SPEC_ROOT = 'tests/e2e/specs';
const BUDGET_HELPER = 'tests/e2e/helpers/timingBudget.js';
// A statement's words for time: a clock, a duration in ms, a budget, or a moment (`shownAt`, `first.at`).
const TIME_WORDS = /\.now\(\)|[a-z\d]Ms\b|_MS\b|elapsed|budget|BUDGET|[a-z]At\b|\.at\b/;
const STATEMENT_LINES = 12;

// Whether the check at this line (from 1) sets an upper limit on a time: its whole statement is read.
function timeLimit(lines, line) {
  let first = line - 1;
  while (first > 0 && !/expect/.test(lines[first]) && line - 1 - first < STATEMENT_LINES) first -= 1;
  let last = line - 1;
  while (last < lines.length - 1 && !/;\s*$/.test(lines[last]) && last - line + 1 < STATEMENT_LINES) last += 1;
  const statement = lines.slice(first, last + 1).join(' ');
  return /\.toBeLessThan/.test(statement) && TIME_WORDS.test(statement);
}

// The case's own source: from its declaration up to the next one.
function declaration(lines, line) {
  const next = lines.findIndex((text, index) => index >= line && /^\s*test(?:\.\w+)*\(/.test(text));
  return lines.slice(line - 1, next < 0 ? undefined : next).join('\n');
}

// Why a passed case has to run all the same, or null: it checks a time limit, or a check of it cannot be read.
function timedReason(result, readSource) {
  const linesOf = (file) => {
    try {
      return readSource(file).split(/\r?\n/);
    } catch {
      return [];
    }
  };
  for (const { location: at, title } of [{ location: result.location }, ...result.checks]) {
    // A check Playwright could not place still names its matcher, unless the case gave it words of its own.
    if (!at && /^Expect "(?:not )?to(?!BeLessThan)\w+"/.test(title)) continue;
    const file = at && path.posix.join(SPEC_ROOT, at.file.replaceAll('\\', '/'));
    if (file === BUDGET_HELPER) return 'it checks a time limit';
    const lines = file ? linesOf(file) : [];
    if (!at?.line || at.line > lines.length) return 'the source of one of its checks cannot be read';
    if (timeLimit(lines, at.line) || (at === result.location && /budget/i.test(declaration(lines, at.line)))) return 'it checks a time limit';
  }
  return null;
}

// One Playwright invocation's results, from its blob report.
function readInvocation(buffer) {
  const report = [...zipEntries(buffer)].find(([name]) => name.endsWith('.jsonl'));
  if (!report) throw new Error('a result file holds no report');
  const invocation = { config: '', project: '', commit: '', runUrl: '', finished: false };
  const tests = new Map();
  const collect = (entries, file) => {
    for (const entry of entries || []) {
      if (entry.testId) tests.set(entry.testId, { file, title: entry.title, location: entry.location, checks: [], ends: [] });
      else collect(entry.entries, file);
    }
  };
  for (const line of report[1].toString('utf8').split('\n').filter((text) => text.trim())) {
    const { method, params } = JSON.parse(line);
    if (method === 'onConfigure') {
      invocation.config = path.posix.basename(params.config.configFile.replaceAll('\\', '/'));
      invocation.commit = params.config.metadata?.ci?.commitHash;
      invocation.runUrl = params.config.metadata?.ci?.buildHref;
    } else if (method === 'onProject') {
      invocation.project = params.project.name;
      for (const suite of params.project.suites || []) collect(suite.entries, suite.title);
    } else if (method === 'onStepBegin' && params.step.category === 'expect') {
      tests.get(params.testId).checks.push(params.step);
    } else if (method === 'onTestEnd') {
      tests.get(params.test.testId).ends.push(params.result.status);
    } else if (method === 'onEnd') {
      invocation.finished = params.result.status === 'passed';
    }
  }
  return { ...invocation, tests: [...tests.values()] };
}

function only(items, what) {
  if (items.length !== 1) throw new Error(`${items.length || 'no'} ${what}`);
  return items[0];
}

function checkRun(run, runId, tested) {
  const own = (repository) => repository?.full_name === tested.repository;
  if (run.id !== runId || !own(run.repository) || !own(run.head_repository)) throw new Error('it is not a run of this repository\'s own branch');
  if (run.path !== WORKFLOW || run.event !== 'pull_request') throw new Error(`it is not a pull request run of ${WORKFLOW}`);
  if (run.head_sha !== tested.sha) throw new Error(`it tested ${run.head_sha}, not ${tested.sha}`);
}

// Why a planned job proves nothing, or null.
function jobRefusal(executions) {
  if (!executions.some((job) => job.run_attempt === 1)) return 'has no attempt 1';
  const bad = executions.find((job) => job.status !== 'completed' || job.conclusion !== 'success');
  return bad ? `ended as ${bad.conclusion || bad.status} in attempt ${bad.run_attempt}` : null;
}

/**
 * What the run proves: `cases` maps a case's unit to its proof or to the reason it is none, and `error` says why the
 * whole run proves nothing. `api` reads GitHub: run(id), jobs(id) of every attempt, artifacts(id), archive(artifact)
 * and commit(sha). `tested` is the commit under test: { repository, sha, tree, readSource(file) }.
 */
function collectProof(api, runId, tested) {
  const cases = new Map();
  try {
    checkRun(api.run(runId), runId, tested);
    const jobs = api.jobs(runId);
    const artifacts = api.artifacts(runId).filter((artifact) => !artifact.expired);
    const archive = (name) => zipEntries(api.archive(only(artifacts.filter((artifact) => artifact.name === name), `artifact ${name}`)));
    const plan = JSON.parse(archive('ci-plan').get('ci-plan.json'));
    if (plan.runId !== String(runId)) throw new Error('its plan was made by another run');
    const merge = api.commit(plan.headSha);
    if (merge.tree.sha !== tested.tree || !merge.parents.some((parent) => parent.sha === tested.sha)) {
      throw new Error('its jobs checked out a tree that is not the tested commit\'s');
    }
    for (const job of plan.jobs.filter((entry) => entry.suite === 'functional')) {
      const refusal = jobRefusal(jobs.filter((execution) => execution.name === `E2E: ${job.name}`));
      for (const lane of job.lanes) {
        let invocations = [];
        let reason = refusal && `${job.name} ${refusal}`;
        if (!reason) {
          try {
            invocations = [...archive(`functional-blob-${lane.name}-1`).values()].map(readInvocation);
            if (invocations.some((entry) => !entry.finished || entry.commit !== plan.headSha || !entry.runUrl?.endsWith(`/actions/runs/${runId}`))) {
              throw new Error('they are unfinished or of another run');
            }
          } catch (error) {
            reason = `the results of ${lane.name} cannot be used: ${error.message}`;
          }
        }
        for (const planned of lane.invocations.flatMap((invocation) => invocation.cases)) {
          const results = invocations.flatMap((invocation) => invocation.tests.filter((entry) => functionalUnit({
            config: invocation.config, project: invocation.project, test: path.posix.join(SPEC_ROOT, entry.file.replaceAll('\\', '/')), case: entry.title,
          }) === functionalUnit(planned)));
          const ends = results.flatMap((result) => result.ends);
          const refused = reason
            || (ends.length === 0 && 'it has no result')
            || (ends.length > 1 && `it has ${ends.length} results`)
            || (ends[0] !== 'passed' && `it ${ends[0]}`)
            || timedReason(results[0], tested.readSource);
          cases.set(functionalUnit(planned), refused ? { reason: refused } : { job: job.name, lane: lane.name });
        }
      }
    }
  } catch (error) {
    return { runId, cases: new Map(), error: `run ${runId} proves nothing: ${error.message}` };
  }
  return { runId, cases, error: null };
}

/** A gate's cases as the proof splits them: `taken` over from the run, and the ones to `run`, each with its reason. */
function splitCases(cases, proof) {
  const split = { taken: [], run: [] };
  for (const unit of cases.map(functionalUnit)) {
    const found = proof.cases.get(unit);
    if (found?.job) split.taken.push({ unit, run: proof.runId, ...found });
    else split.run.push({ unit, reason: proof.error || found?.reason || `run ${proof.runId} has no result of it` });
  }
  return split;
}

// The registry's cases a split gate runs, by the suite or area it names.
function gateCases(gate, registry) {
  const [kind, name] = SPLIT_GATES[gate];
  return registry.cases.filter((owned) => (kind === '--suite' ? owned.suite === name : functionalCaseAreas(owned).includes(name)));
}

function githubApi(repository, gh = (args) => execFileSync('gh', args, { maxBuffer: 512 * 1024 * 1024 })) {
  const get = (endpoint) => JSON.parse(gh(['api', `repos/${repository}/${endpoint}`]));
  const pages = (endpoint, key) => JSON.parse(gh(['api', '--paginate', '--slurp', `repos/${repository}/${endpoint}`])).flatMap((page) => page[key]);
  return {
    run: (id) => get(`actions/runs/${id}`),
    jobs: (id) => pages(`actions/runs/${id}/jobs?filter=all&per_page=100`, 'jobs'),
    artifacts: (id) => pages(`actions/runs/${id}/artifacts?per_page=100`, 'artifacts'),
    commit: (sha) => get(`git/commits/${sha}`),
    archive: (artifact) => gh(['api', `repos/${repository}/actions/artifacts/${artifact.id}/zip`]),
  };
}

function main(argv = process.argv.slice(2)) {
  const argument = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : undefined);
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'ignore'] });
  const sha = git('rev-parse', '--verify', `${argument('--ref')}^{commit}`).trim();
  const sources = new Map();
  const readSource = (file) => {
    if (!sources.has(file)) sources.set(file, git('show', `${sha}:${file}`));
    return sources.get(file);
  };
  const repository = argument('--repository') || process.env.GITHUB_REPOSITORY;
  const proof = collectProof(githubApi(repository), Number(argument('--run')), {
    repository, sha, tree: git('rev-parse', `${sha}^{tree}`).trim(), readSource,
  });
  const registry = JSON.parse(readSource('tests/ci/functional-shards.json'));
  const gates = Object.fromEntries(argument('--gates').split(',').map((gate) => [gate, splitCases(gateCases(gate, registry), proof)]));
  for (const [gate, { taken, run }] of Object.entries(gates)) {
    process.stdout.write(`${gate}: ${taken.length} cases proven by run ${proof.runId}, ${run.length} to run\n`);
    for (const entry of taken) process.stdout.write(`  proven in ${entry.job}: ${entry.unit}\n`);
    for (const entry of run) process.stdout.write(`  runs (${entry.reason}): ${entry.unit}\n`);
  }
  if (argument('--json')) fs.writeFileSync(argument('--json'), `${JSON.stringify(gates, null, 2)}\n`, 'utf8');
  return 0;
}

module.exports = { collectProof, gateCases, splitCases, timeLimit };

if (require.main === module) process.exitCode = main();
