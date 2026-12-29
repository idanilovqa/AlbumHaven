const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const { FUNCTIONAL_CASE_COUNT } = require('../../scripts/ci/validate-functional-shards.cjs');
const { proveRegistry } = require('../../scripts/ci/prove-functional-registry.cjs');

const CONFIG = 'playwright.config.js';
const base = (test, title, extra = {}) => ({ config: CONFIG, project: 'functional', test, case: title, area: 'gallery-search', suite: 'gallery-search-visual', ...extra });
const row = (ownedCase, extra) => ({ config: ownedCase.config, project: ownedCase.project, test: ownedCase.test, case: ownedCase.case, ...extra });

const reader = base('tests/e2e/specs/a.spec.js', 'FTC-A-001 reads');
const mutator = base('tests/e2e/specs/b.spec.js', 'FTC-B-001 writes', { suite: 'metadata-mutations' });
const first = base('tests/e2e/specs/c.spec.js', 'FTC-C-001 first of the group');
const second = base('tests/e2e/specs/c.spec.js', 'FTC-C-002 second of the group');
const ROWS = [
  row(reader, { setupScope: 'suite', stateMode: 'read-only' }),
  row(mutator, { setupScope: 'isolated', stateMode: 'owned-mutation', executionWave: 2, mutationOwnership: { databaseIdentity: 'b' } }),
  row(first, { setupScope: 'isolated', stateMode: 'read-only', executionWave: 1, appProcessScope: 'isolated', setupGroup: 'pair' }),
  row(second, { setupScope: 'isolated', stateMode: 'read-only', executionWave: 1, appProcessScope: 'isolated', setupGroup: 'pair' }),
];
const NOT_ISOLATED = new Set();

function before(cases = [reader, mutator, first, second]) {
  // Today's shape: cases placed in shards, invocations per config and project.
  return { shards: [
    { name: 'functional-1', invocations: [{ config: CONFIG, project: 'functional', workers: 1, cases: cases.slice(0, 2) }] },
    { name: 'functional-2', invocations: [{ config: CONFIG, project: 'functional', workers: 1, cases: cases.slice(2) }] },
  ] };
}

test('a registry with the same cases and constraints proves equal, whatever the old placement was', () => {
  const result = proveRegistry(before(), { cases: [first, second, mutator, reader] }, ROWS, NOT_ISOLATED);
  assert.deepEqual(result.errors, []);
  assert.equal(result.cases, 4);
  assert.equal(result.isolatedInvocations, 2);
});

test('a missing or new case, a changed field and a changed neighbour order are each named', () => {
  assert.deepEqual(proveRegistry(before(), { cases: [first, second, mutator] }, ROWS, NOT_ISOLATED).errors,
    [`missing from the registry: ${CONFIG} | functional | tests/e2e/specs/a.spec.js | FTC-A-001 reads`]);
  const changed = proveRegistry(before(), { cases: [reader, { ...mutator, runnerExclusive: true }, first, second] }, ROWS, NOT_ISOLATED);
  assert.equal(changed.errors.length, 1);
  assert.match(changed.errors[0], /^constraints changed: .*FTC-B-001 writes\n  before .*\n  after .*"runnerExclusive":true/);
  const swapped = proveRegistry(before(), { cases: [reader, mutator, second, first] }, ROWS, NOT_ISOLATED);
  assert.deepEqual(swapped.errors.map((error) => error.split('\n')[0]), [
    `constraints changed: ${CONFIG} | functional | tests/e2e/specs/c.spec.js | FTC-C-001 first of the group`,
    `constraints changed: ${CONFIG} | functional | tests/e2e/specs/c.spec.js | FTC-C-002 second of the group`,
  ]);
});

test('the proof reads the contract with shards from a git ref, and refuses one without shards', () => {
  const { main } = require('../../scripts/ci/prove-functional-registry.cjs');
  const root = path.join(__dirname, '..', '..');
  const registry = JSON.parse(fs.readFileSync(path.join(root, 'tests', 'ci', 'functional-shards.json'), 'utf8'));
  // The registry as one lane of shards: the same cases, so the proof holds.
  const asShards = { shards: [{ name: 'functional-1', invocations: registry.cases.map(({ config, project, ...ownedCase }) => ({
    config, project, workers: 1, cases: [{ config, project, ...ownedCase }],
  })) }] };
  const lines = [];
  const refs = [];
  const gitShow = (ref) => { refs.push(ref); return JSON.stringify(asShards); };
  assert.equal(main(['--before-ref', 'abc1234'], { write: (text) => lines.push(text), gitShow }), 0, lines.join(''));
  assert.deepEqual(refs, ['abc1234']);
  assert.match(lines.join(''), new RegExp(`${FUNCTIONAL_CASE_COUNT} cases, \\d+ isolated or setup-group invocations, every case and its constraints unchanged`));
  assert.throws(() => main(['--before-ref', 'abc1234'], { write: () => {}, gitShow: () => JSON.stringify({ cases: registry.cases }) }),
    /abc1234 holds no shards to prove the registry against/);
  assert.throws(() => main([], { write: () => {}, gitShow }), /--before <file> or --before-ref <git ref>/);
});

test('the registry lists each file\'s cases in Playwright\'s order, and a case out of place is named with where it goes', () => {
  const { registryOrderErrors } = require('../../scripts/ci/validate-functional-shards.cjs');
  const discovered = [reader, first, second, mutator].map(({ config, project, test: file, case: title }) => ({ config, project, test: file, case: title }));
  assert.deepEqual(registryOrderErrors([mutator, reader, first, second], discovered), []);
  assert.deepEqual(registryOrderErrors([reader, second, first, mutator], discovered), [
    'functional case is out of its file\'s order in the registry: FTC-C-001 first of the group must come before '
    + 'FTC-C-002 second of the group (tests/e2e/specs/c.spec.js, as Playwright declares them)',
  ]);
});

test('a case count off by one names the constant, its file and the number to set', () => {
  const validator = require('../../scripts/ci/validate-functional-shards.cjs');
  const root = path.join(__dirname, '..', '..');
  const contract = JSON.parse(fs.readFileSync(path.join(root, 'tests', 'ci', 'functional-shards.json'), 'utf8'));
  const extra = { ...contract.cases[0], case: 'FTC-NEW-001 a case added to the spec' };
  contract.cases.push(extra);
  const errors = validator.validateFunctionalShardContract(contract, []);
  assert.ok(errors.includes(`functional contract owns ${FUNCTIONAL_CASE_COUNT + 1} cases; expected ${FUNCTIONAL_CASE_COUNT}: if the new case is meant, set FUNCTIONAL_CASE_COUNT in scripts/ci/validate-functional-shards.cjs to ${FUNCTIONAL_CASE_COUNT + 1}`), errors.join('\n'));
  assert.ok(errors.includes(`functional suite ${extra.suite} owns ${validator.FUNCTIONAL_SUITES[extra.suite].cases + 1} cases; expected ${validator.FUNCTIONAL_SUITES[extra.suite].cases}: `
    + `if the new case is meant, set FUNCTIONAL_SUITES['${extra.suite}'].cases in scripts/ci/validate-functional-shards.cjs to ${validator.FUNCTIONAL_SUITES[extra.suite].cases + 1}`), errors.join('\n'));
});
