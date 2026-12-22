const test = require('node:test');
const assert = require('node:assert/strict');

const { finishFunctionalReport } = require('../../scripts/ci/functional-times-report.cjs');

const CONFIG = 'playwright.config.js';
const planned = (test, title) => ({ config: CONFIG, project: 'functional', test, case: title, area: 'x', suite: 'gallery-search-visual' });
const unit = (ownedCase) => `functional:${CONFIG}|functional|${ownedCase.test}|${ownedCase.case}`;
const a1 = planned('tests/e2e/specs/a.functional.spec.js', 'FTC-A-001 one');
const a2 = planned('tests/e2e/specs/a.functional.spec.js', 'FTC-A-002 two');
const b1 = planned('tests/e2e/specs/b.functional.spec.js', 'FTC-B-001 three');
const plan = { jobs: [{ suite: 'functional', name: 'functional-job-3', lanes: [
  { name: 'functional-5', invocations: [{ config: CONFIG, project: 'functional', cases: [a1, a2] }] },
  { name: 'functional-9', invocations: [{ config: CONFIG, project: 'functional', cases: [b1] }] },
] }] };
const result = (file, title, seconds, status = 'passed') => ({ file, title, seconds, status });

test('a functional job reports each planned case it ran, its invocation setups and its job setup', () => {
  const report = finishFunctionalReport({
    plan, job: 'functional-job-3', seconds: 600, run: 7, attempt: 1,
    lanes: {
      'functional-5': [
        { config: CONFIG, project: 'functional', wallSeconds: 100, tests: [result('a.functional.spec.js', 'FTC-A-001 one', 80)] },
        { config: CONFIG, project: 'functional', wallSeconds: 70, tests: [result('a.functional.spec.js', 'FTC-A-002 two', 50, 'failed')] },
      ],
      'functional-9': [
        { config: CONFIG, project: 'functional', wallSeconds: 40, tests: [result('b.functional.spec.js', 'FTC-B-001 three', 30)] },
      ],
    },
  });
  assert.deepEqual(report, {
    run: '7', attempt: '1', job: 'functional:functional-job-3', imageCase: 'usual', seconds: 600,
    units: [
      { unit: unit(a1), seconds: 80, passed: true },
      { unit: unit(a2), seconds: 50, passed: false },
      { unit: unit(b1), seconds: 30, passed: true },
    ],
    // Lane functional-5 by the model: its cases (130 s) and one invocation setup per invocation (2 x 20 s);
    // the job setup is the rest of the job's 600 s.
    setups: { 'functional:invocation': 20, 'functional:job': 430 },
  });
});

test('a result no planned case owns is reported under its own unit, so the exactly-once check names it', () => {
  const report = finishFunctionalReport({
    plan, job: 'functional-job-3', seconds: 300, run: 7, attempt: 1,
    lanes: { 'functional-5': [{ config: CONFIG, project: 'functional', wallSeconds: 10, tests: [result('c.functional.spec.js', 'FTC-C-001 stray', 5)] }] },
  });
  assert.deepEqual(report.units, [{ unit: `functional:${CONFIG}|functional|c.functional.spec.js|FTC-C-001 stray`, seconds: 5, passed: true }]);
  assert.throws(() => finishFunctionalReport({ plan, job: 'functional-job-4', seconds: 1, lanes: {} }),
    /^Error: the run's plan has no functional job functional-job-4$/);
});

test('a failed case\'s once-only rerun reports the case once, failed, with its first attempt\'s time', () => {
  const report = finishFunctionalReport({
    plan, job: 'functional-job-3', seconds: 400, run: 7, attempt: 1,
    lanes: { 'functional-9': [
      { config: CONFIG, project: 'functional', wallSeconds: 40, tests: [result('b.functional.spec.js', 'FTC-B-001 three', 30, 'failed')] },
      { config: CONFIG, project: 'functional', wallSeconds: 45, tests: [result('b.functional.spec.js', 'FTC-B-001 three', 31)] },
    ] },
  });
  assert.deepEqual(report.units, [{ unit: unit(b1), seconds: 30, passed: false }]);
});
