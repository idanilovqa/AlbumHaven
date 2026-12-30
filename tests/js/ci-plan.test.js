const test = require('node:test');
const assert = require('node:assert/strict');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const times = require('../../scripts/ci/ci-times.cjs');
const planCi = require('../../scripts/ci/plan-ci.cjs');

const PROFILE = 'synthetic-production-library';
const SELECTION = { performance: { [PROFILE]: ['selected-artist', 'edit-tags-post-edit', 'cold-start'] } };

function store(units = {}) {
  return {
    ...times.emptyStore(),
    units: { 'performance:selected-artist': [100], 'performance:edit-tags-post-edit': [110], 'performance:cold-start': [200], ...units },
    setups: {
      'performance:job': [96],
      [`performance:${PROFILE}:prepare:prepared`]: [160],
      [`performance:${PROFILE}:prepare:raw`]: [278],
      [`performance:${PROFILE}:prepare:built`]: [513],
      [`performance:${PROFILE}:restore`]: [20],
    },
  };
}

function plan(options = {}) {
  return planCi.planRun({
    selection: SELECTION,
    store: store(),
    storeSource: { source: 'store' },
    run: { runId: '1', headSha: 'a'.repeat(40) },
    ...options,
  });
}

function reportsFor(planned, override = {}) {
  return planned.jobs.map((job) => ({ job: job.id, units: job.units.map((unit) => ({ unit, passed: true })), ...override[job.id] }));
}

test('a run plans every selected unit exactly once and records where its times came from', () => {
  const planned = plan();
  assert.equal(planned.schemaVersion, 1);
  assert.equal(planned.times.source, 'store');
  assert.deepEqual(planned.jobs.flatMap((job) => job.units).sort(),
    ['performance:cold-start', 'performance:edit-tags-post-edit', 'performance:selected-artist']);
  assert.deepEqual(planCi.verifyRan(planned, reportsFor(planned)), []);
});

test('a run places its unplanned jobs by the store\'s job minutes and writes them into the plan', () => {
  const measured = { ...store(), jobMinutes: { 'Python Tests: 1/12': [[15.2, '10'], [18.52, '12']], 'A Job The Model Does Not Name': [[5, '10']] } };
  const planned = plan({ store: measured });
  assert.deepEqual(planned.times.jobMinutes, { 'Python Tests: 1/12': [15.2, 18.52] });
  assert.deepEqual(planned.run.unplannedPlacedBy, { store: 1, fallback: Object.keys(require('../ci/ci-run-model.json').unplannedJobs).length - 1 });
  assert.match(planCi.formatSummary(planned), /unplanned jobs placed by measured minutes: 1 from the store, \d+ from the checked-in fallback/);
  assert.deepEqual(plan().times.jobMinutes, {});
});

test('a run planned from the fallback says so in its summary', () => {
  const planned = plan({ storeSource: { source: 'fallback', reason: 'no store restored' } });
  assert.match(planCi.formatSummary(planned), /times: fallback \(no store restored\)/);
});

test('the gate fails a unit that ran twice, one that did not run, one that ran in another job, and an unplanned one', () => {
  const planned = plan();
  const [first, ...rest] = planned.jobs;
  const reports = reportsFor(planned);
  assert.deepEqual(planCi.verifyRan(planned, [...reports, { job: first.id, units: [{ unit: first.units[0], passed: true }] }]),
    [`${first.units[0]} ran 2 times`]);
  assert.deepEqual(planCi.verifyRan(planned, reports.map((report) => (report.job === first.id ? { ...report, units: report.units.slice(1) } : report))),
    [`${first.units[0]} did not run`]);
  assert.deepEqual(planCi.verifyRan(planned, [...reports, { job: first.id, units: [{ unit: 'performance:scan-cold', passed: true }] }]),
    ['performance:scan-cold ran but was not planned']);
  if (rest.length) {
    const moved = reports.map((report) => (report.job === first.id ? { ...report, job: rest[0].id } : report));
    assert.ok(planCi.verifyRan(planned, moved).some((error) => /ran in .* but was planned for/.test(error)));
  }
});

test('a failed unit still counts as having run; a job without a report means its units did not run', () => {
  const planned = plan();
  const reports = reportsFor(planned);
  reports[0].units[0].passed = false;
  assert.deepEqual(planCi.verifyRan(planned, reports), []);
  assert.ok(planCi.verifyRan(planned, reports.slice(1)).length > 0);
});

test('main takes over the merged pull request run\'s plan when it fits the same selection', () => {
  const prPlan = plan();
  const taken = planCi.inheritPlan(prPlan, { selection: SELECTION });
  assert.equal(taken.ok, true);
  assert.deepEqual(taken.plan.jobs, prPlan.jobs);
  assert.equal(taken.plan.inheritedFrom, '1');
});

test('an inherited plan that no longer fits the selection is refused with its reason', () => {
  const prPlan = plan();
  const wider = { performance: { [PROFILE]: [...SELECTION.performance[PROFILE], 'loose-tracks-open'] } };
  assert.deepEqual(planCi.inheritPlan(prPlan, { selection: wider }),
    { ok: false, reason: 'the plan does not hold performance:loose-tracks-open' });
  const narrower = { performance: { [PROFILE]: ['selected-artist', 'cold-start'] } };
  assert.deepEqual(planCi.inheritPlan(prPlan, { selection: narrower }),
    { ok: false, reason: 'the plan holds performance:edit-tags-post-edit, which is not selected' });
});

test('main reuse compares each job\'s units from the plan', () => {
  const planned = plan();
  const digest = planCi.jobUnits(planned);
  assert.deepEqual(Object.keys(digest).sort(), planned.jobs.map((job) => job.id).sort());
  for (const job of planned.jobs) assert.deepEqual(digest[job.id], [...job.units].sort());
});

test('the matrix outputs name each performance job and carry its targets', () => {
  const planned = plan();
  const outputs = planCi.matrixOutputs(planned);
  assert.deepEqual(JSON.parse(outputs.performance_shards_json), planned.jobs.map((job) => job.shard));
  const configs = JSON.parse(outputs.performance_plan_json);
  for (const job of planned.jobs) {
    assert.deepEqual(configs[job.shard].targets, job.targets.map((target) => (target.groups ? `${target.name}#${target.groups.join('+')}` : target.name)));
  }
});

test('the gate checks only the jobs that ran in this run; reused jobs were proved in their own run', () => {
  const planned = plan();
  const [first, ...rest] = planned.jobs;
  const ran = rest.map((job) => job.id);
  const reports = reportsFor(planned).filter((report) => report.job !== first.id);
  assert.deepEqual(planCi.verifyRan(planned, reports, { jobs: ran }), []);
  assert.ok(planCi.verifyRan(planned, reports).some((error) => /did not run/.test(error)));
});

test('the gate reads each job\'s latest attempt: a failed job rerun once ran its units once', () => {
  const planned = plan();
  const reports = reportsFor(planned).flatMap((report) => [{ ...report, attempt: '1' }, { ...report, attempt: '2' }]);
  assert.deepEqual(planCi.verifyRan(planned, planCi.latestAttempts(reports)), []);
  assert.equal(planCi.latestAttempts(reports).every((report) => report.attempt === '2'), true);
});

test('a cancelled run saves no times, every tier merges only what it ran, and only main stores its plan', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const start = workflow.indexOf('\n  ci_times:\n');
  const job = workflow.slice(start, workflow.indexOf('\n  ci_ownership:\n'));
  assert.ok(start > 0);
  // Not after a cancelled run: its jobs' reports may be missing or partial, and none of them is saved.
  assert.match(job, /\n    if: \$\{\{ !cancelled\(\) && needs\.review_scope\.result == 'success' && needs\.review_scope\.outputs\.ci_plan == 'true'/);
  // After every planned job: the performance and the browser suites.
  for (const need of ['e2e_performance_ci', 'test_components', 'e2e_mobile', 'e2e_phase7', 'e2e_phase7_boundary']) {
    assert.match(job.slice(0, job.indexOf('\n    if:')), new RegExp(`\\n      - ${need}$`, 'm'), need);
  }
  // The reports of this run (an intermediate run's are only its selected units) and the store saved per attempt.
  assert.match(job, /pattern: ci-times-\*\n/);
  assert.match(job, /key: ci-times-v1-\$\{\{ github\.run_id \}\}-\$\{\{ github\.run_attempt \}\}/);
  assert.match(job, /\$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && '--plan /);
  assert.match(job, /--run-plan "\$RUNNER_TEMP\/ci-plan\/ci-plan\.json"\n\s+--summary "\$GITHUB_STEP_SUMMARY"/);
});

test('the times are saved under the path and key prefix both restores use, or no store would ever be found', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const steps = (pattern) => [...workflow.matchAll(new RegExp(`uses: actions/cache/${pattern}@v4\\n\\s+with:\\n\\s+path: ([^\\n]+)\\n\\s+key: (ci-times-v1-[^\\n]+)`, 'g'))];
  const restores = steps('restore');
  const saves = steps('save');
  assert.equal(restores.length, 2, 'review_scope and ci_times restore the store');
  assert.equal(saves.length, 1, 'ci_times saves it');
  for (const step of [...restores, ...saves]) assert.equal(step[1], '${{ runner.temp }}/ci-times/ci-times.json');
  for (const step of restores) assert.match(workflow.slice(step.index, step.index + 400), /restore-keys: ci-times-v1-\n/);
  // ci_times writes the merged store over the path it restored and saved.
  assert.match(workflow, /--store "\$RUNNER_TEMP\/ci-times\/ci-times\.json"\n\s+--out "\$RUNNER_TEMP\/ci-times\/ci-times\.json"/);
});

const BROWSER_SELECTION = { ...SELECTION, browser: ['components', 'mobile-layout', 'mobile-feedback', 'phase7-auth', 'phase7-admin'] };

test('a run plans the selected browser groups with the performance suite, and their matrices come from the plan', () => {
  const planned = plan({ selection: BROWSER_SELECTION, store: { ...times.readStore(null).store } });
  const groups = [...new Set(planned.jobs.filter((job) => job.suite === 'browser').map((job) => job.group))];
  assert.deepEqual(groups, ['components', 'mobile', 'phase7']);
  const outputs = planCi.matrixOutputs(planned);
  assert.deepEqual(JSON.parse(outputs.components_shards_json), ['1']);
  assert.deepEqual(JSON.parse(outputs.mobile_shards_json), ['1', '2']);
  const files = JSON.parse(outputs.browser_plan_json);
  assert.deepEqual(Object.keys(files).sort(), planned.jobs.filter((job) => job.suite === 'browser').map((job) => job.id).sort());
  assert.deepEqual(files['phase7:boundary'], { 'phase7-admin': ['tests/e2e/phase7/admin-management/capabilityBoundary.spec.js'] });
  // Without a browser selection nothing of it is planned.
  assert.deepEqual(JSON.parse(planCi.matrixOutputs(plan()).components_shards_json), []);
});

test('a job reads its own files of one suite from the plan, and an unknown job fails', () => {
  const planned = plan({ selection: BROWSER_SELECTION, store: { ...times.readStore(null).store } });
  const env = { BROWSER_PLAN_JSON: planCi.matrixOutputs(planned).browser_plan_json };
  const lines = [];
  planCi.main(['files', '--job', 'mobile:2', '--suite', 'mobile-feedback'], { env, write: (text) => lines.push(text) });
  assert.deepEqual(lines.join('').trim().split('\n'), planned.jobs.find((job) => job.id === 'mobile:2').files['mobile-feedback']);
  // A suite the job has no files of prints nothing, so the job skips that suite's step.
  const none = [];
  planCi.main(['files', '--job', 'phase7:boundary', '--suite', 'phase7-auth'], { env, write: (text) => none.push(text) });
  assert.equal(none.join(''), '');
  assert.throws(() => planCi.main(['files', '--job', 'components:9', '--suite', 'components'], { env, write: () => {} }),
    /the run's plan has no browser job components:9/);
});

test('main takes over a plan with browser jobs only when it holds exactly today\'s spec files', () => {
  const planned = plan({ selection: BROWSER_SELECTION, store: { ...times.readStore(null).store } });
  assert.equal(planCi.inheritPlan(planned, { selection: BROWSER_SELECTION }).ok, true);
  const dropped = { ...planned, jobs: planned.jobs.map((job) => (job.id === 'components:1' ? { ...job, units: job.units.slice(1) } : job)) };
  assert.match(planCi.inheritPlan(dropped, { selection: BROWSER_SELECTION }).reason, /^the plan does not hold components:tests\/components\//);
  assert.deepEqual(planCi.inheritPlan(planned, { selection: SELECTION }),
    { ok: false, reason: 'the plan holds the components suite, which is not selected' });
});

test('the jobs main reused from the pull request run are named from its reuse claim', () => {
  const planned = plan({ selection: BROWSER_SELECTION, store: { ...times.readStore(null).store } });
  const performance = planned.jobs.filter((job) => job.suite === 'performance').map((job) => job.shard);
  const claim = { runId: '7', jobs: ['test_components', 'e2e_phase7', 'e2e_phase7_boundary'], functionalLegs: [], performanceLegs: [performance[0]] };
  assert.deepEqual(planCi.reusedJobIds(planned, claim).sort(),
    ['components:1', 'phase7:boundary', 'phase7:main', `performance:${performance[0]}`].sort());
  assert.deepEqual(planCi.reusedJobIds(planned, null), []);
  // A whole reused performance job reuses every performance job of the plan.
  assert.deepEqual(planCi.reusedJobIds(planned, { ...claim, jobs: ['e2e_performance_ci'], performanceLegs: [] }).sort(),
    performance.map((shard) => `performance:${shard}`).sort());
});

test('the reused command names the reused job ids and their run for the times merge', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-reused-'));
  try {
    const planned = plan({ selection: BROWSER_SELECTION, store: { ...times.readStore(null).store } });
    fs.writeFileSync(path.join(directory, 'plan.json'), JSON.stringify(planned));
    const output = path.join(directory, 'output');
    planCi.main(['reused', '--plan', path.join(directory, 'plan.json'), '--reuse', JSON.stringify({ runId: '7', jobs: ['e2e_mobile'] }),
      '--github-output', output]);
    planCi.main(['reused', '--plan', path.join(directory, 'plan.json'), '--reuse', 'null', '--github-output', output]);
    // A run that reused only jobs outside the plan names no plan job, but still the run its job minutes come from.
    planCi.main(['reused', '--plan', path.join(directory, 'plan.json'), '--reuse', JSON.stringify({ runId: '8', jobs: ['test_python'] }),
      '--github-output', output]);
    assert.equal(fs.readFileSync(output, 'utf8'), 'run_id=7\njobs=["mobile:1","mobile:2"]\nclaimed_run=7\n'
      + 'run_id=\njobs=[]\nclaimed_run=\nrun_id=\njobs=[]\nclaimed_run=8\n');
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a focused job\'s partial report may leave its planned files out, never run one twice or elsewhere', () => {
  const planned = plan();
  const [first] = planned.jobs;
  const reports = reportsFor(planned).map((report) => (report.job === first.id ? { ...report, partial: true, units: [] } : report));
  assert.deepEqual(planCi.verifyRan(planned, reports), []);
  const twice = { ...reports[0], units: [{ unit: first.units[0], passed: true }, { unit: first.units[0], passed: true }] };
  assert.deepEqual(planCi.verifyRan(planned, [twice, ...reports.slice(1)]), [`${first.units[0]} ran 2 times`]);
});

test('files --stage lists a component job\'s shared files or its alone files, together every file once', () => {
  const alone = require('../ci/ci-plan-constraints.json').browser.components.alone;
  const files = ['tests/components/a.spec.js', alone[1], 'tests/components/b.spec.js'];
  const env = { BROWSER_PLAN_JSON: JSON.stringify({ 'components:1': { components: files } }) };
  const listed = (stage) => {
    const lines = [];
    planCi.main(['files', '--job', 'components:1', '--suite', 'components', ...(stage ? ['--stage', stage] : [])],
      { env, write: (text) => lines.push(text.trim()) });
    return lines;
  };
  assert.deepEqual(listed(null), files);
  assert.deepEqual(listed('shared'), ['tests/components/a.spec.js', 'tests/components/b.spec.js']);
  assert.deepEqual(listed('alone'), [alone[1]]);
  assert.throws(() => listed('serial'), /--stage is shared or alone/);
});
