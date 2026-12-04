const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-GALLERY-NAV-036 compares retained heap and DOM nodes. Chrome's DOM counters include detached
// nodes the collector has not reached yet, so the compared samples are taken after a collection.
test('FTC-GALLERY-NAV-036 collects garbage before the baseline and idle samples it compares', () => {
  const source = fs.readFileSync(
    path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'longSessionGalleryMemory.spec.js'), 'utf8');
  assert.match(source, /import \{[^}]*\bcollectGarbage\b[^}]*\} from '\.\.\/helpers\/performanceHelpers\.js';/);
  const sampleStart = source.indexOf('const sample = async (phase, step = 0) => {');
  const firstCounter = source.indexOf("cdp.send('Memory.getDOMCounters')", sampleStart);
  const collect = source.indexOf('await collectGarbage(cdp);', sampleStart);
  assert.ok(sampleStart > 0 && collect > sampleStart && collect < firstCounter);
  assert.match(source.slice(sampleStart, collect), /\/\^\(\?:baseline\|idle-\)\/u\.test\(phase\)/);
});

test('performanceHelpers exports the shared garbage collection step', async () => {
  const helpers = await import('../e2e/helpers/performanceHelpers.js');
  const sent = [];
  await helpers.collectGarbage({ send: async (method) => { sent.push(method); } });
  assert.deepEqual(sent, ['HeapProfiler.enable', 'HeapProfiler.collectGarbage']);
});
