const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountProblematicFiles } = require('./support/problematicFilesPage.cjs');

// FTC-UTIL-PROBLEMS-010 (run 51153258270): with 100 rows shown and scrolled, the "Album not found" filter got a
// 3-item answer, yet its rows never showed and the list asked for no further page. Here the real Settings markup,
// runtime modules, menu handler and virtual list run in Chrome; every list, filter and detail answer is released
// by hand, in each order that can differ in time.
const OWNED = ['missing-a', 'missing-b', 'missing-c'];

// A page-side fetch: list pages past the first, Artist pages and unrelated reads answer at once; first pages,
// filter queries and details wait in window.pf until the test releases them (Artist pages too, once
// window.pf.holdArtists is set). A released answer can hold its body
// back (gate) so the test acts between the answer's arrival and its drawing.
function installServer() {
  const REASONS = ['Missing year', 'Album not found'];
  const album = (key, reason) => ({ key, name: `Album ${key}`, album_artist: `Artist ${key}`, problem_reasons: [reason], detail_loaded: false });
  let shown = Array.from({ length: 300 }, (_value, index) => album(`shown-${String(index).padStart(3, '0')}`, 'Missing year'));
  const owned = ['missing-a', 'missing-b', 'missing-c'].map(key => album(key, 'Album not found'));
  const respond = (body, gate = Promise.resolve()) => {
    const text = JSON.stringify(body);
    const response = new Response(text, { status: 200, headers: { 'content-type': 'application/json' } });
    response.json = () => gate.then(() => JSON.parse(text));
    return response;
  };
  const listPage = (from, count) => {
    const items = shown.slice(from, from + count);
    const next = from + items.length;
    return { complete: next >= shown.length, has_more: next < shown.length, next_cursor: String(next), items, problem_reason_types: REASONS };
  };
  window.pf = { requests: [], held: [], listPage, listOnly: (count) => { shown = shown.slice(0, count); } };
  window.fetch = async (input) => {
    const url = new URL(String(input?.url || input), location.href);
    const params = url.searchParams;
    const record = { path: url.pathname, query: url.search, at: performance.now() };
    window.pf.requests.push(record);
    if (url.pathname === '/utilities/problematic-files') {
      const artists = params.get('artists') === 'true';
      if (artists && !window.pf.holdArtists) return respond({ complete: true, has_more: false, items: [] });
      if (!artists && !params.has('q') && !params.has('reason') && params.has('cursor')) return respond(listPage(Number(params.get('cursor')), 50));
    }
    if (url.pathname !== '/utilities/problematic-files' && url.pathname !== '/utilities/problematic-files/detail') return respond({});
    return new Promise(resolve => window.pf.held.push({ ...record, kind: kindOf(url), arrive: (body, gate) => resolve(respond(body, gate)) }));
  };
  function kindOf(url) {
    if (url.pathname.endsWith('/detail')) return 'detail';
    if (url.searchParams.get('artists') === 'true') return 'artists';
    return url.searchParams.has('q') || url.searchParams.has('reason') ? 'query' : 'first-page';
  }
  // The body each held request gets: the first page re-reads its rows, a query answers the three albums.
  const bodyFor = (held) => {
    const params = new URLSearchParams(held.query);
    if (held.kind === 'detail') {
      const key = params.get('album_key');
      const item = [...shown, ...owned].find(entry => entry.key === key);
      return { ...item, detail_loaded: true, tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] };
    }
    if (held.kind === 'artists') return { complete: true, has_more: false, items: [] };
    if (held.kind === 'query') return { complete: true, has_more: false, items: owned, problem_reason_types: REASONS };
    const page = listPage(0, Number(params.get('limit') || 50));
    // A refresh read after the albums went missing can already list them among its rows.
    if (window.pf.refreshHoldsOwned) page.items = [...page.items.slice(0, page.items.length - owned.length), ...owned];
    return page;
  };
  // Answers the oldest held request of a kind; with gated, its body waits for window.pf.openGate().
  window.pfRelease = (kind, { gated = false } = {}) => {
    const index = window.pf.held.findIndex(held => held.kind === kind);
    if (index < 0) throw new Error(`No ${kind} is held: ${window.pf.held.map(held => held.kind + held.query).join(' | ')}`);
    const [held] = window.pf.held.splice(index, 1);
    let open;
    const gate = gated ? new Promise(resolve => { open = resolve; }) : undefined;
    window.pf.openGate = open || (() => {});
    held.arrive(bodyFor(held), gate);
    return held.query;
  };
}

const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
const held = (page, kind) => page.evaluate(kind => window.pf.held.filter(entry => entry.kind === kind).length, kind);
const listRow = (page, key) => page.locator(`#utility-problematic-list [data-problematic-album-key="${key}"]`);

// The state the E2E step leaves: 100 rows shown and scrolled, a detail loading, a live refresh asked.
async function reachFailingState(page, refreshAnswer) {
  await page.evaluate(() => { state.utility.activeTab = 'problematic-files'; openUtilityModal({ forceLoad: true }); });
  await expect.poll(() => held(page, 'first-page')).toBe(1);
  await page.evaluate(() => window.pfRelease('first-page'));
  await expect(listRow(page, 'shown-000')).toBeVisible();
  const list = page.locator('#utility-problematic-list');
  await list.evaluate(element => element.scrollTo(0, element.scrollHeight));
  await expect.poll(() => page.evaluate(() => state.utility.problematicFiles.length)).toBeGreaterThanOrEqual(100);
  await list.evaluate(element => element.scrollTo(0, Math.round(element.scrollHeight / 3)));
  await settle(page);
  // Releases any automatic detail, then selects a shown row so its detail is in flight.
  while (await held(page, 'detail')) await page.evaluate(() => window.pfRelease('detail'));
  const target = page.locator('#utility-problematic-list [data-problematic-album-key^="shown-"]').nth(3);
  await target.click();
  await expect.poll(() => held(page, 'detail')).toBe(1);
  await page.evaluate(() => { void loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true }); });
  await expect.poll(() => held(page, 'first-page')).toBe(1);
  if (refreshAnswer === 'before the filter') await page.evaluate(() => window.pfRelease('first-page'));
}

async function chooseMissingAlbumsFilter(page) {
  await page.locator('#utility-problem-filter-button').click();
  await page.locator('#utility-problem-filter-menu [data-problem-filter-value="Album not found"]').click();
  await expect.poll(() => held(page, 'query')).toBe(1);
}

// Answers everything still held (a reschedule may ask again), until nothing is held or in flight.
async function quiesce(page) {
  for (let round = 0; round < 20; round += 1) {
    await settle(page);
    const kinds = await page.evaluate(() => window.pf.held.map(entry => entry.kind));
    const pending = await page.evaluate(() => Boolean(state.utility.problematicServerSearchPendingQuery));
    if (!kinds.length && !pending) return;
    for (const kind of kinds) await page.evaluate(kind => window.pfRelease(kind), kind);
    if (!kinds.length) await page.waitForTimeout(300);
  }
}

const ORDERS = [];
for (const refreshAnswer of ['before the filter', 'before the answer', 'before the answer, holding the three albums', 'after the answer']) {
  for (const detailAnswer of ['before the answer', 'after the answer']) {
    for (const between of ['nothing', 'a list scroll', 'a window resize']) ORDERS.push({ refreshAnswer, detailAnswer, between });
  }
}

for (const order of ORDERS) {
  test(`a filter answer after 100 scrolled rows, refresh answered ${order.refreshAnswer}, detail ${order.detailAnswer}, ${order.between} before the draw: the three rows show and paging goes on`, async ({ page }) => {
    const errors = await mountProblematicFiles(page, installServer);
    await reachFailingState(page, order.refreshAnswer);
    await chooseMissingAlbumsFilter(page);
    if (order.refreshAnswer.startsWith('before the answer')) {
      await page.evaluate(holds => { window.pf.refreshHoldsOwned = holds; window.pfRelease('first-page'); }, order.refreshAnswer.includes('holding'));
      if (order.refreshAnswer.includes('holding')) {
        await expect.poll(() => page.evaluate(keys => keys.every(key => state.utility.problematicFiles.some(item => item.key === key)), OWNED),
          'the refreshed list holds the three albums').toBe(true);
      }
    }
    if (order.detailAnswer === 'before the answer') await page.evaluate(() => window.pfRelease('detail'));

    const answeredAt = await page.evaluate(() => { window.pfRelease('query', { gated: true }); return performance.now(); });
    await settle(page);
    if (order.between === 'a list scroll') {
      await page.locator('#utility-problematic-list').evaluate(element => element.scrollTo(0, Math.max(0, element.scrollTop - 400)));
    } else if (order.between === 'a window resize') {
      await page.setViewportSize({ width: 1180, height: 700 });
    }
    await settle(page);
    await page.evaluate(() => window.pf.openGate());
    await settle(page);
    if (order.refreshAnswer === 'after the answer') await page.evaluate(() => window.pfRelease('first-page'));
    if (order.detailAnswer === 'after the answer') await page.evaluate(() => window.pfRelease('detail'));
    await quiesce(page);

    for (const key of OWNED) await expect(listRow(page, key), `${key} is drawn in the list`).toBeInViewport();
    await expect(page.locator('#utility-problematic-list [data-problematic-album-key^="shown-"]')).toHaveCount(0);
    const pagedAfter = await page.evaluate(at => window.pf.requests
      .filter(request => request.at > at && /[?&]cursor=/.test(request.query) && !/[?&](q|reason|artists)=/.test(request.query)).length, answeredAt);
    expect(pagedAfter, 'a filter answered by the server does not read on through the whole list').toBeLessThanOrEqual(1);
    expect(await page.evaluate(() => state.utility.problematicServerSearchPendingQuery)).toBe('');
    expect(errors).toEqual([]);
  });
}

// FTC-UTIL-PROBLEMS-007 (run 52165436730): a repaired album left a list scrolled to its end while a refresh had
// "Loading more results…" under the last row. That line counted as height the list keeps, so its end one moment
// later moved the rows above the repaired album.
for (const accepted of ['while the refresh still loads', 'before the refresh answers']) {
  test(`a repaired album leaves a list at its end without moving it, its save accepted ${accepted}`, async ({ page }) => {
    const errors = await mountProblematicFiles(page, installServer);
    await page.evaluate(() => {
      window.pf.listOnly(24);
      state.utility.activeTab = 'problematic-files';
      openUtilityModal({ forceLoad: true });
    });
    await expect.poll(() => held(page, 'first-page')).toBe(1);
    await page.evaluate(() => window.pfRelease('first-page'));
    await expect(listRow(page, 'shown-000')).toBeVisible();
    await quiesce(page);
    const list = page.locator('#utility-problematic-list');
    await list.evaluate(element => element.scrollTo(0, element.scrollHeight));
    await settle(page);
    await listRow(page, 'shown-023').click();
    await expect.poll(() => held(page, 'detail')).toBe(1);
    await quiesce(page);
    await list.evaluate(element => element.scrollTo(0, element.scrollHeight));
    await settle(page);
    // parity-check: allow-read-only-measurement-evaluate -- read the list's offset and one row's place in it
    const place = () => list.evaluate(element => ({
      scrollTop: element.scrollTop,
      previousTop: element.querySelector('[data-problematic-album-key="shown-022"]').getBoundingClientRect().top
        - element.getBoundingClientRect().top,
    }));
    const before = await place();
    expect(before.scrollTop).toBeGreaterThan(100);

    await page.evaluate(() => {
      window.pf.holdArtists = true;
      claimProblematicSaveTaskMutation('repair', findProblematicItemByKey('shown-023'), 'shown-023');
      // A refresh that was asked for: it reads the Artist rows again too, a background one keeps them.
      void loadProblematicFiles(true, { preserveSelectedDetail: true });
    });
    await expect.poll(() => held(page, 'first-page')).toBe(1);
    const acceptSave = () => page.evaluate(async () => {
      window.pf.listOnly(23);
      await settleProblematicSaveTaskMutation('repair', { reconcileSelection: true, problematicAlbum: null });
    });
    if (accepted === 'before the refresh answers') await acceptSave();
    await page.evaluate(() => window.pfRelease('first-page'));
    await expect.poll(() => held(page, 'artists')).toBe(1);
    if (accepted === 'while the refresh still loads') await acceptSave();
    await settle(page);
    await expect(list.locator('[data-problematic-list-footer]')).toHaveCount(1);
    await quiesce(page);

    await expect(list.locator('[data-problematic-list-footer]')).toHaveCount(0);
    await expect(listRow(page, 'shown-023')).toHaveCount(0);
    await expect(list.locator('.is-active')).toHaveCount(0);
    const after = await place();
    expect(Math.abs(after.scrollTop - before.scrollTop)).toBeLessThanOrEqual(1);
    expect(Math.abs(after.previousTop - before.previousTop)).toBeLessThanOrEqual(1);
    expect(errors).toEqual([]);
  });
}
