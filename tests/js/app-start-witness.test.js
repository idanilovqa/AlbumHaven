'use strict';
// The witness of a performance target's own fixed work: what the isolated app's start log says each start took.
// Read from an attempt's output, written beside the attempt, judged by nothing.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { appStartWitness } = require('../../scripts/ci/app-start-witness.cjs');

const START = (staging, provider, stages, exclusions) => [
  `[isolated-app-prepare] {"step": "fixture-staged-and-locked", "ms": ${staging}}`,
  `[isolated-app-prepare] {"step": "provider-started", "ms": ${provider}}`,
  ...Object.entries(stages).map(([stage, ms]) => `2026-01-01 00:00:00,000 [INFO] music_app: Startup timing stage=${stage} elapsed_ms=${ms}`),
  ...(exclusions === null ? [] : [`2026-01-01 00:00:00,000 [INFO] music_app: Startup recovery step=album-exclusions elapsed_ms=${exclusions}`]),
];

test('each app start of an attempt gives its fixed stages, in order', () => {
  const output = [
    'something before',
    ...START(590, 13907, { imports: 14002, configured: 14731, ready: 15923, 'warmup-pool': 17388, 'warmup-relations-ready': 21868 }, 492),
    '[TEST] a case',
    ...START(464, 1207, { imports: 980, configured: 1362, ready: 2171, 'warmup-pool': 3600, 'warmup-relations-ready': 8100 }, 470),
  ].join('\r\n');
  assert.deepEqual(appStartWitness(output), [
    { stagingMs: 590, providerStartedMs: 13907, importsMs: 14002, importsToReadyMs: 1921, poolToRelationsReadyMs: 4480, albumExclusionsMs: 492 },
    { stagingMs: 464, providerStartedMs: 1207, importsMs: 980, importsToReadyMs: 1191, poolToRelationsReadyMs: 4500, albumExclusionsMs: 470 },
  ]);
});

test('a start that never reached a stage says so with null, and output without a start gives nothing', () => {
  assert.deepEqual(appStartWitness(START(500, 1200, { imports: 900 }, null).join('\n')), [
    { stagingMs: 500, providerStartedMs: 1200, importsMs: 900, importsToReadyMs: null, poolToRelationsReadyMs: null, albumExclusionsMs: null },
  ]);
  assert.deepEqual(appStartWitness('no app here\n'), []);
  assert.deepEqual(appStartWitness(''), []);
  // A line of the tee's mirror carries a prefix; the stage is read all the same.
  assert.equal(appStartWitness('[performance-progress 2026-01-01T00:00:00.000Z +1.8s] [isolated-app-prepare] {"step": "fixture-staged-and-locked", "ms": 77}\n')[0].stagingMs, 77);
});

test('each target of a shared app keeps the witness of the process that ran it', () => {
  const runner = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'run-performance-playwright.cjs'), 'utf8');
  assert.match(runner, /fs\.copyFileSync\(path\.join\(batchArtifactDir, 'app-start-witness\.json'\), path\.join\(targetArtifactDir, 'app-start-witness\.json'\)\);/u);
});

test('the runner writes the witness beside each attempt that has an artifact folder, from the attempt\'s own output', () => {
  const runner = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'run-performance-playwright.cjs'), 'utf8').replace(/\r\n/gu, '\n');
  assert.match(runner, /const combinedOutput = `\$\{result\.stdout \|\| ''\}\$\{result\.stderr \|\| ''\}`;\n\s+if \(artifactDir\) \{\n\s+fs\.mkdirSync\(artifactDir, \{ recursive: true \}\);\n\s+fs\.writeFileSync\(path\.join\(artifactDir, 'app-start-witness\.json'\), `\$\{JSON\.stringify\(\{ starts: appStartWitness\(combinedOutput\) \}, null, 1\)\}\\n`\);\n\s+\}/u);
});
