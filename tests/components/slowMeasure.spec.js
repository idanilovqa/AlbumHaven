'use strict';
// What is written beside a time over its target, read from a real browser and the real test process: the page keeps its
// long tasks itself, so they are there although nothing listened while the measure ran.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { test } = require('../e2e/helpers/ownedBrowserTest.cjs');

const load = (file) => import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', file)).href);

test('a slow measure names the page\'s own long task or the test\'s own pause, whichever held it', async ({ page }) => {
  const { noteTimingCheckpoint, resetClockDisturbances, startMomentWatch, writeSlowMeasures } = await load('interactionDisturbance.js');
  const { measureActionTime } = await load('performanceHelpers.js');
  const { takeEndedClocks } = await load('clockScope.js');
  await page.setContent('<p>x</p>');
  takeEndedClocks();
  resetClockDisturbances();
  const watch = startMomentWatch();
  try {
    const rest = () => new Promise((resolve) => { setTimeout(resolve, 200); });
    await rest();
    const heldByPage = await measureActionTime(() => page.evaluate(() => new Promise((resolve) => {
      setTimeout(() => {
        const until = performance.now() + 150;
        while (performance.now() < until);
        resolve();
      }, 40);
    })));
    noteTimingCheckpoint('held-by-page', heldByPage);
    await rest();
    const heldByTest = await measureActionTime(async () => {
      const until = performance.now() + 400;
      const before = process.cpuUsage();
      // On a busy machine 400 ms can hold less than half of them in computing: it goes on until it has computed enough.
      const computedMs = () => { const { user, system } = process.cpuUsage(before); return (user + system) / 1000; };
      while (performance.now() < until || computedMs() < 300);
    });
    noteTimingCheckpoint('held-by-test', heldByTest);
    await rest();

    const row = (key, actual) => ({ key, actual, targetMaximum: 100, hardCeiling: 5000, units: 'ms' });
    const [byPage, byTest] = await writeSlowMeasures(page, [row('held-by-page', heldByPage), row('held-by-test', heldByTest)], () => {});
    assert.equal(byPage.placedBy, 'its clock', JSON.stringify(byPage));
    assert.ok(byPage.longTasks >= 1 && byPage.longestTaskMs >= 150, JSON.stringify(byPage));
    assert.ok(byPage.longestTaskStartAfterStartMs >= 30 && byPage.longestTaskStartAfterStartMs < heldByPage, JSON.stringify(byPage));
    assert.equal(byTest.longTasks, 0, JSON.stringify(byTest));
    assert.ok(byTest.testPauseMs >= 350 && byTest.testComputedMs >= 200, JSON.stringify(byTest));
    assert.ok(byTest.busyPercent > 0 && byTest.busyOverMs >= 400 && byTest.processors >= 1 && byTest.busyPercentOfCase > 0, JSON.stringify(byTest));
  } finally {
    watch.stop();
    takeEndedClocks();
  }
});
