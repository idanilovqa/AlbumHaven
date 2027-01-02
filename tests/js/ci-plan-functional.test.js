const test = require('node:test');
const assert = require('node:assert/strict');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const ciTimes = require('../../scripts/ci/ci-times.cjs');
const { FUNCTIONAL_LIMITS, functionalUnit, planFunctional, readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
const { FUNCTIONAL_CASE_COUNT } = require('../../scripts/ci/validate-functional-shards.cjs');
const { proveRegistry } = require('../../scripts/ci/prove-functional-registry.cjs');

const registry = readRegistry();
const fallback = () => ciTimes.readStore(null).store;
const lanesOf = (plan) => plan.jobs.flatMap((job) => job.lanes);
const exclusive = (lane) => lane.invocations.some((invocation) => invocation.cases.some((ownedCase) => ownedCase.runnerExclusive === true));

test('the fallback plans every functional case once, in jobs of two lanes or one runner-exclusive lane, within the 13-minute functional target', () => {
  const plan = planFunctional({ cases: registry.cases, store: fallback(), registry });
  const units = plan.jobs.flatMap((job) => job.units);
  assert.equal(units.length, registry.cases.length);
  assert.deepEqual(new Set(units), new Set(registry.cases.map(functionalUnit)));
  assert.deepEqual(plan.estimated, [], 'the fallback has a time for every case');
  assert.deepEqual(plan.warnings, []);
  for (const job of plan.jobs) {
    assert.ok(job.predicted.usual <= FUNCTIONAL_LIMITS.targetSeconds, `${job.id} is predicted at ${job.predicted.usual} s`);
    assert.ok(job.lanes.length === 1 || job.lanes.length === 2, job.id);
    if (job.lanes.some(exclusive)) assert.equal(job.lanes.length, 1, `${job.id} runs a runner-exclusive lane beside another`);
    assert.deepEqual(job.units, job.lanes.flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit))));
  }
  assert.equal(new Set(plan.jobs.map((job) => job.name)).size, plan.jobs.length);
  assert.equal(new Set(lanesOf(plan).map((lane) => lane.name)).size, lanesOf(plan).length);
});

test('a runner-exclusive lane is planned with the setups of jobs of one lane, every other with those of two', () => {
  const own = (lanes) => lanes.flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit))).sort();
  const base = fallback();
  const store = { ...base, setups: { ...base.setups, 'functional:job': [260], 'functional:invocation': [21],
    'functional:job:one-lane': [215], 'functional:invocation:one-lane': [18] } };
  const seconds = (lane) => lane.invocations.reduce((sum, invocation) => sum
    + invocation.cases.reduce((total, ownedCase) => total + ciTimes.plannedSeconds(store.units[functionalUnit(ownedCase)]), 0), 0);
  const plan = planFunctional({ cases: registry.cases, store, registry });
  assert.deepEqual(own(lanesOf(plan)), registry.cases.map(functionalUnit).sort());
  assert.ok(lanesOf(plan).some(exclusive) && lanesOf(plan).some((lane) => !exclusive(lane)));
  for (const lane of lanesOf(plan)) {
    const setups = lane.predictedSeconds - seconds(lane);
    const [job, invocation] = exclusive(lane) ? [215, 18] : [260, 21];
    // The setups are the job's and a whole number of invocations', within the rounding of the lane's seconds.
    const invocations = Math.round((setups - job) / invocation);
    assert.ok(invocations >= 1 && Math.abs(setups - job - invocations * invocation) < 0.2, `${lane.name}: ${setups} s of setups`);
  }
  // Planned again from its own plan, a kept lane keeps its kind's setups too.
  const again = planFunctional({ cases: registry.cases, store, registry, previousPlan: plan });
  assert.deepEqual(again.moves, []);
  assert.deepEqual(lanesOf(again).map((lane) => lane.predictedSeconds), lanesOf(plan).map((lane) => lane.predictedSeconds));
  // A store from before the split plans both kinds with the setups it has.
  assert.equal(ciTimes.functionalSetupSeconds(base, 'job', true), ciTimes.setupSeconds(base, 'functional:job'));
});

test('no planned case loses its constraints, its isolated neighbours or their order', () => {
  const plan = planFunctional({ cases: registry.cases, store: fallback(), registry });
  const result = proveRegistry({ shards: lanesOf(plan) }, { cases: registry.cases }, registry.matrixRows);
  assert.deepEqual(result.errors, []);
  assert.equal(result.cases, registry.cases.length);
});

test('planning again from its own plan moves nothing', () => {
  const store = fallback();
  const first = planFunctional({ cases: registry.cases, store, registry });
  const second = planFunctional({ cases: registry.cases, store, registry, previousPlan: first });
  assert.deepEqual(second.moves, []);
  assert.deepEqual(second.jobs.map((job) => [job.name, job.lanes.map((lane) => lane.name), job.units]),
    first.jobs.map((job) => [job.name, job.lanes.map((lane) => lane.name), job.units]));
});

test('a new case with no time is planned with its file\'s estimate, once, on its first run', () => {
  const template = registry.cases.find((ownedCase) => ownedCase.suite === 'gallery-search-visual' && !ownedCase.runnerExclusive
    && registry.matrixRows.some((row) => row.case === ownedCase.case && row.stateMode === 'read-only' && row.setupScope === 'suite'));
  const added = { ...template, case: 'FTC-NEW-001 a case added after the last run' };
  const row = registry.matrixRows.find((candidate) => candidate.case === template.case && candidate.test === template.test);
  const registryWith = (ownedCase) => ({ ...registry, cases: [...registry.cases, ownedCase],
    matrixRows: [...registry.matrixRows, { ...row, case: ownedCase.case }] });
  const store = fallback();
  // The fallback's lanes may be full to the limit. One lane has room here: a case of the same file, a little longer than
  // the new one is estimated, has left since. The summed time hardly changes, so no lane more or fewer is due.
  const left = { ...template, case: 'FTC-OLD-001 a case removed after the last run' };
  const siblings = registry.cases.filter((ownedCase) => ownedCase.test === added.test).map(functionalUnit);
  const { seconds } = ciTimes.unitSeconds(store, functionalUnit(added), { siblings });
  const before = registryWith(left);
  const previous = planFunctional({ cases: before.cases, registry: before,
    store: { ...store, units: { ...store.units, [functionalUnit(left)]: [seconds + 15] } } });
  const withNew = registryWith(added);
  const plan = planFunctional({ cases: withNew.cases, store, registry: withNew, previousPlan: previous });
  assert.deepEqual(plan.estimated, [{ unit: functionalUnit(added), source: 'sibling estimate' }]);
  assert.equal(plan.jobs.flatMap((job) => job.units).filter((unit) => unit === functionalUnit(added)).length, 1);
  assert.deepEqual(plan.moves, [], 'the other cases keep their lanes');
  const laneSets = (made) => lanesOf(made).map((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit)).sort().join()).sort();
  const packedAnew = planFunctional({ cases: withNew.cases, store, registry: withNew });
  assert.notDeepEqual(laneSets(plan), laneSets(packedAnew), 'packed anew, the cases would lie elsewhere: keeping them is what is proven');
});

test('a lane over the limit moves cases and names why; one that cannot fit is warned about', () => {
  const store = fallback();
  const previous = planFunctional({ cases: registry.cases, store, registry });
  const slow = previous.jobs.find((job) => job.lanes.length === 2).units[0];
  const slower = { ...store, units: { ...store.units, [slow]: [400] } };
  const plan = planFunctional({ cases: registry.cases, store: slower, registry, previousPlan: previous });
  assert.ok(plan.moves.length > 0);
  assert.ok(plan.moves.every((move) => move.reason === 'a functional lane was over the limit'), JSON.stringify(plan.moves[0]));
  assert.ok(plan.jobs.every((job) => job.predicted.usual <= FUNCTIONAL_LIMITS.targetSeconds));

  const huge = { ...store, units: { ...store.units, [slow]: [2000] } };
  const crowded = planFunctional({ cases: registry.cases, store: huge, registry });
  assert.equal(crowded.warnings.length, 2, crowded.warnings.join('\n'));
  assert.match(crowded.warnings[0], /^functional cannot keep every job within 13 min: [A-Z]+-.+ \(33\.\d min\) runs alone in its lane$/);
  assert.match(crowded.warnings[1], /^functional:functional-job-\d+ is predicted at 3\d\.\d min, over the 18 min limit$/);
  const again = planFunctional({ cases: registry.cases, store: huge, registry, previousPlan: crowded });
  assert.deepEqual(again.moves, [], 'a lane of one oversized case is kept, not replanned every run');
});

test('a selection plans only its cases, and none plans no jobs', () => {
  const metadata = registry.cases.filter((ownedCase) => ownedCase.suite === 'metadata-mutations');
  const plan = planFunctional({ cases: metadata, store: fallback(), registry });
  assert.deepEqual(new Set(plan.jobs.flatMap((job) => job.units)), new Set(metadata.map(functionalUnit)));
  assert.deepEqual(planFunctional({ cases: [], store: fallback(), registry }).jobs, []);

  const full = planFunctional({ cases: registry.cases, store: fallback(), registry });
  const narrowed = planFunctional({ cases: metadata, store: fallback(), registry, previousPlan: full });
  assert.ok(narrowed.jobs.length < new Set(full.jobs.filter((job) => job.units.some((unit) => narrowed.jobs.some((entry) => entry.units.includes(unit)))).map((job) => job.id)).size);
  assert.ok(narrowed.moves.length > 0);
  assert.ok(narrowed.moves.every((move) => /^functional needs \d+ fewer jobs?$/.test(move.reason)), narrowed.moves[0]?.reason);
});

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const planCi = require('../../scripts/ci/plan-ci.cjs');

const metadataUnits = registry.cases.filter((ownedCase) => ownedCase.suite === 'metadata-mutations').map(functionalUnit);
const planFor = (functional) => planCi.planRun({ selection: { functional }, store: fallback(), storeSource: { source: 'fallback' } });

test('the run plan holds the selected functional cases, names its jobs for the matrix, and refuses an unknown case', () => {
  const plan = planFor(metadataUnits);
  const functional = plan.jobs.filter((job) => job.suite === 'functional');
  assert.deepEqual(new Set(functional.flatMap((job) => job.units)), new Set(metadataUnits));
  assert.deepEqual(JSON.parse(planCi.matrixOutputs(plan).functional_jobs_json),
    functional.map((job) => ({ name: job.name, lanes: job.lanes.map((lane) => lane.name) })));
  const summary = planCi.formatSummary(plan);
  const job = functional[0];
  assert.ok(summary.includes(`| ${job.id} | ${job.units.length} case${job.units.length === 1 ? '' : 's'} in ${job.lanes.length} lane${job.lanes.length === 1 ? '' : 's'} | ${(job.predicted.usual / 60).toFixed(1)} |`), summary);
  assert.throws(() => planFor(['functional:playwright.config.js|functional|tests/e2e/specs/none.spec.js|FTC-NONE-001']),
    /^Error: the functional selection names functional:playwright\.config\.js\|functional\|tests\/e2e\/specs\/none\.spec\.js\|FTC-NONE-001, which the case registry does not hold$/);
});

test('a plan is taken over only when it runs exactly the selected functional cases with today\'s constraints', () => {
  const plan = planFor(metadataUnits);
  assert.equal(planCi.inheritPlan(plan, { selection: { functional: metadataUnits } }).ok, true);
  assert.deepEqual(planCi.inheritPlan(plan, { selection: { functional: metadataUnits.slice(1) } }),
    { ok: false, reason: `the plan holds ${metadataUnits[0]}, which is not selected` });
  const extra = registry.cases.find((ownedCase) => ownedCase.suite === 'cover-providers');
  assert.deepEqual(planCi.inheritPlan(plan, { selection: { functional: [...metadataUnits, functionalUnit(extra)] } }),
    { ok: false, reason: `the plan does not hold ${functionalUnit(extra)}` });
  const changed = JSON.parse(JSON.stringify(plan));
  const lane = changed.jobs.find((job) => job.suite === 'functional').lanes[0];
  lane.invocations[0].cases[0].runnerExclusive = !lane.invocations[0].cases[0].runnerExclusive;
  assert.match(planCi.inheritPlan(changed, { selection: { functional: metadataUnits } }).reason,
    /^the plan's functional lanes no longer match the case registry: constraints changed: /);
});

test('the plan command hands its jobs the plan file\'s SHA-256, to compare after they download it', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-functional-'));
  const out = path.join(directory, 'plan', 'ci-plan.json');
  const output = path.join(directory, 'github-output');
  const selected = path.join(directory, 'functional-cases.json');
  fs.writeFileSync(selected, JSON.stringify(metadataUnits));
  planCi.main(['plan', '--out', out, '--github-output', output, '--functional-cases', selected], {
    env: { PLAN_SELECTION_JSON: '{}' },
    write: () => {},
  });
  const lines = fs.readFileSync(output, 'utf8').trim().split('\n');
  const hash = crypto.createHash('sha256').update(fs.readFileSync(out)).digest('hex');
  assert.ok(lines.includes(`plan_sha256=${hash}`), lines.join('\n'));
  const jobs = JSON.parse(lines.find((line) => line.startsWith('functional_jobs_json=')).slice('functional_jobs_json='.length));
  assert.ok(jobs.length > 0 && jobs.every((job) => /^functional-job-\d+$/.test(job.name) && job.lanes.length >= 1));

  // A job checks the plan before any setup: the run's hash, its own name and its lanes.
  const said = [];
  const check = (job, lanes, sha256 = hash) => planCi.main(['check', '--plan', out, '--sha256', sha256, '--job', job],
    { env: { LANES_JSON: JSON.stringify(lanes) }, write: (text) => said.push(text) });
  assert.equal(check(jobs[0].name, jobs[0].lanes), 0);
  assert.deepEqual(said, [`[ci-plan] ${jobs[0].name} runs ${jobs[0].lanes.join(' and ')} of the run's plan\n`]);
  assert.throws(() => check('functional-job-999', jobs[0].lanes), /^Error: the run's plan has no functional job functional-job-999$/);
  assert.throws(() => check(jobs[0].name, ['functional-99']), /^Error: the run's plan gives .* the lanes .*, not functional-99$/);
  assert.throws(() => check(jobs[0].name, jobs[0].lanes, 'f'.repeat(64)), /has SHA-256 .*, not the run's f{64}: a functional job runs only the plan made for its run/);
});

test('lanes whose partners emptied are paired with each other, and an unchanged job keeps its name', () => {
  const { pairLanes } = require('../../scripts/ci/plan-functional-suite.cjs');
  const lane = (name, seconds, exclusive = false) => ({ name, seconds, exclusive });
  const previous = [
    { name: 'functional-job-1', lanes: [{ name: 'A' }, { name: 'B' }] },
    { name: 'functional-job-2', lanes: [{ name: 'C' }, { name: 'D' }] },
    { name: 'functional-job-3', lanes: [{ name: 'E' }, { name: 'F' }] },
    { name: 'functional-job-4', lanes: [{ name: 'X' }] },
  ];
  assert.deepEqual(pairLanes([lane('A', 500), lane('C', 400), lane('E', 300), lane('F', 200), lane('X', 600, true)], previous), [
    { name: 'functional-job-3', lanes: ['E', 'F'] },
    { name: 'functional-job-4', lanes: ['X'] },
    { name: 'functional-job-5', lanes: ['A', 'C'] },
  ]);
  // Packed anew, a pair that is still the same keeps its job's name.
  assert.deepEqual(pairLanes([lane('E', 300), lane('F', 200)], []), [{ name: 'functional-job-1', lanes: ['E', 'F'] }]);
  assert.deepEqual(pairLanes([lane('F', 200), lane('E', 300)], previous), [{ name: 'functional-job-3', lanes: ['E', 'F'] }]);
});

test('when B and D of jobs (A,B) and (C,D) lose all their cases, A and C are paired again and nothing else moves', () => {
  const store = fallback();
  const full = planFunctional({ cases: registry.cases, store, registry });
  const [first, second] = full.jobs.filter((job) => job.lanes.length === 2);
  const gone = new Set([...first.lanes[1].invocations, ...second.lanes[1].invocations].flatMap((invocation) => invocation.cases.map(functionalUnit)));
  const kept = registry.cases.filter((ownedCase) => !gone.has(functionalUnit(ownedCase)));
  const plan = planFunctional({ cases: kept, store, registry, previousPlan: full });
  assert.deepEqual(plan.moves, []);
  assert.equal(plan.jobs.length, full.jobs.length - 1);
  const lone = (jobs) => jobs.filter((job) => job.lanes.length === 1 && !job.lanes.some(exclusive));
  assert.ok(lone(plan.jobs).length <= 1, 'at most one shared lane runs alone');
  const fullPairs = (jobs) => jobs.filter((job) => job.lanes.length === 2 && job !== first && job !== second)
    .map((job) => [job.name, job.lanes.map((lane) => lane.name)]);
  const planned = new Map(plan.jobs.map((job) => [job.name, job.lanes.map((lane) => lane.name)]));
  for (const [name, lanes] of fullPairs(full.jobs)) assert.deepEqual(planned.get(name), lanes, `${name} keeps its lanes and name`);
});

test('a functional plan made on its own takes the 13 minutes ci-plan-constraints.json names; a run\'s plan takes the model\'s', () => {
  const constraints = require('../ci/ci-plan-constraints.json').functional;
  assert.equal(constraints.targetSeconds, 780);
  assert.match(constraints.targetReason, /A run's plan does not use it: plan-ci\.cjs takes the functional target from the whole-run model/);
  assert.equal(FUNCTIONAL_LIMITS.targetSeconds, 780);
  assert.equal(FUNCTIONAL_LIMITS.warnSeconds, ciTimes.JOB_LIMITS.warnSeconds);
});

test('a lane alone in its job by an odd count pairs with a lane whose partner emptied, and planning again changes nothing', () => {
  const { pairLanes } = require('../../scripts/ci/plan-functional-suite.cjs');
  const lane = (name, seconds) => ({ name, seconds, exclusive: false });
  const previous = [
    { name: 'functional-job-1', lanes: [{ name: 'A' }, { name: 'B' }] },
    { name: 'functional-job-2', lanes: [{ name: 'E' }] },
  ];
  const once = pairLanes([lane('A', 500), lane('E', 300)], previous);
  assert.deepEqual(once, [{ name: 'functional-job-3', lanes: ['A', 'E'] }]);
  assert.deepEqual(pairLanes([lane('A', 500), lane('E', 300)], once), once);
  // Still alone, a single lane keeps its job's name.
  assert.deepEqual(pairLanes([lane('E', 300)], previous), [{ name: 'functional-job-2', lanes: ['E'] }]);

  const store = fallback();
  const without = (cases, lane) => {
    const owned = new Set(lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit)));
    return cases.filter((ownedCase) => !owned.has(functionalUnit(ownedCase)));
  };
  // An odd number of shared lanes: the registry's own count, or lanes' cases fewer until it is odd. One lane fewer
  // can leave the count even: where the rest fits into two lanes fewer, that saves a job and is planned anew.
  const lone = (plan) => plan.jobs.find((job) => job.lanes.length === 1 && !job.lanes.some(exclusive));
  let cases = registry.cases;
  let full = planFunctional({ cases, store, registry });
  for (let dropped = 0; dropped < 4 && !lone(full); dropped += 1) {
    cases = without(cases, full.jobs.find((job) => job.lanes.length === 2).lanes[1]);
    full = planFunctional({ cases, store, registry, previousPlan: full });
  }
  const single = lone(full);
  const pair = full.jobs.find((job) => job.lanes.length === 2 && job !== single);
  assert.ok(single && pair, 'the plan has an odd number of shared lanes');
  const kept = without(cases, pair.lanes[1]);
  const plan = planFunctional({ cases: kept, store, registry, previousPlan: full });
  assert.equal(plan.jobs.length, full.jobs.length - 1);
  assert.deepEqual(plan.jobs.filter((job) => job.lanes.some((entry) => [pair.lanes[0].name, single.lanes[0].name].includes(entry.name)))
    .map((job) => job.lanes.map((entry) => entry.name).sort()), [[pair.lanes[0].name, single.lanes[0].name].sort()]);
  const again = planFunctional({ cases: kept, store, registry, previousPlan: plan });
  assert.deepEqual(again.moves, []);
  assert.deepEqual(again.jobs.map((job) => [job.name, job.lanes.map((entry) => entry.name), job.units]),
    plan.jobs.map((job) => [job.name, job.lanes.map((entry) => entry.name), job.units]));
});

test('a functional job reads its lanes only from the run\'s plan with the planned SHA-256, and never plans by itself', () => {
  const { readPlanLanes } = require('../../scripts/ci/plan-functional-suite.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-lanes-'));
  const file = path.join(directory, 'ci-plan.json');
  const plan = planFor(metadataUnits);
  fs.writeFileSync(file, `${JSON.stringify(plan, null, 2)}\n`);
  const hash = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
  const lanes = readPlanLanes(file, hash);
  assert.deepEqual(lanes.map((lane) => lane.name), plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes.map((lane) => lane.name)));
  assert.throws(() => readPlanLanes(path.join(directory, 'none.json'), hash),
    /^Error: the run's plan .*none\.json is missing; a functional job runs only the plan made for its run and never plans by itself$/);
  assert.throws(() => readPlanLanes(file, '0'.repeat(64)),
    new RegExp(`^Error: the plan .*ci-plan\\.json has SHA-256 ${hash}, not the run's 0{64}: a functional job runs only the plan made for its run and never plans by itself$`));
  assert.throws(() => readPlanLanes(file, ''), /^Error: the run's plan SHA-256 is missing/);
});

test('the shard runner takes its shards from a given plan, and its lanes resolve to port blocks by number', () => {
  const { shardsForRun } = require('../../scripts/ci/validate-functional-shards.cjs');
  const { resolveFunctionalShard, functionalPortBases } = require('../../scripts/ci/resolve-ci-shard.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-run-'));
  const file = path.join(directory, 'ci-plan.json');
  fs.writeFileSync(file, `${JSON.stringify(planFor(metadataUnits), null, 2)}\n`);
  const hash = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
  const planned = shardsForRun([`--plan=${file}`, `--plan-sha256=${hash}`]);
  assert.deepEqual(new Set(planned.flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit)))), new Set(metadataUnits));
  assert.throws(() => shardsForRun([`--plan=${file}`]), /^Error: the run's plan SHA-256 is missing/);
  // There is no other list of lanes: a lane is always one of the run's plan.
  assert.throws(() => shardsForRun([]), /--run-shard runs a lane of the run's plan: add --plan=<ci-plan\.json> and --plan-sha256=<its hash>/);
  const bases = functionalPortBases(70);
  assert.equal(resolveFunctionalShard('functional-70').portBase, bases[69]);
  assert.equal(resolveFunctionalShard('functional-7').portBase, bases[6]);
  assert.throws(() => resolveFunctionalShard('functional-91'), /^Error: functional lane functional-91 is outside the 90 lanes whose port blocks stay below the dynamic port range/);
  assert.throws(() => resolveFunctionalShard('functional-x'), /^Error: Unknown functional shard: functional-x$/);
});

test('the functional jobs main reused are named by job, or all of them when e2e_functional was reused whole', () => {
  const plan = planFor(metadataUnits);
  const functional = plan.jobs.filter((job) => job.suite === 'functional');
  assert.ok(functional.length >= 2);
  const claim = { runId: 1, jobs: [], functionalLegs: [functional[0].name], performanceLegs: [] };
  assert.deepEqual(planCi.reusedJobIds(plan, claim), [functional[0].id]);
  assert.deepEqual(planCi.reusedJobIds(plan, { ...claim, jobs: ['e2e_functional'], functionalLegs: [] }), functional.map((job) => job.id));
});

test('on a full run the gate compares the functional cases that ran with the tested commit\'s registry, not only with the plan', () => {
  const all = registry.cases.map(functionalUnit);
  const dropped = registry.cases.find((ownedCase) => ownedCase.suite === 'metadata-mutations');
  const lacking = planFor(all.filter((unit) => unit !== functionalUnit(dropped)));
  const reportsOf = (planned) => planned.jobs.map((job) => ({ job: job.id, units: job.units.map((unit) => ({ unit, passed: true })) }));
  // The plan agrees with itself, so the exactly-once check alone stays green.
  assert.deepEqual(planCi.verifyRan(lacking, reportsOf(lacking)), []);
  assert.deepEqual(planCi.functionalCoverageErrors({ plan: lacking, reports: reportsOf(lacking), mode: 'full', registry }), [
    `functional reports ran ${FUNCTIONAL_CASE_COUNT - 1} cases, but the tested commit's registry holds ${FUNCTIONAL_CASE_COUNT}`,
    `functional case ${functionalUnit(dropped)} of the tested commit's registry did not run`,
  ]);
  const full = planFor(all);
  assert.deepEqual(planCi.functionalCoverageErrors({ plan: full, reports: reportsOf(full), mode: 'full', registry }), []);
  // A job main reused ran its cases in the pull request run: they count, from the plan.
  const [reused, ...ran] = full.jobs.filter((job) => job.suite === 'functional');
  assert.deepEqual(planCi.functionalCoverageErrors({
    plan: full, reports: reportsOf({ jobs: ran }), mode: 'full', registry, reusedJobs: [reused.id],
  }), []);

  // An intermediate or focused run compares with the cases the classifier selected, and says so.
  const selected = registry.cases.filter((ownedCase) => ownedCase.suite === 'metadata-mutations');
  const partial = planFor(selected.slice(1).map(functionalUnit));
  assert.deepEqual(planCi.functionalCoverageErrors({
    plan: partial, reports: reportsOf(partial), mode: 'intermediate', registry, selectedTitles: selected.map((ownedCase) => ownedCase.case),
  }), [
    `functional reports ran ${selected.length - 1} cases, but the classifier selected ${selected.length} for this intermediate run`,
    `functional case ${functionalUnit(selected[0])}, which the classifier selected for this intermediate run, did not run`,
  ]);
  const stray = { job: 'functional:functional-job-1', units: [{ unit: 'functional:c|p|t|FTC-X stray', passed: true }] };
  assert.match(planCi.functionalCoverageErrors({ plan: full, reports: [...reportsOf(full), stray], mode: 'full', registry }).join('\n'),
    /functional case functional:c\|p\|t\|FTC-X stray ran but is not in the tested commit's registry/);
});

test('the gate\'s exactly-once step also checks the functional cases against the registry or the selection', () => {
  const workflow = readPrGates();
  const step = workflow.slice(workflow.indexOf('- name: Check each planned unit ran exactly once')).split(/\r?\n\s+- name: /)[0];
  assert.match(step, /FOCUSED_RUN_CASES_JSON: \$\{\{ needs\.review_scope\.outputs\.focused_run_cases_json \}\}/);
  assert.match(step, /\$\{\{ needs\.review_scope\.outputs\.run_functional == 'true' && format\('--functional-mode \{0\}', needs\.review_scope\.outputs\.pipeline_mode\) \|\| '' \}\}/);
});

test('the planner stops before it names a lane or a job above 90, where the plan is made and not in a job', () => {
  const { nameLanes, pairLanes } = require('../../scripts/ci/plan-functional-suite.cjs');
  const { MAXIMUM_FUNCTIONAL_LANE } = require('../../scripts/ci/resolve-ci-shard.cjs');
  assert.equal(MAXIMUM_FUNCTIONAL_LANE, 90);
  // Every name up to 90 is taken by a previous lane or job, so the next one would be 91.
  const previousLanes = Array.from({ length: 90 }, (_, index) => ({ name: `functional-${index + 1}`, invocations: [] }));
  assert.throws(() => nameLanes([{ cases: [] }], previousLanes),
    /^Error: the functional plan would name lane functional-91, above functional-90: lanes beyond it have no port block below the dynamic port range \(resolve-ci-shard\.cjs\); plan fewer lanes or free a name$/);
  assert.deepEqual(nameLanes([{ cases: [] }], previousLanes.slice(0, 89)), ['functional-90']);
  const previousJobs = Array.from({ length: 90 }, (_, index) => ({ name: `functional-job-${index + 1}`, lanes: [{ name: `gone-${index}` }] }));
  assert.throws(() => pairLanes([{ name: 'functional-1', seconds: 10, exclusive: false }], previousJobs),
    /^Error: the functional plan would name job functional-job-91, above functional-job-90: the functional job's max-parallel \(pr-gates\.yml\) runs at most 90 at once; plan fewer jobs or free a name$/);
  assert.deepEqual(pairLanes([{ name: 'functional-1', seconds: 10, exclusive: false }], previousJobs.slice(0, 89)),
    [{ name: 'functional-job-90', lanes: ['functional-1'] }]);
});
