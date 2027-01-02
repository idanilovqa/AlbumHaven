const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { PHONES, expectActionsInsideDialog } = require('./dialogActionRow.js');

// Row 11, with one action beside No: "Saving makes a new album". When the rename
// also no longer matches MusicBrainz (rows 7–8), the two are one dialog: No / Save anyway /
// Save anyway & Unlink, the last only with match review; its answer goes with the save, with no second confirm.
const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const DIALOG = read('music_app/templates/partials/app-form-modal.html')
  .replace(/\{%\s*from[^%]*%\}/g, '')
  .replace(/\{%\s*call[\s\S]*?%\}([\s\S]*?)\{%\s*endcall\s*%\}/, '<button type="button" id="app-form-close" aria-label="Close">$1</button>');

test.use({ viewport: { width: 1280, height: 800 } });

const PATHS = ['Signal Atlas/01.flac', 'Signal Atlas/02.flac'];
const SUGGESTIONS = [{ title: 'Signal Atlas', year: '2003', source: 'musicbrainz', id: 'rg-1' },
  { title: 'Signal Atlas Tour', year: '2005', source: 'musicbrainz', id: 'rg-2' }];

const MUSICBRAINZ = (album) => ({ tag_values: { album_key: 'signal-atlas', album, album_artist: 'Brackenfold Choir', release: 'Signal Atlas' } });

async function apply(page, { album = 'Signal Atlas Demos', answer, paths = PATHS, status = 200, releaseAlbum = 'Signal Atlas',
  review = false, release = MUSICBRAINZ(releaseAlbum) } = {}) {
  await page.setContent(`<!doctype html><html><body>${DIALOG}
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <form id="tag-editor-form"><label>Album Name<input data-tag-field="album"></label></form></body></html>`);
  for (const css of ['runtime/utilities.css', 'dialog-component.css', 'navigation-tree.css', 'button-component.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', css) });
  }
  for (const js of ['button-component.js', 'navigation-tree.js', 'runtime/browser-dialog-helpers.js', 'runtime/alert-components.js',
    'runtime/musicbrainz-tag-warnings.js', 'runtime/tag-editor-musicbrainz-hints.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', js) });
  }
  await page.evaluate(({ album, answer, paths, status, all, release, review }) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.requests = [];
    window.fetch = async (url) => {
      window.requests.push(String(url));
      return { ok: status === 200, status, json: async () => answer };
    };
    window.AlbumHavenCapabilities = { allows: (action) => review && action === 'library.metadata_matches.review' };
    window.state = { tagEditor: {
      album: { musicbrainz_release: release },
      tracks: all.map((p) => ({ path: p })),
      values: Object.fromEntries(all.map((p) => [p, { album: paths.includes(p) ? album : 'Signal Atlas' }])) } };
    window.buildChangedTagEditorUpdates = (_album, _tracks, values) => Object.fromEntries(
      Object.entries(values).filter(([, v]) => v.album !== 'Signal Atlas').map(([p, v]) => [p, { album: v.album }]));
    window.syncTagEditorMusicBrainzHints = () => {};
    window.getAlbumRequestKey = () => 'signal-atlas-ref';
    window.getCachedHydratedTrackModalAlbum = () => null;
    window.result = window.askBeforeNewAlbum();
  }, { album, answer, paths, status, all: PATHS, release, review });
}

const NEW = { new_album: true, artist_name: 'Brackenfold Choir', title: 'Signal Atlas Demos', suggestions: SUGGESTIONS };
const dialog = (page) => page.locator('#app-form-modal');
const actions = (page) => dialog(page).locator('.confirm-modal-actions button:visible');

test('a new album asks first, with the suggestions as tree rows and Save anyway', async ({ page }) => {
  await apply(page, { answer: NEW });
  await expect(dialog(page)).toBeVisible();
  await expect(dialog(page).locator('#app-form-title')).toHaveText('Saving makes a new album');
  await expect(dialog(page).locator('#app-form-content .confirm-modal-text').first()).toHaveText(
    'No MusicBrainz or Discogs release of Brackenfold Choir is titled “Signal Atlas Demos”. Saving makes a new local album with no MusicBrainz/Discogs match.');
  await expect(dialog(page).locator('.navigation-tree--choice .navigation-tree-item')).toHaveCount(2);
  await expect(actions(page)).toHaveText(['No', 'Save anyway']);
  await expect(dialog(page).locator('#app-form-submit')).toBeEnabled();
  expect(await page.evaluate(() => window.requests)).toEqual([
    '/api/musicbrainz/albums/new-album-check?album_key=signal-atlas&title=Signal+Atlas+Demos']);
});

test('choosing a suggestion turns the action into Save, which saves that release\'s title', async ({ page }) => {
  await apply(page, { answer: NEW });
  const rows = dialog(page).locator('.navigation-tree--choice .navigation-tree-item');
  await rows.first().click();
  await expect(actions(page)).toHaveText(['No', 'Save']);
  await rows.first().click();
  await expect(actions(page)).toHaveText(['No', 'Save anyway'], { timeout: 2000 });
  await rows.nth(1).click();
  await expect(actions(page)).toHaveText(['No', 'Save']);
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toEqual({ musicbrainzChoice: 'continue' });
  expect(await page.evaluate(() => Object.values(window.state.tagEditor.values).map((v) => v.album)))
    .toEqual(['Signal Atlas Tour', 'Signal Atlas Tour']);
});

test('Save anyway keeps the user\'s title and saves with Continue', async ({ page }) => {
  await apply(page, { answer: NEW });
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toEqual({ musicbrainzChoice: 'continue' });
  expect(await page.evaluate(() => window.state.tagEditor.values['Signal Atlas/01.flac'].album)).toBe('Signal Atlas Demos');
});

test('No returns to the editor with the edits kept', async ({ page }) => {
  await apply(page, { answer: NEW });
  await dialog(page).locator('#app-form-cancel').click();
  expect(await page.evaluate(() => window.result)).toBe(false);
  expect(await page.evaluate(() => window.state.tagEditor.values['Signal Atlas/01.flac'].album)).toBe('Signal Atlas Demos');
});

test('an album matched only on Discogs asks alone: No and Save anyway, never Unlink, then the confirm as built', async ({ page }) => {
  await apply(page, { answer: { ...NEW, suggestions: [{ title: 'Signal Atlas', year: '2003', source: 'discogs', id: '41' }] },
    release: { source: 'discogs', album_key: 'signal-atlas' }, review: true });
  await expect(dialog(page).locator('#app-form-title')).toHaveText('Saving makes a new album');
  expect(await page.evaluate(() => window.requests)).toEqual([
    '/api/musicbrainz/albums/new-album-check?album_key=signal-atlas&title=Signal+Atlas+Demos']);
  await expect(dialog(page).locator('.musicbrainz-differs-list')).toHaveCount(0);
  await expect(dialog(page).locator('.navigation-tree--choice .navigation-tree-item')).toHaveCount(1);
  await expect(actions(page)).toHaveText(['No', 'Save anyway']);
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toBe(true);
});

test('an album with neither match asks nothing and sends no check', async ({ page }) => {
  await apply(page, { answer: NEW, release: null });
  expect(await page.evaluate(() => window.result)).toBe(true);
  expect(await page.evaluate(() => window.requests)).toEqual([]);
});

test('with no suggestions only No and Save anyway show', async ({ page }) => {
  await apply(page, { answer: { ...NEW, suggestions: [] } });
  await expect(dialog(page).locator('.navigation-tree--choice')).toHaveCount(0);
  await expect(dialog(page).getByText('Suggested:')).toHaveCount(0);
  await expect(actions(page)).toHaveText(['No', 'Save anyway']);
});

for (const [name, options] of [
  ['a known album', { answer: { ...NEW, new_album: false } }],
  ['a failed check', { answer: {}, status: 503 }],
]) {
  test(`${name} goes straight on`, async ({ page }) => {
    await apply(page, options);
    expect(await page.evaluate(() => window.result)).toBe(true);
    await expect(dialog(page)).toBeHidden();
  });
}

test('an edit of one track of several, or no album change, asks nothing', async ({ page }) => {
  await apply(page, { answer: NEW, paths: [PATHS[0]] });
  expect(await page.evaluate(() => window.result)).toBe(true);
  expect(await page.evaluate(() => window.requests)).toEqual([]);
});

test('a rename that is a new album and no longer matches MusicBrainz asks once, listing what changes', async ({ page }) => {
  await apply(page, { answer: NEW, review: true });
  await expect(dialog(page).locator('#app-form-title')).toHaveText('Saving makes a new album');
  await expect(dialog(page).locator('.musicbrainz-differs-list li')).toHaveText(
    ['Album: Signal Atlas→Signal Atlas Demos']);
  await expect(dialog(page).locator('.navigation-tree--choice .navigation-tree-item')).toHaveCount(2);
  await expect(actions(page)).toHaveText(['No', 'Save anyway', 'Save anyway & Unlink']);
});

for (const viewport of PHONES) {
  test(`at ${viewport.width} px its three actions stay inside the dialog`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await apply(page, { answer: NEW, review: true });
    await expectActionsInsideDialog(dialog(page), ['No', 'Save anyway', 'Save anyway & Unlink']);
  });
}

test('Save anyway & Unlink saves with Unlink', async ({ page }) => {
  await apply(page, { answer: NEW, review: true });
  await dialog(page).getByRole('button', { name: 'Save anyway & Unlink' }).click();
  expect(await page.evaluate(() => window.result)).toEqual({ musicbrainzChoice: 'unlink' });
  await expect(dialog(page)).toBeHidden();
});

test('without match review there is no Unlink', async ({ page }) => {
  await apply(page, { answer: NEW, review: false });
  await expect(actions(page)).toHaveText(['No', 'Save anyway']);
});

test('a suggestion equal to the matched release saves with no MusicBrainz answer', async ({ page }) => {
  await apply(page, { answer: NEW, review: true });
  await dialog(page).locator('.navigation-tree--choice .navigation-tree-item').first().click();
  await expect(actions(page)).toHaveText(['No', 'Save', 'Save anyway & Unlink']);
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toEqual({ musicbrainzChoice: '' });
});

test('a new album that still matches MusicBrainz asks alone, and the confirm follows as built', async ({ page }) => {
  await apply(page, { answer: NEW, review: true, releaseAlbum: '' });
  await expect(dialog(page).locator('.musicbrainz-differs-list')).toHaveCount(0);
  await expect(actions(page)).toHaveText(['No', 'Save anyway']);
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toBe(true);
});

test('the combined answer saves at once; only a lone row 11 opens the confirm', async ({ page }) => {
  await apply(page, { answer: { ...NEW, new_album: false } });
  await page.evaluate(() => {
    window.calls = [];
    window.openTagEditConfirmModal = () => window.calls.push('confirm');
    window.confirmManualTagEdit = (choice) => window.calls.push(`save:${choice}`);
    window.askBeforeNewAlbum = async () => window.nextAnswer;
  });
  for (const [answer, call] of [[true, 'confirm'], [{ musicbrainzChoice: 'unlink' }, 'save:unlink'], [false, null]]) {
    await page.evaluate(async (next) => { window.calls = []; window.nextAnswer = next; await window.openTagEditConfirmAfterNewAlbumCheck(); }, answer);
    expect(await page.evaluate(() => window.calls)).toEqual(call ? [call] : []);
  }
});

// The question "This edit no longer matches MusicBrainz" says when the typed name is another album of the artist.
const CONFIRM = read('music_app/templates/partials/confirm-modals.html')
  .match(/<div class="confirm-modal" id="tag-edit-confirm-modal" hidden>[\s\S]*?<\/div>\s*<\/div>\s*<\/div>/)[0]
  .replace(/\{#[\s\S]*?#\}/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
const JOINS = { new_album: false, joins_album: true, artist_name: 'Brackenfold Choir', title: 'Harbor Lights', suggestions: [] };

async function question(page, options) {
  await apply(page, { album: 'Harbor Lights', ...options });
  expect(await page.evaluate(() => window.result)).toBe(true);
  return page.evaluate((html) => {
    document.body.insertAdjacentHTML('beforeend', html);
    const modal = document.getElementById('tag-edit-confirm-modal');
    modal.hidden = false;
    window.syncTagEditConfirmMusicBrainz(window.buildChangedTagEditorUpdates(null, null, window.state.tagEditor.values));
    return [...modal.querySelectorAll('#tag-edit-musicbrainz-differs > p.confirm-modal-text')].map((line) => line.textContent);
  }, CONFIRM);
}

test('a rename onto another album of the artist says the songs will join it', async ({ page }) => {
  expect(await question(page, { answer: JOINS })).toEqual([
    '“Harbor Lights” is already an album of Brackenfold Choir. These songs will join it.']);
  await expect(page.locator('#tag-edit-confirm-title')).toHaveText('This edit no longer matches MusicBrainz');
  await expect(page.locator('#tag-edit-confirm-modal [data-musicbrainz-joins]')).toBeVisible();
});

test('a rename to a name no album of the artist has says nothing about joining', async ({ page }) => {
  expect(await question(page, { answer: { ...JOINS, joins_album: false } })).toEqual([]);
});

test('the joining line goes when the name is typed over after the check', async ({ page }) => {
  expect(await question(page, { answer: JOINS })).toHaveLength(1);
  const lines = await page.evaluate((paths) => {
    for (const path of paths) window.state.tagEditor.values[path].album = 'Harbor Nights';
    window.syncTagEditConfirmMusicBrainz(window.buildChangedTagEditorUpdates(null, null, window.state.tagEditor.values));
    return document.querySelectorAll('#tag-edit-confirm-modal [data-musicbrainz-joins]').length;
  }, PATHS);
  expect(lines).toBe(0);
});
