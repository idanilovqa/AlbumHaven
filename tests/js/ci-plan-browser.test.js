const test = require('node:test');
const assert = require('node:assert/strict');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const fs = require('node:fs');
const path = require('node:path');

const times = require('../../scripts/ci/ci-times.cjs');
const { planBrowser, browserSpecFiles, BROWSER_CONSTRAINTS } = require('../../scripts/ci/plan-browser-suites.cjs');

const SUITES = ['components', 'mobile-layout', 'mobile-feedback', 'phase7-auth', 'phase7-admin'];

function fallback() {
  return times.readStore(null).store;
}

function plannedUnits(plan) {
  return plan.jobs.flatMap((job) => job.units);
}

test('every spec file of every selected suite is planned exactly once', () => {
  const plan = planBrowser({ suites: SUITES, store: fallback() });
  const expected = Object.values(BROWSER_CONSTRAINTS).flatMap(({ suites }) => Object.entries(suites)
    .flatMap(([suite, { testDir }]) => browserSpecFiles(testDir).map((file) => `${suite}:${file}`)));
  assert.ok(expected.length > 100);
  assert.deepEqual([...plannedUnits(plan)].sort(), [...expected].sort());
});

test('the job counts follow from the measured times: fewer, fuller jobs within the limits', () => {
  const plan = planBrowser({ suites: SUITES, store: fallback() });
  const count = (group) => plan.jobs.filter((job) => job.group === group).length;
  // Measured 2026-12-22: the component files take about 7 min on two workers after a 1-3.5 min setup, the phone
  // files about 22 min on one; question 41's hand split ran 3 and 4 jobs.
  assert.equal(count('components'), 1);
  assert.equal(count('mobile'), 2);
  assert.equal(count('phase7'), 2);
  for (const job of plan.jobs) assert.ok(job.predicted.usual <= times.JOB_LIMITS.targetSeconds, `${job.id} ${job.predicted.usual}`);
  assert.deepEqual(plan.jobs.filter((job) => job.group !== 'phase7').map((job) => job.shard), ['1', '1', '2']);
});

test('phase 7 keeps its two fixed jobs: the boundary file alone, the auth suite and the rest of admin together', () => {
  const plan = planBrowser({ suites: ['phase7-auth', 'phase7-admin'], store: fallback() });
  const byId = Object.fromEntries(plan.jobs.map((job) => [job.id, job]));
  assert.deepEqual(Object.keys(byId).sort(), ['phase7:boundary', 'phase7:main']);
  assert.deepEqual(byId['phase7:boundary'].units, ['phase7-admin:tests/e2e/phase7/admin-management/capabilityBoundary.spec.js']);
  assert.ok(byId['phase7:main'].units.some((unit) => unit.startsWith('phase7-auth:')));
  assert.ok(byId['phase7:main'].units.every((unit) => !unit.endsWith('capabilityBoundary.spec.js')));
  assert.deepEqual(byId['phase7:main'].files['phase7-admin'].length, 9);
});

test('a phone job runs each of its suites\' files, layout first', () => {
  const plan = planBrowser({ suites: ['mobile-layout', 'mobile-feedback'], store: fallback() });
  for (const job of plan.jobs) {
    assert.deepEqual(Object.keys(job.files).filter((suite) => job.files[suite].length),
      ['mobile-layout', 'mobile-feedback'].filter((suite) => job.files[suite]?.length));
    for (const [suite, files] of Object.entries(job.files)) {
      assert.deepEqual(files, [...files].sort());
      for (const file of files) assert.ok(job.units.includes(`${suite}:${file}`));
    }
  }
});

test('a new spec file without a measured time is planned with its suite\'s median and named as estimated', () => {
  const plan = planBrowser({
    suites: ['components'], store: fallback(),
    listFiles: (testDir) => [...browserSpecFiles(testDir), `${testDir}/brandNew.spec.js`],
  });
  assert.ok(plannedUnits(plan).includes('components:tests/components/brandNew.spec.js'));
  // The seeded file is named; so is any real file that has no measured time yet (a spec added since the fallback).
  const measured = new Set(Object.keys(fallback().units));
  assert.ok(plan.estimated.some((entry) => entry.unit === 'components:tests/components/brandNew.spec.js'));
  assert.ok(plan.estimated.every((entry) => entry.source === 'suite estimate' && !measured.has(entry.unit)), 'only files without a time');
});

test('files stay in their previous job unless a move is worth it, and every move is logged', () => {
  const store = fallback();
  const first = planBrowser({ suites: ['mobile-layout', 'mobile-feedback'], store });
  // The same plan again moves nothing.
  const again = planBrowser({ suites: ['mobile-layout', 'mobile-feedback'], store, previousPlan: { jobs: first.jobs } });
  assert.deepEqual(again.jobs.map((job) => job.units), first.jobs.map((job) => job.units));
  assert.deepEqual(again.moves, []);
  // A previous plan with every phone file in one job is over the limit: the files move, each logged.
  const crowded = { jobs: [{ ...first.jobs[0], id: 'mobile:1', shard: '1', units: plannedUnits(first) }] };
  const fixed = planBrowser({ suites: ['mobile-layout', 'mobile-feedback'], store, previousPlan: crowded });
  assert.equal(fixed.jobs.length, 2);
  assert.ok(fixed.moves.length > 0);
  assert.ok(fixed.moves.every((move) => move.from === 'mobile:1' && move.to === 'mobile:2' && /over the limit/.test(move.reason)));
});

test('a group that cannot fit even in its most jobs takes its best plan and warns', () => {
  const store = fallback();
  const unit = 'components:tests/components/smallAlertOverlay.spec.js';
  store.units[unit] = [3000];
  const plan = planBrowser({ suites: ['components'], store });
  assert.ok(plan.warnings.some((warning) => /components cannot keep every job within 15 min/.test(warning)
    && warning.includes('smallAlertOverlay.spec.js')), plan.warnings.join('\n'));
});

test('only the selected suites are planned: the auth suite alone needs no boundary job', () => {
  const plan = planBrowser({ suites: ['phase7-auth'], store: fallback() });
  assert.deepEqual(plan.jobs.map((job) => job.id), ['phase7:main']);
  assert.ok(plan.jobs[0].units.every((unit) => unit.startsWith('phase7-auth:')));
  assert.throws(() => planBrowser({ suites: ['phone'], store: fallback() }), /unknown browser suite phone/);
});

test('a selected suite without spec files plans no job and says so', () => {
  const plan = planBrowser({ suites: ['components'], store: fallback(), listFiles: () => [] });
  assert.deepEqual(plan.jobs, []);
  assert.deepEqual(plan.warnings, ['components has no spec files to plan']);
});

// On Windows npm and npx hand their arguments to cmd.exe, which stops at 8,191 characters; a planned job's file list
// outgrows that as the suites grow. Node's own command line takes about 32,000.
test('every planned browser job calls Playwright\'s CLI with node, never passing its files through npm or npx', () => {
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const jobBody = (name) => {
    const start = workflow.indexOf(`\n  ${name}:\n`);
    assert.ok(start > 0, name);
    const next = workflow.slice(start + 1).search(/\n  [a-z0-9_]+:\n/);
    return workflow.slice(start, next < 0 ? undefined : start + 1 + next);
  };
  const jobsOf = { components: ['test_components'], mobile: ['e2e_mobile'], phase7: ['e2e_phase7', 'e2e_phase7_boundary'] };
  for (const [group, { suites }] of Object.entries(BROWSER_CONSTRAINTS)) {
    for (const job of jobsOf[group]) {
      const body = jobBody(job);
      assert.doesNotMatch(body, /\b(npm|npx)\b[^\n]*(test|playwright)/, `${job} runs Playwright through npm or npx`);
      const configs = Object.values(suites).map(({ config }) => config)
        .filter((config) => body.includes(`node node_modules/@playwright/test/cli.js test --config=${config}`));
      assert.ok(configs.length > 0, `${job} calls no planned suite's config with node`);
    }
  }
  for (const { suites } of Object.values(BROWSER_CONSTRAINTS)) {
    for (const { config } of Object.values(suites)) {
      assert.ok(workflow.includes(`node node_modules/@playwright/test/cli.js test --config=${config}`), config);
    }
  }
});

// The component specs that assert elapsed time run alone on one worker after the shared two-worker pass
// (playwright.component.config.js, PLAYWRIGHT_COMPONENT_STAGE), so a job's time is its shared files spread over the
// workers plus its alone files one after another.
test('a job\'s alone files add their summed time after the shared files\' longest worker', () => {
  const { predict } = require('../../scripts/ci/plan-browser-suites.cjs');
  const units = ['components:a', 'components:b', 'components:c', 'components:d'];
  const seconds = { 'components:a': 10, 'components:b': 10, 'components:c': 30, 'components:d': 5 };
  const setup = { job: 100, switch: 0 };
  assert.equal(predict(units, seconds, setup, { workers: 2, alone: new Set() }), 130);
  assert.equal(predict(units, seconds, setup, { workers: 2, alone: new Set(['components:c', 'components:d']) }), 145);
  assert.equal(predict(['components:c'], seconds, setup, { workers: 2, alone: new Set(['components:c']) }), 130);
});

test('the components group names its alone files, each a planned spec file, and the plan counts them serially', () => {
  const { alone } = BROWSER_CONSTRAINTS.components;
  assert.deepEqual(alone, ['tests/components/dropdownControl.spec.js', 'tests/components/looseTracksNavigationCycles.spec.js',
    'tests/components/looseTracksPerformance.spec.js']);
  for (const file of alone) assert.ok(browserSpecFiles('tests/components').includes(file), file);
  const store = fallback();
  const plan = planBrowser({ suites: ['components'], store });
  const job = plan.jobs[0];
  const measured = Object.keys(store.units).filter((key) => key.startsWith('components:'));
  const own = (unit) => times.unitSeconds(store, unit, { suite: measured }).seconds;
  const serial = alone.reduce((sum, file) => sum + own(`components:${file}`), 0);
  const shared = job.units.filter((unit) => !alone.includes(unit.slice('components:'.length))).map(own);
  const { lanesSeconds } = require('../../scripts/ci/plan-browser-suites.cjs');
  assert.equal(job.predicted.usual, Math.round((times.setupSeconds(store, 'components:job') ?? 0) + lanesSeconds(shared, 2) + serial));
});

test('the component job runs the shared stage and then the alone stage, and fails when either failed', () => {
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const start = workflow.indexOf('- name: Run component tests');
  const step = workflow.slice(start, workflow.indexOf('- name: Write the job\'s time report', start));
  const list = (name) => `$${name} = @(node scripts/ci/plan-ci.cjs files --job "components:\${{ matrix.shard }}" --suite components --stage ${name})`;
  assert.ok(step.includes(list('shared')), 'the shared stage takes its files from the plan');
  assert.ok(step.includes(list('alone')), 'the alone stage takes its files from the plan');
  assert.ok(step.indexOf("PLAYWRIGHT_COMPONENT_STAGE = 'shared'") > 0);
  assert.ok(step.indexOf("PLAYWRIGHT_COMPONENT_STAGE = 'shared'") < step.indexOf("PLAYWRIGHT_COMPONENT_STAGE = 'alone'"));
  assert.equal(step.split('node node_modules/@playwright/test/cli.js test --config=playwright.component.config.js').length - 1, 2);
  // Both stages run before the step fails, so one stage's failure does not hide the other's.
  assert.ok(step.includes('if ($failed.Count) { throw "Component stage failed: $($failed -join \', \')." }'));
  assert.equal(step.split('throw "Component stage failed').length - 1, 1);
});
