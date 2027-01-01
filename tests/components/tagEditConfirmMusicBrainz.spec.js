const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Delivery 2 tag warnings, rows 7-8 (approved E5): an edit that moves an album away from its MusicBrainz
// match asks first, with Cancel, Save, keep match and Save & unlink.
const root = path.join(__dirname, '..', '..');
const TEMPLATE = fs.readFileSync(path.join(root, 'music_app/templates/partials/confirm-modals.html'), 'utf8');
const MODAL = TEMPLATE.match(/<div class="confirm-modal" id="tag-edit-confirm-modal"[\s\S]*?\r?\n {2}<\/div>\r?\n/)[0]
  .replace(/\{#[\s\S]*?#\}/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');

test.use({ viewport: { width: 1280, height: 800 } });

const RELEASE = { release: 'Brackenfold Choir – Signal Atlas (2003)', album: 'Signal Atlas', album_artist: 'Brackenfold Choir',
  tracks: { 'Signal Atlas/01.flac': 'First Light', 'Signal Atlas/02.flac': 'Harbor Song' },
  track_artists: { 'Signal Atlas/01.flac': 'Brackenfold Choir', 'Signal Atlas/02.flac': 'Oru Sund' } };
const PATHS = Object.keys(RELEASE.tracks);

async function openConfirm(page, edit, { paths = PATHS, review = true } = {}) {
  await page.setContent(`<!doctype html><html><body>${MODAL}</body></html>`);
  // The app's base button style is loaded too: it once showed the hidden plain button as a fourth action.
  for (const css of ['runtime/base-layout.css', 'runtime/utilities.css', 'runtime/alert-components.css', 'button-component.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', css) });
  }
  for (const js of ['button-component.js', 'runtime/alert-components.js', 'runtime/musicbrainz-tag-warnings.js', 'runtime/tag-editor-musicbrainz-hints.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', js) });
  }
  return page.evaluate(({ edit, paths, review, release, all }) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.AlbumHavenCapabilities = { allows: (action) => review || action !== 'library.metadata_matches.review' };
    window.state = { tagEditor: { album: { musicbrainz_release: { tag_values: release } }, tracks: all.map((p) => ({ path: p })) } };
    document.getElementById('tag-edit-confirm-modal').hidden = false;
    const updates = Object.fromEntries(paths.map((p) => [p, { ...edit }]));
    return window.syncTagEditConfirmMusicBrainz(updates);
  }, { edit, paths, review, release: RELEASE, all: PATHS });
}

const modal = (page) => page.locator('#tag-edit-confirm-modal');
const visibleButtons = (page) => modal(page).locator('.confirm-modal-actions button:visible');

test('a big album and artist change asks with the approved three actions', async ({ page }) => {
  expect(await openConfirm(page, { album_artist: 'The Brackenfold Collective', album: 'Rehearsal Room Sessions' })).toBe(true);

  await expect(modal(page).locator('#tag-edit-confirm-title')).toHaveText('This edit no longer matches MusicBrainz');
  const differs = modal(page).locator('#tag-edit-musicbrainz-differs');
  await expect(differs.locator('.tag-editor-musicbrainz-hint')).toHaveText('MusicBrainz: Brackenfold Choir – Signal Atlas (2003)');
  await expect(differs.locator('.musicbrainz-differs-list li')).toHaveText([
    'Album artist: Brackenfold Choir→The Brackenfold Collective',
    'Album: Signal Atlas→Rehearsal Room Sessions']);
  // Each line is the shared change line: the matched value, an arrow, the typed value as a label.
  await expect(differs.locator('.musicbrainz-differs-list .alert-label-change .alert-label')).toHaveText(
    ['The Brackenfold Collective', 'Rehearsal Room Sessions']);
  await expect(differs.locator('.musicbrainz-differs-list .alert-label-change__from')).toHaveText(
    ['Brackenfold Choir', 'Signal Atlas']);
  await expect(modal(page).locator('#tag-edit-confirm-text')).toHaveText('Are you sure to apply these tag edits?');
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Save, keep match', 'Save & unlink']);
  await expect(modal(page).locator('[data-musicbrainz-choice="continue"]')).toHaveClass(/ui-button--tonal/);
  await expect(modal(page).locator('[data-musicbrainz-choice="unlink"]')).toHaveClass(/ui-button--primary/);
});

test('an artist two letters away asks too', async ({ page }) => {
  expect(await openConfirm(page, { album_artist: 'Brackenfold Cho' })).toBe(true);
  await expect(modal(page).locator('.musicbrainz-differs-list li')).toHaveText(['Album artist: Brackenfold Choir→Brackenfold Cho']);
});

test('one song given another artist asks, naming that song\'s own MusicBrainz artist', async ({ page }) => {
  expect(await openConfirm(page, { artist: 'The Brackenfold Collective' }, { paths: [PATHS[1]] })).toBe(true);
  await expect(modal(page).locator('#tag-edit-confirm-title')).toHaveText('This edit no longer matches MusicBrainz');
  await expect(modal(page).locator('.musicbrainz-differs-list li')).toHaveText(['Artist: Oru Sund→The Brackenfold Collective']);
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Save, keep match', 'Save & unlink']);
});

test('one song given a quite different name asks, naming the name MusicBrainz has; a near spelling does not', async ({ page }) => {
  expect(await openConfirm(page, { title: 'Quiet Engines' }, { paths: [PATHS[1]] })).toBe(true);
  await expect(modal(page).locator('.musicbrainz-differs-list li')).toHaveText(['Track name: Harbor Song→Quiet Engines']);
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Save, keep match', 'Save & unlink']);
  expect(await openConfirm(page, { title: 'Harbor Songs' }, { paths: [PATHS[1]] })).toBe(false);
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Yes, apply tags']);
});

test('every song given another artist lists each MusicBrainz artist once, after the album\'s own changes', async ({ page }) => {
  expect(await openConfirm(page, { artist: 'Lumo Duo', album: 'Rehearsal Room Sessions' })).toBe(true);
  await expect(modal(page).locator('.musicbrainz-differs-list li')).toHaveText([
    'Album: Signal Atlas→Rehearsal Room Sessions',
    'Artist: Brackenfold Choir→Lumo Duo', 'Artist: Oru Sund→Lumo Duo']);
});

for (const [name, edit, options] of [
  ['a song\'s artist one letter away', { artist: 'Oru Sunt' }, { paths: [PATHS[1]] }],
  ['a song given its MusicBrainz artist', { artist: 'Oru Sund' }, { paths: [PATHS[1]] }],
  ['a song moved to another album with its artist', { artist: 'Lumo Duo', album: 'Elsewhere' }, { paths: [PATHS[1]] }],
  ['a near spelling of the album', { album: 'Signal Atlsa' }, {}],
  ['an artist one letter away', { album_artist: 'Brackenfold Choi' }, {}],
  ['a single-track edit', { album: 'Rehearsal Room Sessions' }, { paths: [PATHS[0]] }],
  ['a track title change', { title: 'Something Else Entirely' }, {}],
]) {
  test(`${name} keeps the plain confirm`, async ({ page }) => {
    expect(await openConfirm(page, edit, options)).toBe(false);
    await expect(modal(page).locator('#tag-edit-confirm-title')).toHaveText('Apply tag edits');
    await expect(modal(page).locator('#tag-edit-confirm-text')).toHaveText('Are you sure?');
    await expect(modal(page).locator('#tag-edit-musicbrainz-differs')).toBeHidden();
    await expect(visibleButtons(page)).toHaveText(['Cancel', 'Yes, apply tags']);
  });
}

test('without match review there is no Save & unlink', async ({ page }) => {
  expect(await openConfirm(page, { album: 'Rehearsal Room Sessions' }, { review: false })).toBe(true);
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Save, keep match']);
});

test('a later plain edit gets the plain confirm back', async ({ page }) => {
  await openConfirm(page, { album: 'Rehearsal Room Sessions' });
  expect(await page.evaluate(() => window.syncTagEditConfirmMusicBrainz({ 'Signal Atlas/01.flac': { year: '2004' } }))).toBe(false);
  await expect(modal(page).locator('#tag-edit-confirm-title')).toHaveText('Apply tag edits');
  await expect(visibleButtons(page)).toHaveText(['Cancel', 'Yes, apply tags']);
});
