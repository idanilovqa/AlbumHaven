const test = require('node:test');
const assert = require('node:assert/strict');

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
  const workflow = fs.readFileSync(path.resolve(__dirname, '../../.github/workflows/pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
  const start = workflow.indexOf('\n  ci_times:\n');
  const job = workflow.slice(start, workflow.indexOf('\n  ci_ownership:\n'));
  assert.ok(start > 0);
  // Not after a cancelled run: its jobs' reports may be missing or partial, and none of them is saved.
  assert.match(job, /\n    if: \$\{\{ !cancelled\(\) && needs\.review_scope\.result == 'success' && needs\.review_scope\.outputs\.run_performance == 'true'/);
  // The reports of this run (an intermediate run's are only its selected units) and the store saved per attempt.
  assert.match(job, /pattern: ci-times-performance-\*/);
  assert.match(job, /key: ci-times-v1-\$\{\{ github\.run_id \}\}-\$\{\{ github\.run_attempt \}\}/);
  assert.match(job, /\$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && '--plan /);
  assert.match(job, /--run-plan "\$RUNNER_TEMP\/ci-plan\/ci-plan\.json"\n\s+--summary "\$GITHUB_STEP_SUMMARY"/);
});

test('the times are saved under the path and key prefix both restores use, or no store would ever be found', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const workflow = fs.readFileSync(path.resolve(__dirname, '../../.github/workflows/pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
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
