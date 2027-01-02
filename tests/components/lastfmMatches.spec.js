const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// Last.fm matches in Problematic Files: the page's own Settings, list, tables and floating window over a stand-in
// server that keeps the choices.
const SONGS = [
  { id: 501, title: 'Harbour Lights (live)', artist: 'The Lanterns', album: 'Quay Sessions', folder: '', disc: null, year: 1999, length: 251, cover_url: '', labels: [] },
  { id: 502, title: 'Harbour Lights', artist: 'Lantern Trio', album: '', folder: 'Demos', disc: 2, year: null, length: 190, cover_url: '', labels: ['different_length', 'another_artist'] },
];

function createServer({ need = 120, canChoose = true } = {}) {
  const item = (id, section) => ({ id, artist: `Artist ${id}`, title: id % 7 ? `Song ${id}` : `Song ${id} with a name long enough to take a second line of its narrow column`,
    album: `Album ${id}`, length: id % 5 === 0 ? 0 : 200 + id, plays: 1000 - id, reason: 'similar_title', counted: null, choice: null,
    ...(section === 'version' ? { reason: 'other_version', counted: SONGS[1] } : {}) });
  const lists = {
    need: Array.from({ length: need }, (_, index) => item(index + 1, 'need')),
    version: [item(901, 'version')], split: [], none: [],
  };
  const server = { requests: [], hold: null, fail: null, choices: new Map() };
  const all = () => Object.values(lists).flat().map((row) => ({ ...row, choice: server.choices.get(row.id) || null }));
  const summary = () => ({ available: true, plays: 5000, placed: 4000 + server.choices.size, missing_albums: 2, no_count: { unknown: 60, various: 1, untitled: 0, unheard: 0, missing: 1 },
    sections: { need: lists.need.filter((row) => !server.choices.has(row.id)).length, version: 1, split: 0, none: 0, yours: server.choices.size } });
  const page = (rows, query, words) => {
    const found = rows.filter((row) => words(row).toLowerCase().includes((query.get('q') || '').toLowerCase()));
    const start = Number(query.get('after') || 0);
    return { items: found.slice(start, start + 50), next: start + 50 < found.length ? String(start + 50) : null, total: found.length };
  };
  server.answer = async ({ path, query, method, body }) => {
    if (path === '/utilities/problematic-files') {
      return { ok: true, complete: true, items: ['one', 'two'].map((key) => ({ key, name: `Album ${key}`, album_artist: 'Someone', detail_loaded: false, detail_loading_deferred: true, problem_reasons: ['Missing cover art'] })) };
    }
    if (!path.startsWith('/utilities/lastfm/')) return null;
    server.requests.push(`${method} ${path.slice('/utilities/lastfm/'.length)}?${query}`);
    if (server.hold?.(path, query)) await server.held;
    if (server.fail?.(path, query, method)) return { httpStatus: 409, error: 'This is not the song you played.' };
    if (path.endsWith('/summary')) return { ...summary(), can_choose: canChoose };
    if (path.endsWith('/missing-albums')) {
      return page([{ id: 1, album: 'First Tide', artist: 'The Lanterns', songs: 9, plays: 120, counted: 14 }, { id: 2, album: 'Low Water', artist: 'Lantern Trio', songs: 1, plays: 1, counted: 0 }],
        query, (row) => `${row.album} ${row.artist}`);
    }
    if (path.endsWith('/no-count')) {
      const song = (index, section) => ({ id: index, title: `${section} song ${index}`, artist: section === 'unknown' ? 'Unknown Artist' : 'Various',
        album: index % 2 ? 'Quay Sessions' : '', folder: index % 2 ? '' : 'Demos', disc: null, year: index % 2 ? 1999 : null, length: 200 + index });
      const section = query.get('section');
      return page(Array.from({ length: { unknown: 60, various: 1, missing: 1 }[section] || 0 }, (_, index) => song(index + 1, section)), query, (row) => row.title);
    }
    const [, id, action] = path.match(/matches\/(\d+)\/(songs|choice)$/) || [];
    if (action === 'songs') {
      const typed = query.get('q');
      return { length: 210, songs: typed === 'none' ? [] : typed ? [{ ...SONGS[0], title: `Found ${typed}` }] : SONGS, more: typed === 'many' ? 12 : 0, others: typed ? 3 : 0 };
    }
    if (action === 'choice') {
      if (method === 'DELETE') server.choices.delete(Number(id));
      else server.choices.set(Number(id), { song: SONGS.find((song) => song.id === body.song_id) || null });
      return { item: all().find((row) => row.id === Number(id)), summary: { ...summary(), can_choose: true } };
    }
    const section = query.get('section');
    return page(section === 'yours' ? all().filter((row) => row.choice) : all().filter((row) => lists[section].some((kept) => kept.id === row.id) && !row.choice),
      query, (row) => `${row.title} ${row.artist}`);
  };
  return server;
}

// The page's clock stands still: each step lets waits and animation frames come due.
async function settle(page) {
  for (let turn = 0; turn < 4; turn += 1) {
    await page.clock.runFor(150);
    await page.evaluate(() => new Promise((resolve) => { const channel = new MessageChannel(); channel.port1.onmessage = resolve; channel.port2.postMessage(0); }));
  }
}

async function openMatches(page, server, { phone = false, entry = 'lastfm:matches' } = {}) {
  const errors = await mountPageRuntime(page, server.answer, { everyStyle: true, ...(phone ? { viewport: { width: 390, height: 800 } } : {}) });
  if (phone) {
    // The phone page's frame: its header's parts and the outlet that Settings moves into.
    await page.evaluate(() => {
      const ids = ['mobile-back-button', 'mobile-library-button', 'mobile-page-title', 'mobile-page-summary', 'mobile-settings-actions', 'mobile-settings-button'];
      document.getElementById('shell-main-surface').insertAdjacentHTML('beforeend', `<div id="mobile-page-header">${
        ids.map((id) => `<span id="${id}"></span>`).join('')}</div><div class="mobile-page-outlet" id="mobile-page-outlet"></div>`);
    });
  }
  await page.evaluate(() => { state.utility.activeTab = 'problematic-files'; openUtilityModal(); });
  await settle(page);
  await page.locator(`[data-problematic-album-key="${entry}"]`).click();
  await settle(page);
  return errors;
}

const row = (page, key) => page.locator(`[data-lastfm-row="${key}"]`);
const songs = (page) => page.locator('[data-lastfm-song]');
const undo = (page) => page.locator('[data-lastfm-undo]:visible');

test.describe('PC', () => {
  test('two entries open the lists; a section reads its first page once it is open and only rows near the screen are mounted', async ({ page }) => {
    const server = createServer();
    const errors = await openMatches(page, server);
    const entry = page.locator('[data-problematic-album-key="lastfm:matches"]');
    await expect(entry).toContainText('121 songs not matched');
    await expect(entry).toHaveClass(/is-selected/);
    await expect(entry.locator('.lastfm-mark svg')).toBeVisible();
    await expect(page.locator('.utility-rule-description')).toHaveText('4,000 of your 5,000 plays have a song in your library. Match the others here.');
    await expect(row(page, 'need:1')).toContainText('Similar title');
    await expect(row(page, 'need:5').locator('[data-cdt-column="length"]')).toHaveText('–');
    expect(server.requests.filter((request) => request.includes('section=')).every((request) => request.includes('section=need'))).toBe(true);
    expect(await page.locator('[data-lastfm-row]').count()).toBeLessThan(60);

    const toggle = page.locator('[data-utility-section-toggle="lastfm:need"]');
    await toggle.click();
    await expect(row(page, 'need:1')).toBeHidden();
    await page.locator('[data-utility-section-toggle="lastfm:version"]').click();
    await settle(page);
    await expect(row(page, 'version:901').locator('[data-cdt-column="why"]')).toContainText('Lantern Trio · Folder “Demos” · Disc 2 · 3:10');
    await expect(row(page, 'version:901').locator('[data-cdt-column="why"] .utility-track-problem-chip')).toHaveText(['Different length', 'Another artist']);
    expect(errors).toEqual([]);
  });

  test('scrolling reads the later pages, keeps rows of different heights in place and the next heading near its own', async ({ page }) => {
    const server = createServer();
    const errors = await openMatches(page, server);
    const detail = page.locator('#utility-problematic-detail');
    const heading = () => page.locator('[data-utility-section-toggle="lastfm:version"]').evaluate((node) => Math.round(node.getBoundingClientRect().top + document.getElementById('utility-problematic-detail').scrollTop));
    const before = await heading();
    let compared = 0;
    for (let step = 0; step < 14; step += 1) {
      const kept = page.locator('[data-lastfm-row]').nth(10);
      const key = await kept.getAttribute('data-lastfm-row');
      const top = (await kept.boundingBox()).y;
      await detail.evaluate((node) => { node.scrollTop += 200; });
      await settle(page);
      // A row that left the mounted ones has no place to compare.
      const moved = await row(page, key).count() ? await row(page, key).boundingBox() : null;
      compared += moved ? 1 : 0;
      if (moved) expect(Math.abs(moved.y - (top - 200)), `row ${key}`).toBeLessThanOrEqual(2);
    }
    expect(compared).toBeGreaterThan(7);
    await detail.evaluate((node) => { node.scrollTop = node.scrollHeight; });
    await settle(page);
    await settle(page);
    await expect(row(page, 'need:120')).toBeVisible();
    expect(Math.abs(await heading() - before)).toBeLessThan(200);
    const pages = server.requests.filter((request) => request.includes('section=need'));
    expect(pages.length).toBe(3);
    expect(errors).toEqual([]);
  });

  test('one window: another song loads where it stands, and the same row closes it', async ({ page }) => {
    const errors = await openMatches(page, createServer());
    const floating = page.locator('.floating-window');
    await row(page, 'need:1').locator('.utility-rule-album-title').first().click();
    await settle(page);
    await expect(floating).toContainText('Song 1');
    await expect(floating).toContainText('Artist 1 · Album 1');
    await expect(floating).toContainText('3:30 on Last.fm');
    await expect(page.locator('#lastfm-song-search')).toBeFocused();
    await expect(row(page, 'need:1').locator('[data-lastfm-find]')).toHaveAttribute('aria-expanded', 'true');
    const bar = await floating.locator('.floating-window__bar').boundingBox();
    await page.mouse.move(bar.x + 60, bar.y + 10);
    await page.mouse.down();
    await page.mouse.move(120, 140);
    await page.mouse.up();
    const dragged = await floating.boundingBox();
    await row(page, 'need:3').locator('[data-lastfm-find]').click();
    await settle(page);
    await expect(floating).toHaveCount(1);
    await expect(floating.locator('.floating-window__title')).toHaveText('Song 3');
    const after = await floating.boundingBox();
    expect([after.x, after.y]).toEqual([dragged.x, dragged.y]);
    await expect(row(page, 'need:1').locator('[data-lastfm-find]')).toHaveAttribute('aria-expanded', 'false');
    await row(page, 'need:3').locator('[data-cdt-column="plays"]').click();
    await expect(floating).toHaveCount(0);
    await row(page, 'need:3').locator('[data-lastfm-find]').click();
    await page.keyboard.press('Escape');
    await expect(floating).toHaveCount(0);
    await expect(page.locator('#utility-modal')).toBeVisible();
    expect(errors).toEqual([]);
  });

  test('a choice shows at once in the row and the numbers, can be changed, and pressing it again takes it back', async ({ page }) => {
    const server = createServer();
    const errors = await openMatches(page, server);
    await row(page, 'need:1').locator('[data-lastfm-find]').click();
    await settle(page);
    await page.locator('.floating-window').evaluate((node) => { node.dataset.same = '1'; });
    const other = await row(page, 'need:2').elementHandle();
    const why = row(page, 'need:1').locator('[data-cdt-column="why"]');
    await songs(page).first().click();
    await expect(why).toContainText('Harbour Lights (live)');
    await expect(songs(page).first()).toHaveClass(/is-selected/);
    await expect(page.locator('[data-problematic-album-key="lastfm:matches"]')).toContainText('120 songs not matched');
    await expect(page.locator('[data-utility-section-toggle="lastfm:yours"]')).toContainText('Chosen by you (1)');
    await page.locator('[data-lastfm-none]').click();
    await expect(why).toContainText('Not in my library');
    await expect(songs(page).first()).not.toHaveClass(/is-selected/);
    await expect(page.locator('[data-lastfm-none]')).toHaveAttribute('aria-pressed', 'true');
    await page.locator('[data-lastfm-none]').click();
    await expect(why).toContainText('Similar title');
    await expect(page.locator('[data-utility-section-toggle="lastfm:yours"]')).toContainText('Chosen by you (0)');
    // The window and the other rows stood all along.
    await settle(page);
    await expect(page.locator('.floating-window[data-same="1"]')).toBeVisible();
    expect(await other.evaluate((node) => node.isConnected)).toBe(true);
    expect(server.requests.filter((request) => request.includes('/choice')).map((request) => request.split(' ')[0])).toEqual(['PUT', 'PUT', 'DELETE']);
    expect(errors).toEqual([]);
  });

  test('Undo stands beside the choice alone and gives the name back to the matching', async ({ page }) => {
    const server = createServer();
    const errors = await openMatches(page, server);
    await row(page, 'need:1').locator('[data-lastfm-find]').click();
    await settle(page);
    const why = row(page, 'need:1').locator('[data-cdt-column="why"]');
    await expect(undo(page)).toHaveCount(0);
    await songs(page).nth(1).click();
    await expect(undo(page)).toHaveText('Undo');
    await expect(undo(page)).toBeEnabled();
    const [song, button, box] = await Promise.all([songs(page).nth(1), undo(page), page.locator('.floating-window')].map((part) => part.boundingBox()));
    expect(button.x).toBeGreaterThanOrEqual(song.x + song.width);
    expect(button.x + button.width).toBeLessThanOrEqual(box.x + box.width);
    expect(Math.abs((button.y + button.height / 2) - (song.y + song.height / 2))).toBeLessThanOrEqual(1);
    await undo(page).click();
    await expect(why).toContainText('Similar title');
    await expect(undo(page)).toHaveCount(0);
    await expect(songs(page).nth(1)).not.toHaveClass(/is-selected/);
    await expect(songs(page).nth(1)).toBeFocused();
    await expect(page.locator('[data-utility-section-toggle="lastfm:yours"]')).toContainText('Chosen by you (0)');
    await page.locator('[data-lastfm-none]').click();
    await expect(undo(page)).toHaveAttribute('data-lastfm-undo', 'none');
    await expect(undo(page)).toBeEnabled();
    await undo(page).click();
    await expect(why).toContainText('Similar title');
    await expect(page.locator('[data-lastfm-none]')).toHaveAttribute('aria-pressed', 'false');
    expect(server.requests.filter((request) => request.includes('/choice')).map((request) => request.split(' ')[0])).toEqual(['PUT', 'DELETE', 'PUT', 'DELETE']);
    expect(errors).toEqual([]);
  });

  test('a refused choice is undone on screen and says why', async ({ page }) => {
    const server = createServer();
    await openMatches(page, server);
    await row(page, 'need:1').locator('[data-lastfm-find]').click();
    await settle(page);
    server.fail = (path) => path.endsWith('/choice');
    await songs(page).first().click();
    await expect(page.locator('#toast-layer')).toContainText('This is not the song you played.');
    await expect(songs(page).first()).not.toHaveClass(/is-selected/);
    await expect(undo(page)).toHaveCount(0);
    await expect(row(page, 'need:1').locator('[data-cdt-column="why"]')).toContainText('Similar title');
  });

  test('a late reply for other words is dropped', async ({ page }) => {
    const server = createServer();
    await openMatches(page, server);
    await row(page, 'need:1').locator('[data-lastfm-find]').click();
    await settle(page);
    let release;
    server.held = new Promise((resolve) => { release = resolve; });
    server.hold = (path, query) => query.get('q') === 'slow';
    await page.locator('#lastfm-song-search').fill('slow');
    await settle(page);
    await page.locator('#lastfm-song-search').fill('many');
    await settle(page);
    await expect(page.locator('[data-lastfm-offers]')).toContainText('Found many');
    await expect(page.locator('[data-lastfm-offers]')).toContainText('12 more. Type more words to narrow it down.');
    await expect(page.locator('[data-lastfm-offers]')).toContainText('3 other songs found, but they are not this song.');
    release();
    await settle(page);
    await expect(page.locator('[data-lastfm-offers]')).not.toContainText('Found slow');
    await page.locator('#lastfm-song-search').fill('none');
    await settle(page);
    await expect(songs(page)).toHaveCount(0);
  });

  test('the filter reads the lists again and a list that cannot be read offers another try', async ({ page }) => {
    const server = createServer();
    await openMatches(page, server);
    await page.locator('#lastfm-filter').fill('song 77');
    await settle(page);
    await expect(page.locator('[data-lastfm-row]')).toHaveCount(1);
    await expect(row(page, 'need:77')).toBeVisible();
    await page.locator('#lastfm-filter').fill('nothing like it');
    await settle(page);
    await expect(page.locator('[data-lastfm-list="need"]')).toContainText('No songs match your filter.');
    server.fail = (path) => path.endsWith('/matches');
    await page.locator('#lastfm-filter').fill('');
    await settle(page);
    await expect(page.locator('[data-lastfm-list="need"]')).toContainText('These songs could not be read.');
    server.fail = null;
    await page.locator('[data-lastfm-retry]').click();
    await settle(page);
    await expect(row(page, 'need:1')).toBeVisible();
  });

  test('without the permission the lists have no looking glass and no choice', async ({ page }) => {
    await openMatches(page, createServer({ canChoose: false }));
    await expect(page.locator('[data-cdt-row-key="need:1"]')).toBeVisible();
    await expect(page.locator('[data-lastfm-find]')).toHaveCount(0);
    await page.locator('[data-cdt-row-key="need:1"]').click();
    await expect(page.locator('.floating-window')).toHaveCount(0);
  });

  test('the missing albums, and leaving for an album entry closes what was open', async ({ page }) => {
    const errors = await openMatches(page, createServer(), { entry: 'lastfm:missing-albums' });
    await expect(page.locator('[data-cdt-row-key="albums:1"]')).toContainText('First Tide');
    await expect(page.locator('[data-cdt-row-key="albums:1"] [data-cdt-column="why"]')).toHaveText('14 plays');
    await expect(page.locator('[data-cdt-row-key="albums:2"] [data-cdt-column="why"]')).toHaveText('–');
    await page.locator('[data-problematic-album-key="lastfm:matches"]').click();
    await settle(page);
    await row(page, 'need:1').locator('[data-lastfm-find]').click();
    await settle(page);
    await page.locator('[data-problematic-album-key="two"]').click();
    await settle(page);
    await expect(page.locator('.floating-window')).toHaveCount(0);
    await expect(page.locator('[data-lastfm-view]')).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  test('the songs without a public count stand in their own entry, by reason, and can be filtered', async ({ page }) => {
    const server = createServer();
    const errors = await openMatches(page, server, { entry: 'lastfm:no-count' });
    await expect(page.locator('[data-problematic-album-key="lastfm:no-count"]')).toContainText('62 songs');
    await expect(page.locator('.lastfm-matches .utility-detail-title')).toHaveText('No public count');
    await expect(page.locator('.lastfm-matches .utility-detail-section-title')).toHaveText([
      'Unknown artist (60)', 'Credited to Various (1)', 'No real title (0)', 'On Last.fm with 0 plays (0)', 'Not found on Last.fm (1)']);
    const first = page.locator('[data-cdt-row-key="unknown:1"]');
    await expect(first).toContainText('Unknown Artist');
    await expect(first.locator('[data-cdt-column="album"]')).toContainText('Quay Sessions');
    await expect(first.locator('[data-cdt-column="length"]')).toHaveText('3:21');
    await expect(page.locator('[data-cdt-row-key="unknown:2"] [data-cdt-column="album"]')).toContainText('Folder “Demos”');
    await expect(page.locator('.lastfm-matches [data-lastfm-find]')).toHaveCount(0);
    await page.locator('[data-utility-section-toggle="lastfm:various"]').click();
    await settle(page);
    await expect(page.locator('[data-cdt-row-key="various:1"]')).toContainText('various song 1');
    await page.locator('#lastfm-filter').fill('song 59');
    await settle(page);
    await expect(page.locator('[data-lastfm-list="unknown"] [data-cdt-row-key]')).toHaveCount(1);
    await expect(page.locator('[data-cdt-row-key="unknown:59"]')).toBeVisible();
    await expect(page.locator('[data-lastfm-list="various"]')).toContainText('No songs match your filter.');
    expect(errors).toEqual([]);
  });
});

test('phone: a song without a public count says its artist, place and length in one line under its title', async ({ page }) => {
  const errors = await openMatches(page, createServer(), { phone: true, entry: 'lastfm:no-count' });
  await expect(page.locator('[data-cdt-row-key="unknown:1"]')).toContainText('Unknown Artist · Quay Sessions · 3:21');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});

test('phone: the songs open in the row, the choice stays readable and undoing it in the choices closes them', async ({ page }) => {
  const server = createServer();
  const errors = await openMatches(page, server, { phone: true });
  await expect(row(page, 'need:1').locator('[data-cdt-column="length"]')).toHaveText('999 plays · 3:21');
  await row(page, 'need:1').locator('.utility-rule-album-title').first().click();
  await settle(page);
  const finder = page.locator('.lastfm-finder');
  await expect(row(page, 'need:1').locator('.lastfm-finder')).toBeVisible();
  await expect(page.locator('.floating-window')).toHaveCount(0);
  const [table, open] = [await page.locator('#lastfm-need').boundingBox(), await finder.boundingBox()];
  expect(Math.abs(open.width - table.width)).toBeLessThanOrEqual(3);
  await page.locator('#lastfm-song-search').fill('harbour');
  await settle(page);
  await expect(songs(page)).toHaveCount(1);
  await page.locator('[data-lastfm-none]').click();
  await expect(row(page, 'need:1').locator('[data-cdt-column="why"]')).toContainText('Not in my library');
  await expect(page.locator('#lastfm-song-search')).toHaveValue('harbour');
  await row(page, 'need:1').locator('[data-lastfm-find]').click();
  await expect(finder).toHaveCount(0);
  await page.locator('[data-utility-section-toggle="lastfm:need"]').click();
  await page.locator('[data-utility-section-toggle="lastfm:yours"]').click();
  await settle(page);
  await row(page, 'yours:1').locator('[data-lastfm-find]').click();
  await settle(page);
  await undo(page).click();
  await expect(page.locator('[data-lastfm-list="yours"]')).toContainText('Nothing chosen yet.');
  await expect(finder).toHaveCount(0);
  expect(errors).toEqual([]);
});
