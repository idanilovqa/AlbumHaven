const test = require('node:test');
const assert = require('node:assert/strict');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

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

test('a job of one lane reports its setups under their own names, and its summary row shows them', () => {
  const { formatSummaryRow } = require('../../scripts/ci/functional-times-report.cjs');
  const alone = { jobs: [{ ...plan.jobs[0], lanes: [plan.jobs[0].lanes[0]], predicted: { usual: 500 } }] };
  const report = finishFunctionalReport({
    plan: alone, job: 'functional-job-3', seconds: 400, run: 7, attempt: 1,
    lanes: { 'functional-5': [
      { config: CONFIG, project: 'functional', wallSeconds: 100, tests: [result('a.functional.spec.js', 'FTC-A-001 one', 80)] },
      { config: CONFIG, project: 'functional', wallSeconds: 68, tests: [result('a.functional.spec.js', 'FTC-A-002 two', 50)] },
    ] },
  });
  assert.deepEqual(report.setups, { 'functional:invocation:one-lane': 18, 'functional:job:one-lane': 234 });
  assert.match(formatSummaryRow(alone, report), /\| 3\.9 min \| not sampled/);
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

test('the report carries the job\'s memory, and its summary row shows predicted, actual, setup and peak memory', () => {
  const { formatSummaryRow } = require('../../scripts/ci/functional-times-report.cjs');
  const planned = { ...plan, jobs: [{ ...plan.jobs[0], predicted: { usual: 655.4 } }] };
  const memory = { peakCommittedMb: 9421, minAvailableMb: 2210, samples: 120 };
  const report = finishFunctionalReport({
    plan: planned, job: 'functional-job-3', seconds: 600, run: 7, attempt: 1, memory,
    lanes: { 'functional-5': [{ config: CONFIG, project: 'functional', wallSeconds: 100, tests: [result('a.functional.spec.js', 'FTC-A-001 one', 80)] }] },
  });
  assert.deepEqual(report.memory, memory);
  assert.equal(formatSummaryRow(planned, report),
    '| functional-job-3 | functional-5, functional-9 | 10.9 min | 10.0 min | 8.7 min | 9421 MB | 2210 MB |\n');
  assert.equal(formatSummaryRow(planned, { ...report, memory: null }),
    '| functional-job-3 | functional-5, functional-9 | 10.9 min | 10.0 min | 8.7 min | not sampled | not sampled |\n');
});

test('the functional job samples its memory while its lanes run and writes the peak commit and the lowest available', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const jobScript = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'ci', 'run-functional-job.ps1'), 'utf8');
  assert.match(jobScript, /Get-CimInstance -ClassName Win32_OperatingSystem/);
  assert.match(jobScript, /\(\$os\.TotalVirtualMemorySize - \$os\.FreeVirtualMemory\) \/ 1024/, 'committed: the commit limit less the free commit');
  assert.match(jobScript, /\$os\.FreePhysicalMemory \/ 1024/, 'available: free physical memory');
  assert.match(jobScript, /functional-job-memory\.json/);
  // Each sample also as a timed line beside the lanes' stamps, with the CPU load, for a failure's moment.
  assert.match(jobScript, /\[System\.Diagnostics\.PerformanceCounter\]::new\('Processor', '% Processor Time', '_Total'\)/);
  assert.match(jobScript, /\$samples\.Add\(\[ordered\]@\{ at = \(Get-Date\)\.ToUniversalTime\(\)\.ToString\('o'\); cpuPercent = /);
  assert.match(jobScript, /Write-Host "\[functional-job-sample\] \$\(ConvertTo-Json -InputObject \$sample -Compress\)"/);
  const workflow = readPrGates();
  assert.match(workflow, /functional-times-report\.cjs --plan [^\n]*`\r?\n\s+--started-at [^\n]*`\r?\n\s+--memory "\$env:RUNNER_TEMP\\functional-job-memory\.json" --summary \$env:GITHUB_STEP_SUMMARY\r?\n/);
});

test('the report carries the CPU model of the machine the job ran on, only when it is given', () => {
  const lanes = { 'functional-5': [], 'functional-9': [] };
  assert.equal(finishFunctionalReport({ plan, job: 'functional-job-3', seconds: 600, lanes, cpu: 'AMD EPYC 7763 64-Core Processor' }).cpu,
    'AMD EPYC 7763 64-Core Processor');
  assert.equal('cpu' in finishFunctionalReport({ plan, job: 'functional-job-3', seconds: 600, lanes }), false);
  const { cpuModel } = require('../../scripts/ci/cpu-sample.cjs');
  assert.equal(cpuModel(), require('node:os').cpus()[0].model.trim());
  // The performance shard's report names it the same way.
  const runner = require('node:fs').readFileSync(require('node:path').join(__dirname, '..', '..', 'scripts', 'ci', 'run-performance-shard.ps1'), 'utf8');
  assert.match(runner, /cpu = \[string\]\(& \$nodePath -e "process\.stdout\.write\(require\(process\.argv\[1\]\)\.cpuModel\(\)\)"/);
});
