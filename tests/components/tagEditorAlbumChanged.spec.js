const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// An album changed by another writer while Edit Tags shows it (its one file became its CUE sheet's songs): the
// editor says so in its footer with Reload, Apply stays off until the reload, and the reload shows the songs.
const root = path.resolve(__dirname, '../..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const primary = read('music_app/templates/partials/primary-modals.html');
const tagMarkup = primary.slice(primary.indexOf('  <div class="tag-editor-modal"'), primary.indexOf('  <div class="track-modal"'));
const mountFooter = read('music_app/static/js/runtime/bootstrap-init.js').match(/const tagEditorFooter = [\s\S]*?\r?\n}\r?\n/)[0];
const SENTENCE = 'This album changed while it was open. Reload to see its songs.';
const ONE_FILE = [{ path: 'Lantern Quay.mp3', title: 'Lantern Quay' }];
const SONGS = ['Tidewater', 'Salt Lamp', 'Harbour Bell'].map((title, index) => (
  { path: `Lantern Quay.mp3::${index + 1}`, title, track_number: index + 1 }));

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('http://tag-editor-component.test/', (route) => route.fulfill({
    contentType: 'text/html', body: `<!doctype html><html><body>${tagMarkup}</body></html>`,
  }));
  await page.goto('http://tag-editor-component.test/');
  for (const file of ['runtime/base-layout.css', 'runtime/track-modal-and-lightbox.css', 'dialog-component.css',
    'runtime/utilities.css', 'button-component.css', 'runtime/alert-components.css', 'appearance-backgrounds.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  for (const file of ['button-component.js', 'editor-page.js', 'runtime/alert-components.js', 'runtime/markup-format-helpers.js',
    'runtime/modal-and-overlay-helpers.js', 'runtime/album-artbox.js', 'runtime/utility-loaders-and-cover-lookup.js',
    'runtime/tag-editor-and-optimistic-updates.js', 'runtime/track-modal-lightbox-helpers.js',
    'runtime/browser-dialog-helpers.js', 'runtime/bootstrap-utility-event-handlers.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  await page.addScriptTag({ content: mountFooter });
  await page.evaluate(({ oneFile, songs }) => {
    const album = { name: 'Lantern Quay', album_key: 'lantern-quay', id: 7, tracks: oneFile };
    window.state = { ui: {}, utility: {}, coverLookup: {}, tagEditor: {
      album, tracks: oneFile, tracksMode: 'all', selectedPaths: [oneFile[0].path], selectedPath: oneFile[0].path,
      values: { [oneFile[0].path]: getTrackTagInitialValues(oneFile[0], album) },
    } };
    // Stand-ins for what the page around the editor owns.
    window.settleTagEditorSessionMutationClaim = () => {};
    window.claimTagEditViewMutation = () => null;
    window.setAlbumCardSurface = () => {};
    window.getTrackFileType = () => 'MP3';
    window.getTrackFileName = (track) => String(track?.path || '');
    window.getAlbumRequestKey = (shown) => shown.album_key;
    window.albumRequiresHydration = () => false;
    window.reads = 0;
    // The library as it is after the sheet was written: the file's three songs.
    window.loadTrackModalAlbumDetails = async () => { window.reads += 1; return { ...album, tracks: songs }; };
    document.getElementById('tag-editor-modal').hidden = false;
    renderTagEditor();
    attachModalEvents();
    document.addEventListener('click', (event) => handleUtilityBootstrapClick(event));
    window.handleLibrarySettingsInput = () => false;
    window.handleFoobarSourceInput = () => false;
    document.addEventListener('input', (event) => handleUtilityBootstrapInput(event));
  }, { oneFile: ONE_FILE, songs: SONGS });
});

const footer = (page) => page.locator('#tag-editor-footer');
const alert = (page) => footer(page).locator('#tag-editor-cue-alert .on-page-alert');
const apply = (page) => page.locator('#tag-editor-apply');
const rows = (page) => page.locator('#tag-editor-track-list [data-tag-editor-track]');

test('TAG-EDITOR-CHANGED: an album changed under the open editor is told in its footer with Reload, and Apply stays off until the reload', async ({ page }) => {
  await expect(rows(page)).toHaveCount(1);
  await expect(apply(page), 'nothing is edited yet').toBeDisabled();
  await page.getByLabel('Track Name', { exact: true }).fill('Lantern Quay (whole)');
  await expect(apply(page), 'an edit waits to be applied').toBeEnabled();
  await expect(alert(page)).toHaveCount(0);
  const applyBox = await apply(page).boundingBox();

  await page.evaluate(() => checkOpenTagEditorAlbumAfterLibraryChange());
  await expect(alert(page)).toBeVisible();
  await expect(alert(page)).toHaveClass(/on-page-alert--warning/);
  await expect(alert(page).locator('.on-page-alert__message')).toHaveText(SENTENCE);
  const reload = alert(page).getByRole('button', { name: 'Reload', exact: true });
  await expect(reload).toBeVisible();
  await expect(reload).toHaveClass(/ui-button/);
  await expect(apply(page), 'nothing is applied to a track the album no longer holds').toBeDisabled();
  await expect(rows(page), 'the editor still shows what it was opened with').toHaveCount(1);
  expect(await page.evaluate(() => window.reads)).toBe(1);
  // The alert takes the footer's own alert place: inside the footer and the window, Apply where it was.
  const [alertBox, footerBox] = [await alert(page).boundingBox(), await footer(page).boundingBox()];
  expect(alertBox.x).toBeGreaterThanOrEqual(footerBox.x);
  expect(alertBox.x + alertBox.width).toBeLessThanOrEqual((await apply(page).boundingBox()).x);
  expect(alertBox.y + alertBox.height).toBeLessThanOrEqual(900);
  expect((await apply(page).boundingBox()).x).toBeCloseTo(applyBox.x, 0);

  // Another edit does not bring Apply back.
  await page.getByLabel('Track Name', { exact: true }).fill('Lantern Quay (again)');
  await expect(apply(page)).toBeDisabled();

  await reload.click();
  await expect(rows(page)).toHaveCount(3);
  await expect(rows(page)).toContainText(['Lantern Quay.mp3::1', 'Lantern Quay.mp3::2', 'Lantern Quay.mp3::3']);
  await expect(page.getByLabel('Track Name', { exact: true }), 'the first of them is open').toHaveValue('Tidewater');
  await expect(alert(page)).toHaveCount(0);
  await expect(apply(page), 'nothing is edited yet').toBeDisabled();
  await page.getByLabel('Track Name', { exact: true }).fill('Tidewater (live)');
  await expect(apply(page), 'the reloaded editor applies edits again').toBeEnabled();
});

test('TAG-EDITOR-CHANGED: a library change that leaves the album\'s tracks as they are shows no alert and keeps Apply', async ({ page }) => {
  await page.evaluate((oneFile) => {
    window.loadTrackModalAlbumDetails = async () => ({ ...state.tagEditor.album, tracks: oneFile });
  }, ONE_FILE);
  await page.getByLabel('Track Name', { exact: true }).fill('Lantern Quay (whole)');
  await page.evaluate(() => checkOpenTagEditorAlbumAfterLibraryChange());
  await expect(apply(page)).toBeEnabled();
  await expect(alert(page)).toHaveCount(0);
});
