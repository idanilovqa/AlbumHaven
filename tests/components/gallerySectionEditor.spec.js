const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { applyFixtureAppearance } = require('./appearanceFixture.js');

const root = path.resolve(__dirname, '../..');
const read = (file) => fs.readFileSync(path.join(root, 'music_app', file), 'utf8');
const indexTemplate = read('templates/index.html');
const stylesheets = [...(indexTemplate + read('templates/partials/appearance-bootstrap.html')).matchAll(/(?:filename='|\/static\/)(css\/[\w/-]+\.css)/g)].map((match) => match[1]);
const typesMenu = indexTemplate.slice(indexTemplate.indexOf('<div class="gallery-anchored-menu" id="gallery-album-types-menu"'));

// Real menu, dialog, editor, drag and grid; only the server and the page around them are stand-ins.
async function mount(page, { width = 1280, height = 800, albums, sections = {}, family = [] } = {}) {
  await page.setViewportSize({ width, height });
  page.on('pageerror', (error) => { throw error; });
  await page.setContent(`<!doctype html><html><body>
    <button id="types" style="position:fixed;right:20px;top:10px">Types</button>
    <div id="albums-scroll" style="position:absolute;inset:50px 0 0;overflow:auto"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
    ${typesMenu.slice(0, typesMenu.indexOf('{% set ')).replace(/{%[^]*?%}|{{[^]*?}}/g, '')}
    ${read('templates/partials/app-form-modal.html')
    .replace(/{% call action_button[^]*?%}([^]*?){% endcall %}/, '<button class="button ui-button ui-button--icon ui-button--medium action-button action-button--bare app-form-close" type="button" id="app-form-close" aria-label="Close">$1</button>')
    .replace(/{%[^]*?%}|{{[^]*?}}/g, '')}</body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: path.join(root, 'music_app/static', file) });
  await applyFixtureAppearance(page, { palette_id: 'midnight', panel_index: 0 });
  for (const file of ['button-component', 'runtime/markup-format-helpers', 'runtime/mobile-navigation', 'runtime/alert-components',
    'runtime/gallery-main-components', 'runtime/album-artbox', 'runtime/gallery-card-component', 'runtime/browser-dialog-helpers',
    'runtime/modal-and-overlay-helpers', 'runtime/gallery-album-types', 'runtime/gallery-main-state', 'runtime/gallery-section-draft',
    'runtime/gallery-lane-drag', 'runtime/gallery-section-editor']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', `${file}.js`) });
  }
  const grid = read('static/js/runtime/virtual-artist-grid.js');
  const main = read('static/js/runtime/gallery-main-interactions.js');
  const between = (text, start, end) => text.slice(text.indexOf(start), text.indexOf(end, text.indexOf(start)));
  await page.evaluate(() => {
    window.scheduleBrowserAnimationFrame = (callback) => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = (id) => cancelAnimationFrame(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
    window.clearBrowserTimeout = (id) => clearTimeout(id);
    window.buildDisplayGroups = (groups) => groups;
    window.resolveGalleryRendererMode = () => 'cards';
  });
  await page.addScriptTag({ content: `${grid.slice(0, grid.indexOf('const virtualGrid ='))}; window.Grid = VirtualArtistGrid;` });
  await page.addScriptTag({ content: between(main, 'function syncGalleryAlbumTypeControls', '\nfunction updateGalleryMainControls') });
  await page.evaluate(({ albums, sections, family }) => {
    window.requests = [];
    window.respond = (_url, body) => ({ status: 200, body });
    window.fetch = async (url, options) => {
      const body = JSON.parse(options.body);
      window.requests.push({ url, body });
      const answer = window.respond(url, body);
      return { ok: answer.status === 200, status: answer.status, json: async () => answer.body };
    };
    const album = (item) => ({ name: item.key, album_artist: 'Lantern Choir', year: '1999', release_key: `mb:${item.key}`, ...item });
    window.state = {
      view: {
        selected_artist: 'Lantern Choir', query: '',
        primary_artist_groups: [{ artist: 'Lantern Choir', albums: albums.map(album) }],
        family_artist_groups: family.length ? [{ artist: 'Paper Lanterns', albums: family.map(album) }] : [],
        artist_sections: [{ artist: 'Lantern Choir', artist_id: 7, revision: 2, sections: [], albums: {}, ...sections }],
      },
      gallery: { mainState: createGalleryMainState() },
    };
    window.getAlbumIdentity = (item) => item.key;
    window.getAlbumRequestKey = (item) => item.key;
    window.buildAlbumDisplayCoverUrl = window.buildAlbumLightboxCoverUrl = (item) => item.cover || '';
    window.forgetReusableBrowseViews = () => { window.forgotten = true; };
    const grid = window.grid = new window.Grid();
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails']) grid[method] = () => {};
    window.renderArtistGroups = () => {
      const filter = (groups) => filterGalleryModel({ groups, filterState: state.gallery.mainState }).groups;
      grid.lastKey = '';
      grid.setGroups(filter(state.view.primary_artist_groups), filter(state.view.family_artist_groups), [], { preserveScroll: true }, {
        mode: 'cards', cardMinWidth: 150,
        renderAlbumHtml: (item) => `<article class="album-card" data-gallery-card-key="${getAlbumCardNodeIdentity(item)}" style="height:60px"><button class="album-card__artbox-trigger" data-open-tracklist="1" data-album-key="${item.key}" data-album="{}">${item.name}</button></article>`,
      });
      syncGalleryAlbumTypeControls(state.gallery.mainState);
    };
    const menu = document.getElementById('gallery-album-types-menu');
    document.getElementById('types').addEventListener('click', () => {
      menu.hidden = false;
      menu.style.cssText = 'right:20px;top:40px';
      syncGalleryAlbumTypeControls(state.gallery.mainState);
    });
    menu.addEventListener('click', (event) => {
      const type = event.target.closest('[data-gallery-album-type]');
      if (type) {
        state.gallery.mainState = reduceGalleryMainState(state.gallery.mainState, { type: 'toggle-album-type', albumType: type.dataset.galleryAlbumType });
        renderArtistGroups();
      }
      const editor = event.target.closest('[data-gallery-customize], [data-gallery-fix-types]');
      if (!editor) return;
      menu.hidden = true;
      openGallerySectionEditor(editor.matches('[data-gallery-fix-types]') ? 'types' : 'sections');
    });
    renderArtistGroups();
  }, { albums, sections, family });
}

const DISCOGRAPHY = [
  { key: 'First Light', type_key: 'studio', year: '1991' }, { key: 'Small Fires', type_key: 'ep', year: '1993' },
  { key: 'Harbour Night', type_key: 'live', year: '1995' }, { key: 'Second Light', type_key: 'studio', year: '1997' },
  { key: 'Odd Tape', type_key: 'unknown', year: '1998' }, { key: 'Collected', type_key: 'compilation', year: '2001' },
];
const EARLY = { sections: [{ id: 1, parent: 'studio_ep', name: 'Early years' }], albums: { 'mb:First Light': 1 } };
// The year each album shows is not always its tag's: a reissue tagged later than its original, and an original
// year later than the tag.
const RETAGGED = [
  { key: 'Tagged First', type_key: 'studio', year: '1980', display_year: '1996' },
  { key: 'Untouched', type_key: 'studio', year: '1990' },
  { key: 'Zeta File', type_key: 'studio', year: '1990', display_title: 'Amber' },
  { key: 'Reissue', type_key: 'studio', year: '2009', display_year: '1974' },
  { key: 'Undated', type_key: 'studio', year: '' },
];
const card = (page, name) => page.locator(`[data-gallery-lane-card="${name}"]:not(.gallery-lane-ghost)`);
const lane = (page, key) => page.locator(`[data-gallery-lane="${key}"]`);
const cards = (scope) => scope.locator('[data-gallery-lane-card]').evaluateAll((nodes) => nodes.map((node) => node.dataset.galleryLaneCard));
const headings = (page) => page.locator('#artist-groups .artist-subsection-title').allTextContents();
const open = async (page, name) => {
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  await page.getByRole('button', { name, exact: true }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  // On a narrow screen the dialog is a sheet that slides in: a finger meets it once it stands still.
  await page.getByRole('dialog').evaluate((node) => Promise.all(node.getAnimations().map((animation) => animation.finished)));
};
const save = (page) => page.getByRole('dialog').getByRole('button', { name: /^Save/ });
const middle = async (locator) => {
  const box = await locator.boundingBox();
  return [box.x + box.width / 2, box.y + Math.min(box.height / 2, 20)];
};

test('the menu filters an artist page by type, and its sections keep release order', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  expect(await headings(page)).toEqual(['Studio & EP', 'Early years', 'Live Albums', 'Compilations', 'Unknown Type']);
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  const menu = page.locator('#gallery-album-types-menu');
  await expect(menu.locator('[data-gallery-album-type]')).toHaveText(['✓Studio', '✓EP', '✓Live', '✓Compilation', '✓Unknown type']);
  await menu.locator('[data-gallery-album-type="live"]').click();
  await expect(menu.locator('[data-gallery-album-type="live"]')).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#artist-groups [data-album-key="Harbour Night"]')).toHaveCount(0);
  expect(await headings(page)).toEqual(['Studio & EP', 'Early years', 'Compilations', 'Unknown Type']);
  await menu.locator('[data-gallery-album-type="live"]').click();
  await expect(page.locator('#artist-groups [data-album-key="Harbour Night"]')).toHaveCount(1);
});

test('the page\'s sections and the editor\'s lanes are in the order of the years the albums show, not of their tags', async ({ page }) => {
  await mount(page, { albums: RETAGGED, sections: { sections: [], albums: {} },
    family: [{ key: 'Family Record', type_key: 'studio', year: '2010', display_year: '1985' }] });
  expect(await page.locator('#artist-groups [data-album-key]').evaluateAll((nodes) => nodes.map((node) => node.dataset.albumKey)))
    .toEqual(['Reissue', 'Zeta File', 'Untouched', 'Tagged First', 'Undated', 'Family Record']);
  await open(page, 'Customize');
  expect(await cards(lane(page, 'studio_ep/'))).toEqual(['Reissue', 'Family Record', 'Zeta File', 'Untouched', 'Tagged First', 'Undated']);
  await expect(card(page, 'Reissue')).toContainText('1974');
  await expect(card(page, 'Reissue')).not.toContainText('2009');
  await page.getByRole('switch').click();
  expect(await cards(lane(page, 'studio_ep/'))).toEqual(['Reissue', 'Zeta File', 'Untouched', 'Tagged First', 'Undated']);
});

test('a mouse drag marks only the lanes of the album\'s own section, and Save puts it in the gallery', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: { ...EARLY, sections: [...EARLY.sections, { id: 2, parent: 'live', name: 'Radio' }] } });
  await open(page, 'Customize');
  await expect(save(page)).toBeDisabled();
  await expect(page.locator('[data-gallery-lane-target]')).toHaveCount(0);
  await page.mouse.move(...await middle(card(page, 'Second Light')));
  await page.mouse.down();
  await page.mouse.move(...await middle(lane(page, 'live/2')), { steps: 5 });
  expect(await page.locator('[data-gallery-lane-target]').evaluateAll((nodes) => nodes.map((node) => node.dataset.galleryLane))).toEqual(['studio_ep/1']);
  await expect(lane(page, 'studio_ep/1')).toHaveCSS('border-top-style', 'dotted');
  await page.mouse.up();
  expect(await cards(lane(page, 'live/2'))).toEqual([]);
  await expect(page.locator('[data-gallery-lane-target], .gallery-lane-ghost')).toHaveCount(0);
  await expect(page.locator('[data-gallery-lane-menu]')).toBeHidden();

  // The first drag was held near the edge and scrolled the lanes. That ended with its ghost (above), so the album is
  // brought back into view and measured anew.
  await card(page, 'Second Light').scrollIntoViewIfNeeded();
  await page.mouse.move(...await middle(card(page, 'Second Light')));
  await page.mouse.down();
  await page.mouse.move(...await middle(lane(page, 'studio_ep/1')), { steps: 5 });
  await expect(lane(page, 'studio_ep/1')).toHaveAttribute('data-gallery-lane-over', '');
  await page.mouse.up();
  expect(await cards(lane(page, 'studio_ep/1'))).toEqual(['First Light', 'Second Light']);
  await page.evaluate(() => { window.respond = (_url, body) => ({ status: 200, body: { artist_sections: {
    artist_id: 7, revision: 3, sections: body.sections, albums: { 'mb:First Light': 1, ...body.albums } } } }); });
  await save(page).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => [window.requests, window.forgotten])).toEqual([[{ url: '/api/library/artist-sections', body: {
    artist_id: 7, revision: 2, sections: [{ id: 1, parent: 'studio_ep', name: 'Early years' }, { id: 2, parent: 'live', name: 'Radio' }],
    albums: { 'mb:Second Light': 1 } } }], true]);
  expect(await page.locator('#artist-groups [data-album-key]').evaluateAll((nodes) => nodes.map((node) => node.dataset.albumKey)))
    .toEqual(['Small Fires', 'First Light', 'Second Light', 'Harbour Night', 'Collected', 'Odd Tape']);
});

test('by keyboard: a subsection is made, named, filled and deleted; Escape keeps unsaved changes', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY });
  await open(page, 'Customize');
  await card(page, 'Small Fires').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menuitem', { name: 'New subsection' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(card(page, 'Small Fires')).toBeFocused();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter');
  const name = page.getByRole('textbox', { name: 'Subsection name' });
  await expect(name).toBeFocused();
  await page.keyboard.type('Bonfires');
  expect(await cards(lane(page, 'studio_ep/new-1'))).toEqual(['Small Fires']);
  await card(page, 'First Light').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menuitem')).toHaveText(['Bonfires', 'New subsection']);
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  expect(await cards(lane(page, 'studio_ep/new-1'))).toEqual(['First Light', 'Small Fires']);
  await expect(card(page, 'First Light')).toBeFocused();
  await expect(page.getByText('First Light moved to Bonfires.')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByText('You have unsaved changes.', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Delete subsection' }).click();
  expect(await cards(lane(page, 'studio_ep/'))).toEqual(['First Light', 'Small Fires', 'Second Light']);
  await expect(save(page)).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => window.requests)).toEqual([]);
});

test('a conflict keeps the changes, and puts them on the newest version when asked', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  await page.getByRole('textbox', { name: 'Subsection name' }).fill('First years');
  await page.evaluate(() => { window.respond = () => ({ status: 409, body: { detail: 'x', artist_sections: { artist_id: 7, revision: 9,
    sections: [{ id: 1, parent: 'studio_ep', name: 'Early years' }, { id: 5, parent: 'live', name: 'Radio' }], albums: { 'mb:Harbour Night': 5 } } } }); });
  await save(page).click();
  await expect(page.getByText('Someone else changed these sections')).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Subsection name' })).toHaveValue('First years');
  await expect(save(page)).toBeDisabled();
  await page.getByRole('button', { name: 'Add my changes' }).click();
  expect(await cards(lane(page, 'live/5'))).toEqual(['Harbour Night']);
  await page.evaluate(() => { window.respond = (_url, body) => ({ status: 200, body: { artist_sections: { ...body, artist_id: 7, albums: {} } } }); });
  await save(page).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => window.requests.at(-1).body)).toEqual({ artist_id: 7, revision: 9, albums: {},
    sections: [{ id: 1, parent: 'studio_ep', name: 'First years' }, { id: 5, parent: 'live', name: 'Radio' }] });
});

test('Escape cancels a drag and nothing else, and closing the dialog under a drag leaves nothing behind', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  const drag = async () => {
    await page.mouse.move(...await middle(card(page, 'Second Light')));
    await page.mouse.down();
    await page.mouse.move(...await middle(lane(page, 'studio_ep/1')), { steps: 5 });
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(1);
  };
  await drag();
  await page.keyboard.press('Escape');
  await expect(page.locator('.gallery-lane-ghost, [data-gallery-lane-target], [data-gallery-lane-over]')).toHaveCount(0);
  await page.mouse.up();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(save(page)).toBeDisabled();
  await expect(page.locator('[data-gallery-lane-menu]')).toBeHidden();
  await drag();
  await page.locator('#app-form-cancel').evaluate((button) => button.click());
  await page.mouse.up();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(page.locator('.gallery-lane-ghost')).toHaveCount(0);
  expect(await page.evaluate(() => window.requests)).toEqual([]);
});

test('nothing changes while a save runs, and a refused album stays while the other changes wait', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  for (const name of ['Second Light', 'Small Fires']) {
    await card(page, name).click();
    await page.getByRole('menuitem', { name: 'Early years' }).click();
  }
  await page.evaluate(() => {
    const send = window.fetch;
    window.fetch = async (...request) => { await new Promise((resolve) => { window.release = resolve; }); return send(...request); };
    window.respond = () => ({ status: 422, body: { detail: 'x', release_keys: ['mb:Second Light'] } });
  });
  await save(page).click();
  await expect(page.locator('#app-form-content')).toHaveJSProperty('inert', true);
  await page.evaluate(() => window.release());
  await expect(page.getByText('Second Light changed type since this page was opened', { exact: false })).toBeVisible();
  await expect(page.locator('#app-form-content')).toHaveJSProperty('inert', false);
  expect(await cards(lane(page, 'studio_ep/1'))).toEqual(['First Light', 'Small Fires']);
  await expect(save(page)).toBeEnabled();
});

test('another artist opened from the same page never takes this artist\'s subsections', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await page.evaluate(() => {
    state.view.selected_artist = 'Paper Lanterns';
    state.view.primary_artist_groups[0].artist = 'Paper Lanterns';
    renderArtistGroups();
  });
  expect(await headings(page)).not.toContain('Early years');
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  await expect(page.locator('[data-gallery-customize]')).toBeHidden();
});

test('an artist found by a search has its sections, Customize and its types, other found artists stay out of the editor', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  const before = await headings(page);
  await page.evaluate(() => {
    state.view.query = 'lantern';
    state.view.primary_artist_groups[0].albums.push({ ...state.view.primary_artist_groups[0].albums[0], key: 'boxed-1', name: 'Boxed Light', type_key: 'boxset', release_key: 'album:9000' });
    state.view.artist_groups = [...state.view.primary_artist_groups,
      { artist: 'Paper Lanterns', albums: [{ key: 'other-1', name: 'Other Light', year: '2001', type_key: 'live', release_key: 'album:9001' }] }];
    renderArtistGroups();
  });
  expect(await headings(page)).toContain('Boxsets');
  // The chosen artist keeps every heading it has without the search; no heading ever counts 0 albums.
  for (const heading of before) expect(await headings(page)).toContain(heading);
  expect((await page.locator('#artist-groups .artist-subsection-count').allTextContents()).filter((count) => /^0\b/.test(count.trim()))).toEqual([]);
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  await expect(page.locator('[data-gallery-customize]')).toBeVisible();
  await expect(page.locator('#gallery-album-types-menu [data-gallery-album-type="boxset"]')).toBeVisible();
  // A search's plain list of several artists gives the editor the chosen artist's albums only.
  expect(await page.evaluate(() => {
    state.view.primary_artist_groups = [];
    return gallerySectionEditorAlbums('sections').artist.map((album) => album.key);
  })).toEqual(expect.arrayContaining(['boxed-1']));
  expect(await page.evaluate(() => gallerySectionEditorAlbums('sections').artist.map((album) => album.key))).not.toContain('other-1');
});

test('a zoom keeps every section heading above its own albums', async ({ page }) => {
  await mount(page, { width: 390, height: 1400, albums: DISCOGRAPHY, sections: EARLY });
  const order = () => page.evaluate(() => [...document.querySelectorAll('#artist-groups .artist-subsection-title, #artist-groups .album-card')]
    .map((node) => ({ name: node.textContent.trim(), box: node.getBoundingClientRect() }))
    .sort((left, right) => Math.round(left.box.top - right.box.top) || left.box.left - right.box.left).map(({ name }) => name));
  const settled = await order();
  await page.evaluate(() => {
    const box = document.querySelector('#artist-groups .album-card').getBoundingClientRect();
    grid.beginPinchPreview({ clientX: box.left + 10, clientY: box.top + 10, columns: grid.columns });
    grid.updatePinchPreview(grid.columns - 0.4);
  });
  await expect(page.locator('#artist-groups')).toHaveAttribute('data-mobile-pinch-preview');
  await expect(page.locator('#artist-groups .artist-subsection-title')).toHaveCount(5);
  expect(await order()).toEqual(settled);
});

test('Artist Family albums can be left out, and an album whose type changed is in its new section with nothing asked', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, family: [{ key: 'Paper Songs', type_key: 'studio' }],
    sections: { ...EARLY, albums: { 'mb:Harbour Night': 1 } } });
  await open(page, 'Customize');
  await expect(card(page, 'Paper Songs')).toHaveCount(1);
  await page.getByRole('switch', { name: 'Include Artist Family albums' }).click();
  await expect(card(page, 'Paper Songs')).toHaveCount(0);
  expect(await cards(lane(page, 'live/'))).toContain('Harbour Night');
  expect(await cards(lane(page, 'studio_ep/1'))).not.toContain('Harbour Night');
  await expect(page.getByRole('dialog').getByText(/changed type|review/i)).toHaveCount(0);
  await expect(card(page, 'Harbour Night').locator('.status-badge')).toHaveCount(0);
  await expect(save(page)).toBeDisabled();
});

test('Fix gives an unknown album its type, which moves it to that section of the gallery, and takes it back', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY });
  await open(page, 'Fix unknown types');
  expect(await cards(lane(page, 'unknown'))).toEqual(['Odd Tape']);
  await page.mouse.move(...await middle(card(page, 'Odd Tape')));
  await page.mouse.down();
  await page.mouse.move(...await middle(lane(page, 'demo')), { steps: 5 });
  await expect(lane(page, 'demo')).toHaveAttribute('data-gallery-lane-over', '');
  await page.mouse.up();
  await page.evaluate(() => { window.respond = () => ({ status: 200, body: { albums: { 'Odd Tape': { type_key: 'demo', release_key: 'album:1', type_chosen: true } } } }); });
  await save(page).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => window.requests)).toEqual([{ url: '/api/library/album-types', body: { albums: { 'Odd Tape': 'demo' } } }]);
  expect(await headings(page)).toEqual(['Studio & EP', 'Live Albums', 'Demos', 'Compilations']);
  // Album Details opened from the gallery now reads the saved type in its header, not "ALBUM".
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/album-details-components.js') });
  expect(await page.evaluate(() => {
    const album = state.view.primary_artist_groups[0].albums.find(({ key }) => key === 'Odd Tape');
    return albumDetailsReleaseType({ release_type: 'ALBUM', ...album });
  })).toBe('Demo');
  // It was the last unknown album: the type is no row any more, but the choice can be changed or taken back.
  await open(page, 'Change the types you chose');
  await expect(page.locator('[data-gallery-album-type="unknown"]')).toHaveCount(0);
  expect(await cards(lane(page, 'unknown'))).toEqual([]);
  expect(await cards(lane(page, 'demo'))).toEqual(['Odd Tape']);
  await card(page, 'Odd Tape').click();
  await page.getByRole('menuitem', { name: 'Unknown type', exact: true }).click();
  await page.evaluate(() => { window.respond = () => ({ status: 200, body: { albums: { 'Odd Tape': { type_key: 'unknown', release_key: 'album:1' } } } }); });
  await save(page).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => window.requests.at(-1).body)).toEqual({ albums: { 'Odd Tape': null } });
  expect(await headings(page)).toEqual(['Studio & EP', 'Live Albums', 'Compilations', 'Unknown Type']);
});

test('one album listed outside the gallery gets its type in the same editor, which holds that album alone', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY });
  await page.evaluate(() => {
    window.loose = { key: 'Loose Tape', name: 'Loose Tape', album_artist: 'Paper Lanterns', year: '1988', type_key: 'unknown' };
    window.chosen = openGalleryAlbumTypeEditor(window.loose);
  });
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(await cards(page.getByRole('dialog'))).toEqual(['Loose Tape']);
  await card(page, 'Loose Tape').click();
  await page.getByRole('menuitem', { name: 'Live', exact: true }).click();
  expect(await cards(lane(page, 'live'))).toEqual(['Loose Tape']);
  const saved = { type_key: 'live', release_key: 'album:9', type_chosen: true };
  await page.evaluate((fields) => { window.respond = () => ({ status: 200, body: { albums: { 'Loose Tape': fields } } }); }, saved);
  await save(page).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(await page.evaluate(() => window.requests)).toEqual([{ url: '/api/library/album-types', body: { albums: { 'Loose Tape': 'live' } } }]);
  expect(await page.evaluate(() => window.chosen)).toEqual(saved);
  expect(await page.evaluate(() => window.loose.type_key)).toBe('live');
  // Cancel saves nothing and says so.
  await page.evaluate(() => { window.chosen = openGalleryAlbumTypeEditor(window.loose); });
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
  expect(await page.evaluate(() => window.chosen)).toBeNull();
  expect(await page.evaluate(() => window.requests.length)).toBe(1);
});

test('the menu has no Unknown type and no Fix on a page without an unknown album or a chosen type', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY.filter(({ type_key: type }) => type !== 'unknown') });
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  await expect(page.locator('[data-gallery-album-type="live"]')).toBeEnabled();
  await expect(page.locator('[data-gallery-album-type="unknown"], [data-gallery-fix-types]')).toHaveCount(0);
});

test('Customize heads each section as the gallery does, with its album count and Add subsection on one line', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  const section = page.getByRole('region', { name: 'Studio & EP', exact: true });
  const heading = section.locator('.gallery-lane-group__heading > .gallery-divider');
  await expect(heading).toContainText('3 albums');
  const [line, add] = [await heading.boundingBox(), await section.getByRole('button', { name: 'Add a subsection to Studio & EP' }).boundingBox()];
  expect(add.x).toBeGreaterThanOrEqual(line.x + line.width);
  expect(Math.abs((line.y + line.height / 2) - (add.y + add.height / 2))).toBeLessThan(2);
});

test('a type turned on again that the page does not hold leaves the menu, and the focus stays in it', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY });
  await page.evaluate(() => { state.gallery.mainState = createGalleryMainState({ hiddenAlbumTypes: ['demo'] }); });
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  const menu = page.locator('#gallery-album-types-menu');
  const demo = menu.locator('[data-gallery-album-type="demo"]');
  await expect(demo).toHaveAttribute('aria-pressed', 'false');
  await demo.focus();
  await page.keyboard.press('Enter');
  await expect(demo).toHaveCount(0);
  await expect(menu.locator('[data-gallery-album-type="studio"]')).toBeFocused();
});

// Every control in the editor is a shared component as its owner draws it: the editor's own sheet places them only.
test('the editor restyles no shared control', async ({ page }) => {
  expect(read('static/css/gallery-section-editor.css')).not.toMatch(/gallery-pick-card|utility-search-input|ui-button|action-button|gallery-switch|status-badge|on-page-alert|context-menu/);
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  const name = page.getByRole('textbox', { name: 'Subsection name' });
  await expect(name).toHaveAttribute('class', 'utility-search-input');
  const plain = await name.evaluate((input) => {
    const other = input.parentElement.parentElement.appendChild(Object.assign(document.createElement('input'), { className: 'utility-search-input', type: 'text' }));
    const weight = getComputedStyle(other).fontWeight;
    other.remove();
    return weight;
  });
  await expect(name).toHaveCSS('font-weight', plain);
});

// "Featured On" was the menu's last visible row and still had a line under it.
for (const [name, width, palette] of [['PC, dark', 1280, 'midnight'], ['PC, light', 1280, 'paper'], ['phone, dark', 390, 'midnight'], ['phone, light', 390, 'paper']]) {
  test(`the Album types menu draws a line only between two groups that show something (${name})`, async ({ page }, testInfo) => {
    // Nothing here has a subsection or a loose track: the group after "Featured On" shows nothing.
    await mount(page, { width, albums: DISCOGRAPHY });
    await applyFixtureAppearance(page, { palette_id: palette, panel_index: 0 });
    await page.getByRole('button', { name: 'Types', exact: true }).click();
    const menu = page.locator('#gallery-album-types-menu');
    const lines = () => menu.evaluate((node) => [...node.querySelectorAll('.gallery-menu-group')]
      .filter((group) => getComputedStyle(group).display !== 'none' && getComputedStyle(group, '::before').content !== 'none')
      .map((group) => [...group.children].find((child) => !child.hidden).textContent.trim().replace(/^✓/, '')));
    await menu.evaluate((node) => { node.querySelectorAll('[data-open-non-album-tracks], [data-gallery-customize]').forEach((item) => { item.hidden = true; }); });
    expect(await lines()).toEqual(['Featured On']);
    const box = async (locator) => locator.boundingBox();
    const featured = await box(menu.getByRole('button', { name: 'Featured On' }));
    const whole = await box(menu);
    // Under "Featured On" there is the menu's own padding and edge, nothing else.
    expect(whole.y + whole.height - (featured.y + featured.height)).toBeLessThanOrEqual(10);
    const picture = testInfo.outputPath('album-types-menu.png');
    await menu.screenshot({ path: picture });
    await testInfo.attach(`album-types-menu-${name}`, { path: picture, contentType: 'image/png' });
    await menu.evaluate((node) => { node.querySelector('[data-gallery-customize]').hidden = false; });
    expect(await lines()).toEqual(['Featured On', 'Customize']);
    // A group that shows nothing between two that do leaves one line, not two.
    await menu.evaluate((node) => { node.querySelector('[data-gallery-featured-on]').hidden = true; });
    expect(await lines()).toEqual(['Customize']);
  });
}

test.describe('touch', () => {
  test.use({ hasTouch: true });
  const touch = async (page, type, points) => {
    page.touchClient ??= await page.context().newCDPSession(page);
    await page.touchClient.send('Input.dispatchTouchEvent', { type, touchPoints: points.map(([x, y]) => ({ x, y })) });
  };

  test('a finger holds a card to move it; a swipe scrolls and moves nothing', async ({ page }) => {
    const many = Array.from({ length: 40 }, (_, index) => ({ key: `Record ${index}`, type_key: 'studio', year: 1900 + index }));
    await mount(page, { width: 820, height: 700, albums: many, sections: EARLY });
    await open(page, 'Customize');
    const [x, y] = await middle(card(page, 'Record 8'));
    await touch(page, 'touchStart', [[x, y]]);
    for (let step = 1; step <= 6; step += 1) await touch(page, 'touchMove', [[x, y - step * 25]]);
    await touch(page, 'touchEnd', []);
    await expect.poll(() => page.locator('#app-form-content').evaluate((node) => node.scrollTop)).toBeGreaterThan(20);
    await expect(save(page)).toBeDisabled();

    await page.locator('#app-form-content').evaluate((node) => { node.scrollTop = 0; });
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(0);
    const start = await middle(card(page, 'Record 0'));
    await touch(page, 'touchStart', [start]);
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(1);
    // Held at the bottom edge, the list scrolls down to the lane below the forty albums.
    const edge = await page.locator('#app-form-content').evaluate((node) => node.getBoundingClientRect().bottom - 30);
    await touch(page, 'touchMove', [[start[0], edge]]);
    // The list scrolls a few pixels a frame: on a busy computer the frames, and so the way down, take longer.
    await expect.poll(() => page.locator('#app-form-content').evaluate((node) => node.scrollHeight - node.clientHeight - node.scrollTop), { timeout: 20000 }).toBeLessThan(2);
    await touch(page, 'touchMove', [await middle(lane(page, 'studio_ep/1'))]);
    await expect(lane(page, 'studio_ep/1')).toHaveAttribute('data-gallery-lane-over', '');
    await touch(page, 'touchEnd', []);
    expect(await cards(lane(page, 'studio_ep/1'))).toEqual(['Record 0']);
    await expect(page.locator('[data-gallery-lane-menu]')).toBeHidden();
  });

  test('in Fix on a phone the albums without a type have one heading', async ({ page }) => {
    await mount(page, { width: 390, height: 844, albums: DISCOGRAPHY });
    await page.getByRole('button', { name: 'Types', exact: true }).tap();
    await page.getByRole('button', { name: 'Fix unknown types' }).tap();
    await expect(page.getByRole('dialog')).toBeVisible();
    await expect(lane(page, 'unknown')).toBeVisible();
    await expect(page.getByRole('dialog').getByText('Unknown type', { exact: true })).toHaveCount(1);
  });

  test('on a phone a subsection is added, a swipe only scrolls, and albums go in by a held drag and by the menu', async ({ page }) => {
    const many = Array.from({ length: 30 }, (_, index) => ({ key: `Record ${index}`, type_key: 'studio', year: 1900 + index }));
    await mount(page, { width: 390, height: 844, albums: many });
    await open(page, 'Customize');
    const content = page.locator('#app-form-content');
    // The editor is the phone's bottom sheet, as wide as the screen, and nothing in it is wider.
    expect(await page.getByRole('dialog').evaluate((node) => { const box = node.getBoundingClientRect(); return [box.left, box.width]; })).toEqual([0, 390]);
    expect(await content.evaluate((node) => node.scrollWidth - node.clientWidth)).toBe(0);
    await page.getByRole('button', { name: 'Add a subsection to Studio & EP' }).tap();
    await expect(page.getByRole('textbox', { name: 'Subsection name' })).toBeFocused();
    await page.keyboard.type('First albums');
    await expect(lane(page, 'studio_ep/new-1')).toHaveAttribute('aria-label', 'First albums');
    await expect(page.getByRole('button', { name: 'Delete subsection First albums' })).toBeVisible();

    await content.evaluate((node) => { node.scrollTop = 0; });
    const [x, y] = await middle(card(page, 'Record 7'));
    await touch(page, 'touchStart', [[x, y]]);
    for (let step = 1; step <= 6; step += 1) await touch(page, 'touchMove', [[x, y - step * 25]]);
    await touch(page, 'touchEnd', []);
    await expect.poll(() => content.evaluate((node) => node.scrollTop)).toBeGreaterThan(20);
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(0);
    expect(await cards(lane(page, 'studio_ep/new-1'))).toEqual([]);

    await content.evaluate((node) => { node.scrollTop = 0; });
    const start = await middle(card(page, 'Record 3'));
    await touch(page, 'touchStart', [start]);
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(1);
    // Held at the bottom edge, the list scrolls down to the new subsection under the thirty albums.
    const edge = await content.evaluate((node) => node.getBoundingClientRect().bottom - 30);
    await touch(page, 'touchMove', [[start[0], edge]]);
    await expect.poll(() => content.evaluate((node) => node.scrollHeight - node.clientHeight - node.scrollTop)).toBeLessThan(2);
    await touch(page, 'touchMove', [await middle(lane(page, 'studio_ep/new-1'))]);
    await expect(lane(page, 'studio_ep/new-1')).toHaveAttribute('data-gallery-lane-over', '');
    await touch(page, 'touchEnd', []);
    expect(await cards(lane(page, 'studio_ep/new-1'))).toEqual(['Record 3']);

    await card(page, 'Record 1').scrollIntoViewIfNeeded();
    await card(page, 'Record 1').tap();
    await page.getByRole('menuitem', { name: 'First albums' }).tap();
    expect(await cards(lane(page, 'studio_ep/new-1'))).toEqual(['Record 1', 'Record 3']);
    await page.evaluate(() => { window.respond = () => ({ status: 200, body: { artist_sections: {
      artist_id: 7, revision: 3, sections: [{ id: 5, parent: 'studio_ep', name: 'First albums' }], albums: { 'mb:Record 1': 5, 'mb:Record 3': 5 } } } }); });
    await save(page).tap();
    await expect(page.getByRole('dialog')).toBeHidden();
    expect(await page.evaluate(() => window.requests)).toEqual([{ url: '/api/library/artist-sections', body: {
      artist_id: 7, revision: 2, sections: [{ id: 'new-1', parent: 'studio_ep', name: 'First albums' }],
      albums: { 'mb:Record 3': 'new-1', 'mb:Record 1': 'new-1' } } }]);
    expect((await headings(page)).some((heading) => heading.includes('First albums'))).toBe(true);
  });
});

test('the X and a press outside keep unsaved changes, and dropping them after a conflict shows the newest version', async ({ page }) => {
  await mount(page, { albums: DISCOGRAPHY, sections: EARLY });
  await open(page, 'Customize');
  await card(page, 'Second Light').click();
  await page.getByRole('menuitem', { name: 'Early years' }).click();
  await page.getByRole('button', { name: 'Close' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByText('You have unsaved changes.', { exact: false })).toBeVisible();
  await page.mouse.click(4, 400);
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(await cards(lane(page, 'studio_ep/1'))).toEqual(['First Light', 'Second Light']);

  await page.evaluate(() => { window.respond = () => ({ status: 409, body: { artist_sections: {
    artist_id: 7, revision: 3, sections: [{ id: 1, parent: 'studio_ep', name: 'Early days' }], albums: {} } } }); });
  await save(page).click();
  await page.getByRole('button', { name: 'Drop my changes' }).click();
  await expect(page.getByRole('textbox', { name: 'Subsection name' })).toHaveValue('Early days');
  expect(await cards(lane(page, 'studio_ep/1'))).toEqual([]);
  await expect(save(page)).toBeDisabled();
  // The pressed button is gone with the alert; the keyboard is still inside the dialog.
  expect(await page.evaluate(() => Boolean(document.activeElement.closest('[role="dialog"]')))).toBe(true);
});

test('an album moved into a long lane is shown and focused there, past the first page of cards', async ({ page }) => {
  const many = Array.from({ length: 60 }, (_, index) => ({ key: `Record ${index}`, type_key: 'studio', year: 1900 + index }));
  await mount(page, { albums: many, sections: { sections: EARLY.sections,
    albums: Object.fromEntries(many.slice(0, 55).map((album) => [`mb:${album.key}`, 1])) } });
  await open(page, 'Customize');
  await card(page, 'Record 59').click();
  await page.getByRole('menuitem', { name: 'Early years' }).click();
  await expect(card(page, 'Record 59')).toBeFocused();
  await expect(lane(page, 'studio_ep/1').locator('[data-gallery-lane-card]')).toHaveCount(49);
  await expect(lane(page, 'studio_ep/1').getByRole('button', { name: 'Show 7 more' })).toBeVisible();
});

test('in Fix every type is a full section, an empty one its heading alone, and a drop moves one card and nothing else', async ({ page }) => {
  const types = ['studio', 'ep', 'live', 'demo', 'compilation'];
  await mount(page, { albums: Array.from({ length: 300 }, (_, at) => (at % 2
    ? { key: `Chosen ${at}`, type_key: types[at % types.length], type_chosen: true, year: String(1900 + (at % 90)) }
    : { key: `Unknown ${at}`, type_key: 'unknown', year: String(1900 + (at % 90)) })) });
  await open(page, 'Fix unknown types');
  const box = (key) => lane(page, key).boundingBox();
  const [unknown, studio, single, boxset] = [await box('unknown'), await box('studio'), await box('single'), await box('boxset')];
  // Every section is as wide as the dialog, one under the other, whether it holds an album or not.
  expect(unknown.y).toBeLessThan(studio.y);
  expect(studio.width).toBe(unknown.width);
  expect([single.width, boxset.width, single.x, boxset.x]).toEqual([unknown.width, unknown.width, unknown.x, unknown.x]);
  expect(boxset.y).toBeGreaterThanOrEqual(single.y + single.height);
  await expect(lane(page, 'single')).toHaveText('Single');
  await expect(lane(page, 'unknown')).toContainText('150 albums');

  const name = (await cards(lane(page, 'unknown')))[0];
  await card(page, name).evaluate((node) => { window.dragged = node; });
  const drag = async (key) => {
    const from = await middle(card(page, name));
    await page.mouse.move(...from);
    await page.mouse.down();
    await page.mouse.move(from[0] + 10, from[1] + 10);
    await expect(page.locator('.gallery-lane-ghost')).toHaveCount(1);
    await lane(page, key).evaluate((node) => node.scrollIntoView({ block: 'center' }));
    await page.mouse.move(...await middle(lane(page, key)));
    await expect(lane(page, key)).toHaveAttribute('data-gallery-lane-over', '');
    await page.evaluate(() => {
      window.changes = { added: [], removed: [] };
      window.watch = new MutationObserver((records) => records.forEach((record) => {
        const list = (nodes) => [...nodes].filter((node) => node.nodeType === 1 && !node.matches('.gallery-lane-ghost'))
          .map((node) => node.dataset.galleryLaneCard || node.className);
        window.changes.added.push(...list(record.addedNodes));
        window.changes.removed.push(...list(record.removedNodes));
      }));
      window.watch.observe(document.querySelector('[data-gallery-lanes]'), { childList: true, subtree: true });
    });
    await page.mouse.up();
    return page.evaluate(() => { window.watch.disconnect(); return window.changes; });
  };
  await page.evaluate(() => { window.requests.length = 0; });
  const next = await drag('single');
  // The card itself, and the one album that takes its place on the first page of the long list it left.
  expect(next.removed).toEqual([name]);
  expect(next.added).toHaveLength(2);
  expect(next.added).toContain(name);
  expect(await cards(lane(page, 'single'))).toEqual([name]);
  expect(await card(page, name).evaluate((node) => node === window.dragged && node === document.activeElement)).toBe(true);
  await expect(lane(page, 'single')).toContainText('1 album');
  await expect(lane(page, 'unknown')).toContainText('149 albums');
  expect((await box('single')).width).toBe(unknown.width);
  const back = await drag('boxset');
  expect([back.removed, back.added]).toEqual([[name], [name]]);
  await expect(lane(page, 'single')).toHaveText('Single');
  expect(await page.evaluate(() => window.requests)).toEqual([]);
});

test('a Move menu longer than the screen scrolls inside itself and stays open', async ({ page }) => {
  await mount(page, { width: 900, height: 420, albums: DISCOGRAPHY });
  await page.getByRole('button', { name: 'Types', exact: true }).click();
  await page.getByRole('button', { name: 'Fix unknown types' }).click();
  await card(page, 'Odd Tape').click();
  const menu = page.locator('[data-gallery-lane-menu]');
  await expect(menu).toBeVisible();
  expect(await menu.evaluate((node) => node.scrollHeight > node.clientHeight && node.getBoundingClientRect().bottom <= window.innerHeight)).toBe(true);
  await menu.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(menu).toBeVisible();
  await page.getByRole('menuitem', { name: 'Other', exact: true }).click();
  expect(await cards(lane(page, 'other'))).toEqual(['Odd Tape']);
});

test('a lane of hundreds of albums mounts a page of cards at a time', async ({ page }) => {
  await mount(page, { albums: Array.from({ length: 300 }, (_, index) => ({ key: `Record ${index}`, type_key: 'studio', year: 1900 + index })) });
  await open(page, 'Customize');
  await expect(page.locator('[data-gallery-lane-card]')).toHaveCount(48);
  await page.getByRole('button', { name: 'Show 48 more' }).click();
  await expect(page.locator('[data-gallery-lane-card]')).toHaveCount(96);
  await expect(card(page, 'Record 48')).toBeFocused();
});
