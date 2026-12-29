'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { copies, originalOf } = require('../../scripts/ci/ci-waves.cjs');
const { expandAliases } = require('../../scripts/ci/workflow-source.cjs');
const { sample, steadySample } = require('../../scripts/ci/cpu-sample.cjs');

test('the steady sample is the fastest of its rounds, with how far the rounds lay apart', () => {
  const steady = steadySample({ rounds: 3 });
  assert.equal(steady.version, 2);
  assert.equal(steady.rounds, 3);
  for (const field of ['hashMs', 'loopMs', 'hashSpreadMs', 'loopSpreadMs', 'cpus']) {
    assert.ok(Number.isFinite(steady[field]) && steady[field] >= 0, field);
  }
  assert.equal(typeof steady.model, 'string');
  // One slow round (another process taking the core) moves the spread, not the figure.
  const rounds = [{ hashMs: 40, loopMs: 500 }, { hashMs: 95, loopMs: 480 }, { hashMs: 41, loopMs: 900 }];
  let at = 0;
  assert.deepEqual(steadySample({ rounds: 3, measure: () => rounds[at++] }), {
    version: 2, rounds: 3, hashMs: 40, loopMs: 480, hashSpreadMs: 55, loopSpreadMs: 420, cpus: steady.cpus, model: steady.model,
  });
});

test('a performance job samples its machine as each target\'s turn begins and after its cases, and keeps both', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'ci', 'run-performance-shard.ps1'), 'utf8').replace(/\r\n/g, '\n');
  // Before: the last statement ahead of the runner. After: the first one once its exit code is kept.
  // Before: as the target's turn begins, with the restore just done and before its preparation, its app's start
  // and every clock. Never directly before the runner: a witness must not disturb what it witnesses.
  assert.match(source, /\$restorePreparedDatabaseBeforeNextTarget = \$false\n\s+\}\n\s+# [^\n]+\n\s+# [^\n]+\n\s+\$machineBefore = Read-MachineSample\n\s+\$machineAfter = \$null\n\s+\$preferencesBefore = Get-WorkerPreferences/u);
  assert.doesNotMatch(source, /\$machineBefore = Read-MachineSample\n\s+try \{\n\s+& \$nodePath \$performanceRunner /u);
  assert.equal(source.match(/\$machineBefore = /gu).length, 1);
  assert.match(source, /\$env:ALBUM_HAVEN_PERFORMANCE_IMAGE_CLONER_URL = \$null\n\s+\}\n\s+\$machineAfter = Read-MachineSample\n/u);
  assert.match(source, /\$machineSamples\[\$unitTarget\] = \[ordered\]@\{ before = \$machineBefore; after = \$machineAfter \}\n\s+Write-CiJob \$unitTarget \$conclusion/u);
  assert.match(source, /machine = \$machineSamples\[\$Target\]\n/u);
  // Measurement only: a sample that cannot be taken is absent, never a failed target.
  assert.match(source, /function Read-MachineSample \{\n\s+try \{[^}]+--steady[^}]+\} catch \{ return \$null \}\n\}/u);
});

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

test('a heavy gate samples its machine before any measured work and keeps the sample beside its values', () => {
  const workflow = expandAliases(fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'heavy-gates.yml'), 'utf8').replace(/\r\n/g, '\n'));
  const block = workflow.split(/\n(?=  [a-z_0-9-]+:\n)/).find((part) => part.startsWith('  gate:'));
  const steps = block.slice(block.indexOf('\n    steps:\n')).split(/\n(?=      - )/).slice(1);
  const step = (name) => {
    const at = steps.findIndex((text) => text.includes(`name: ${name}\n`));
    assert.ok(at >= 0, name);
    return { at, text: `${steps[at]}\n` };
  };
  // The trusted copy, straight after its checkout: before any tested code runs, and for a tested ref without the script.
  const trusted = step('Checkout trusted fixture scripts');
  const taken = step("Sample this machine's CPU speed");
  assert.match(trusted.text, /\n +scripts\/ci\/cpu-sample\.cjs\n/);
  assert.equal(taken.at, trusted.at + 1);
  assert.match(taken.text, /node \.trusted-ci\/scripts\/ci\/cpu-sample\.cjs\n/);
  assert.match(taken.text, /Out-File -FilePath test-results\/cpu-sample\.json /);
  assert.ok(taken.at < step('Run ${{ matrix.gate }} gate').at);
  assert.match(step('Upload gate results').text, /\n +test-results\/cpu-sample\.json\n/);
});
