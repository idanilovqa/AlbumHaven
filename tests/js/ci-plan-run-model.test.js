'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const model = require('../../scripts/ci/plan-run-model.cjs');

// A functional suite of 18,000 s of work at a target: as many jobs as it takes, each predicted at the target.
function planAt(targetSeconds, { source = 'store', work = 18000 } = {}) {
  const count = Math.ceil(work / targetSeconds);
  return {
    times: { source },
    jobs: Array.from({ length: count }, (_, index) => ({
      id: `functional:functional-job-${index + 1}`, suite: 'functional', predicted: { usual: targetSeconds },
    })),
  };
}

test('the model is deterministic: the same plan gives the same prediction', () => {
  assert.deepEqual(model.predictRun(planAt(780)), model.predictRun(planAt(780)));
});

test('wave one holds the longest jobs on every unreserved slot; the later waves hold the rest by length', () => {
  const jobs = model.runJobs(planAt(780));
  const waves = model.wavesOf(jobs, 5);
  assert.equal(waves[0].length, model.MODEL.slots - model.MODEL.reservedSlots);
  assert.equal(waves[1].length, 5);
  assert.equal(waves.flat().length, jobs.length);
  const shortestFirst = Math.min(...waves[0].map((job) => job.minutes));
  assert.ok([...waves[1], ...waves[2]].every((job) => job.minutes <= shortestFirst));
  assert.ok(waves[2].every((job) => job.minutes <= Math.min(...waves[1].map((entry) => entry.minutes))));
});

test('a fallback plan is set to the reference machine by the fallback level; a store plan is not', () => {
  const [fromFallback] = model.runJobs(planAt(780, { source: 'fallback' }));
  const [fromStore] = model.runJobs(planAt(780));
  assert.equal(fromStore.minutes, 13);
  assert.equal(fromFallback.minutes, 13 * model.MODEL.fallbackLevel);
});

test('the rule takes the shortest whole-run p90 among the targets whose slowest functional job stays within 17.5 min', () => {
  assert.equal(model.MODEL.slowestFunctionalP90Seconds, 1050);
  const chosen = model.chooseFunctionalTarget((target) => planAt(target));
  const limit = model.MODEL.slowestFunctionalP90Seconds / 60;
  const within = chosen.candidates.filter((candidate) => candidate.slowestFunctionalP90Minutes <= limit);
  assert.ok(within.length > 0 && within.length < chosen.candidates.length, 'some targets pass the limit and some do not');
  const best = Math.min(...within.map((candidate) => candidate.p90Minutes));
  assert.equal(chosen.candidates.find((candidate) => candidate.targetSeconds === chosen.targetSeconds).p90Minutes, best);
  assert.equal(chosen.warning, null);
});

test('when no target keeps the slowest functional job within the limit, the rule takes the safest and warns', () => {
  // A case too long for any target: one job of 20 min whatever the target.
  const chosen = model.chooseFunctionalTarget((target) => ({
    times: { source: 'store' },
    jobs: [{ id: 'functional:functional-job-1', suite: 'functional', predicted: { usual: Math.max(target, 1200) } }],
  }));
  assert.match(chosen.warning, /^no functional target keeps the slowest functional job within 17\.5 min at p90; planning at /);
  const safest = Math.min(...chosen.candidates.map((candidate) => candidate.slowestFunctionalP90Minutes));
  assert.equal(chosen.candidates.find((candidate) => candidate.targetSeconds === chosen.targetSeconds).slowestFunctionalP90Minutes, safest);
});

test('a run\'s plan records the chosen target, every candidate, the waves and the prediction before the run', () => {
  const plan = require('../../scripts/ci/plan-ci.cjs').fallbackPlan();
  const { run } = plan;
  assert.ok(run.candidates.some((candidate) => candidate.targetSeconds === run.functionalTargetSeconds));
  assert.equal(run.waves.length, model.WAVES);
  const planned = plan.jobs.map((job) => job.id);
  assert.ok(planned.every((id) => run.waves.flat().includes(id)), 'every planned job is in a wave');
  assert.ok(run.medianMinutes > 0 && run.p90Minutes >= run.medianMinutes);
  assert.ok(plan.jobs.filter((job) => job.suite === 'functional').every((job) => job.predicted.usual <= run.functionalTargetSeconds
    || plan.warnings.some((warning) => warning.includes('runs alone in its lane'))));
});

test('the run summary sets the real end of the tests against the prediction and the replay with the run\'s machines', () => {
  const plan = { times: { source: 'store' }, jobs: planAt(780).jobs };
  plan.run = { ...model.predictRun(plan), testsEndMedianMinutes: 20, testsEndP90Minutes: 21 };
  const at = (minutes) => new Date(Date.parse('2026-12-23T04:00:00Z') + minutes * 60000).toISOString();
  const jobs = [
    { name: 'PR Review Scope', created_at: at(0), started_at: at(0.1), completed_at: at(0.6), conclusion: 'success' },
    { name: 'E2E: functional-job-1', created_at: at(1), started_at: at(1.1), completed_at: at(15), conclusion: 'success' },
    { name: 'Python Tests: 2/8', created_at: at(1), started_at: at(2), completed_at: at(21.5), conclusion: 'failure' },
    { name: 'Cloud Verification Gate', created_at: at(22), started_at: at(22), completed_at: at(23), conclusion: 'success' },
  ];
  const summary = model.formatRunAgainstModel(plan, jobs, [
    { job: 'functional:functional-job-1', cpu: 'AMD EPYC 9V45 96-Core Processor' },
  ]);
  assert.match(summary, /\| predicted before the run \(machines drawn\) \| 20\.0 \| 21\.0 \|/);
  assert.match(summary, /\| the plan's waves with this run's machines \(1 planned jobs' machines known\) \| \d+\.\d \| \d+\.\d \|/);
  assert.match(summary, /\| this run \| 21\.5 \| \|/);
});

test('the plan\'s shortest functional job measures one migrated-cluster restore after its lanes, and it never fails the job', () => {
  const { shortestFunctionalJob } = require('../../scripts/ci/plan-ci.cjs');
  const job = (name, seconds) => ({ suite: 'functional', name, predicted: { usual: seconds } });
  assert.equal(shortestFunctionalJob({ jobs: [job('functional-job-2', 600), job('functional-job-9', 300), job('functional-job-3', 300),
    { suite: 'performance', name: 'p', predicted: { usual: 1 } }] }), 'functional-job-3');
  const fs = require('node:fs');
  const path = require('node:path');
  const root = path.join(__dirname, '..', '..');
  const runner = fs.readFileSync(path.join(root, 'scripts', 'ci', 'run-functional-job.ps1'), 'utf8').replace(/\r\n/g, '\n');
  assert.match(runner, /\n    if \(\$MeasureRestore\) \{ Measure-MigratedClusterRestore \}\n/);
  const measure = runner.slice(runner.indexOf('function Measure-MigratedClusterRestore'), runner.indexOf('# A lane server listens'));
  assert.match(measure, /\} catch \{\n        \$result\.error = \$_\.Exception\.GetType\(\)\.Name\n        Write-Host "::warning::/);
  assert.match(measure, /'-SkipFixtureLoad'/);
  for (const step of ['basebackup', 'provision', 'archive', 'extract', 'restoredStart', 'ledger']) assert.match(measure, new RegExp(`& \\$timed '${step}'`));
  const workflow = fs.readFileSync(path.join(root, '.github', 'workflows', 'pr-gates.yml'), 'utf8');
  assert.match(workflow, /\$shortest = node scripts\/ci\/plan-ci\.cjs shortest-functional-job --plan /);
  assert.match(workflow, /-MeasureRestore:\(\$shortest -ceq '\$\{\{ matrix\.job\.name \}\}'\)/);
});
