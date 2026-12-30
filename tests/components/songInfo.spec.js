const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Song info: the "i" of a track row opens the song in the shared dialog; on phones a left swipe uncovers the "i".
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app/static');
const button = (label, className, id, hidden) => `<button type="button" class="ui-button action-button ui-button--bare ${className}" id="${id}" aria-label="${label}"${hidden ? ' hidden' : ''}>`;
const MODAL = fs.readFileSync(path.join(root, 'music_app/templates/partials/app-form-modal.html'), 'utf8')
  .replace(/\{% call action_button\('([^']+)', class_name='([^']+)', id='([^']+)'[^%]*?(hidden=true)?\) %\}/g, (_all, ...args) => button(...args))
  .replace(/\{% endcall %\}/g, '</button>').replace(/\{%[\s\S]*?%\}/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
const mbid = (number) => `00000000-0000-4000-8000-${String(number).padStart(12, '0')}`;
const VERSIONS = [[2, 'Night Ferry Live', 'live', '1989'], [1, 'Glass Harbour', 'studio', '1991'], [3, 'Lanterns: The Long Collected Recordings of Amberline', 'demo', '2004']];
const SONG = {
  track: { track_id: 1, title: 'Der gläserne Hafen', artist: 'Amberline', album_key: 'k1', album_title: 'Glass Harbour', translated_title: 'The Glass Harbour' },
  state: 'matched', reason: null, decision_source: 'automatic', details_pending: false, can_request: true, can_review: true,
  recording: { mbid: mbid(1), title: 'Der gläserne Hafen', artist_credit: 'Amberline', disambiguation: '', url: `https://musicbrainz.org/recording/${mbid(1)}` },
  works: [{ mbid: mbid(2), title: 'Der gläserne Hafen', type: 'Song', disambiguation: '', english_title: 'The Glass Harbour', attributes: [], inferred: true,
    credits: [{ role: 'composer', name: 'Ada North' }], url: `https://musicbrainz.org/work/${mbid(2)}` }],
  versions: VERSIONS.map(([id, title, kind, date]) => ({ track_id: id, title: 'Der gläserne Hafen', artist: 'Amberline', album_key: `k${id}`, album_title: title,
    duration_seconds: 200, date, this_track: id === 1, same_recording: id === 1, inferred: id === 3, kind })),
  version_count: 3, related_works: [], recording_relations: [], cover_count: 1, release_count: 0, releases: [],
  covers: [{ mbid: mbid(3), title: 'The Glass Harbour', artist_credit: 'Copper Lane', date: '2010', track_id: null, url: `https://musicbrainz.org/recording/${mbid(3)}` }],
};

async function mount(page) {
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body style="margin:0;background:#101a29;color:#e6eef6">${MODAL}<div id="track-modal"></div></body></html>`);
  for (const file of ['css/button-component.css', 'css/utilities.css', 'css/runtime/utilities.css', 'css/dialog-component.css', 'css/runtime/alert-components.css',
    'css/runtime/compact-data-table.css', 'css/runtime/album-track-table.css', 'css/mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate((song) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.formatTrackDuration = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    window.buildUtilitySectionHeading = (title) => `<h4 class="utility-section-heading">${title}</h4>`;
    window.buildUtilitySubsectionLabel = (title) => `<h5>${title}</h5>`;
    window.showToast = () => {};
    window.state = { player: {}, view: {} };
    window.getPlayerPlaybackSnapshot = () => ({ paused: true });
    window.formatAlbumDuration = window.formatTrackDuration;
    window.requests = [];
    window.fetch = async (url, options = {}) => { window.requests.push(`${options.method || 'GET'} ${url}`); return { ok: true, json: async () => song }; };
  }, SONG);
  for (const file of ['button-component.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js', 'runtime/player-track-source.js',
    'runtime/album-track-table.js', 'runtime/browser-dialog-helpers.js', 'runtime/song-info.js',
    'runtime/tag-editor-and-optimistic-updates.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(() => {
    const album = document.getElementById('track-modal');
    // Tracks as /album-details answers them: the file's opaque reference as path and track_id, the track's own number beside it.
    album.innerHTML = buildTrackListHtml([1, 2, 3].map((id) => ({ path: `TrackReference${id}`, track_id: `TrackReference${id}`,
      local_track_id: id, title: `Track ${id}`, track_number: id, duration_seconds: 200 })), { name: 'Glass Harbour' });
    album.addEventListener('click', handleSongInfoTriggerClick);
    bindSongInfoSwipe(document);
  });
}

test('the i opens the song as a widget that grows to the whole screen and back', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mount(page);
  await page.getByRole('button', { name: 'Song info: Track 1' }).click();
  const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
  await expect(dialog.getByText('The Glass Harbour').first()).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Night Ferry Live' })).toBeVisible();
  await expect(dialog.getByText('Inferred').first()).toBeVisible();
  expect((await dialog.boundingBox()).width).toBeLessThanOrEqual(640);
  // Every row's columns start where the header's do.
  for (const column of ['artist', 'kind', 'date', 'length']) {
    const starts = await dialog.locator(`[data-cdt-column="${column}"]`).evaluateAll((cells) => cells.map((cell) => Math.round(cell.getBoundingClientRect().left)));
    expect(starts).toHaveLength(4);
    expect(new Set(starts).size, column).toBe(1);
  }
  await dialog.getByRole('button', { name: 'Show full screen' }).click();
  expect((await dialog.boundingBox()).width).toBeGreaterThan(1200);
  await dialog.getByRole('button', { name: 'Show as a small window' }).click();
  expect((await dialog.boundingBox()).width).toBeLessThanOrEqual(640);
  expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
  expect(await page.evaluate(() => window.requests)).toEqual(['GET /api/songs/1']);
  await dialog.getByRole('button', { name: 'Close' }).click();
  await expect(dialog).toBeHidden();
});

test('a narrow window with a mouse keeps the i in its column', async ({ page }) => {
  await page.setViewportSize({ width: 700, height: 800 });
  await mount(page);
  const info = page.getByRole('button', { name: 'Song info: Track 1' });
  await expect(info).toBeVisible();
  await info.click();
  await expect(page.locator('#app-form-modal .confirm-modal-dialog').getByText('The Glass Harbour').first()).toBeVisible();
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 760 }, hasTouch: true, isMobile: true });

  test('a left swipe uncovers one row\'s i, which opens the bottom sheet', async ({ page }) => {
    await mount(page);
    const swipe = (index, dx) => page.locator('.album-track-table__row').nth(index).evaluate((row, distance) => {
      const box = row.getBoundingClientRect();
      const at = (x) => new Touch({ identifier: 1, target: row, clientX: x, clientY: box.top + 10 });
      row.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, touches: [at(200)], changedTouches: [at(200)] }));
      row.dispatchEvent(new TouchEvent('touchend', { bubbles: true, cancelable: true, touches: [], changedTouches: [at(200 + distance)] }));
    }, dx);
    // Covered is not hidden from a screen reader: the button is found by its role and name without any swipe.
    const info = (id) => page.getByRole('button', { name: `Song info: Track ${id}`, includeHidden: true });
    const field = (id) => info(id).locator('xpath=ancestor::*[@data-cdt-column="song-info"][1]');
    const covered = async (id) => { await expect(field(id)).toHaveCSS('opacity', '0'); await expect(field(id)).toHaveCSS('pointer-events', 'none'); };
    const uncovered = async (id) => { await expect(field(id)).toHaveCSS('opacity', '1'); await expect(field(id)).toHaveCSS('pointer-events', 'auto'); };
    await expect(page.getByRole('button', { name: 'Song info: Track 1' })).toHaveCount(1);
    await covered(1);
    // A keyboard or a switch reaching the button uncovers it, as a swipe does; leaving covers it again.
    await page.keyboard.press('Tab');
    await info(1).focus();
    await uncovered(1);
    await info(1).blur();
    await covered(1);
    await swipe(0, -90);
    await uncovered(1);
    await swipe(1, -90);
    await covered(1);
    const area = await info(2).boundingBox();
    expect(area.x + area.width).toBeLessThanOrEqual(390);
    // The uncovered field hides none of the row's length.
    const row = page.locator('.album-track-table__row').nth(1);
    await expect.poll(async () => {
      const [length, field] = await Promise.all([row.getByText('3:20').boundingBox(), row.locator('[data-cdt-column="song-info"]').boundingBox()]);
      return length.x + length.width <= field.x;
    }).toBe(true);
    await info(2).tap();
    const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
    await expect(dialog).toBeVisible();
    await expect.poll(async () => { const box = await dialog.boundingBox(); return Math.round(box.y + box.height); }).toBe(760);
    expect((await dialog.boundingBox()).width).toBe(390);
    await covered(2);
  });
});
