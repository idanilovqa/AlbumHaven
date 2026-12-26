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
    page: () => page,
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
  });
  assert.equal(clockIsRunning(), false, 'work beside a running clock is not in it');
  release();
  assert.deepEqual(await clock, { end: undefined, waits: [] });
  assert.equal(clockIsRunning(), false);
});

test('inside a clock the wait looks again at each next frame and ends at the first that holds', async () => {
  const { waitAtEachFrame } = await load('helpers/clockScope.js');
  const { page, locator, seen } = paintedPage({ visibleFrom: 7 });
  const from = performance.now();
  const wait = await waitAtEachFrame(page, () => locator.isVisible(), { timeout: 5000, message: 'the dialog' });
  const tookMs = performance.now() - from;
  assert.deepEqual([seen.frames, seen.looks], [7, 8]);
  assert.deepEqual([wait.what, wait.looks], ['the dialog', 8]);
  assert.ok(wait.latestMs > 0 && wait.latestMs < tookMs, JSON.stringify({ wait, tookMs }));

  const ready = paintedPage({ visibleFrom: 0 });
  assert.equal((await waitAtEachFrame(ready.page, () => ready.locator.isVisible(), { timeout: 5000 })).latestMs, 0);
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

test('a verdict is awaited after the end is read, and one that disagrees fails the clock', async () => {
  const { askAfterClock, startClock, stopClock, whileClockRuns } = await load('helpers/clockScope.js');
  const order = [];
  const { end } = await whileClockRuns(async () => {
    askAfterClock(new Promise((resolve) => { setTimeout(() => { order.push('verdict'); resolve(); }, 30); }));
  }, () => { order.push('end'); return 7; });
  assert.deepEqual([end, order], [7, ['end', 'verdict']]);
  await assert.rejects(whileClockRuns(async () => { askAfterClock(Promise.reject(new Error('not the text'))); }), /not the text/u);
  await assert.rejects((async () => {
    startClock();
    askAfterClock(Promise.reject(new Error('not the text')));
    await stopClock();
  })(), /not the text/u);
});

test('a clock read by hand runs from its start to its stop, and does not leak into the caller', async () => {
  const { clockIsRunning, startClock, stopClock } = await load('helpers/clockScope.js');
  const step = async () => {
    const before = performance.now();
    const startedAt = startClock();
    assert.ok(startedAt >= before && startedAt <= performance.now(), 'the start is read when the clock starts');
    await null;
    assert.equal(clockIsRunning(), true);
    assert.deepEqual(await stopClock(), []);
    assert.equal(clockIsRunning(), false);
  };
  await step();
  assert.equal(clockIsRunning(), false);
  await assert.rejects(stopClock(), /No clock is running here/u);
});

test('a timed action inside another running clock leaves its verdicts and waits to that clock', async () => {
  const { askAfterClock, startClock, stopClock, waitAtEachFrame, whileClockRuns } = await load('helpers/clockScope.js');
  const { page } = paintedPage();
  let agree;
  startClock();
  await whileClockRuns(async () => {
    await waitAtEachFrame(page, () => true, { message: 'inner' });
    askAfterClock(new Promise((resolve) => { agree = resolve; }));
  });
  // Reached although the verdict is still open.
  agree();
  assert.deepEqual((await stopClock()).map((wait) => wait.what), ['inner']);
});

test('a wait on the server alone looks again after one frame\'s time in a clock, and after its own pause outside', async (t) => {
  const { startLooks, whileClockRuns } = await load('helpers/clockScope.js');
  // The pauses it asks for, not how long a busy machine makes them.
  const pauses = [];
  const { setTimeout: startTimer } = globalThis;
  t.mock.method(globalThis, 'setTimeout', (then, ms) => { pauses.push(ms); return startTimer(then, 1); });
  const threeLooks = async () => {
    pauses.length = 0;
    const from = performance.now();
    const looks = startLooks(null, 'the save task');
    await looks.next(120);
    await looks.next(120);
    return { ...looks.held(), pauses: [...pauses], tookMs: performance.now() - from };
  };
  const outside = await threeLooks();
  let inside;
  const { waits } = await whileClockRuns(async () => { inside = await threeLooks(); });
  assert.deepEqual([outside.pauses, inside.pauses], [[120, 120], [16, 16]]);
  assert.deepEqual([inside.looks, waits.length], [3, 1]);
  assert.ok(inside.latestMs > 0 && inside.latestMs <= inside.tookMs);
});

test('the report gets every ended clock once, with the line that started it and its waits', async () => {
  const { startClock, stopClock, takeEndedClocks, waitAtEachFrame } = await load('helpers/clockScope.js');
  const { measureActionTime } = await load('helpers/performanceHelpers.js');
  const { page, locator } = paintedPage({ visibleFrom: 2 });
  takeEndedClocks();
  startClock();
  await waitAtEachFrame(page, () => locator.isVisible(), { message: 'the dialog' });
  await stopClock();
  await measureActionTime(async () => {});
  const clocks = takeEndedClocks();
  assert.deepEqual(clocks.map((clock) => clock.waits.map((wait) => [wait.what, wait.looks])), [[['the dialog', 3]], []]);
  for (const clock of clocks) assert.match(clock.at, /^e2e-clock-scope\.test\.js:\d+$/u);
  assert.notEqual(clocks[0].at, clocks[1].at);
  assert.deepEqual(takeEndedClocks(), []);
});

test('an ended clock says how late its end can be at most: from the last look that failed to the end that was read', async (t) => {
  const { startClock, stopClock, takeEndedClocks, waitAtEachFrame, whileClockRuns } = await load('helpers/clockScope.js');
  let at = 1000;
  t.mock.method(performance, 'now', () => at);
  const { page } = paintedPage({ onFrame: () => { at += 16; } });
  // The last look that fails starts at `missedAt`, so the page can be ready from then on.
  let missedAt;
  const heldAtLook = (last) => {
    let looks = 0;
    return () => { looks += 1; if (looks < last) missedAt = at; return looks >= last; };
  };
  const lateness = () => takeEndedClocks().map((clock) => clock.latestMs);
  takeEndedClocks();

  // Work between the look that held and the end belongs to the time that is read.
  const { end } = await whileClockRuns(async () => {
    await waitAtEachFrame(page, heldAtLook(3));
    at += 40;
  }, () => performance.now());
  assert.equal(end - missedAt, 56);
  assert.deepEqual(lateness(), [56]);

  // A later wait that holds at its first look does not take the earlier one's lateness away.
  startClock();
  await waitAtEachFrame(page, heldAtLook(2));
  at += 5;
  await waitAtEachFrame(page, () => true);
  at += 7;
  await stopClock();
  assert.deepEqual(lateness(), [28]);

  // A timed action inside a clock: its looks are the outer clock's too.
  startClock();
  await whileClockRuns(() => waitAtEachFrame(page, heldAtLook(2)));
  at += 9;
  await stopClock();
  assert.deepEqual(lateness(), [16, 25]);

  // No look failed: the looks say nothing about when the page was ready.
  await whileClockRuns(() => waitAtEachFrame(page, () => true));
  assert.deepEqual(lateness(), [null]);
});
