const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Song info opens in the shared dialog from Problematic Files' list of tracks with an unclear recording. A track row
// of an album has no button for it, on a PC or on a phone.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app/static');
const button = (label, className, id, hidden) => `<button type="button" class="ui-button action-button ui-button--bare ${className}" id="${id}" aria-label="${label}"${hidden ? ' hidden' : ''}>`;
const MODAL = fs.readFileSync(path.join(root, 'music_app/templates/partials/app-form-modal.html'), 'utf8')
  .replace(/\{% call action_button\('([^']+)', class_name='([^']+)', id='([^']+)'[^%]*?(hidden=true)?\) %\}/g, (_all, ...args) => button(...args))
  .replace(/\{% endcall %\}/g, '</button>').replace(/\{#[\s\S]*?#\}/g, '').replace(/\{%[\s\S]*?%\}/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
const TREE_ITEM = fs.readFileSync(path.join(root, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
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
  version_count: 3, related_works: [], recording_relations: [{ mbid: mbid(4), relation: 'edit', direction: 'forward', title: 'Der gläserne Hafen',
    artist_credit: 'Amberline', release_title: 'Harbour Single', year: '1991', video: false, url: `https://musicbrainz.org/recording/${mbid(4)}` }], cover_count: 1, release_count: 0, releases: [],
  covers: [{ mbid: mbid(3), title: 'The Glass Harbour', artist_credit: 'Copper Lane', date: '2010', track_id: null, url: `https://musicbrainz.org/recording/${mbid(3)}` }],
};

async function mount(page) {
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body style="margin:0;background:#101a29;color:#e6eef6">${MODAL}<script id="navigation-tree-item-template" type="text/plain">${TREE_ITEM}</script><div id="track-modal"></div><div id="problematic"></div></body></html>`);
  for (const file of ['css/button-component.css', 'css/utilities.css', 'css/runtime/utilities.css', 'css/dialog-component.css', 'css/runtime/alert-components.css',
    'css/runtime/compact-data-table.css', 'css/runtime/album-track-table.css', 'css/navigation-tree.css', 'css/runtime/album-artbox-and-gallery-card.css', 'css/mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate((song) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.formatTrackDuration = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    window.buildUtilitySectionHeading = (title) => `<h4 class="utility-section-heading">${title}</h4>`;
    window.buildUtilitySubsectionLabel = (title) => `<h5>${title}</h5>`;
    window.showToast = () => {};
    // The rows' own love and stars belong to the library page, not to this one.
    window.noteTrackPreference = () => null;
    for (const cell of ['buildTrackRatingHtml', 'buildTrackPlaysHtml', 'buildLoveButtonHtml', 'trackRatingValue', 'trackLoveTier', 'trackLoveDiffers',
      'trackTableField', 'buildTrackFieldButtonHtml', 'buildAlbumRatingHtml', 'applyTrackPreferences']) window[cell] = () => '';
    // No cover is served here: every version shows the artbox's own empty state.
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
    window.state = { player: {}, view: {}, utility: {} };
    window.getPlayerPlaybackSnapshot = () => ({ paused: true });
    window.formatAlbumDuration = window.formatTrackDuration;
    window.requests = [];
    window.fetch = async (url, options = {}) => { window.requests.push(`${options.method || 'GET'} ${url}`); return { ok: true, json: async () => song }; };
  }, SONG);
  for (const file of ['button-component.js', 'navigation-tree.js', 'runtime/album-artbox.js', 'runtime/markup-format-helpers.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js',
    'runtime/player-track-source.js', 'runtime/album-track-table.js', 'runtime/browser-dialog-helpers.js', 'runtime/album-details-components.js',
    'runtime/album-research.js', 'runtime/album-page-link.js', 'runtime/musicbrainz-album-info.js', 'runtime/utility-list-builders.js',
    'runtime/problematic-detail-builders.js', 'runtime/song-info.js', 'runtime/tag-editor-and-optimistic-updates.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(() => {
    // Tracks as /album-details answers them, and the album's entry in Problematic Files.
    document.getElementById('track-modal').innerHTML = buildTrackListHtml([1, 2, 3].map((id) => ({ path: `TrackReference${id}`,
      track_id: `TrackReference${id}`, title: `Track ${id}`, track_number: id, duration_seconds: 200 })), { name: 'Glass Harbour' });
    document.getElementById('problematic').innerHTML = buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Recordings unclear'],
      musicbrainz_unclear_recordings: { album_key: 'k1', release_mbid: 'r1', musicbrainz_url: 'https://musicbrainz.org/release/00000000-0000-4000-8000-000000000009',
        tracks: [{ track_id: 1, disc: 1, position: 1, title: 'Track 1', reason: 'length_conflict' }] } });
    document.addEventListener('click', handleSongInfoTriggerClick);
  });
}

const rowHasNoSongInfo = async (page) => {
  const album = page.locator('#track-modal');
  await expect(album.locator('.album-track-table__row')).toHaveCount(3);
  await expect(album.getByText('Track 1')).toBeVisible();
  await expect(album.getByRole('button', { name: /Song info/, includeHidden: true })).toHaveCount(0);
  await expect(album.locator('[data-open-song-info], [data-cdt-column="song-info"]')).toHaveCount(0);
};
const fromProblematicFiles = (page) => page.locator('#problematic').getByRole('button', { name: 'Track 1' });

test('a track row has no Song info button; Problematic Files opens the song as a widget that grows to the whole screen and back', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mount(page);
  await rowHasNoSongInfo(page);
  await fromProblematicFiles(page).click();
  const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
  await expect(dialog.getByText('The Glass Harbour').first()).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Night Ferry Live' })).toBeVisible();
  await expect(dialog.getByText('Inferred').first()).toBeVisible();
  expect((await dialog.boundingBox()).width).toBeLessThanOrEqual(640);
  // The facts' values start on one line, the versions' titles on another, and the lengths end on a third.
  const edges = (selector, side) => dialog.locator(selector).evaluateAll((nodes, edge) => nodes.map((node) => Math.round(node.getBoundingClientRect()[edge])), side);
  for (const [selector, side, count] of [['#song-info-facts [data-cdt-column="value"] .song-info__line > :first-child', 'left', 4],
    ['[data-navigation-tree-item="wide"] .utility-list-item-title', 'left', 3], ['.song-info__length', 'right', 3]]) {
    const found = await edges(selector, side);
    expect(found, selector).toHaveLength(count);
    expect(new Set(found).size, selector).toBe(1);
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

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 760 }, hasTouch: true, isMobile: true });

  test('a left swipe on a track row uncovers nothing; Problematic Files opens the song as a bottom sheet', async ({ page }) => {
    await mount(page);
    await rowHasNoSongInfo(page);
    const row = page.locator('#track-modal .album-track-table__row').first();
    const before = await row.getByText('Track 1').boundingBox();
    await row.evaluate((node) => {
      const box = node.getBoundingClientRect();
      const at = (x) => new Touch({ identifier: 1, target: node, clientX: x, clientY: box.top + 10 });
      node.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, touches: [at(200)], changedTouches: [at(200)] }));
      node.dispatchEvent(new TouchEvent('touchend', { bubbles: true, cancelable: true, touches: [], changedTouches: [at(110)] }));
    });
    await rowHasNoSongInfo(page);
    expect(await row.getByText('Track 1').boundingBox()).toEqual(before);
    await fromProblematicFiles(page).tap();
    const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
    await expect(dialog.getByText('The Glass Harbour').first()).toBeVisible();
    await expect.poll(async () => { const box = await dialog.boundingBox(); return Math.round(box.y + box.height); }).toBe(760);
    expect((await dialog.boundingBox()).width).toBe(390);
    // Nothing is wider than the sheet: a table of the song's facts or of related recordings wraps inside it.
    const pushedOut = () => dialog.locator('#app-form-content').evaluate((node) => [node.scrollWidth - node.clientWidth, node.scrollLeft]);
    await expect(dialog.locator('[data-cdt-column="relation"]').first()).toBeAttached();
    expect(await pushedOut()).toEqual([0, 0]);
    // A song whose recording is not known says why in full: nothing is cut or pushed out of the sheet.
    await page.evaluate((song) => {
      window.fetch = async () => ({ ok: true, json: async () => ({ ...song, state: 'unresolved', reason: 'length_conflict', recording: null }) });
      return openSongInfo('1');
    }, SONG);
    const why = dialog.locator('.on-page-alert__message');
    await expect(why).toHaveText('The recording at this place on the MusicBrainz release has another length.');
    expect(await why.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    expect(await pushedOut()).toEqual([0, 0]);
  });
});

for (const [device, viewport] of [['PC', { width: 1280, height: 800 }], ['a phone', { width: 390, height: 760 }]]) {
  test(`on ${device} a long album title in the versions list stays inside its own row`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mount(page);
    await page.evaluate((song) => {
      const titles = ['«В поисках новой жертвы среди огней ночного города…»', `Harbour${'lantern'.repeat(14)}`, '"Night Ferry and the Long Way Home Across the Water"'];
      const versions = titles.map((title, index) => ({ ...song.versions[0], track_id: 40 + index, album_key: `long${index}`, album_title: title,
        artist: 'Дубинин и Холстинин', this_track: index === 0 }));
      const host = document.createElement('div');
      host.id = 'long-versions';
      host.className = 'song-info';
      host.style.cssText = 'width: min(560px, calc(100vw - 40px)); margin: 0 auto;';
      host.innerHTML = songInfoVersionsHtml({ ...song, versions, version_count: versions.length });
      // Inside the dialog, whose wide tree items these are.
      const dialog = document.createElement('div');
      dialog.id = 'app-form-modal';
      dialog.append(host);
      document.body.replaceChildren(dialog);
    }, SONG);
    // A version is the shared wide tree item: its lines are cut inside the row, never run under the marks or out of it.
    const boxes = await page.locator('#long-versions [data-navigation-tree-item="wide"]').evaluateAll((items) => items.map((item) => {
      const [title, marks, own, host] = [item.querySelector('.utility-list-item-title'), item.querySelector('.song-info__marks'), item,
        document.getElementById('long-versions')].map((element) => element.getBoundingClientRect());
      return { title: title.right, marks: marks.left, marksEnd: marks.right, row: own.right, host: host.right, art: item.querySelector('.navigation-tree-artwork').getBoundingClientRect().width };
    }));
    expect(boxes).toHaveLength(3);
    for (const box of boxes) {
      expect(box.title).toBeLessThanOrEqual(box.marks + 0.5);
      expect(box.marksEnd).toBeLessThanOrEqual(box.row + 0.5);
      expect(box.row).toBeLessThanOrEqual(box.host + 0.5);
      expect(box.art).toBeGreaterThan(0);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
