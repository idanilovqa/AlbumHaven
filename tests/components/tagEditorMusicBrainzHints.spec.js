const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Delivery 2 tag warnings (matrix rows): Edit Tags against the album's MusicBrainz match.
const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const TEMPLATE = read('music_app/templates/partials/primary-modals.html');
const NOTE = TEMPLATE.match(/<p [^>]*id="tag-editor-musicbrainz-note"[\s\S]*?<\/p>/)[0];
const field = (name) => TEMPLATE.match(new RegExp(`<label>[^<]*<input[^>]*data-tag-field="${name}"[^>]*></label>`))[0];

// The editor's desktop size: its footer keeps one row.
test.use({ viewport: { width: 1280, height: 800 } });

const RELEASE = { release: 'Brackenfold Choir – Signal Atlas (2003)', album: 'Signal Atlas', album_artist: 'Brackenfold Choir',
  tracks: { 'Signal Atlas/05.flac': 'Stockholm Lights' } };

async function mountEditor(page, { values = {}, release = RELEASE, selected = ['Signal Atlas/05.flac'], album = null,
  fields = ['album_artist', 'album', 'title'] } = {}) {
  await page.setContent(`<!doctype html><html><body><div class="tag-editor-modal"><div class="tag-editor-dialog">
    <form class="tag-editor-form" id="tag-editor-form"><div class="tag-editor-artwork" id="tag-editor-artwork"></div>
      ${fields.map(field).join('')}</form>
    <div class="tag-editor-actions utility-modal-footer" id="tag-editor-footer">${NOTE}</div></div></div></body></html>`);
  for (const css of ['appearance-backgrounds.css', 'runtime/utilities.css', 'runtime/alert-components.css', 'button-component.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', css) });
  }
  for (const js of ['button-component.js', 'editor-page.js', 'runtime/alert-components.js', 'runtime/musicbrainz-tag-warnings.js', 'runtime/tag-editor-musicbrainz-hints.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', js) });
  }
  await page.evaluate(({ values, release, selected, album }) => {
    const initial = { album_artist: 'Brackenfold Choir', album: 'Signal Atlas', artist: 'Brackenfold Choir', title: 'Stockholm Lights', ...values };
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.state = { tagEditor: { album: album || { musicbrainz_release: release ? { tag_values: release } : null },
      tracks: selected.map((path) => ({ path })), values: Object.fromEntries(selected.map((path) => [path, { ...initial }])) } };
    window.getSelectedTagEditorPaths = () => selected;
    // As in the app: the tags each track opened with, its identity, and the Album Details loaded so far.
    window.getTrackTagInitialValues = () => ({ ...initial });
    window.getTagEditorTrackIdentity = (track) => track.path;
    window.getAlbumRequestKey = (album) => album?.album_key || '';
    window.loadedAlbumDetails = new Map();
    window.getCachedHydratedTrackModalAlbum = (key) => window.loadedAlbumDetails.get(key) || null;
    window.getTagEditorFieldDisplayValue = (name, paths) => {
      const shown = new Set(paths.map((path) => window.state.tagEditor.values[path][name]));
      return { value: shown.size === 1 ? [...shown][0] : '', mixed: shown.size > 1 };
    };
    document.querySelectorAll('[data-tag-field]').forEach((input) => {
      input.value = initial[input.getAttribute('data-tag-field')];
      input.addEventListener('input', () => {
        selected.forEach((path) => { window.state.tagEditor.values[path][input.getAttribute('data-tag-field')] = input.value; });
        window.syncTagEditorMusicBrainzHints();
      });
      // As in the app, a field's change (it fires on the mousedown that leaves it) syncs the editor again.
      input.addEventListener('change', () => queueMicrotask(() => window.syncTagEditorMusicBrainzHints()));
    });
    window.EditorPage.mountFooter(document.getElementById('tag-editor-footer'), { showReset: false, canSave: false,
      leadingElement: [document.getElementById('tag-editor-musicbrainz-note')],
      secondary: { label: 'Cancel', attributes: { 'data-close-tag-editor': '1' } },
      primary: { label: 'Apply', attributes: { id: 'tag-editor-apply' } } });
    document.addEventListener('click', (event) => window.handleTagEditorMusicBrainzHintClick(event));
    window.syncTagEditorMusicBrainzHints();
  }, { values, release, selected, album });
}

const input = (page, name) => page.locator(`#tag-editor-form [data-tag-field="${name}"]`);

test('an editor opened before Album Details loaded takes the match when the details arrive', async ({ page }) => {
  // Edit Tags opened from the gallery's copy of the album, which carries no match: nothing shows yet.
  await mountEditor(page, { album: { album_key: 'brackenfold choir::signal atlas' }, values: { title: 'Stockholm Light' } });
  await expect(page.locator('#tag-editor-musicbrainz-note')).toBeHidden();
  await input(page, 'album').fill('Signal Atlsa');
  await expect(input(page, 'album')).not.toHaveClass(/ui-field-warning-glow/);

  await page.evaluate((release) => {
    const details = { album_key: 'brackenfold choir::signal atlas', musicbrainz_release: { tag_values: release } };
    window.loadedAlbumDetails.set(details.album_key, details);
    window.refreshTagEditorMusicBrainzRelease(details.album_key, details);
  }, RELEASE);

  // The note measures the tags the editor opened with, not the album typed since.
  await expect(page.locator('#tag-editor-musicbrainz-note')).toBeVisible();
  await expect(input(page, 'album')).toHaveClass(/ui-field-warning-glow/);
  await expect(page.locator('label:has([data-tag-field="album"]) .tag-editor-musicbrainz-hint')).toHaveText('MusicBrainz: Signal Atlas (Use this)');
});

test('a near spelling shows a MusicBrainz hint under the field', async ({ page }) => {
  await mountEditor(page);
  await input(page, 'album').fill('Signal Atlsa');

  await expect(input(page, 'album')).toHaveClass(/ui-field-warning-glow/);
  const hint = page.locator('label:has([data-tag-field="album"]) .tag-editor-musicbrainz-hint');
  await expect(hint).toHaveText('MusicBrainz: Signal Atlas (Use this)');
  await expect(page.locator('[data-tag-editor-musicbrainz-panel]')).toHaveCount(0);

  await hint.getByRole('button', { name: 'Use this' }).click();
  await expect(input(page, 'album')).toHaveValue('Signal Atlas');
  await expect(input(page, 'album')).not.toHaveClass(/ui-field-warning-glow/);
  await expect(hint).toHaveCount(0);
  expect(await page.evaluate(() => window.state.tagEditor.values['Signal Atlas/05.flac'].album)).toBe('Signal Atlas');
});

test('a hint for a name with quotes still takes the click its own field\'s change re-syncs under', async ({ page }) => {
  const release = { ...RELEASE, album: 'Signal "Atlas" O\'Neil' };
  await mountEditor(page, { release, values: { album: 'Signal "Atlas" O\'Neil' } });
  await input(page, 'album').fill('Signal "Atlas" ONeil');
  await page.locator('label:has([data-tag-field="album"]) .tag-editor-musicbrainz-hint').getByRole('button', { name: 'Use this' }).click();
  await expect(input(page, 'album')).toHaveValue('Signal "Atlas" O\'Neil');
});

test('with every track selected the album hint shows and Use this writes every track', async ({ page }) => {
  const release = { ...RELEASE, tracks: { ...RELEASE.tracks, 'Signal Atlas/06.flac': 'Harbour Lights' } };
  await mountEditor(page, { release, selected: ['Signal Atlas/05.flac', 'Signal Atlas/06.flac'] });
  await input(page, 'album').fill('Signal Atlsa');
  await expect(input(page, 'album')).toHaveClass(/ui-field-warning-glow/);
  await page.locator('label:has([data-tag-field="album"]) .tag-editor-musicbrainz-hint').getByRole('button', { name: 'Use this' }).click();
  expect(await page.evaluate(() => Object.values(window.state.tagEditor.values).map((values) => values.album)))
    .toEqual(['Signal Atlas', 'Signal Atlas']);
});

test('the hint also works on a track title', async ({ page }) => {
  await mountEditor(page);
  await input(page, 'title').fill('Stockholm Light');
  await expect(page.locator('label:has([data-tag-field="title"]) .tag-editor-musicbrainz-hint'))
    .toHaveText('MusicBrainz: Stockholm Lights (Use this)');
});

test('a big difference shows the panel, field by field', async ({ page }) => {
  await mountEditor(page);
  await input(page, 'album_artist').fill('The Brackenfold Collective');
  await input(page, 'album').fill('Rehearsal Room Sessions');

  await expect(input(page, 'album_artist')).toHaveClass(/ui-field-warning-glow/);
  await expect(input(page, 'album')).toHaveClass(/ui-field-warning-glow/);
  const panel = page.locator('[data-tag-editor-musicbrainz-panel]');
  await expect(panel.locator('.on-page-alert__title')).toHaveText('Tags differ significantly from MusicBrainz match');
  await expect(panel.locator('.on-page-alert__message')).toHaveText('This album is matched to Brackenfold Choir – Signal Atlas (2003).');
  await expect(panel.locator('.musicbrainz-differs-list li')).toHaveText([
    'Album artist: MusicBrainz: Brackenfold Choir (Use this)', 'Album: MusicBrainz: Signal Atlas (Use this)']);
  await expect(page.locator('.tag-editor-musicbrainz-hint')).toHaveCount(0);
  // The lines start at one left edge.
  const lefts = await panel.locator('.musicbrainz-differs-list .ui-external-link__icon')
    .evaluateAll((icons) => icons.map((icon) => Math.round(icon.getBoundingClientRect().left)));
  expect(new Set(lefts).size).toBe(1);

  await panel.locator('li', { hasText: 'Album:' }).getByRole('button', { name: 'Use this' }).click();
  await expect(input(page, 'album')).toHaveValue('Signal Atlas');
  await expect(input(page, 'album_artist')).toHaveValue('The Brackenfold Collective');
  await expect(panel.locator('.musicbrainz-differs-list li')).toHaveText(['Album artist: MusicBrainz: Brackenfold Choir (Use this)']);
});

test('an artist one to three letters away is a hint; a word added is the panel', async ({ page }) => {
  await mountEditor(page);
  await input(page, 'album_artist').fill('Brackenfold Choi');
  await expect(page.locator('label:has([data-tag-field="album_artist"]) .tag-editor-musicbrainz-hint')).toHaveCount(1);
  await input(page, 'album_artist').fill('The Brackenfold Choir');
  await expect(page.locator('label:has([data-tag-field="album_artist"]) .tag-editor-musicbrainz-hint')).toHaveCount(0);
  await expect(page.locator('[data-tag-editor-musicbrainz-panel] .musicbrainz-differs-list li')).toHaveCount(1);
});

test('a song artist far from its MusicBrainz artist shows the panel, as an album artist does', async ({ page }) => {
  const release = { ...RELEASE, track_artists: { 'Signal Atlas/05.flac': 'Oru Sund', 'Signal Atlas/06.flac': 'Oru Sund',
    'Signal Atlas/07.flac': 'Brackenfold Choir' } };
  const fields = ['album_artist', 'album', 'artist', 'title'];
  await mountEditor(page, { release, fields, values: { artist: 'Oru Sund' } });
  await expect(page.locator('.tag-editor-musicbrainz-panel')).toHaveCount(0);
  await expect(page.locator('#tag-editor-musicbrainz-note')).toBeHidden();

  await input(page, 'artist').fill('The Brackenfold Collective');
  await expect(input(page, 'artist')).toHaveClass(/ui-field-warning-glow/);
  await expect(page.locator('.tag-editor-musicbrainz-panel .musicbrainz-differs-list li')).toHaveText(['Artist: MusicBrainz: Oru Sund (Use this)']);
  await page.locator('.tag-editor-musicbrainz-panel [data-use-musicbrainz-value="artist"]').click();
  await expect(input(page, 'artist')).toHaveValue('Oru Sund');
  await expect(page.locator('.tag-editor-musicbrainz-panel')).toHaveCount(0);

  // One letter away is the hint under the field; songs with different MusicBrainz artists are not compared together.
  await input(page, 'artist').fill('Oru Sunt');
  await expect(page.locator('.tag-editor-musicbrainz-hint')).toHaveText('MusicBrainz: Oru Sund (Use this)');
  await mountEditor(page, { release, fields, selected: ['Signal Atlas/05.flac', 'Signal Atlas/06.flac'], values: { artist: 'Lumo Duo' } });
  await expect(page.locator('.tag-editor-musicbrainz-panel .musicbrainz-differs-list li')).toHaveText(['Artist: MusicBrainz: Oru Sund (Use this)']);
  await mountEditor(page, { release, fields, selected: ['Signal Atlas/05.flac', 'Signal Atlas/07.flac'], values: { artist: 'Lumo Duo' } });
  await expect(input(page, 'artist')).not.toHaveClass(/ui-field-warning-glow/);
  await expect(page.locator('.tag-editor-musicbrainz-panel')).toHaveCount(0);
});

test('no match or the same value shows no glow, line or panel', async ({ page }) => {
  await mountEditor(page, { release: null });
  await input(page, 'album').fill('Signal Atlsa');
  await expect(page.locator('.ui-field-warning-glow, .tag-editor-musicbrainz-hint, [data-tag-editor-musicbrainz-panel]')).toHaveCount(0);

  await mountEditor(page);
  await input(page, 'album').fill('Signal Atlas');
  await expect(page.locator('.ui-field-warning-glow, .tag-editor-musicbrainz-hint, [data-tag-editor-musicbrainz-panel]')).toHaveCount(0);
});

test('a difference that existed when the editor opened is explained once, in the footer', async ({ page }) => {
  await mountEditor(page, { values: { album: 'Signal Atlsa' } });
  const note = page.locator('#tag-editor-footer .tag-editor-musicbrainz-note');
  await expect(note).toHaveText('Fields marked in yellow are shown corrected in your library. See Edits Queue → Data Correction.');
  await expect(note.getByRole('button', { name: 'Edits Queue → Data Correction' })).toBeVisible();
  await expect(input(page, 'album')).toHaveClass(/ui-field-warning-glow/);
  // The note stays while the editor is open, even once the field is fixed: it explains what the editor opened with.
  await input(page, 'album').fill('Signal Atlas');
  await expect(note).toBeVisible();

  await mountEditor(page);
  await expect(page.locator('.tag-editor-musicbrainz-note')).toBeHidden();
});

test('the footer keeps its height with or without the note', async ({ page }) => {
  await mountEditor(page);
  const without = await page.locator('#tag-editor-footer').evaluate((footer) => footer.getBoundingClientRect().height);
  await mountEditor(page, { values: { album: 'Signal Atlsa' } });
  const withNote = await page.locator('#tag-editor-footer').evaluate((footer) => footer.getBoundingClientRect().height);
  expect(withNote).toBe(without);
});


// The alert is the shared one in its dialog form: it reads as part of the form, not above it.
test('the panel is no larger than the dialog\'s own text', async ({ page }) => {
  await mountEditor(page);
  await input(page, 'album').fill('Rehearsal Room Sessions');
  const panel = page.locator('[data-tag-editor-musicbrainz-panel]');
  await expect(panel).toHaveClass(/on-page-alert--dialog/);
  const shown = await panel.evaluate((alert) => {
    const size = (element) => parseFloat(getComputedStyle(element).fontSize);
    const icon = alert.querySelector('.on-page-alert__icon');
    const title = alert.querySelector('.on-page-alert__title');
    return {
      field: size(document.querySelector('[data-tag-field="album"]')),
      title: size(title),
      titleWeight: Number(getComputedStyle(title).fontWeight),
      message: size(alert.querySelector('.on-page-alert__message')),
      line: size(alert.querySelector('.musicbrainz-differs-list li span')),
      iconWidth: icon.getBoundingClientRect().width,
      iconSquare: getComputedStyle(icon).backgroundColor,
      height: alert.getBoundingClientRect().height,
    };
  });
  expect(shown.title).toBeLessThanOrEqual(shown.field);
  expect(shown.titleWeight).toBe(600);
  expect(shown.message).toBeLessThan(shown.title);
  expect(shown.line).toBeLessThan(shown.title);
  expect(shown.iconWidth).toBeLessThanOrEqual(18);
  expect(shown.iconSquare).toBe('rgba(0, 0, 0, 0)');
  // A heading, one message line and one field's line.
  expect(shown.height).toBeLessThanOrEqual(80);
});
