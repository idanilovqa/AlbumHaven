const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// The MusicBrainz editor's list in Settings: its pages come by themselves through the shared virtualized list, and a
// row's review takes the list's place. MusicBrainz is never reached: every request that leaves the page fails.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app/static');
const TREE_ITEM = fs.readFileSync(path.join(root, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
const DRAFT = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/musicbrainz_contributions/release_draft.json'), 'utf8'));
const PAGE = 50;

async function mount(page) {
  await page.route('**/*', (route) => route.abort());
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width"></head>
    <body style="margin:0;background:#101a29;color:#e6eef6"><div id="app-form-modal" hidden></div><aside id="list"></aside>
    <main id="detail" style="height:520px;overflow:auto"></main><div class="utility-modal-footer" id="utility-modal-footer" hidden></div>
    <script id="navigation-tree-item-template" type="text/plain">${TREE_ITEM}</script></body></html>`);
  for (const file of ['css/button-component.css', 'css/gallery-main.css', 'css/utilities.css', 'css/runtime/utilities.css',
    'css/runtime/alert-components.css', 'css/runtime/compact-data-table.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate(({ draft, size }) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.state = { utility: { activeTab: 'contributions' } };
    window.AlbumHavenCapabilities = { allows: () => true };
    window.showToast = () => {};
    window.activeAppFormDialog = null;
    window.dialogs = 0;
    window.showAppFormDialog = async () => { window.dialogs += 1; return null; };
    window.getUtilityModalElements = () => ({ overlay: document.body, list: document.getElementById('list'), detail: document.getElementById('detail') });
    window.buildUtilitySectionHeading = (title) => `<h2>${title}</h2>`;
    let footer = null;
    window.mountUtilityPageFooter = (_tab, options) => {
      const host = document.getElementById('utility-modal-footer');
      footer?.();
      footer = window.EditorPage.mountFooter(host, options);
      host.hidden = false;
      return host;
    };
    window.unmountUtilityPageFooter = () => {
      const host = document.getElementById('utility-modal-footer');
      footer?.();
      footer = null;
      host.innerHTML = '';
      host.hidden = true;
    };
    const row = (id) => ({ id, kind: 'add_release', title: `Tide ${String(id).padStart(3, '0')}`, artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open' });
    window.requests = [];
    window.fetch = async (url, options = {}) => {
      window.requests.push(`${options.method || 'GET'} ${url}`);
      if (url.startsWith('/api/contributions?')) {
        const asked = new URL(url, 'https://app.invalid').searchParams;
        const after = Number(asked.get('after_id') || 0);
        const found = Array.from({ length: size * 3 }, (_, index) => row(index + 1))
          .filter((item) => item.title.toLowerCase().includes((asked.get('q') || '').toLowerCase()));
        const rest = found.filter((item) => item.id > after);
        const last = rest[size - 1];
        // Three pages; each answer takes a moment, as a server's does.
        await new Promise((resolve) => setTimeout(resolve, 60));
        return { ok: true, json: async () => ({ items: rest.slice(0, size),
          next: rest.length > size ? { title: `tide ${last.id}`, id: last.id } : null,
          counts: after ? null : { add_release: found.length }, most_counted: 1000 }) };
      }
      const id = Number(url.split('/')[3]);
      return { ok: true, json: async () => (options.method === 'PUT' ? { ...row(id), state: JSON.parse(options.body).state }
        : { ...row(id), chosen_fields: null, draft }) };
    };
    window.submitted = [];
    HTMLFormElement.prototype.submit = function record() { window.submitted.push(this.action); };
  }, { draft: DRAFT, size: PAGE });
  for (const file of ['button-component.js', 'editor-page.js', 'navigation-tree.js', 'runtime/gallery-main-components.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js',
    'runtime/in-page-tabs.js', 'runtime/problematic-files-virtual-list.js', 'runtime/musicbrainz-contributions.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(() => {
    document.addEventListener('click', (event) => { handleContributionEvent(event); });
    return loadUtilityContributions();
  });
}

const pages = (page) => page.evaluate(() => window.requests.filter((request) => request.startsWith('GET /api/contributions?')));
const shownRows = (page) => page.evaluate(() => contributions.items.length);

test('scrolling to the end of the list reads exactly one next page and appends it, with no button', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mount(page);
  const detail = page.locator('#detail');
  await expect(detail.getByText('Tide 001')).toBeVisible();
  await expect(detail.getByRole('button', { name: 'Show more' })).toHaveCount(0);
  expect(await detail.evaluate((node) => node.querySelectorAll('[data-contributions-more]').length)).toBe(0);
  expect(await pages(page)).toHaveLength(1);
  expect(await shownRows(page)).toBe(PAGE);
  // Only the rows near the screen are mounted.
  expect(await detail.locator('#contributions .compact-data-table-body > *').count()).toBeLessThan(PAGE);

  await detail.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect.poll(() => shownRows(page)).toBe(PAGE * 2);
  expect(await pages(page)).toEqual(['GET /api/contributions?view=open', `GET /api/contributions?view=open&after_title=tide+${PAGE}&after_id=${PAGE}`]);
  // The page that arrived asks for no further one until the list is scrolled to its new end.
  await page.waitForTimeout(300);
  expect(await pages(page)).toHaveLength(2);

  await detail.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect.poll(() => shownRows(page)).toBe(PAGE * 3);
  await detail.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect(detail.getByText(`Tide ${PAGE * 3}`)).toBeVisible();
  await page.waitForTimeout(300);
  expect(await pages(page)).toHaveLength(3);
  await expect(detail.getByRole('button', { name: 'Show more' })).toHaveCount(0);
  await expect(detail.getByText('Loading…')).toHaveCount(0);
});

test('a search narrows the rows and the counts, and its further pages carry it', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mount(page);
  const detail = page.locator('#detail');
  const search = (text) => page.evaluate((typed) => { state.utility.contributionsSearchQuery = typed; return searchContributions(); }, text);
  await search('TIDE 01');
  await expect(detail.getByText('Tide 010')).toBeVisible();
  await expect(detail.getByText('Tide 001')).toHaveCount(0);
  expect(await shownRows(page)).toBe(10);

  await search('tide');
  expect(await shownRows(page)).toBe(PAGE);
  await detail.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect.poll(() => shownRows(page)).toBe(PAGE * 2);
  expect((await pages(page)).slice(1)).toEqual(['GET /api/contributions?view=open&q=TIDE+01', 'GET /api/contributions?view=open&q=tide',
    `GET /api/contributions?view=open&q=tide&after_title=tide+${PAGE}&after_id=${PAGE}`]);

  await search('zzzz');
  await expect(detail.getByText('Nothing here matches the search.')).toBeVisible();
});

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 760 }]) {
  test(`a row's review takes the list's place and Back returns to the same place at ${viewport.width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport);
    await mount(page);
    const detail = page.locator('#detail');
    const footer = page.locator('#utility-modal-footer');
    await detail.evaluate((node) => { node.scrollTop = 100; });
    const left = await detail.evaluate((node) => node.scrollTop);
    const row = detail.locator('#contributions .compact-data-table-body > *').filter({ hasText: 'Tide 004' });
    await row.getByRole('button', { name: 'Add to MusicBrainz' }).click();

    await expect(detail.getByRole('button', { name: 'Back to MusicBrainz editor' })).toBeVisible();
    await expect(detail.getByRole('heading', { name: 'Add to MusicBrainz' })).toBeVisible();
    await expect(detail.getByText('Missing album • Tide 004 • Lantern Choir')).toBeVisible();
    await expect(detail.getByRole('switch', { name: 'Title' })).toBeChecked();
    await expect(detail.locator('#contributions')).toHaveCount(0);
    // No second window; the actions stand in the Settings footer, the solid one last.
    expect(await page.evaluate(() => window.dialogs)).toBe(0);
    await expect(page.locator('#app-form-modal')).toBeHidden();
    const actions = footer.getByRole('button');
    await expect(actions).toHaveText(['Back', 'Add to MusicBrainz']);
    await expect(actions.last()).toHaveClass(/ui-button--primary/);
    await expect(actions.last()).toBeEnabled();
    expect(await detail.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await testInfo.attach(`review-in-place-${viewport.width}.png`, { body: await page.screenshot(), contentType: 'image/png' });

    await detail.getByRole('switch', { name: 'Title' }).click();
    await expect(actions.last()).toBeDisabled();
    await detail.getByRole('switch', { name: 'Title' }).click();
    await actions.last().click();
    expect(await page.evaluate(() => window.submitted)).toEqual(['https://musicbrainz.org/release/add']);
    await expect(footer.getByRole('button')).toHaveText(['Not yet', 'I submitted it']);
    await footer.getByRole('button', { name: 'Not yet' }).click();

    await expect(footer).toBeHidden();
    await expect(detail.getByText('Tide 004')).toBeVisible();
    expect(await detail.evaluate((node) => node.scrollTop)).toBe(left);
    expect(await pages(page)).toHaveLength(1);

    // The back arrow does the same from a review that was only looked at.
    await detail.locator('#contributions .compact-data-table-body > *').filter({ hasText: 'Tide 004' }).getByRole('button').first().click();
    await detail.getByRole('button', { name: 'Back to MusicBrainz editor' }).click();
    await expect(detail.getByText('Tide 004')).toBeVisible();
    expect(await detail.evaluate((node) => node.scrollTop)).toBe(left);
    expect(await page.evaluate(() => window.dialogs)).toBe(0);
  });
}
