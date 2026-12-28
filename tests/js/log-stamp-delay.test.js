'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const { delaysOfReport, stampDelays } = require('../../scripts/ci/log-stamp-delay.cjs');

const line = (written, stamped) => `2026-01-01T00:00:${stamped}Z [performance-progress 2026-01-01T00:00:${written}Z +1.0s] text`;

test('the delay of a line is the runner\'s stamp minus the time it was written; other lines have none', () => {
  const delays = stampDelays(['\uFEFF' + line('10.000', '10.0215000'), '2026-01-01T00:00:11.0000000Z plain', line('12.500', '12.5021000')].join('\r\n'));
  assert.deepEqual(delays.map(({ delayMs }) => Math.round(delayMs * 10) / 10), [21.5, 2.1]);
});

test('each time of a report gets the median delay around its clock, and none where no line was written', () => {
  const log = [line('05.000', '05.0900000'), line('09.800', '09.8020000'), line('10.000', '10.0300000'), line('10.100', '10.1200000')].join('\n');
  const checkpoint = (key, second, timingMs) => ({ key, timingMs, recordedAt: `2026-01-01T00:00:${second}.200Z` });
  const metrics = { timingCheckpoints: [checkpoint('slow', '10', 300), checkpoint('silent', '30', 100), { key: 'text', timingMs: null, recordedAt: '' }] };
  assert.deepEqual(delaysOfReport(stampDelays(log), metrics), [
    { key: 'slow', timingMs: 300, delay: { delayMs: 20, lines: 3 } },
    { key: 'silent', timingMs: 100, delay: null },
  ]);
});
