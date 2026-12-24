const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const catalog = require('../components/sdk/regressions.json');

// Whether each bug still fits today's code is the replay's own check: here it would fail every change that moves the code.
test('every recorded regression says what it is and where it comes from', () => {
  assert.equal(new Set(catalog.map(({ id }) => id)).size, catalog.length);
  for (const entry of catalog) {
    assert.ok(entry.edits.length && entry.failure && /^(acceptance report|regression from history, not owner-reported)$/.test(entry.origin), entry.id);
  }
});

test('every recorded regression has its test', () => {
  const spec = fs.readFileSync(path.join(__dirname, '..', 'components', 'historicalRegressions.spec.js'), 'utf8');
  assert.deepEqual([...spec.matchAll(/^regression\('(HR-\d+) /gm)].map(([, id]) => id), catalog.map(({ id }) => id));
});
