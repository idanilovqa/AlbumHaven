'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  auditViolations,
  computeKey,
  isInput,
  readRecords,
  summaryMarkdown,
  workflowBlock,
} = require('../../scripts/ci/job-reuse.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const inputs = JSON.parse(fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'job-reuse-inputs.json'), 'utf8'));
const prGates = fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml'), 'utf8').replaceAll('\r\n', '\n');
const IMAGE = { ImageOS: 'win25', ImageVersion: '20261201.1', RUNNER_ARCH: 'X64' };

const WORKFLOW = [
  'name: Example',
  'env:',
  '  SHARED: one',
  'jobs:',
  '  test_python:',
  '    runs-on: windows-2025',
  '    steps:',
  '      - run: pytest',
  '  test_js:',
  '    runs-on: ubuntu-latest',
  '',
].join('\n');

const FILES = [
  { mode: '100644', blob: 'a1', file: 'music_app/app.py' },
  { mode: '100644', blob: 'b1', file: 'docs/guide.md' },
  { mode: '100644', blob: 'c1', file: 'docs/release-notes.md' },
  { mode: '100644', blob: 'd1', file: 'tests/e2e/specs/search.spec.js' },
];

function key(overrides = {}) {
  return computeKey({
    job: 'test_python',
    variant: '1/5',
    inputs,
    files: FILES,
    workflowText: WORKFLOW,
    env: IMAGE,
    ...overrides,
  });
}

function changed(file, blob) {
  return FILES.map((entry) => (entry.file === file ? { ...entry, blob } : entry));
}

test('a change to a declared input changes the key, an excluded file does not, a kept file does', () => {
  const base = key();
  assert.match(base, /^job-reuse-v1-test_python-1_5-[0-9a-f]{40}$/);
  assert.equal(key(), base);
  assert.notEqual(key({ files: changed('music_app/app.py', 'a2') }), base);
  assert.equal(key({ files: changed('docs/guide.md', 'b2') }), base);
  assert.equal(key({ files: changed('tests/e2e/specs/search.spec.js', 'd2') }), base);
  assert.notEqual(key({ files: changed('docs/release-notes.md', 'c2') }), base);
  assert.notEqual(key({ files: [...FILES, { mode: '100644', blob: 'e1', file: 'tests/py/test_new.py' }] }), base);
  assert.notEqual(key({ files: FILES.map((entry) => (entry.file === 'music_app/app.py' ? { ...entry, mode: '100755' } : entry)) }), base);
});

test('the job definition, shared env, runner image and variant are part of the key; other jobs are not', () => {
  const base = key();
  assert.notEqual(key({ workflowText: WORKFLOW.replace('      - run: pytest', '      - run: pytest -x') }), base);
  assert.notEqual(key({ workflowText: WORKFLOW.replace('windows-2025', 'windows-2026') }), base);
  assert.notEqual(key({ workflowText: WORKFLOW.replace('SHARED: one', 'SHARED: two') }), base);
  assert.equal(key({ workflowText: WORKFLOW.replace('ubuntu-latest', 'ubuntu-24.04') }), base);
  assert.notEqual(key({ env: { ...IMAGE, ImageVersion: '20261208.1' } }), base);
  assert.notEqual(key({ variant: '2/5' }), base);
});

test('an unknown image, job or variant never produces a key', () => {
  assert.throws(() => key({ env: { ...IMAGE, ImageVersion: '' } }), /runner image is unknown/);
  assert.throws(() => key({ job: 'e2e_functional' }), /no declared inputs/);
  assert.throws(() => key({ variant: '6/5' }), /no variant 6\/5/);
});

test('workflow blocks end at the next sibling', () => {
  assert.equal(workflowBlock(WORKFLOW, 'env', 0), 'env:\n  SHARED: one');
  assert.match(workflowBlock(WORKFLOW, 'test_python', 2), /run: pytest$/);
  assert.throws(() => workflowBlock(WORKFLOW, 'missing', 2), /no missing block/);
});

test('the audit reports excluded files and listings and accepts kept ones', () => {
  const python = inputs.jobs.test_python;
  assert.equal(isInput(python, 'docs/release-notes.md'), true);
  assert.equal(isInput(python, 'docs/guide.md'), false);
  assert.deepEqual(auditViolations(python, [
    'music_app/app.py',
    'docs/release-notes.md',
    'docs/future-feature-plans/foobar-reference-assets/',
    'docs/future-feature-plans/foobar-reference-assets/a.txt',
    'apps/android-shell/playback-engine/src/main/cpp/host/x.cpp',
    'docs/',
    'docs/guide.md',
    'apps/android-shell/app/build.gradle',
    'tests/components/a.spec.js',
    'docs/guide.md',
  ]), ['apps/android-shell/app/build.gradle', 'docs/', 'docs/guide.md', 'tests/components/a.spec.js']);
});

test('the reuse summary names every reused job and the run it came from', (t) => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'job-reuse-test-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  assert.match(summaryMarkdown(readRecords(directory)), /None: every job ran in this run/);
  fs.mkdirSync(path.join(directory, 'job-reuse-test_python-2-1'));
  fs.writeFileSync(path.join(directory, 'job-reuse-test_python-2-1', 'job-reuse-source.json'), JSON.stringify({
    job: 'test_python', variant: '2/5', key: 'job-reuse-v1-x', sha: 'abc', runId: '42', runAttempt: '1', runUrl: 'https://example.test/runs/42/attempts/1',
  }));
  const summary = summaryMarkdown(readRecords(directory));
  assert.match(summary, /\| test_python \| 2\/5 \| \[run 42 attempt 1\]\(https:\/\/example\.test\/runs\/42\/attempts\/1\) \| `abc` \| `job-reuse-v1-x` \|/);
});

// The declarations and the workflow move together.
function jobBlock(job) {
  return workflowBlock(prGates, job, 2);
}

function cachePaths(body) {
  const lines = body.split('\n');
  const start = lines.findIndex((line) => line.trim() === 'path: |');
  const paths = [];
  for (const line of lines.slice(start + 1)) {
    if (!line.startsWith('            ')) break;
    paths.push(line.trim());
  }
  return paths;
}

function steps(block) {
  return block.split('\n      - name: ').slice(1).map((step) => ({ name: step.split('\n')[0], body: step }));
}

test('every declared job wires the same reuse steps and its variants match its matrix', () => {
  assert.equal(inputs.workflow, '.github/workflows/pr-gates.yml');
  for (const [job, declaration] of Object.entries(inputs.jobs)) {
    const block = jobBlock(job);
    const names = steps(block).map((step) => step.name);
    for (const name of ['Compute the job reuse key', 'Restore an earlier success of these inputs', 'Report the reused job', 'Upload the reuse record']) {
      assert.ok(names.includes(name), `${job} lacks ${name}`);
    }
    assert.deepEqual(names.slice(-2), ['Record this success for reuse', 'Save this success for reuse'], `${job} saves its key last`);
    assert.match(block, new RegExp(`job-reuse\\.cjs key --job ${job} --variant`));
    assert.match(block, new RegExp(`job-reuse\\.cjs record --job ${job} --variant`));
    assert.match(block, /if: \$\{\{ success\(\) && steps\.reuse_key\.outputs\.key != '' && steps\.reuse\.outputs\.cache-hit != 'true' \}\}/);
    const restore = steps(block).find((step) => step.name === 'Restore an earlier success of these inputs').body;
    const save = steps(block).find((step) => step.name === 'Save this success for reuse').body;
    assert.deepEqual(cachePaths(restore), cachePaths(save), `${job} restores what it saves`);
    for (const evidence of ['job-reuse-source.json', ...declaration.evidence]) {
      assert.ok(save.includes(evidence), `${job} saves ${evidence}`);
    }
    for (const evidence of declaration.evidence) {
      const upload = steps(block).find((step) => step.name.startsWith('Upload') && step.body.includes(evidence));
      assert.ok(upload, `${job} uploads ${evidence}`);
      assert.match(upload.body, /if: \$\{\{ always\(\) \}\}/);
    }
  }
  const matrix = /shard: \[([^\]]+)\]/.exec(jobBlock('test_python'))[1].split(',').map((shard) => shard.trim());
  assert.deepEqual(inputs.jobs.test_python.variants, matrix.map((shard) => `${shard}/${matrix.length}`));
});

// After the lookup, a reused job runs only Node set-up, the Android release check and its uploads.
test('every step after the lookup skips on a reused success', () => {
  const allowed = new Set(['Set up Node.js', 'Classify Android release', 'Enforce Android release order']);
  for (const job of Object.keys(inputs.jobs)) {
    const all = steps(jobBlock(job));
    const lookup = all.findIndex((step) => step.name === 'Upload the reuse record');
    for (const step of all.slice(lookup + 1)) {
      if (allowed.has(step.name) || step.name.startsWith('Upload') || step.name === 'Save this success for reuse') continue;
      assert.match(step.body, /\n {8}if: \$\{\{ [^\n]*steps\.reuse\.outputs\.cache-hit != 'true'/, `${job}: ${step.name} runs on a reused success`);
    }
    const before = all.slice(0, all.findIndex((step) => step.name === 'Compute the job reuse key')).map((step) => step.name);
    assert.ok(before.every((name) => ['Checkout', ...allowed].includes(name)), `${job}: ${before}`);
  }
});

test('Python shards audit their reads and the gate lists every reused job', () => {
  const python = jobBlock('test_python');
  assert.match(python, /JOB_REUSE_AUDIT: \$\{\{ runner\.temp \}\}\\job-reuse-reads\.txt/);
  assert.match(python, /job-reuse\.cjs audit --job test_python --reads/);
  for (const [job, declaration] of Object.entries(inputs.jobs)) {
    if (declaration.exclude.length) assert.equal(declaration.audit, 'python', `${job} excludes paths without an audit`);
  }
  const gate = jobBlock('cloud_verification_gate');
  assert.match(gate, /pattern: job-reuse-\*/);
  assert.match(gate, /job-reuse\.cjs summary --dir "\$RUNNER_TEMP\/job-reuse" >> "\$GITHUB_STEP_SUMMARY"/);
});
