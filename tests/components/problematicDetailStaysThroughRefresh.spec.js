const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountProblematicFiles } = require('./support/problematicFilesPage.cjs');

// FTC-UTIL-PROBLEMS-026: an entry opened from a search stays drawn while other albums change. Each change moves the
// index revision and the status poll reads the list again; the open detail used to fall back to "Loading" and the
// page read on through the whole list, 50 albums at a time, every time. Here the real runtime modules run in Chrome
// with a server that answers after a short delay; an observer records every state the detail and the list pass through.
const REFRESHES = 4;
const LABEL = 'Data Correction Needed';

// The library: 600 albums, of which the search finds one that sorts last, and 300 albums listed for a correction only.
function installLibrary({ changedRow = false } = {}) {
  const album = (key, reason) => ({ key, name: `Album ${key}`, album_artist: `Artist ${key}`, problem_reasons: [reason], detail_loaded: false });
  const albums = Array.from({ length: 600 }, (_value, index) => album(`plain-${String(index).padStart(3, '0')}`, 'Missing year'));
  albums.push(album('zulu-target', 'Missing year'));
  const corrections = Array.from({ length: 300 }, (_value, index) => {
    const key = `fix-${String(index).padStart(3, '0')}${index === 250 ? '-target' : ''}`;
    return { key: `musicbrainz-correction:${key}`, entity_kind: 'musicbrainz_correction', name: `Album ${key}`,
      album_artist: `Artist ${key}`, year: 2012, problem_reasons: ['Data Correction Needed'], detail_loaded: false,
      musicbrainz_correction: { album_key: key, correction_count: 2, auto_count: 0, review_count: 2 } };
  });
  window.library = { requests: [], searches: 0, state: 'pending' };
  window.fetch = async (input) => {
    const url = new URL(String(input?.url || input), location.href);
    const params = url.searchParams;
    window.library.requests.push(url.pathname + url.search);
    await new Promise((resolve) => setTimeout(resolve, 30));
    const respond = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
    if (url.pathname === '/utilities/problematic-files/detail') {
      const item = albums.find((entry) => entry.key === params.get('album_key'));
      return respond({ ...item, detail_loaded: true, tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] });
    }
    if (url.pathname === '/utilities/problematic-files') {
      if (params.get('artists') === 'true') return respond({ complete: true, has_more: false, items: [] });
      const reasons = params.getAll('reason');
      if (params.has('q') || reasons.length) {
        window.library.searches += 1;
        const found = albums.filter((entry) => (!params.has('q') || entry.key.includes(params.get('q')))
          && (!reasons.length || entry.problem_reasons.some((reason) => reasons.includes(reason))));
        return respond({ complete: true, has_more: false,
          items: found.map((entry) => (changedRow ? { ...entry, search_text: `read ${window.library.searches}` } : entry)) });
      }
      const from = Number(params.get('cursor') || 0);
      const items = albums.slice(from, from + Number(params.get('limit') || 50));
      const next = from + items.length;
      return respond({ complete: next >= albums.length, has_more: next < albums.length, next_cursor: String(next), items,
        problem_reason_types: ['Missing year', 'Data Correction Needed'],
        musicbrainz_correction_album_count: window.library.correctionCount ?? corrections.length });
    }
    if (url.pathname === '/api/musicbrainz/corrections/albums') {
      const from = Number(params.get('offset'));
      const found = corrections.filter((entry) => entry.key.includes(params.get('query') || ''));
      const items = found.slice(from, from + 100);
      return respond({ items, total: found.length, next_offset: from + 100 < found.length ? from + 100 : null });
    }
    if (url.pathname === '/api/musicbrainz/corrections') {
      return respond({ correction: { album_key: params.get('album_key'), corrections: [{ field: 'title', label: 'Track 3 title',
        disc_number: 1, track_number: 3, current_value: 'Requiem', proposed_value: 'Réquiem', mode: 'review', state: window.library.state }] } });
    }
    return respond({});
  };
}

async function openSearched(page, options, { query, key, text, filter = '' }) {
  const errors = await mountProblematicFiles(page, installLibrary, options);
  // The page's startup (bootstrap-init.js) hands typing in the search box to the list.
  await page.evaluate(() => attachUtilityModalEvents());
  await page.evaluate(() => {
    state.utility.activeTab = 'problematic-files';
    openUtilityModal({ forceLoad: true });
  });
  await expect.poll(() => page.evaluate(() => state.utility.loaded)).toBe(true);
  // Settings opens without a filter: it is chosen once the list is there.
  if (filter) await page.evaluate((reason) => { state.utility.selectedProblemFilters = [normalizeProblemFilterReason(reason)]; }, filter);
  await page.locator('#utility-problematic-search').fill(query);
  const row = page.locator(`#utility-problematic-list [data-problematic-album-key="${key}"]`);
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.locator('#utility-problematic-detail')).toContainText(text);
  await page.waitForTimeout(400);
  // Every state the detail and the row pass through from here on.
  await page.evaluate(({ shown, rowKey }) => {
    const detail = document.getElementById('utility-problematic-detail');
    const list = document.getElementById('utility-problematic-list');
    window.lost = [];
    window.openNode = detail.firstElementChild;
    window.library.requests.length = 0;
    new MutationObserver(() => {
      if (!detail.textContent.includes(shown)) window.lost.push(`detail: ${detail.textContent.trim().slice(0, 80)}`);
      if (!list.querySelector(`[data-problematic-album-key="${rowKey}"]`)) window.lost.push(`list: ${list.textContent.trim().slice(0, 80)}`);
    }).observe(document.getElementById('utility-modal'), { childList: true, subtree: true, characterData: true });
  }, { shown: text, rowKey: key });
  return errors;
}

// As the status poll does once another album's change moved the index revision.
async function refresh(page, times = REFRESHES) {
  for (let count = 0; count < times; count += 1) {
    await page.evaluate(() => loadProblematicFiles(true, { preserveSelectedDetail: true, keepUnchangedDetail: true }));
    await page.waitForTimeout(500);
  }
}

const seen = (page) => page.evaluate(() => ({ lost: window.lost, requests: window.library.requests,
  sameNode: window.openNode === document.getElementById('utility-problematic-detail').firstElementChild }));
const pagesOf = (requests) => requests.filter((url) => /^\/utilities\/problematic-files\?.*cursor=[^&]/.test(url) && !/artists=/.test(url));

test('FTC-UTIL-PROBLEMS-026 a searched album stays open, untouched, while other albums change', async ({ page }) => {
  const errors = await openSearched(page, {}, { query: 'zulu', key: 'zulu-target', text: 'Album zulu-target' });
  await refresh(page);
  const { lost, requests, sameNode } = await seen(page);
  expect(lost, 'the open detail and its row never left the screen').toEqual([]);
  expect(sameNode, 'the detail was not drawn again').toBe(true);
  expect(requests.filter((url) => url.includes('/detail'))).toEqual([]);
  expect(pagesOf(requests), 'a search never reads on through the whole list').toEqual([]);
  expect(errors).toEqual([]);
});

test('FTC-UTIL-PROBLEMS-026 a searched album whose own row changed is read again behind the detail shown', async ({ page }) => {
  await openSearched(page, { changedRow: true }, { query: 'zulu', key: 'zulu-target', text: 'Album zulu-target' });
  await refresh(page);
  const { lost, requests } = await seen(page);
  expect(lost).toEqual([]);
  expect(requests.filter((url) => url.includes('/detail')).length).toBe(REFRESHES);
});

for (const counts of ['stays', 'moves']) {
  test(`FTC-UTIL-PROBLEMS-026 a data correction found past the first page stays open while the number of such albums ${counts}`, async ({ page }) => {
    const errors = await openSearched(page, {}, { filter: LABEL, query: '-target', key: 'musicbrainz-correction:fix-250-target', text: 'Requiem' });
    for (let count = 0; count < REFRESHES; count += 1) {
      if (counts === 'moves') await page.evaluate((next) => { window.library.correctionCount = next; }, 299 - count);
      await refresh(page, 1);
    }
    const { lost, requests, sameNode } = await seen(page);
    expect(lost, 'the open detail and its row never left the screen').toEqual([]);
    expect(sameNode).toBe(true);
    if (counts === 'stays') expect(requests.filter((url) => url.includes('/corrections/albums'))).toEqual([]);
    expect(errors).toEqual([]);
  });
}

test('FTC-UTIL-PROBLEMS-026 a data correction changed by its own button shows the new state without "Loading"', async ({ page }) => {
  await openSearched(page, {}, { filter: LABEL, query: '-target', key: 'musicbrainz-correction:fix-250-target', text: 'Requiem' });
  await page.evaluate(async () => {
    window.library.state = 'undone';
    await reloadProblematicCorrectionAlbum(selectedProblematicItem());
  });
  await expect(page.locator('#utility-problematic-detail')).toContainText('Undone');
  expect((await seen(page)).lost).toEqual([]);
});
