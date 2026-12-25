'use strict';
// While a performance clock runs, the shared waits look once per frame of the page instead of on Playwright's steps.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const load = (file) => import(pathToFileURL(path.join(__dirname, '..', 'e2e', file)).href);

// A page that paints when the test says so, and a locator that is visible from a given frame on.
function paintedPage({ visibleFrom = Infinity, hiddenFrom = Infinity, onFrame = () => {} } = {}) {
  const seen = { frames: 0, looks: 0, ownWaits: [] };
  const page = { evaluate: async () => { seen.frames += 1; await onFrame(seen.frames); } };
  const locator = {
    isVisible: async () => { seen.looks += 1; return seen.frames >= visibleFrom && seen.frames < hiddenFrom; },
    waitFor: async (options) => { seen.ownWaits.push(options); },
    toString: () => 'the dialog',
  };
  return { page, locator, seen };
}

test('a clock covers everything it awaits, and nothing beside or after it', async () => {
  const { clockIsRunning, whileClockRuns } = await load('helpers/clockScope.js');
  assert.equal(clockIsRunning(), false);
  let release;
  const clock = whileClockRuns(async () => {
    await new Promise((resolve) => { release = resolve; });
    await Promise.all([1, 2].map(async () => { await null; assert.equal(clockIsRunning(), true); }));
    return 'ended';
  });
  assert.equal(clockIsRunning(), false, 'work beside a running clock is not in it');
  release();
  assert.equal(await clock, 'ended');
  assert.equal(clockIsRunning(), false);
});

test('inside a clock the wait looks again at each next frame and ends at the first that holds', async () => {
  const { waitAtEachFrame } = await load('helpers/clockScope.js');
  const { page, locator, seen } = paintedPage({ visibleFrom: 7 });
  await waitAtEachFrame(page, () => locator.isVisible(), { timeout: 5000 });
  assert.deepEqual([seen.frames, seen.looks], [7, 8]);

  const ready = paintedPage({ visibleFrom: 0 });
  await waitAtEachFrame(ready.page, () => ready.locator.isVisible(), { timeout: 5000 });
  assert.deepEqual([ready.seen.frames, ready.seen.looks], [0, 1], 'a condition that already holds costs one look');
});

test('the wait fails by its timeout and says what it waited for, also when the page never paints', async () => {
  const { waitAtEachFrame } = await load('helpers/clockScope.js');
  const { page, locator } = paintedPage({ onFrame: () => new Promise((resolve) => { setTimeout(resolve, 5); }) });
  await assert.rejects(waitAtEachFrame(page, () => locator.isVisible(), { timeout: 60, message: 'Expected the dialog' }), /Expected the dialog \(looked once per frame for 60 ms\)/u);
  const frozen = { evaluate: () => new Promise(() => {}) };
  await assert.rejects(waitAtEachFrame(frozen, async () => false, { timeout: 40, message: 'Expected the dialog' }), /Expected the dialog/u);
});

test('a navigation inside the clock is waited through; a failed look or a closed page is not hidden', async () => {
  const { waitAtEachFrame } = await load('helpers/clockScope.js');
  const navigated = paintedPage({ visibleFrom: 3, onFrame: (frame) => { if (frame === 2) throw new Error('page.evaluate: Execution context was destroyed, most likely because of a navigation'); } });
  await waitAtEachFrame(navigated.page, () => navigated.locator.isVisible(), { timeout: 5000 });
  assert.equal(navigated.seen.frames, 3);
  const closed = paintedPage({ onFrame: () => { throw new Error('Target page, context or browser has been closed'); } });
  await assert.rejects(waitAtEachFrame(closed.page, () => closed.locator.isVisible(), { timeout: 5000 }), /has been closed/u);
  await assert.rejects(waitAtEachFrame(closed.page, async () => { throw new Error('strict mode violation'); }, { timeout: 5000 }), /strict mode violation/u);
});

test('the shared visible and hidden waits look per frame inside a timed action and wait as before outside', async () => {
  const { BasePage } = await load('poms/basePage.js');
  const { measureActionTime } = await load('helpers/performanceHelpers.js');
  const shown = paintedPage({ visibleFrom: 4, hiddenFrom: 9 });
  const pom = new BasePage(shown.page);
  await measureActionTime(async () => {}, async () => {
    await pom.waitForVisible(shown.locator, { timeout: 5000 });
    assert.equal(shown.seen.frames, 4);
    await pom.waitForHidden(shown.locator, { timeout: 5000 });
  });
  assert.equal(shown.seen.frames, 9);
  assert.deepEqual(shown.seen.ownWaits, []);
  await pom.waitForVisible(shown.locator, { timeout: 5000 });
  await pom.waitForHidden(shown.locator, { timeout: 7000 });
  assert.deepEqual(shown.seen.ownWaits, [{ state: 'visible', timeout: 5000 }, { state: 'hidden', timeout: 7000 }]);
  assert.equal(shown.seen.frames, 9);
});

test('a timed album open ends at the first frame whose snapshot is interactive', async () => {
  const { TrackModalActions } = await load('actions/trackModalActions.js');
  const { measureActionTime } = await load('helpers/performanceHelpers.js');
  const { page, seen } = paintedPage();
  const summary = { trackRows: 2, playButtons: 2, title: 'Fixture Album' };
  const actions = { trackModal: { page, readExactAlbumDetailsSnapshot: async () => { seen.looks += 1; return { visible: true, loading: seen.frames < 6, summary }; } } };
  let result;
  await measureActionTime(async () => {}, async () => { result = await TrackModalActions.prototype.waitForInteractiveSummary.call(actions, { timeout: 5000 }); });
  assert.equal(result, summary);
  assert.deepEqual([seen.frames, seen.looks], [6, 7]);
});
