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

test('the search-settled wait counts its own passes when asked, with no page read for the counting', async () => {
  const { SearchToolbar } = await import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'poms', 'searchToolbar.js')).href);
  // A view request stays in flight: every pass ends before any page read, so a page is never touched.
  const toolbar = { productionViewObserver: { read: () => ({ activeRequestCount: 1, pendingPayloadReadCount: 0 }) } };
  const passRecord = {};
  await assert.rejects(
    SearchToolbar.prototype.waitForQuerySettled.call(toolbar, 'query', { timeout: 120, passRecord }),
    /Timed out after 120 ms waiting for settled search query/u,
  );
  assert.ok(passRecord.passes >= 2 && passRecord.passes <= 6, JSON.stringify(passRecord));
  assert.equal(passRecord.waitingPasses, passRecord.passes);
  assert.ok(passRecord.totalMs >= 100 && passRecord.totalMs < 400, JSON.stringify(passRecord));
  // Unasked, the wait is as it was.
  await assert.rejects(SearchToolbar.prototype.waitForQuerySettled.call(toolbar, 'query', { timeout: 30 }), /Timed out after 30 ms/u);
});

test('the Edit Tags post-edit search writes its settle passes beside the frame clocks, not among them', () => {
  const source = require('node:fs').readFileSync(path.join(__dirname, '..', '..', FRAME_INTERVAL_SPECS[0]), 'utf8');
  assert.match(source, /waitForQuery\(ARTIST, \{ timeout: 60000, passRecord: searchSettlePasses \}\)/u);
  // clockProbes names the clocks taken once a frame; this clock is not one of them yet.
  assert.match(source, /details: \{ intervalsMs: \[\.\.\.MEASURED_CLOCK_PROBE_INTERVALS_MS\], clockProbes, waitPasses: \{ searchGalleryReadyMs: searchSettlePasses \}, editOpenDisturbances \}/u);
  assert.doesNotMatch(source, /clockProbes\.searchGalleryReadyMs/u);
});

// The selected-artist gallery check, run against a stand-in page.
async function selectedArtistGalleryCheck(pageState, artist, options) {
  const { GalleryActions } = await import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'actions', 'galleryActions.js')).href);
  let check;
  await GalleryActions.prototype.waitForSelectedArtistGallery.call({
    galleryPage: { artistHeadingSelector: 'heading', waitForPageCondition: async (callback, _options, selectors) => { check = () => callback(selectors); } },
  }, artist, options);
  const previous = { document: globalThis.document, location: globalThis.location };
  globalThis.document = {
    querySelectorAll: (selector) => (selector === 'heading' ? pageState.headings.map((textContent) => ({ textContent })) : []),
    querySelector: (selector) => (selector.includes('album-card') ? (pageState.cards ? {} : null)
      : selector.includes('artist-link.active') ? (pageState.activeRow ? { textContent: pageState.activeRow } : null) : null),
  };
  globalThis.location = { search: pageState.search || '' };
  try {
    return check();
  } finally {
    globalThis.document = previous.document;
    globalThis.location = previous.location;
  }
}

test('a first artist clicked from All Artists is not ready while the All Artists gallery still shows', async () => {
  // All Artists, a moment after the click: the tree row is selected, the old gallery still shows every artist.
  const allArtists = { headings: ['Fixture Artist A', 'Fixture Artist B'], cards: true, activeRow: 'Fixture Artist A' };
  const ownGallery = { headings: ['Fixture Artist A'], cards: true, activeRow: 'Fixture Artist A' };
  assert.equal(await selectedArtistGalleryCheck(allArtists, 'Fixture Artist A', { timeout: 1 }), true, 'the plain check passes on the old gallery');
  assert.equal(await selectedArtistGalleryCheck(allArtists, 'Fixture Artist A', { timeout: 1, requireExclusiveView: true }), false);
  assert.equal(await selectedArtistGalleryCheck(ownGallery, 'Fixture Artist A', { timeout: 1, requireExclusiveView: true }), true);

  const source = require('node:fs').readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'coldStartFirstPage.spec.js'), 'utf8');
  assert.match(source, /waitForSelectedArtistGallery\(firstArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u);
});

test('the artist-family search writes its settle passes too, and names no clock as taken once a frame', () => {
  const source = require('node:fs').readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'artistFamilyResponsiveness.spec.js'), 'utf8');
  assert.match(source, /waitForQuery\(SEARCH_QUERY, \{ timeout: 120000, passRecord: searchSettlePasses \}\)/u);
  assert.match(source, /key: 'measured-clock-probes',[\s\S]{0,200}details: \{ waitPasses: \{ searchGalleryReadyMs: searchSettlePasses \} \}/u);
  assert.doesNotMatch(source, /clockProbes/u);
});

// A name the checkpoint writes must be declared where the checkpoint can see it: the first run of the pass counter
// failed with "searchSettlePasses is not defined", because it was declared inside the block that measures.
test('what a spec writes into its measured-clock-probes checkpoint is declared in the test\'s own scope', () => {
  for (const file of ['editTagsPostEditPerformance.spec.js', 'artistFamilyResponsiveness.spec.js']) {
    const source = require('node:fs').readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', file), 'utf8').replace(/\r\n/gu, '\n');
    const at = source.indexOf("key: 'measured-clock-probes'");
    const checkpointIndent = /\n( *)await [\w.]+\.recordTimingCheckpoint\(\{\n\s+key: 'measured-clock-probes'/u.exec(source)[1].length;
    const details = /details: \{([^\n]*)\}/u.exec(source.slice(at))[1];
    const names = [...new Set([...details.matchAll(/(?:^|[\s{:,(.\[])([a-z][A-Za-z]+)(?=\s*[,}\])]|$)/gu)].map((match) => match[1]))]
      .filter((name) => new RegExp(`\\b(?:const|let) ${name}\\b`, 'u').test(source));
    assert.ok(names.includes('searchSettlePasses'), file);
    for (const name of names) {
      const declared = new RegExp(`\\n( *)(?:const|let) ${name}\\b`, 'u').exec(source.slice(0, at));
      assert.ok(declared, `${file}: ${name} is declared before the checkpoint`);
      assert.ok(declared[1].length <= checkpointIndent, `${file}: ${name} is declared in a block the checkpoint is outside of`);
    }
  }
});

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

test('the notification drawer and its pages end their clocks on the frame interval, on the condition they always had', () => {
  const spec = require('node:fs').readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'notificationHistoryPerformance.spec.js'), 'utf8').replace(/\r\n/gu, '\n');
  const drawer = spec.slice(spec.indexOf("'Open the first 50-row history page'"), spec.indexOf("'drawerOpenMs', drawerOpen.durationMs"));
  const pages = spec.slice(spec.indexOf("'Traverse every cursor page through native wheel input'"), spec.indexOf('paginationTimings.push(durationMs)'));
  for (const [name, part, condition] of [['drawer', drawer, '.loadedTasks > 0'], ['pages', pages, '.loadedTasks > previousCount']]) {
    assert.ok(part.length > 0, name);
    assert.doesNotMatch(part, /expect\.poll/u, name);
    assert.match(part, /await waitForMeasuredClockEnd\(/u, name);
    assert.ok(part.includes(condition), `${name}: ${condition}`);
    assert.match(part, /timeout: MEASURED_WAIT_TIMEOUT_MS/u, name);
  }
  // The recorded file finds the new way by the row's own key.
  assert.match(spec, /clockProbes: \{ drawerOpenMs: [^}]*paginationMaximumMs: /u);
  const rules = JSON.parse(require('node:fs').readFileSync(path.join(__dirname, '..', 'ci', 'performance-limit-rules.json'), 'utf8'));
  const times = JSON.parse(require('node:fs').readFileSync(path.join(__dirname, '..', 'ci', 'performance-times.json'), 'utf8'));
  for (const [id, ceiling] of [['notification-history.drawerOpenMs', 700], ['notification-history.paginationMs', 474]]) {
    assert.ok(rules.methodChanges[id], id);
    assert.equal(times[id].ci.hardCeilingMs, ceiling, id);
  }
});
