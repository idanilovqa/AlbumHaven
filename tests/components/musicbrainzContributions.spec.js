const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountProblematicFiles } = require('./support/problematicFilesPage.cjs');

// The MusicBrainz editor in the real Settings window: its list, and a row's review in the list's place. MusicBrainz
// is never reached: form.submit is recorded, and every request that leaves the page is aborted.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app/static');
const fixture = (name) => JSON.parse(fs.readFileSync(path.join(root, `tests/fixtures/musicbrainz_contributions/${name}.json`), 'utf8'));
const DRAFT = fixture('release_draft');
const SERIES_DRAFT = fixture('series_draft');
const RELATIONSHIP = { id: '90:82', kind: 'artist_relationship', title: 'Tidewater', artist: '', chosen_fields: null, draft: fixture('relationship_draft') };
const ITEM = { id: 4, kind: 'add_release', title: 'Quiet Tide', artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open', year: 1994, chosen_fields: null };
const SIZES = [{ width: 1280, height: 800 }, { width: 390, height: 760 }];
// What the page loads and the shared mount does not, in the page's order.
const STYLES = ['css/runtime/compact-data-table.css', 'css/dialog-component.css', 'css/app-chrome.css', 'css/gallery-main.css', 'css/mobile-layout.css', 'css/appearance-backgrounds.css'];

function installServer({ items }) {
  window.AlbumHavenCapabilities = { allows: () => true, allowsUtilityTab: () => true };
  window.requests = [];
  window.submitted = [];
  window.fetch = async (url, options = {}) => {
    const address = new URL(url, 'https://app.invalid');
    if (!address.pathname.startsWith('/api/contributions')) return { ok: false, status: 404, json: async () => ({}) };
    const body = options.body ? JSON.parse(options.body) : null;
    window.requests.push([options.method || 'GET', address.pathname, body]);
    if (address.pathname === '/api/contributions') {
      const view = address.searchParams.get('view');
      const kinds = address.searchParams.get('kind')?.split(',');
      const listed = items.filter((item) => !kinds || kinds.includes(item.kind));
      const counts = {};
      for (const item of items) counts[item.kind] = (counts[item.kind] || 0) + 1;
      return { ok: true, status: 200, json: async () => ({ items: view === 'open' ? listed : [{ ...items[0], title: `${view} album`, view }], next: null, counts, most_counted: 1000 }) };
    }
    const named = address.pathname.replace('/relationships/', '/').split('/')[3];
    const item = items.find(({ id }) => String(id) === decodeURIComponent(named));
    return { ok: true, status: 200, json: async () => (options.method === 'PUT' ? { ...item, draft: undefined, state: body.state, view: body.state === 'submitted' ? 'submitted' : 'open' } : item) };
  };
  HTMLFormElement.prototype.submit = function record() {
    window.submitted.push({ action: this.action, method: this.method, target: this.target, rel: this.rel, active: navigator.userActivation.isActive, fields: [...new FormData(this)] });
  };
}

async function mount(page, items, viewport = SIZES[0]) {
  const errors = await mountProblematicFiles(page, installServer, { items });
  // The page's own click handler (handleGalleryMainClick) hands the editor its clicks.
  await page.evaluate(() => document.addEventListener('click', (event) => { handleContributionEvent(event); }));
  await page.setViewportSize(viewport);
  for (const file of STYLES) await page.addStyleTag({ path: path.join(staticRoot, file) });
  if (!await page.evaluate(() => Boolean(window.EditorPage))) await page.addScriptTag({ path: path.join(staticRoot, 'js/editor-page.js') });
  await page.evaluate((phone) => {
    if (phone) {
      // As the app hosts it on a phone: a page inside the outlet, which scrolls.
      const surface = document.createElement('main');
      surface.id = 'shell-main-surface';
      surface.className = 'shell-main-surface';
      surface.style.cssText = 'display:flex;flex-direction:column;height:100vh';
      surface.innerHTML = `<header class="gallery-bar mobile-page-header" id="mobile-page-header" data-gallery-bar hidden>
          <button class="action-button action-button--bare mobile-bar-action" type="button" id="mobile-settings-button" aria-label="Settings sections" hidden></button>
          <button class="action-button action-button--bare mobile-bar-action page-gallery-bar__back" type="button" id="mobile-back-button" data-mobile-back="1" aria-label="Back" hidden></button>
          <div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title"></h1><p class="gallery-bar__summary" id="mobile-page-summary"></p></div>
          <div class="gallery-bar__actions" id="mobile-settings-actions" hidden></div></header>
        <div class="mobile-page-outlet" id="mobile-page-outlet" hidden></div><button id="mobile-library-button" hidden></button>`;
      document.body.prepend(surface);
      // The library history owner numbers entries, so a step back is known to be one.
      let position = 0;
      history.replaceState({ albumHavenNavigationPosition: position }, '');
      window.AlbumHavenSettingsNavigation = { instance: { pushLibraryHistory(url, snapshot) {
        position = (history.state?.albumHavenNavigationPosition ?? position) + 1;
        history.pushState({ ...snapshot, albumHavenNavigationPosition: position }, '', url);
      } } };
      closeArtistsDrawer = () => false;
      window.addEventListener('popstate', () => handleMobilePagePopState());
      document.addEventListener('click', (event) => { if (event.target.closest('[data-mobile-back]')) navigateMobileBack(); });
    }
    state.utility.activeTab = 'contributions';
    if (phone) presentMobileUtilityPage();
    renderUtilityModalContent();
    return loadUtilityContributions();
  }, viewport.width < 768);
  return { errors, detail: page.locator('#utility-problematic-detail'), footer: page.locator('#utility-modal-footer') };
}

const picture = async (page, testInfo, name) => testInfo.attach(name, { body: await page.screenshot(), contentType: 'image/png' });
const fits = async (locator) => expect(await locator.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);

for (const viewport of SIZES) {
  test(`the list names each problem in a red label with a short button at ${viewport.width}px`, async ({ page }, testInfo) => {
    const { detail, footer, errors } = await mount(page, [{ ...ITEM, draft: DRAFT }, { ...ITEM, id: 5, kind: 'series_albums', title: 'The Harbour List', artist: '', draft: SERIES_DRAFT }], viewport);
    await expect(detail.getByText('Quiet Tide')).toBeVisible();
    await expect(detail.locator('.alert-label--error').filter({ hasText: 'Album missing' })).toBeVisible();
    await expect(detail.getByRole('button', { name: 'Add to MusicBrainz' })).toHaveText(['Add', 'Add']);
    await expect(footer).toBeHidden();
    await fits(detail);
    await picture(page, testInfo, `list-${viewport.width}`);
    expect(errors).toEqual([]);
  });

  test(`the review shows what would be sent, opens the form from the click and takes the user's word at ${viewport.width}px`, async ({ page }, testInfo) => {
    const { detail, footer, errors } = await mount(page, [{ ...ITEM, draft: DRAFT }], viewport);
    await detail.getByRole('button', { name: 'Add to MusicBrainz' }).click();
    // One header with one way back: the review's own on a PC, the page's on a phone.
    const phone = viewport.width < 768;
    await expect(page.locator('.gallery-bar__title:visible')).toHaveText(['Quiet Tide']);
    await expect(page.locator('.gallery-bar__summary:visible')).toHaveText(['Lantern Choir \u00b7 1994']);
    await expect(page.locator('.page-gallery-bar__back:visible')).toHaveCount(1);
    await expect(page.locator(phone ? '#mobile-back-button' : '[data-contribution-back]')).toBeVisible();
    await expect(page.locator('#utility-modal-close')).toBeVisible({ visible: !phone });
    await expect(detail.locator('.alert-label--error')).toHaveText(['Album missing']);
    await expect(detail.getByRole('textbox', { name: 'Title', exact: true })).toHaveValue('Quiet Tide');
    await expect(detail.getByRole('textbox', { name: 'Album type', exact: true })).toHaveValue('Album');
    await expect(detail.getByText('Only one web page says this.', { exact: false })).toHaveCount(1);
    await expect(detail.locator('#contribution-tracks-1')).toContainText('Ebb');
    await expect(detail.getByRole('textbox', { name: 'Edit note' })).toHaveValue(/^Sources:\nhttps:\/\/www\.discogs\.com\/release\/4501/);
    await expect(detail.getByRole('link', { name: 'https://www.discogs.com/release/4501' })).toBeVisible();
    // The one X is the Settings window's own; no other window opens.
    await expect(detail.locator('[data-close-utility-modal]')).toHaveCount(0);
    await fits(detail);
    await picture(page, testInfo, `review-${viewport.width}`);
    await detail.getByRole('textbox', { name: 'Edit note' }).scrollIntoViewIfNeeded();
    await picture(page, testInfo, `review-end-${viewport.width}`);

    const actions = footer.getByRole('button');
    await expect(actions).toHaveText(['Back', 'Add to MusicBrainz']);
    const title = detail.getByRole('switch', { name: 'Title', exact: true });
    await title.click();
    await expect(actions.last()).toBeDisabled();
    await title.click();
    await detail.getByRole('switch', { name: 'Barcode' }).click();
    await detail.getByRole('textbox', { name: 'Edit note' }).fill('From the booklet.');
    expect(await page.evaluate(() => window.submitted.length)).toBe(0);
    await actions.last().click();
    const [form] = await page.evaluate(() => window.submitted);
    expect([form.action, form.method, form.target, form.rel, form.active]).toEqual(['https://musicbrainz.org/release/add', 'post', '_blank', 'noopener noreferrer', true]);
    const sent = new Map(form.fields);
    expect(sent.get('mediums.1.track.0.name')).toBe('Slack');
    expect(sent.get('edit_note')).toBe('From the booklet.');
    expect(sent.has('barcode')).toBe(false);

    await expect(actions).toHaveText(['Not yet', 'I submitted it']);
    await detail.getByRole('button', { name: 'Open the page again' }).click();
    expect(await page.evaluate(() => window.submitted.length)).toBe(2);
    await actions.last().click();
    await expect.poll(() => page.evaluate(() => window.requests.map(([method, , body]) => [method, body?.state || ''])))
      .toEqual([['GET', ''], ['GET', ''], ['PUT', 'opened'], ['PUT', 'submitted']]);
    expect(await page.evaluate(() => window.requests[2][2].fields.includes('barcode'))).toBe(false);
    await expect(footer).toBeHidden();
    if (phone) await expect(page.locator('#mobile-page-title')).toHaveText('MusicBrainz editor');
    else await expect(detail.getByRole('heading', { name: 'MusicBrainz editor' })).toBeVisible();
    expect(errors).toEqual([]);
  });

  test(`the albums a series lacks are shown one by one and open on its own page at ${viewport.width}px`, async ({ page }, testInfo) => {
    const { detail, footer } = await mount(page, [{ ...ITEM, kind: 'series_albums', title: 'The Harbour List', artist: '', draft: SERIES_DRAFT }], viewport);
    await detail.locator('[data-contribution-review]').click();
    // The review's own header on a PC, the page's on a phone.
    await expect(page.locator('.gallery-bar__title:visible')).toHaveText(['The Harbour List']);
    await expect(detail.getByRole('switch', { name: 'Quiet Tide' })).toBeChecked();
    await expect(detail.getByRole('textbox', { name: 'Quiet Tide' })).toHaveValue('Lantern Choir \u2022 Number 18');
    // Only one page lists this one.
    await expect(detail.getByRole('switch', { name: 'Slack Water' })).not.toBeChecked();
    await fits(detail);
    await picture(page, testInfo, `series-review-${viewport.width}`);
    await footer.getByRole('button').last().click();
    const [form] = await page.evaluate(() => window.submitted);
    expect([form.action, form.method, form.active]).toEqual(['https://musicbrainz.org/series/55555555-5555-4555-8555-555555555555/edit', 'get', true]);
    expect(form.fields.map(([name]) => name)).toEqual(['rels.0.type', 'rels.0.target', 'rels.0.attributes.0.type', 'rels.0.attributes.0.text_value', 'edit-series.edit_note']);
    await expect(detail.getByText('MusicBrainz is open in a new tab')).toBeVisible();
    await expect(footer.getByRole('button')).toHaveText(['Not yet', 'I submitted it']);
  });
}

for (const viewport of [SIZES[0], { width: 375, height: 760 }]) {
  test(`a missing relationship is prepared from its own entry and adds the member on the band's page at ${viewport.width}px`, async ({ page }, testInfo) => {
    const { detail, footer, errors } = await mount(page, [RELATIONSHIP], viewport);
    await page.evaluate(() => {
      const artist = (name, digit, discogs) => ({ name, musicbrainz_url: `https://musicbrainz.org/artist/${digit.repeat(8)}-${digit.repeat(4)}-4${digit.repeat(3)}-8${digit.repeat(3)}-${digit.repeat(12)}`,
        discogs_url: `https://www.discogs.com/artist/${discogs}` });
      getUtilityModalElements().detail.innerHTML = buildMissingRelationshipProblemDetail({ key: 'missing-relationship::90:82', entity_kind: 'musicbrainz_relationship',
        problem_reasons: ['MBID: Missing relationship'], relationship: { band: artist('Tidewater', '8', 90), member: artist('Ada Birk', '9', 82), former: true } });
    });
    await expect(detail.getByText('Discogs lists Ada Birk as a former member of Tidewater.', { exact: false })).toBeVisible();
    await expect(detail.locator('.utility-detected-actions button')).toHaveText(['Add to MusicBrainz']);
    await fits(detail);
    await picture(page, testInfo, `relationship-entry-${viewport.width}`);

    await detail.getByRole('button', { name: 'Add to MusicBrainz' }).click();
    await expect(page.locator('.gallery-bar__title:visible')).toHaveText(['Tidewater']);
    await expect(detail.locator('.alert-label--error')).toHaveText(['MBID: Missing relationship']);
    await expect(detail.getByRole('textbox', { name: 'Former member', exact: true })).toHaveValue('Ada Birk');
    await expect(detail.getByRole('textbox', { name: 'Edit note' })).toHaveValue('Sources:\nhttps://www.discogs.com/artist/90\nhttps://www.discogs.com/artist/82');
    await fits(detail);
    await picture(page, testInfo, `relationship-review-${viewport.width}`);
    const actions = footer.getByRole('button');
    await expect(actions).toHaveText(['Back', 'Add to MusicBrainz']);
    await actions.last().click();
    const [form] = await page.evaluate(() => window.submitted);
    expect([form.action, form.method, form.target, form.active]).toEqual(['https://musicbrainz.org/artist/88888888-8888-4888-8888-888888888888/edit', 'get', '_blank', true]);
    expect(form.fields.map(([name]) => name)).toEqual(['rels.0.type', 'rels.0.target', 'rels.0.backward', 'rels.0.ended', 'edit-artist.edit_note']);
    await expect(detail.getByText('MusicBrainz is open in a new tab')).toBeVisible();
    await expect(actions).toHaveText(['Done']);
    await actions.click();
    await expect(footer).toBeHidden();
    expect(await page.evaluate(() => window.requests.filter(([method]) => method !== 'GET'))).toEqual([]);
    expect(errors).toEqual([]);
  });
}

test('on a phone the page\'s arrow and the phone\'s own Back lead from a review to the list, and only then out of Settings', async ({ page }, testInfo) => {
  const { detail, footer, errors } = await mount(page, [{ ...ITEM, draft: DRAFT }], SIZES[1]);
  const title = page.locator('#mobile-page-title');
  const add = detail.getByRole('button', { name: 'Add to MusicBrainz' });
  await expect(title).toHaveText('MusicBrainz editor');
  await expect(detail.getByRole('heading', { name: 'MusicBrainz editor' })).toBeHidden();
  const leave = [() => page.locator('#mobile-back-button').click(), () => page.evaluate(() => history.back()),
    () => footer.getByRole('button', { name: 'Back' }).click()];
  for (const back of leave) {
    await add.click();
    await expect(title).toHaveText('Quiet Tide');
    await expect(page.locator('.page-gallery-bar__back:visible')).toHaveCount(1);
    await back();
    await expect(title).toHaveText('MusicBrainz editor');
    await expect(add).toBeVisible();
    await expect(footer).toBeHidden();
    await expect(page.locator('#utility-modal')).toBeVisible();
  }
  await page.evaluate(() => history.forward());
  await expect(title).toHaveText('Quiet Tide');
  await expect(detail.getByRole('textbox', { name: 'Title', exact: true })).toHaveValue('Quiet Tide');
  await picture(page, testInfo, 'review-phone-header');
  expect(errors).toEqual([]);
});

test('the search box\'s filter button narrows the list to the chosen kinds, none chosen at first', async ({ page }, testInfo) => {
  const { detail } = await mount(page, [{ ...ITEM, draft: DRAFT }, { ...ITEM, id: 5, kind: 'series_albums', title: 'The Harbour List', artist: '', draft: SERIES_DRAFT }]);
  await expect(detail.getByText('The Harbour List')).toBeVisible();
  const filter = page.locator('#utility-problem-filter-button');
  await expect(filter).toHaveAttribute('title', 'Filter by kind of problem');
  await filter.click();
  const choices = page.locator('#utility-problem-filter-menu');
  await expect(choices.getByText('Album missing')).toBeVisible();
  await expect(choices.getByText('Series not full')).toBeVisible();
  await expect(choices.locator('[aria-selected="true"], [aria-checked="true"]')).toHaveCount(0);
  await picture(page, testInfo, 'list-filter-1280');
  await choices.getByText('Album missing').click();
  await expect(detail.getByText('The Harbour List')).toHaveCount(0);
  await expect(detail.getByText('Quiet Tide')).toBeVisible();
});

test('the list keeps its rows when its own tab is pressed again, and loads a tab chosen by key', async ({ page }) => {
  const { detail } = await mount(page, [{ ...ITEM, draft: DRAFT }]);
  await expect(detail.getByText('Quiet Tide')).toBeVisible();
  await detail.getByRole('tab', { name: 'To do' }).click();
  await expect(detail.getByText('Quiet Tide')).toBeVisible();
  await page.keyboard.press('ArrowRight');
  await expect(detail.getByText('submitted album')).toBeVisible();
  await expect(detail.getByRole('tab', { name: 'Submitted' })).toBeFocused();
  await expect(detail.getByRole('button', { name: 'Not submitted' })).toBeVisible();
});
