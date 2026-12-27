'use strict';
// The slow attempt's record against a real browser: a script that blocks the page while a clock runs is named.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { test } = require('../e2e/helpers/ownedBrowserTest.cjs');

const load = (file) => import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', file)).href);

test('a script that keeps the page busy for 150 ms is named with its work', async ({ page }) => {
  const { readyClock, takeEndedClocks, whileClockRuns } = await load('clockScope.js');
  const { noteOverTarget, takeSlowRecords, watchPage } = await load('slowAttemptRecord.js');
  await page.setContent(`<button id=a>x</button><script>
    document.querySelector('#a').addEventListener('click', function blockThePage() {
      for (const from = performance.now(); performance.now() - from < 150;);
    });
  </script>`);
  takeEndedClocks();
  await watchPage(page, { port: 1 });
  await readyClock();
  await whileClockRuns(async () => {
    await page.locator('#a').click();
    await page.evaluate(() => new Promise((resolve) => { requestAnimationFrame(() => requestAnimationFrame(resolve)); }));
  });
  noteOverTarget({ metricId: 'a.ms', actualMs: 150, targetMaximum: 40, targetMet: false });

  const [record] = await takeSlowRecords();

  assert.ok(record.page.scriptMs >= 145, JSON.stringify(record));
  assert.equal(record.frames.longest[0].script.name, 'blockThePage');
  assert.ok(record.frames.longest[0].script.durationMs >= 145);
  // A computer so full that the clock is several times longer than the script says that instead.
  assert.match(record.inWords, record.page.workMs >= record.clockMs / 2 ? /the page's (own work took .* blockThePage|tasks lasted)/u : /./u);
  if (process.platform === 'win32') assert.ok(record.machine?.browser.renderer > 0, JSON.stringify(record));
});
