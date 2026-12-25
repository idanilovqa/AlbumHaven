const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const { expect } = require('@playwright/test');

const load = () => import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', 'measuredClock.js')).href);

test('a measured clock ends within a frame or two of its condition, not on Playwright\'s 100 and 250 ms steps', async () => {
  const { MEASURED_CLOCK_PROBE_INTERVALS_MS, waitForMeasuredClockEnd } = await load();
  assert.deepEqual([...MEASURED_CLOCK_PROBE_INTERVALS_MS], [16]);

  // True 130 ms in: default polling looks at 0 and 100 ms and then not before 350 ms.
  const startedAt = performance.now();
  const cost = await waitForMeasuredClockEnd(expect, async () => performance.now() - startedAt >= 130, { timeout: 5000 });
  const endedAfterMs = performance.now() - startedAt;

  assert.ok(endedAfterMs >= 130 && endedAfterMs < 300, `the wait ended ${endedAfterMs} ms in`);
  assert.ok(cost.probes >= 3, `it looked ${cost.probes} times`);
  assert.ok(cost.meanProbeMs >= 0 && cost.meanProbeMs < 50, `one look took ${cost.meanProbeMs} ms`);
});

test('the wait ends on the value it was given to wait for and fails by its timeout with its message', async () => {
  const { waitForMeasuredClockEnd } = await load();

  const values = ['true', 'busy', null];
  const cost = await waitForMeasuredClockEnd(expect, async () => values.shift(), { timeout: 5000, expected: null });
  assert.equal(cost.probes, 3);
  assert.deepEqual(values, []);

  await assert.rejects(
    waitForMeasuredClockEnd(expect, async () => false, { timeout: 150, message: 'the dialog must show' }),
    /the dialog must show/u,
  );
});

test('the cost of several waits that ended one clock is their looks together and the mean over all of them', async () => {
  const { combinedMeasuredClockProbes } = await load();

  assert.deepEqual(
    combinedMeasuredClockProbes({ probes: 1, meanProbeMs: 10 }, { probes: 3, meanProbeMs: 2 }),
    { probes: 4, meanProbeMs: 4 },
  );
});

// The statement that ends before each read of a clock, in the specs whose clocks have been moved to the frame
// interval. A spec joins the list with the commit that moves its clocks. The rule sees the spec's own lines; a
// retrying wait inside an action a clock calls is held by that action's `measuredClock` path.
const FRAME_INTERVAL_SPECS = [
  'tests/e2e/syntheticLargeLibrary/editTagsPostEditPerformance.spec.js',
];
const CLOCK_READ = /\b(?:performance|Date)\.now\(\)\s*-\s*[A-Za-z_$]|=\s*Date\.now\(\)\s*$/u;

function steppedClockEnds(source) {
  const lines = source.split(/\r?\n/u);
  const found = [];
  lines.forEach((line, index) => {
    if (!CLOCK_READ.test(line)) return;
    let start = index - 1;
    while (start >= 0 && !/^\s*(?:await\b|const\b|let\b|[A-Za-z_$][\w$.]*\s*(?:=|\.push\()\s*await\b)/u.test(lines[start])) start -= 1;
    const statement = lines.slice(Math.max(start, 0), index).join('\n');
    const defaultPoll = /\bexpect(?:\.soft)?\.poll\(/u.test(statement) && !/\bintervals\s*:/u.test(statement);
    const locatorAssertion = /\bawait expect(?:\.soft)?\([^\n]*\)\s*\.(?:not\.)?to[A-Z]\w*\(/u.test(statement);
    if (defaultPoll || locatorAssertion) found.push(`${index + 1}: ${lines[index].trim()}`);
  });
  return found;
}

test('the rule sees a clock that ends on a default poll or a locator assertion, and passes one that ends on the frame interval', () => {
  assert.deepEqual(steppedClockEnds(`
    const startedAt = performance.now();
    await expect.poll(async () => (
      Object.values(await page.read()).every(Boolean)
    ), { timeout: 60000 }).toBe(true);
    metrics.alignedMs = performance.now() - startedAt;
  `).length, 1);
  assert.deepEqual(steppedClockEnds(`
    await expect(dialog).toBeVisible({ timeout: 60000 });
    metrics.shellMs = performance.now() - startedAt;
  `).length, 1);
  assert.deepEqual(steppedClockEnds(`
    await expect.poll(() => read(), { timeout: 3000 }).toBe(true);
    metrics.committedMs = Date.now()
      - response.request().timing().startTime;
  `).length, 1);
  assert.deepEqual(steppedClockEnds(`
    await expect(dialog).toBeVisible();
    const startedAt = performance.now();
    probes.shell = await waitForMeasuredClockEnd(expect, () => dialog.isVisible(), { timeout: 60000 });
    metrics.shellMs = performance.now() - startedAt;
    await expect.poll(() => read(), { intervals: [16] }).toBe(true);
    metrics.laterMs = performance.now() - startedAt;
  `), []);
});

for (const specPath of FRAME_INTERVAL_SPECS) {
  test(`no measured clock of ${path.basename(specPath)} ends on a retrying wait with Playwright's own steps`, () => {
    const source = require('node:fs').readFileSync(path.join(__dirname, '..', '..', specPath), 'utf8');
    assert.deepEqual(steppedClockEnds(source), []);
    const editorOpens = source.match(/tagEditorActions\.waitForOpen\(/gu) || [];
    assert.equal(
      (source.match(/tagEditorActions\.waitForOpen\(\{[^}]*measuredClock: true/gu) || []).length,
      editorOpens.length,
      'each timed open of the tag editor ends on the frame interval',
    );
  });
}

// A clock can also be wrong without a stepped wait: timed by the test process around a wait on the page, it reads
// how long the page took to answer. The All Artists start-up ends are read on the page's clock instead.
function startupHydrationClocks(source) {
  const from = source.indexOf('export async function measureStartupSidebarHydration');
  const body = source.slice(from, source.indexOf('\nexport ', from + 1));
  return {
    body,
    timedByTheTestProcess: /measureActionTime\([\s\S]{0,120}?waitForSidebar(?:FullyHydrated|AndAllArtistsCountSynchronized)\(/u.test(body),
    readOnThePage: /fullSidebarMs = [^\n]*sinceEntryMs\(/u.test(body) && /fullCountSynchronizedMs = [^\n]*sinceEntryMs\(/u.test(body)
      && /end\.seenAtMs - entry\.seenAtMs/u.test(body),
  };
}

test('the All Artists start-up ends are read on the page\'s clock, never timed by the test process around a page wait', () => {
  const before = startupHydrationClocks(`
export async function measureStartupSidebarHydration(galleryActions, navigationPanelActions) {
  const fullSidebarMsPromise = measureActionTime(
    async () => {},
    async () => navigationPanelActions.waitForSidebarFullyHydrated(),
  );
}
export function next() {}`);
  assert.deepEqual([before.timedByTheTestProcess, before.readOnThePage], [true, false], 'the rule sees the old way');

  const helper = require('node:fs').readFileSync(
    path.join(__dirname, '..', 'e2e', 'helpers', 'allArtistsResponsivenessHelpers.js'), 'utf8',
  );
  const now = startupHydrationClocks(helper);
  assert.ok(now.body.length > 200, 'the start-up measurement is still where this rule looks');
  assert.deepEqual([now.timedByTheTestProcess, now.readOnThePage], [false, true]);
  assert.deepEqual(steppedClockEnds(now.body), []);
});
