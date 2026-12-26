'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { copies, originalOf } = require('../../scripts/ci/ci-waves.cjs');
const { expandAliases } = require('../../scripts/ci/workflow-source.cjs');
const { sample } = require('../../scripts/ci/cpu-sample.cjs');

test('the CPU sample does the same fixed work every time and reports it as numbers', () => {
  const first = sample();
  const second = sample();
  assert.equal(first.checksum, second.checksum, 'the same work every time');
  for (const field of ['hashMs', 'loopMs', 'cpus']) assert.ok(Number.isInteger(first[field]) && first[field] >= 0, field);
  assert.equal(typeof first.model, 'string');
  // Under 2 s even on a machine three times slower than this one would allow it about 0.6 s here.
  assert.ok(first.hashMs + first.loopMs < 2000, `${first.hashMs + first.loopMs} ms`);
});

test('every test job samples its machine at its start, before any setup', () => {
  // Read as GitHub runs it: each copied job's aliases expanded (scripts/ci/workflow-source.cjs), so a copy is checked too.
  const workflow = expandAliases(fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml'), 'utf8'));
  const jobs = workflow.split(/\n(?=  [a-z_0-9]+:\n)/);
  // The sample runs repository code, so it waits for the steps that must come first: the release classification
  // reads checkout's history untouched, the trusted base is read before any tested script runs, and the
  // performance jobs refuse an untrusted timing contract first.
  const first = { test_js: 'Classify Android release', e2e_functional: 'Checkout trusted fixture downloader', e2e_performance_ci: 'Refuse an untrusted ci timing contract', e2e_performance_library_image: 'Refuse an untrusted ci timing contract' };
  for (const job of ['test_android', 'test_android_instrumentation', 'test_js', 'test_components', 'test_node_windows', 'test_python',
    'e2e_production_parity', 'e2e_phase7', 'e2e_phase7_boundary', 'e2e_mobile', 'e2e_functional', 'e2e_performance_ci',
    'e2e_performance_library_image', 'ci_ownership', ...copies()]) {
    const block = jobs.find((part) => part.startsWith(`  ${job}:`));
    const steps = block.slice(block.indexOf('\n    steps:\n')).split(/\n(?=      - )/).slice(1);
    const at = steps.findIndex((step) => /name: Sample this machine's CPU speed\n\s+run: node scripts\/ci\/cpu-sample\.cjs\n/.test(`${step}\n`));
    assert.ok(at > 0, job);
    assert.match(steps[0], /uses: actions\/checkout@/, job);
    // A copy runs its original's steps.
    const before = first[originalOf(job)];
    if (before) assert.match(steps[at - 1], new RegExp(`name: ${before}`), job);
    else assert.equal(at, 1, job);
  }
});
