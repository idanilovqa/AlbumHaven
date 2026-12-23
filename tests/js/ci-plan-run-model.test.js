'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const model = require('../../scripts/ci/plan-run-model.cjs');
const ciWaves = require('../../scripts/ci/ci-waves.cjs');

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

// The waves of tests/ci/ci-waves.json: every definition in its own wave; a split one's units, longest first, in wave one
// while it has a free slot, the rest in its copy's wave.
function withPerformance(plan, count = 8) {
  return {
    ...plan,
    jobs: [...plan.jobs, ...Array.from({ length: count }, (_, index) => ({
      id: `performance:p${index + 1}`, suite: 'performance', shard: `p${index + 1}`, predicted: { usual: 900 - index * 60 },
    }))],
  };
}

test('each job starts in its definition\'s wave; a split job fills wave one longest first, then its copy\'s wave', () => {
  const jobs = model.runJobs(withPerformance(planAt(780)));
  const waves = model.wavesOf(jobs);
  assert.equal(waves.flat().length, jobs.length);
  for (const [index, wave] of waves.entries()) {
    for (const job of wave) {
      const own = ciWaves.WAVES.split[job.definition];
      const expected = own ? [own.wave, own.copyWave] : [ciWaves.DEFINITION_WAVES[job.definition]];
      assert.ok(expected.includes(index + 1), `${job.id} in wave ${index + 1}`);
      if (own) assert.equal(job.runsIn, index + 1 === own.wave ? job.definition : own.copy, job.id);
    }
  }
  // 24 functional, two Android build and one image job leave nine of wave one's 36 slots to the 13 split units.
  assert.equal(waves[0].length, model.FIRST_WAVE);
  const split = (wave) => wave.filter((job) => ciWaves.WAVES.split[job.definition]);
  assert.equal(split(waves[0]).length, model.FIRST_WAVE - 27);
  const shortestFirst = Math.min(...split(waves[0]).map((job) => job.minutes));
  assert.ok([...split(waves[1]), ...split(waves[2])].every((job) => job.minutes <= shortestFirst));
  // Each unit is in exactly one list of its job, an instrumentation leg in the order of android-connected-jobs.json.
  const lists = model.splitLists(waves);
  assert.deepEqual([...lists.e2e_performance_ci, ...lists.e2e_performance_ci_wave3].sort(), jobs.filter((job) => job.suite === 'performance').map((job) => job.unit).sort());
  const legs = ciWaves.unitsOf('test_android_instrumentation').map((leg) => leg.job);
  const instrumentation = [...lists.test_android_instrumentation, ...lists.test_android_instrumentation_wave2];
  assert.deepEqual([...instrumentation].sort(), [...legs].sort());
  for (const definition of ciWaves.definitionsOf('test_android_instrumentation')) {
    assert.deepEqual(lists[definition], legs.filter((leg) => lists[definition].includes(leg)));
  }
  // With room for all of them, every split unit runs in wave one and the copies have nothing.
  const roomy = model.splitLists(model.wavesOf(model.runJobs(withPerformance(planAt(1800), 2))));
  assert.deepEqual([roomy.e2e_performance_ci_wave3, roomy.test_android_instrumentation_wave2], [[], []]);
});

// The review_scope outputs of the lists (plan-ci.cjs wave-lists): the plan decides them, the performance list keeps only
// the shards the run still runs, an instrumentation leg goes as the matrix takes it, and without the plan's lists every
// unit runs in its original's wave.
test('the wave lists the jobs read come from the plan alone, and an empty one stays an empty list', () => {
  const { waveListOutputs } = require('../../scripts/ci/plan-ci.cjs');
  const legs = ciWaves.unitsOf('test_android_instrumentation');
  const plan = { run: { lists: {
    e2e_performance_ci: ['p1', 'p2'], e2e_performance_ci_wave3: ['p3'],
    test_android_instrumentation: [legs[1].job], test_android_instrumentation_wave2: legs.filter((_, index) => index !== 1).map((leg) => leg.job),
  } } };
  const outputs = waveListOutputs(plan, { performanceRun: ['p1', 'p3'] });
  assert.deepEqual(Object.fromEntries(Object.entries(outputs).map(([key, value]) => [key, JSON.parse(value)])), {
    e2e_performance_ci_wave1_json: ['p1'], e2e_performance_ci_wave3_json: ['p3'],
    test_android_instrumentation_wave1_json: [legs[1]], test_android_instrumentation_wave2_json: legs.filter((_, index) => index !== 1),
  });
  assert.equal(waveListOutputs(plan, { performanceRun: ['p1', 'p2'] }).e2e_performance_ci_wave3_json, '[]');
  // Without the plan's lists, or with the copies turned off (CI_WAVE_COPIES=off), the originals run everything.
  const off = waveListOutputs(plan, { performanceRun: ['p1', 'p2', 'p3'], copies: 'off' });
  assert.deepEqual([off.e2e_performance_ci_wave1_json, off.e2e_performance_ci_wave3_json, off.test_android_instrumentation_wave2_json],
    ['["p1","p2","p3"]', '[]', '[]']);
  assert.throws(() => waveListOutputs(plan, { performanceRun: [], copies: 'no' }), /CI_WAVE_COPIES must be empty or off, not no/);
  for (const without of [null, { jobs: [] }]) {
    assert.deepEqual(waveListOutputs(without, { performanceRun: ['p1'] }), {
      e2e_performance_ci_wave1_json: '["p1"]', e2e_performance_ci_wave3_json: '[]',
      test_android_instrumentation_wave1_json: JSON.stringify(legs), test_android_instrumentation_wave2_json: '[]',
    });
  }
});

test('review_scope writes the lists even when the run made no plan', () => {
  const { execFileSync } = require('node:child_process');
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'wave-lists-'));
  const output = path.join(folder, 'github-output');
  execFileSync(process.execPath, [path.join(__dirname, '..', '..', 'scripts', 'ci', 'plan-ci.cjs'), 'wave-lists',
    '--plan', path.join(folder, 'missing.json'), '--performance-run', '["scan-library"]', '--github-output', output]);
  const lines = fs.readFileSync(output, 'utf8').trim().split('\n');
  const split = Object.keys(ciWaves.WAVES.split).flatMap(ciWaves.definitionsOf);
  assert.deepEqual(lines.map((line) => line.split('=')[0]).sort(), split.map(ciWaves.listOutput).sort());
  assert.ok(lines.includes('e2e_performance_ci_wave1_json=["scan-library"]') && lines.includes('e2e_performance_ci_wave3_json=[]'));
  fs.rmSync(folder, { recursive: true, force: true });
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

// Run 51303958530: with the times of 51282626774 the functional suite needed more than 60 shared lanes at 10 min, and
// that one candidate stopped the whole plan. A target that cannot be planned is now named, never chosen.
test('a functional target that cannot be planned is skipped and named; with none plannable the plan fails', () => {
  const chosen = model.chooseFunctionalTarget((target) => (target === 600 ? null : planAt(target)));
  assert.deepEqual(chosen.candidates.find((candidate) => candidate.targetSeconds === 600), { targetSeconds: 600, unplannable: true });
  assert.notEqual(chosen.targetSeconds, 600);
  assert.equal(chosen.candidates.length, (1080 - 600) / 60 + 1, 'every target stays a candidate row');
  assert.throws(() => model.chooseFunctionalTarget(() => null), /^Error: functional cannot be planned at any target from 10 to 18 min$/);

  const { planFunctional, readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
  const ciTimes = require('../../scripts/ci/ci-times.cjs');
  const registry = readRegistry();
  // Shorter than one job's setup: no lane fits, so far more than 60 would be needed.
  assert.throws(() => planFunctional({ cases: registry.cases, store: ciTimes.readStore(null).store, registry,
    limits: { ...ciTimes.JOB_LIMITS, targetSeconds: 120 } }), (error) => error.code === 'FUNCTIONAL_LANES_EXCEEDED');

  const ci = require('../../scripts/ci/plan-ci.cjs');
  const plan = ci.fallbackPlan();
  plan.run.candidates.unshift({ targetSeconds: 540, unplannable: true });
  assert.match(ci.formatSummary(plan), /\n\| 9 \| cannot be planned in 60 lanes of one kind \| \| \| \|\n/);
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
  assert.deepEqual(Object.keys(run.lists).sort(), Object.keys(ciWaves.DEFINITION_WAVES).filter((definition) => ciWaves.WAVES.split[ciWaves.originalOf(definition)]).sort());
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
  assert.match(summary, /\| the plan's waves with this run's machines \(1 planned jobs' machines known\), 38 slots \| \d+\.\d \| \d+\.\d \|/);
  assert.match(summary, /\| this run \| 21\.5 \| \|/);
});

// The account's 40 slots are shared with other runs: the slots this run held while one of its
// jobs waited are measured from its jobs, and the summary replays the plan's waves with them as well as with 38.
test('the run summary says how many slots other runs took and replays the waves with the slots this run had', () => {
  const at = (minutes) => new Date(Date.parse('2026-12-23T04:00:00Z') + minutes * 60000).toISOString();
  const running = (count, from, to) => Array.from({ length: count }, (_, index) => ({
    name: `E2E: functional-job-${index + 1}`, created_at: at(from), started_at: at(from), completed_at: at(to), conclusion: 'success' }));
  // 30 jobs run from 1 to 12 min; one waits from 3 to 12 (the account was full with 30 of this run's), then starts.
  const waited = { name: 'Python Tests: 1/8', created_at: at(3), started_at: at(12), completed_at: at(20), conclusion: 'success' };
  const skipped = { name: 'Android Instrumentation ()', created_at: at(3), started_at: at(3), completed_at: at(3), conclusion: 'skipped' };
  assert.deepEqual(model.heldSlots([...running(30, 1, 12), waited, skipped]), { held: 30, waitedMinutes: 9 });
  // When no job waited, nothing was taken from it.
  assert.deepEqual(model.heldSlots(running(30, 1, 12)), { held: null, waitedMinutes: 0 });
  // The time-weighted median: 30 held for 6 of the 9 waiting minutes, 20 for 3.
  const fewer = [...running(20, 1, 12), ...running(10, 1, 9).map((job, index) => ({ ...job, name: `E2E: functional-job-${index + 21}` })), waited];
  assert.equal(model.heldSlots(fewer).held, 30);

  const plan = { times: { source: 'store' }, jobs: planAt(780).jobs };
  plan.run = { ...model.predictRun(plan), testsEndMedianMinutes: 20, testsEndP90Minutes: 21 };
  const summary = model.formatRunAgainstModel(plan, [...running(30, 1, 12), waited], []);
  assert.match(summary, /While its jobs waited \(9\.0 min\), this run held 30 of the account's 40 slots: other runs took 10, where the model leaves them 2\./);
  const rows = (label) => summary.match(new RegExp(`\\| ${label} \\| (\\d+\\.\\d) \\| (\\d+\\.\\d) \\|`)).slice(1).map(Number);
  const full = rows("the plan's waves with this run's machines \\(0 planned jobs' machines known\\), 38 slots");
  const held = rows("the plan's waves with this run's machines and the 30 slots it held");
  assert.ok(held[0] >= full[0] && held[1] >= full[1], `${held} against ${full}`);
  assert.doesNotMatch(model.formatRunAgainstModel(plan, running(30, 1, 12), []), /slots it held/);
  assert.match(model.formatRunAgainstModel(plan, running(30, 1, 12), []), /No job of this run waited for a slot\./);
});

