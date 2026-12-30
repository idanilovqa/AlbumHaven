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
  // The fixed jobs of wave one take their slots first; the split units, longest first, fill the rest of its 36.
  assert.equal(waves[0].length, model.FIRST_WAVE);
  const split = (wave) => wave.filter((job) => ciWaves.WAVES.split[job.definition]);
  const fixedFirst = jobs.filter((job) => !ciWaves.WAVES.split[job.definition] && ciWaves.DEFINITION_WAVES[job.definition] === 1);
  assert.ok(fixedFirst.length > 0 && fixedFirst.every((job) => waves[0].includes(job)));
  assert.equal(split(waves[0]).length, model.FIRST_WAVE - fixedFirst.length);
  const shortestFirst = Math.min(...split(waves[0]).map((job) => job.minutes));
  assert.ok([...split(waves[1]), ...split(waves[2])].every((job) => job.minutes <= shortestFirst));
  // Python, functional, phone and Android unit jobs are split too: their units go by time like the others'.
  assert.deepEqual(Object.keys(ciWaves.WAVES.split).sort(), ['e2e_functional', 'e2e_mobile', 'e2e_performance_ci',
    'test_android', 'test_android_instrumentation', 'test_python']);
  // Each unit is in exactly one list of its job; units this file or another lists keep that list's order.
  const lists = model.splitLists(waves);
  for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
    const own = jobs.filter((job) => job.definition === original).map((job) => String(job.unit)).sort();
    // This plan has no phone jobs; every other split definition has units.
    assert.ok(own.length > 0 || original === 'e2e_mobile', original);
    assert.deepEqual([...lists[original], ...lists[copy]].map(String).sort(), own, original);
    const order = ciWaves.unitsOf(original)?.map(ciWaves.unitName);
    for (const definition of order ? [original, copy] : []) {
      assert.deepEqual(lists[definition], order.filter((unit) => lists[definition].includes(unit)), definition);
    }
  }
  // With room for all of them, every split unit runs in wave one and the copies have nothing.
  const roomy = model.splitLists(model.wavesOf(model.runJobs(withPerformance(planAt(5400), 2))));
  assert.deepEqual(ciWaves.copies().map((copy) => roomy[copy]), ciWaves.copies().map(() => []));
});

// The run model names the unit each unplanned split job runs, so the planner can place it: a Python shard by its
// number, an Android unit leg by its leg, each exactly once.
test('every unplanned job of a split definition names its unit, and each unit has one job', () => {
  const unplanned = Object.values(require('../../tests/ci/ci-run-model.json').unplannedJobs);
  for (const original of Object.keys(ciWaves.WAVES.split).filter((definition) => ciWaves.unitsOf(definition))) {
    const named = unplanned.filter((job) => job.definition === original).map((job) => job.unit);
    assert.deepEqual([...named].sort(), ciWaves.unitsOf(original).map(ciWaves.unitName).sort(), original);
  }
});

// An unplanned job is placed by its slowest sample: a long job started in a later wave ends the run late, a short one
// started early costs a slot for a while. The samples are kept by hand, so the last recorded run checks them: a job
// that took far longer there than the model's slowest sample (over a minute and over a fifth) fails here by name.
test('no unplanned job is placed by minutes far below the last recorded run', () => {
  const { unplannedJobs, lastRecordedRun } = require('../../tests/ci/ci-run-model.json');
  assert.deepEqual(Object.keys(lastRecordedRun.minutes).sort(), Object.keys(unplannedJobs).sort());
  const placed = Object.fromEntries(model.runJobs(planAt(780)).filter((job) => !job.planned).map((job) => [job.id, job.minutes]));
  const stale = Object.entries(lastRecordedRun.minutes)
    .filter(([id, recorded]) => recorded - placed[id] > Math.max(1, recorded / 5))
    .map(([id, recorded]) => `${id}: placed by ${placed[id]} min, run ${lastRecordedRun.run} took ${recorded}`);
  assert.deepEqual(stale, []);
  for (const [id, { minutes }] of Object.entries(unplannedJobs)) assert.equal(placed[id], Math.max(...minutes), id);
});

// The measured source: the CI Times store's job minutes (ci-times.cjs mergeJobMinutes), which every run's job list
// keeps current. The checked-in minutes above are only the fallback for a job the store has no sample of.
test('an unplanned job is placed by the store\'s measured minutes when the store has them, else by the checked-in ones', () => {
  const { unplannedJobs } = require('../../tests/ci/ci-run-model.json');
  const plan = { ...planAt(780), times: { source: 'store', jobMinutes: { 'Python Tests: 1/14': [21.5, 19], 'Python Tests: 2/14': [3.1] } } };
  const placed = Object.fromEntries(model.runJobs(plan).filter((job) => !job.planned).map((job) => [job.id, job]));
  assert.equal(placed['Python Tests: 1/14'].minutes, 21.5);
  assert.deepEqual(placed['Python Tests: 1/14'].samples, [21.5, 19]);
  assert.equal(placed['Python Tests: 2/14'].minutes, 3.1);
  assert.equal(placed['Python Tests: 3/14'].minutes, Math.max(...unplannedJobs['Python Tests: 3/14'].minutes));
  // A job the model does not name is not added, and the prediction names how many jobs each source placed.
  const predicted = model.predictRun({ ...plan, times: { ...plan.times, jobMinutes: { ...plan.times.jobMinutes, 'Some Other Job': [99] } } });
  assert.deepEqual(predicted.unplannedPlacedBy, { store: 2, fallback: Object.keys(unplannedJobs).length - 2 });
  assert.equal(model.predictRun(planAt(780)).unplannedPlacedBy.store, 0);
  // The slowest job measured long is in wave one, whatever the checked-in minutes say.
  assert.ok(predicted.waves[0].includes('Python Tests: 1/14'));
});

test('the CI Times job hands the merge this run\'s job list and, on main, the reused run\'s', () => {
  const workflow = readPrGates();
  const merge = workflow.slice(workflow.indexOf('- name: Merge the measured times'), workflow.indexOf('- name: Save the measured times'));
  assert.match(merge, /--run-jobs "\$RUNNER_TEMP\/ci-run-jobs\.jsonl"/);
  assert.match(merge, /--reused-run-jobs "\$RUNNER_TEMP\/ci-reused-run-jobs\.jsonl"/);
  assert.match(merge, /--claimed-run "\$CLAIMED_RUN"/);
  assert.match(merge, /CLAIMED_RUN: \$\{\{ steps\.reused\.outputs\.claimed_run \}\}/);
  const list = workflow.slice(workflow.indexOf("- name: List the reused run's jobs"), workflow.indexOf('- name: Merge the measured times'));
  assert.match(list, /if: \$\{\{ steps\.reused\.outputs\.claimed_run != '' \}\}/);
  assert.match(list, /continue-on-error: true/);
  assert.match(list, /actions\/runs\/\$CLAIMED_RUN\/jobs\?per_page=100"\s+--jq '\.jobs\[\] \| \{name, created_at, started_at, completed_at, conclusion\}' > "\$RUNNER_TEMP\/ci-reused-run-jobs\.jsonl"/);
});

// The review_scope outputs of the lists (plan-ci.cjs wave-lists): the plan decides them, a list whose units a run input
// holds keeps only the units the run still runs, each unit goes as the matrix takes it, and without the plan's lists
// every unit runs in its original's wave.
const functionalJob = (name) => ({ name, lanes: [`${name}-lane`] });
const runUnits = (performance) => ({
  performanceRunShards: performance, functionalJobs: ['f1', 'f2', 'f3'].map(functionalJob), mobileShards: ['1', '2', '3'],
});
function listsPlan() {
  const legs = ciWaves.unitsOf('test_android_instrumentation');
  return { run: { lists: {
    e2e_performance_ci: ['p1', 'p2'], e2e_performance_ci_wave3: ['p3'],
    test_android_instrumentation: [legs[1].job], test_android_instrumentation_wave2: legs.filter((_, index) => index !== 1).map((leg) => leg.job),
    test_python: ['6'], test_python_wave2: ['1', '2', '3', '4', '5', '7', '8', '9', '10', '11', '12', '13', '14'],
    e2e_functional: ['f1', 'f3'], e2e_functional_wave2: ['f2'],
    e2e_mobile: ['3', '2', '1'], e2e_mobile_wave2: [],
    test_android: [], test_android_wave2: ['build', 'sandbox-unit-tests'],
  } } };
}
const parsed = (outputs) => Object.fromEntries(Object.entries(outputs).map(([key, value]) => [key, JSON.parse(value)]));

test('the wave lists the jobs read come from the plan alone, and an empty one stays an empty list', () => {
  const { waveListOutputs } = require('../../scripts/ci/plan-ci.cjs');
  const legs = ciWaves.unitsOf('test_android_instrumentation');
  const androidUnits = ciWaves.unitsOf('test_android');
  const plan = listsPlan();
  // Main reuses p2 and f3: their lists drop them.
  const outputs = waveListOutputs(plan, { runUnits: { ...runUnits(['p1', 'p3']), functionalJobs: ['f1', 'f2'].map(functionalJob) } });
  assert.deepEqual(parsed(outputs), {
    e2e_performance_ci_wave1_json: ['p1'], e2e_performance_ci_wave3_json: ['p3'],
    test_android_instrumentation_wave1_json: [legs[1]], test_android_instrumentation_wave2_json: legs.filter((_, index) => index !== 1),
    test_python_wave1_json: [6], test_python_wave2_json: [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14],
    e2e_functional_wave1_json: [functionalJob('f1')], e2e_functional_wave2_json: [functionalJob('f2')],
    e2e_mobile_wave1_json: ['3', '2', '1'], e2e_mobile_wave2_json: [],
    test_android_wave1_json: [], test_android_wave2_json: androidUnits,
  });
  assert.equal(waveListOutputs(plan, { runUnits: runUnits(['p1', 'p2']) }).e2e_performance_ci_wave3_json, '[]');
  // Without the plan's lists, or with the copies turned off (CI_WAVE_COPIES=off), the originals run everything.
  const off = parsed(waveListOutputs(plan, { runUnits: runUnits(['p1', 'p2', 'p3']), copies: 'off' }));
  const everything = {
    e2e_performance_ci_wave1_json: ['p1', 'p2', 'p3'], test_android_instrumentation_wave1_json: legs,
    test_python_wave1_json: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14], e2e_functional_wave1_json: ['f1', 'f2', 'f3'].map(functionalJob),
    e2e_mobile_wave1_json: ['1', '2', '3'], test_android_wave1_json: androidUnits,
  };
  const copiesEmpty = Object.fromEntries(ciWaves.copies().map((copy) => [ciWaves.listOutput(copy), []]));
  assert.deepEqual(off, { ...everything, ...copiesEmpty });
  assert.throws(() => waveListOutputs(plan, { runUnits: runUnits([]), copies: 'no' }), /CI_WAVE_COPIES must be empty or off, not no/);
  for (const without of [null, { jobs: [] }]) {
    assert.deepEqual(parsed(waveListOutputs(without, { runUnits: runUnits(['p1', 'p2', 'p3']) })), { ...everything, ...copiesEmpty });
  }
});

// The planner places every unit by its time; a unit the plan put in no wave, or in both, stops the lists by its name.
test('a unit the plan puts in no wave or in both waves is an error that names it', () => {
  const { waveListOutputs } = require('../../scripts/ci/plan-ci.cjs');
  const missing = listsPlan();
  missing.run.lists.test_python_wave2 = missing.run.lists.test_python_wave2.filter((unit) => unit !== '7');
  assert.throws(() => waveListOutputs(missing, { runUnits: runUnits(['p1', 'p2', 'p3']) }), /^Error: test_python's unit 7 is in no wave of the plan$/);
  const twice = listsPlan();
  twice.run.lists.e2e_functional_wave2.push('f1');
  assert.throws(() => waveListOutputs(twice, { runUnits: runUnits(['p1', 'p2', 'p3']) }), /^Error: e2e_functional's unit f1 is in both waves of the plan$/);
  const leg = listsPlan();
  leg.run.lists.test_android_wave2 = ['build'];
  assert.throws(() => waveListOutputs(leg, { runUnits: runUnits(['p1', 'p2', 'p3']) }), /test_android's unit sandbox-unit-tests is in no wave/);
  // A plan made before a job was split holds no list for it or its copy: its units all run in the original's wave.
  const older = listsPlan();
  delete older.run.lists.test_python;
  delete older.run.lists.test_python_wave2;
  const fromOlder = parsed(waveListOutputs(older, { runUnits: runUnits(['p1', 'p2', 'p3']) }));
  assert.deepEqual([fromOlder.test_python_wave1_json, fromOlder.test_python_wave2_json], [[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14], []]);
  assert.deepEqual(fromOlder.e2e_functional_wave2_json, [functionalJob('f2')]);
  // One list of the two is enough to hold the plan to it.
  delete older.run.lists.e2e_functional_wave2;
  assert.throws(() => waveListOutputs(older, { runUnits: runUnits(['p1', 'p2', 'p3']) }), /e2e_functional's unit f2 is in no wave of the plan/);
  // A run input that is missing is an error too, not an empty job.
  assert.throws(() => waveListOutputs(listsPlan(), { runUnits: { performanceRunShards: [] } }), /wave-lists needs the run's functionalJobs for e2e_functional/);
});

test('review_scope writes the lists even when the run made no plan', () => {
  const { execFileSync } = require('node:child_process');
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'wave-lists-'));
  const output = path.join(folder, 'github-output');
  execFileSync(process.execPath, [path.join(__dirname, '..', '..', 'scripts', 'ci', 'plan-ci.cjs'), 'wave-lists',
    '--plan', path.join(folder, 'missing.json'), '--performance-run', '["scan-library"]',
    '--functional-jobs-run', '[{"name":"functional-job-1","lanes":["a"]}]', '--mobile-shards', '["1"]', '--github-output', output]);
  const lines = fs.readFileSync(output, 'utf8').trim().split('\n');
  const split = Object.keys(ciWaves.WAVES.split).flatMap(ciWaves.definitionsOf);
  assert.deepEqual(lines.map((line) => line.split('=')[0]).sort(), split.map(ciWaves.listOutput).sort());
  assert.ok(lines.includes('e2e_performance_ci_wave1_json=["scan-library"]') && lines.includes('e2e_performance_ci_wave3_json=[]'));
  assert.ok(lines.includes('e2e_functional_wave1_json=[{"name":"functional-job-1","lanes":["a"]}]') && lines.includes('e2e_mobile_wave1_json=["1"]'));
  assert.ok(lines.includes('test_python_wave1_json=[1,2,3,4,5,6,7,8,9,10,11,12,13,14]') && lines.includes('test_python_wave2_json=[]'));
  // review_scope hands the step every run input the lists are cut to.
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const step = workflow.slice(workflow.indexOf('- name: Split the plan\'s units over the waves\n')).split('\n      - name: ', 1)[0];
  for (const flag of ['--performance-run "$PERFORMANCE_RUN_JSON"', '--functional-jobs-run "$FUNCTIONAL_RUN_JSON"', '--mobile-shards "$MOBILE_SHARDS_JSON"']) {
    assert.ok(step.includes(flag), flag);
  }
  assert.match(step, /FUNCTIONAL_RUN_JSON: \$\{\{ steps\.reuse\.outputs\.functional_jobs_run_json \|\| steps\.plan\.outputs\.functional_jobs_json \|\| '\[\]' \}\}/);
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
  // From 10 min on, so that the made-up plans reach both sides of the limit.
  const chosen = model.chooseFunctionalTarget((target) => planAt(target),
    { ...model.MODEL, functionalTargets: { ...model.MODEL.functionalTargets, fromSeconds: 600 } });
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
  const chosen = model.chooseFunctionalTarget((target) => (target === 900 ? null : planAt(target)));
  assert.deepEqual(chosen.candidates.find((candidate) => candidate.targetSeconds === 900), { targetSeconds: 900, unplannable: true });
  assert.notEqual(chosen.targetSeconds, 900);
  assert.equal(chosen.candidates.length, (1080 - 900) / 60 + 1, 'every target stays a candidate row');
  assert.throws(() => model.chooseFunctionalTarget(() => null), /^Error: functional cannot be planned at any target from 15 to 18 min$/);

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
    { name: 'Python Tests: 2/14', created_at: at(1), started_at: at(2), completed_at: at(21.5), conclusion: 'failure' },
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
  const waited = { name: 'Python Tests: 1/14', created_at: at(3), started_at: at(12), completed_at: at(20), conclusion: 'success' };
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

