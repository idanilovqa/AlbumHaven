const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

// Every E2E test carries a stable FTC id somewhere in its title path, so a failure, a flake record
// and the case catalogue name the same case. The matrix lists every case the browser suites
// discover (ci-fixture-data-contracts.test.js keeps it complete); Phase 7 is read from its sources.

const repoRoot = path.resolve(__dirname, '..', '..');
const CASE_ID = /FTC-[A-Z0-9]+(?:-[A-Z0-9]+)+/g;
const matrix = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'), 'utf8'))
  .filter(entry => entry.config !== 'playwright.component.config.js');

// Titles still without an id, each waiting for the change that also owns a list keyed by its exact
// title. Remove a file here when its titles get their ids; never add one.
const WAITING_FOR_ID = [
  'tests/e2e/mobile-feedback/trackTablePinch.spec.js',
  'tests/e2e/specs/albumSourceOwnership.spec.js',
  'tests/e2e/specs/looseTracksOwnerDefects.functional.spec.js',
  'tests/e2e/syntheticLargeLibrary/mobileGalleryPinch.spec.js',
];

// Ids that two files already shared when this check was added. An id is never reused, so this list
// only shrinks.
const SHARED_BEFORE_THIS_CHECK = [
  'FTC-ALBUM-DETAILS-030', 'FTC-ALBUM-DETAILS-031', 'FTC-COVERS-061', 'FTC-COVERS-063',
  'FTC-GALLERY-NAV-032', 'FTC-GALLERY-NAV-033', 'FTC-GALLERY-NAV-035', 'FTC-PLAYER-013',
  'FTC-PLAYER-015', 'FTC-SEARCH-NAV-003', 'FTC-SEARCH-NAV-026', 'FTC-UTIL-LOOPS-024',
];

function phase7Titles() {
  const root = path.join(repoRoot, 'tests', 'e2e', 'phase7');
  return fs.readdirSync(root, { recursive: true }).filter(name => name.endsWith('.spec.js')).flatMap((name) => {
    const source = fs.readFileSync(path.join(root, name), 'utf8');
    return [...source.matchAll(/^\s*test\(\s*(['"`])(.*?)\1/gm)].map(([, , title]) => ({ file: name, title }));
  });
}

test('every E2E test has an FTC id', () => {
  const missing = matrix.filter(entry => !entry.case.match(CASE_ID)).map(entry => entry.test);
  assert.deepEqual([...new Set(missing)].sort(), WAITING_FOR_ID);
  const phase7 = phase7Titles();
  assert.ok(phase7.length > 0);
  assert.deepEqual(phase7.filter(({ title }) => !title.match(CASE_ID)), []);
});

test('no two E2E files claim the same FTC id', () => {
  const files = new Map();
  for (const entry of matrix) {
    const id = entry.case.match(CASE_ID)?.at(-1);
    if (id) files.set(id, (files.get(id) || new Set()).add(entry.test));
  }
  const shared = [...files].filter(([, owners]) => owners.size > 1).map(([id]) => id).sort();
  assert.deepEqual(shared, SHARED_BEFORE_THIS_CHECK);
});
