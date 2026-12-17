const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Row 11 (owner-approved 2026-12-17, with the one-action change): "Saving makes a new album".
const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const DIALOG = read('music_app/templates/partials/app-form-modal.html')
  .replace(/\{%\s*from[^%]*%\}/g, '')
  .replace(/\{%\s*call[\s\S]*?%\}([\s\S]*?)\{%\s*endcall\s*%\}/, '<button type="button" id="app-form-close" aria-label="Close">$1</button>');

test.use({ viewport: { width: 1280, height: 800 } });

const PATHS = ['Signal Atlas/01.flac', 'Signal Atlas/02.flac'];
const SUGGESTIONS = [{ title: 'Signal Atlas', year: '2003', source: 'musicbrainz', id: 'rg-1' },
  { title: 'Signal Atlas Tour', year: '2005', source: 'musicbrainz', id: 'rg-2' }];

async function apply(page, { album = 'Signal Atlas Demos', answer, paths = PATHS, status = 200 } = {}) {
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
  await page.evaluate(({ album, answer, paths, status, all }) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.requests = [];
    window.fetch = async (url) => {
      window.requests.push(String(url));
      return { ok: status === 200, status, json: async () => answer };
    };
    window.state = { tagEditor: {
      album: { musicbrainz_release: { tag_values: { album_key: 'signal-atlas', album: 'Signal Atlas', album_artist: 'Brackenfold Choir' } } },
      tracks: all.map((p) => ({ path: p })),
      values: Object.fromEntries(all.map((p) => [p, { album: paths.includes(p) ? album : 'Signal Atlas' }])) } };
    window.buildChangedTagEditorUpdates = (_album, _tracks, values) => Object.fromEntries(
      Object.entries(values).filter(([, v]) => v.album !== 'Signal Atlas').map(([p, v]) => [p, { album: v.album }]));
    window.syncTagEditorMusicBrainzHints = () => {};
    window.result = window.askBeforeNewAlbum();
  }, { album, answer, paths, status, all: PATHS });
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
  expect(await page.evaluate(() => window.result)).toBe(true);
  expect(await page.evaluate(() => Object.values(window.state.tagEditor.values).map((v) => v.album)))
    .toEqual(['Signal Atlas Tour', 'Signal Atlas Tour']);
});

test('Save anyway keeps the user\'s title', async ({ page }) => {
  await apply(page, { answer: NEW });
  await dialog(page).locator('#app-form-submit').click();
  expect(await page.evaluate(() => window.result)).toBe(true);
  expect(await page.evaluate(() => window.state.tagEditor.values['Signal Atlas/01.flac'].album)).toBe('Signal Atlas Demos');
});

test('No returns to the editor with the edits kept', async ({ page }) => {
  await apply(page, { answer: NEW });
  await dialog(page).locator('#app-form-cancel').click();
  expect(await page.evaluate(() => window.result)).toBe(false);
  expect(await page.evaluate(() => window.state.tagEditor.values['Signal Atlas/01.flac'].album)).toBe('Signal Atlas Demos');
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
