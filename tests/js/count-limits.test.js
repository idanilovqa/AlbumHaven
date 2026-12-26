const assert = require('node:assert/strict');
const test = require('node:test');

const { countLimitRows, formatCountLimits } = require('../../scripts/ci/count-limits.cjs');

const entry = (id, budgets) => ({ id, proof: 'contract', testIdentity: `test ${id}`, cardinalities: { small: 20, production: 1000 }, budgets });
const line = (id, small, production, more = {}) => ({ id, test: `test ${id}`, counts: { 20: small, 1000: production }, ...more });

test('each count limit stands beside the largest count its own test judged by it, widest first', () => {
  const registry = { interactions: [
    entry('exact', { requests: 4 }), entry('roomy', { requests: 6, timers: 5 }), entry('by-key', { scanned_rows: 65 }),
    entry('idle', { stat_calls: 2 }), entry('unmeasured', { requests: 1 }), { id: 'static', proof: 'static' },
  ] };
  const rows = countLimitRows(registry, [
    line('exact', { requests: 3 }, { requests: 4 }),
    line('exact', { requests: 99 }, { requests: 99 }, { focused: true }),
    { ...line('exact', { requests: 98 }, { requests: 98 }), test: 'another test' },
    line('roomy', { requests: 2, timers: 4 }, { requests: 2, timers: 4 }),
    // Its small library is read by key, not judged by the budget: 93 rows there say nothing about the limit.
    line('by-key', { scanned_rows: 93 }, { scanned_rows: 9 }, { unjudgedSmall: ['scanned_rows'] }),
    line('idle', { stat_calls: 0 }, { stat_calls: 0 }),
  ]);
  assert.deepEqual(rows, [
    { id: 'idle', operation: 'stat_calls', measured: 0, budget: 2 },
    { id: 'by-key', operation: 'scanned_rows', measured: 9, budget: 65 },
    { id: 'roomy', operation: 'requests', measured: 2, budget: 6 },
    { id: 'roomy', operation: 'timers', measured: 4, budget: 5 },
    { id: 'exact', operation: 'requests', measured: 4, budget: 4 },
  ]);
  assert.equal(formatCountLimits(rows, 1.5), [
    '## Count limits beside their measured count', '',
    '5 count limits measured: 1 equal their count, 4 are above it, 3 of those more than 1.5 times (marked). Report only.', '',
    '| | interaction | operation | measured | limit | ratio |',
    '|---|---|---|---|---|---|',
    '| WIDE | idle | stat_calls | 0 | 2 | none measured |',
    '| WIDE | by-key | scanned_rows | 9 | 65 | 7.22 |',
    '| WIDE | roomy | requests | 2 | 6 | 3 |',
    '| | roomy | timers | 4 | 5 | 1.25 |',
    '',
  ].join('\n'));
  assert.equal(formatCountLimits([], 1.5), '## Count limits beside their measured count\n\nNo measured count in this evidence.\n');
});

test('the pipeline prints both reports after the evidence is verified and never fails for them', () => {
  const workflow = require('../../scripts/ci/workflow-source.cjs').readPrGates().replace(/\r\n/g, '\n');
  for (const [after, evidence] of [
    ['- name: Verify bounded interaction JavaScript contract evidence', '$RUNNER_TEMP/node-tests/bounded-interactions-evidence.jsonl'],
    ['- name: Verify bounded interaction Python contract evidence', '$RUNNER_TEMP/bounded-interactions-evidence.jsonl'],
  ]) {
    const start = workflow.indexOf('- name: Report the count limits', workflow.indexOf(after));
    assert.ok(start > 0, after);
    const step = workflow.slice(start, workflow.indexOf('- name:', start + 10));
    assert.match(step, /continue-on-error: true/);
    assert.ok(step.includes(`node scripts/ci/count-limits.cjs --evidence "${evidence}" --summary "$GITHUB_STEP_SUMMARY"`), step);
  }
});
