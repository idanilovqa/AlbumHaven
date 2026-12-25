'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const ciWaves = require('../../scripts/ci/ci-waves.cjs');
const { PR_GATES_PATH, expandAliases, jobSource, needsOf, readPrGates } = require('../../scripts/ci/workflow-source.cjs');

test('an alias reads as its anchored value, inline or block, at the alias\'s own indentation', () => {
  const workflow = [
    'jobs:',
    '  first:',
    '    runs-on: &runner windows-2025',
    '    env: &env',
    '      A: one',
    '',
    '      B: two',
    '    steps: &steps',
    '      - name: Step',
    '        run: echo ${{ matrix.shard }}',
    '  second:',
    '    runs-on: *runner',
    '    env: *env',
    '    nested:',
    '      steps: *steps',
  ].join('\r\n');
  assert.equal(expandAliases(workflow), [
    'jobs:',
    '  first:',
    '    runs-on: windows-2025',
    '    env:',
    '      A: one',
    '',
    '      B: two',
    '    steps:',
    '      - name: Step',
    '        run: echo ${{ matrix.shard }}',
    '  second:',
    '    runs-on: windows-2025',
    '    env:',
    '      A: one',
    '',
    '      B: two',
    '    nested:',
    '      steps:',
    '        - name: Step',
    '          run: echo ${{ matrix.shard }}',
  ].join('\n'));
  assert.equal(jobSource(workflow, 'second').split('\n')[1], '    runs-on: windows-2025');
  assert.match(jobSource(workflow, 'second', { raw: true }), /runs-on: \*runner/);
});

test('a merge key or an alias without its anchor is refused, as GitHub refuses it', () => {
  assert.throws(() => expandAliases('jobs:\n  first:\n    <<: *base\n'), /merge keys/);
  assert.throws(() => expandAliases('jobs:\n  first:\n    steps: *missing\n'), /alias \*missing without its anchor/);
});

// A reader that scans pr-gates.yml's text finds in each copy what GitHub runs: the run before this reader existed
// would have found no steps in a job that has only `steps: *anchor`, and passed because nothing matched.
test('every job of pr-gates.yml reads with its steps, a copy\'s included, and no alias is left', () => {
  const workflow = readPrGates();
  assert.doesNotMatch(workflow, /^\s*[A-Za-z0-9_-]+: \*[A-Za-z0-9_-]+\s*$/m);
  assert.doesNotMatch(workflow, /: &[A-Za-z0-9_-]+(?: |$)/m);
  const raw = require('node:fs').readFileSync(PR_GATES_PATH, 'utf8');
  for (const copy of ciWaves.copies()) {
    assert.match(jobSource(raw, copy, { raw: true }), /^    steps: \*[a-z-]+$/m, copy);
    const source = jobSource(raw, copy);
    assert.match(source, /^    steps:\n(?: {6}#.*\n)* {6}- name: /m, copy);
    assert.equal(source.match(/^ {6}- name: /gm).length, jobSource(raw, ciWaves.originalOf(copy)).match(/^ {6}- name: /gm).length, copy);
    assert.ok(needsOf(source).includes(ciWaves.startJobOf(ciWaves.DEFINITION_WAVES[copy])), copy);
  }
});
