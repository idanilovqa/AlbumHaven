const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const Reporter = require('../../scripts/ci/playwright-times-reporter.cjs');

const ROOT = path.resolve(__dirname, '..', '..');

function fakeTest(id, file, outcome) {
  return { id, location: { file: path.join(ROOT, ...file.split('/')) }, outcome: () => outcome };
}

test('the reporter writes each spec file\'s summed time, retries included, and fails a flaky or failed file', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'times-reporter-'));
  const previous = process.env.CI_TIMES_PARTS_DIR;
  process.env.CI_TIMES_PARTS_DIR = directory;
  try {
    const reporter = new Reporter({ suite: 'mobile-feedback' });
    reporter.onTestEnd(fakeTest('a1', 'tests/e2e/mobile-feedback/a.spec.js', 'expected'), { duration: 1200 });
    reporter.onTestEnd(fakeTest('a2', 'tests/e2e/mobile-feedback/a.spec.js', 'skipped'), { duration: 0 });
    reporter.onTestEnd(fakeTest('b1', 'tests/e2e/mobile-feedback/b.spec.js', 'flaky'), { duration: 3000 });
    reporter.onTestEnd(fakeTest('b1', 'tests/e2e/mobile-feedback/b.spec.js', 'flaky'), { duration: 2500 });
    reporter.onEnd();
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(directory, 'mobile-feedback.json'), 'utf8')), {
      suite: 'mobile-feedback',
      files: {
        'tests/e2e/mobile-feedback/a.spec.js': { seconds: 1.2, passed: true },
        'tests/e2e/mobile-feedback/b.spec.js': { seconds: 5.5, passed: false },
      },
    });
  } finally {
    if (previous === undefined) delete process.env.CI_TIMES_PARTS_DIR;
    else process.env.CI_TIMES_PARTS_DIR = previous;
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a suite run in two passes keeps both passes\' files in its one part', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'times-reporter-'));
  const previous = process.env.CI_TIMES_PARTS_DIR;
  process.env.CI_TIMES_PARTS_DIR = directory;
  try {
    const shared = new Reporter({ suite: 'components' });
    shared.onTestEnd(fakeTest('a1', 'tests/components/a.spec.js', 'expected'), { duration: 1200 });
    shared.onEnd();
    const timing = new Reporter({ suite: 'components' });
    timing.onTestEnd(fakeTest('t1', 'tests/components/t.spec.js', 'expected'), { duration: 16000 });
    timing.onEnd();
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(directory, 'components.json'), 'utf8')), {
      suite: 'components',
      files: {
        'tests/components/a.spec.js': { seconds: 1.2, passed: true },
        'tests/components/t.spec.js': { seconds: 16, passed: true },
      },
    });
  } finally {
    if (previous === undefined) delete process.env.CI_TIMES_PARTS_DIR;
    else process.env.CI_TIMES_PARTS_DIR = previous;
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a config adds the reporter only when CI asks for the times', () => {
  assert.deepEqual(Reporter.withTimesReporter([['list']], 'components', {}), [['list']]);
  const reporters = Reporter.withTimesReporter([['list']], 'components', { CI_TIMES_PARTS_DIR: 'x' });
  assert.deepEqual(reporters, [['list'], [require.resolve('../../scripts/ci/playwright-times-reporter.cjs'), { suite: 'components' }]]);
});

test('every planned browser config uses the reporter for its own suite', () => {
  const { BROWSER_CONSTRAINTS } = require('../../scripts/ci/plan-browser-suites.cjs');
  for (const { suites } of Object.values(BROWSER_CONSTRAINTS)) {
    for (const [suite, { config }] of Object.entries(suites)) {
      assert.match(fs.readFileSync(path.join(ROOT, config), 'utf8'), new RegExp(`withTimesReporter\\([^\\n]*'${suite}'\\)`), config);
    }
  }
});

test('the job report combines its suites: units from each part, the setup its time less its tests over the workers', () => {
  const parts = [
    { suite: 'mobile-layout', files: { 'tests/e2e/mobile-layout/l.spec.js': { seconds: 100, passed: true } } },
    { suite: 'mobile-feedback', files: { 'tests/e2e/mobile-feedback/f.spec.js': { seconds: 200, passed: false } } },
  ];
  assert.deepEqual(Reporter.finishReport({ parts, job: 'mobile:2', seconds: 450.4, run: 9, attempt: 2 }), {
    run: '9', attempt: '2', job: 'mobile:2', imageCase: 'usual', seconds: 450,
    units: [
      { unit: 'mobile-layout:tests/e2e/mobile-layout/l.spec.js', seconds: 100, passed: true },
      { unit: 'mobile-feedback:tests/e2e/mobile-feedback/f.spec.js', seconds: 200, passed: false },
    ],
    setups: { 'mobile:job': 150 },
  });
  // Two component workers: 300 s of files in lanes of 200 and 100 takes 200 s.
  const components = [{ suite: 'components', files: { a: { seconds: 200, passed: true }, b: { seconds: 100, passed: true } } }];
  assert.equal(Reporter.finishReport({ parts: components, job: 'components:1', seconds: 290, run: 1, attempt: 1 }).setups['components:job'], 90);
  assert.throws(() => Reporter.finishReport({ parts: [], job: 'phone:1', seconds: 1, run: 1, attempt: 1 }), /unknown browser job phone:1/);
});

test('finish writes the report from the job\'s start time, and a job whose suites wrote nothing reports no units', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'times-finish-'));
  try {
    const out = path.join(directory, 'out', 'ci-times-report.json');
    Reporter.main(['finish', '--parts', path.join(directory, 'none'), '--job', 'phase7:boundary', '--started-at', '2026-12-22T20:00:00Z', '--out', out],
      { env: { GITHUB_RUN_ID: '5', GITHUB_RUN_ATTEMPT: '1' }, now: Date.parse('2026-12-22T20:07:30Z') });
    assert.deepEqual(JSON.parse(fs.readFileSync(out, 'utf8')),
      // With the machine's CPU model: one hosted job runs on several models of different speed.
      { run: '5', attempt: '1', job: 'phase7:boundary', imageCase: 'usual', seconds: 450, units: [], setups: { 'phase7:job': 450 },
        cpu: require('node:os').cpus()[0].model.trim() });
    assert.throws(() => Reporter.main(['finish', '--parts', directory, '--job', 'phase7:main', '--out', out], { env: {} }), /--started-at/);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a focused run\'s report is partial', () => {
  const report = Reporter.finishReport({ parts: [], job: 'phase7:main', seconds: 10, run: 1, attempt: 1, partial: true });
  assert.equal(report.partial, true);
});
