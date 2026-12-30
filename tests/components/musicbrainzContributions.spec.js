const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// The review of a prepared MusicBrainz edit in the shared dialog. MusicBrainz itself is never reached: form.submit
// is recorded, and every request that leaves the page fails the test.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app/static');
const button = (label, className, id, hidden) => `<button type="button" class="ui-button action-button ui-button--bare ${className}" id="${id}" aria-label="${label}"${hidden ? ' hidden' : ''}>`;
const MODAL = fs.readFileSync(path.join(root, 'music_app/templates/partials/app-form-modal.html'), 'utf8')
  .replace(/\{% call action_button\('([^']+)', class_name='([^']+)', id='([^']+)'[^%]*?(hidden=true)?\) %\}/g, (_all, ...args) => button(...args))
  .replace(/\{% endcall %\}/g, '</button>').replace(/\{%[\s\S]*?%\}/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
const TREE_ITEM = fs.readFileSync(path.join(root, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
const DRAFT = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/musicbrainz_contributions/release_draft.json'), 'utf8'));
const ITEM = { id: 4, kind: 'add_release', title: 'Quiet Tide', artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open', chosen_fields: null, draft: DRAFT };

async function mount(page) {
  await page.route('**/*', (route) => route.abort());
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body style="margin:0;background:#101a29;color:#e6eef6">${MODAL}<button type="button" id="open">Open</button><aside id="list"></aside><main id="detail"></main><script id="navigation-tree-item-template" type="text/plain">${TREE_ITEM}</script></body></html>`);
  for (const file of ['css/button-component.css', 'css/gallery-main.css', 'css/utilities.css', 'css/runtime/utilities.css', 'css/dialog-component.css', 'css/runtime/alert-components.css', 'css/runtime/compact-data-table.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate((item) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.state = { utility: { activeTab: '' } };
    window.AlbumHavenCapabilities = { allows: () => true };
    window.toasts = [];
    window.showToast = (message) => window.toasts.push(message);
    window.requests = [];
    window.getUtilityModalElements = () => ({ overlay: document.body, list: document.getElementById('list'), detail: document.getElementById('detail') });
    window.buildUtilitySectionHeading = (title) => `<h2>${title}</h2>`;
    window.fetch = async (url, options = {}) => {
      window.requests.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : null]);
      if (url.startsWith('/api/contributions?')) {
        const view = new URL(url, 'https://app.invalid').searchParams.get('view');
        return { ok: true, json: async () => ({ items: [{ ...item, title: `${view} album`, view }], next: null, counts: { add_release: 1 }, most_counted: 1000 }) };
      }
      return { ok: true, json: async () => (options.method === 'PUT' ? { ...item, state: JSON.parse(options.body).state } : item) };
    };
    window.submitted = [];
    HTMLFormElement.prototype.submit = function record() {
      window.submitted.push({ action: this.action, method: this.method, target: this.target, rel: this.rel, active: navigator.userActivation.isActive, fields: [...new FormData(this)] });
    };
  }, ITEM);
  for (const file of ['button-component.js', 'navigation-tree.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js', 'runtime/in-page-tabs.js', 'runtime/browser-dialog-helpers.js', 'runtime/musicbrainz-contributions.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(() => document.getElementById('open').addEventListener('click', () => { void reviewContribution(4); }));
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 760 }]) {
  test(`the review shows what would be sent, opens the form from the click and takes the user's word at ${viewport.width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport);
    await mount(page);
    await page.getByRole('button', { name: 'Open', exact: true }).click();
    const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
    await expect(dialog.getByText('5012345678900')).toBeVisible();
    await expect(dialog.getByText('Only one web page says this.', { exact: false })).toHaveCount(1);
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    expect(await dialog.locator('#app-form-content').evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await testInfo.attach('review', { body: await page.screenshot(), contentType: 'image/png' });
    const barcode = dialog.getByRole('switch', { name: 'Barcode' });
    await expect(barcode).toBeChecked();
    await barcode.click();
    await expect(barcode).not.toBeChecked();
    expect(await page.evaluate(() => window.submitted.length)).toBe(0);
    await dialog.getByRole('button', { name: 'Open in MusicBrainz' }).click();
    const [form] = await page.evaluate(() => window.submitted);
    expect([form.action, form.method, form.target, form.rel, form.active]).toEqual(['https://musicbrainz.org/release/add', 'post', '_blank', 'noopener noreferrer', true]);
    const names = form.fields.map(([name]) => name);
    expect(names).toContain('mediums.1.track.0.name');
    expect(names).not.toContain('barcode');
    await expect(dialog.getByRole('button', { name: 'I submitted it' })).toBeVisible();
    await dialog.getByRole('button', { name: 'I submitted it' }).click();
    await expect.poll(() => page.evaluate(() => window.requests.map(([method, , body]) => [method, body?.state || '']))).toEqual([['GET', ''], ['PUT', 'opened'], ['PUT', 'submitted']]);
    expect(await page.evaluate(() => window.requests[1][2].fields.includes('barcode'))).toBe(false);
  });
}

test('a dialog acts on its own item alone, and an unfinished one can be kept for later', async ({ page }) => {
  await mount(page);
  const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
  // The first item is followed and left; the second one's page is the one that opens again.
  await page.getByRole('button', { name: 'Open', exact: true }).click();
  await dialog.getByRole('button', { name: 'Open in MusicBrainz' }).click();
  await dialog.getByRole('button', { name: 'Not yet' }).click();
  await expect(page.locator('#app-form-modal')).toBeHidden();
  await page.getByRole('button', { name: 'Open', exact: true }).click();
  await dialog.getByRole('switch', { name: 'Title' }).click();
  await expect(dialog.getByRole('switch', { name: 'Title' })).not.toBeChecked();
  await expect(dialog.getByRole('button', { name: 'Open in MusicBrainz' })).toBeDisabled();
  await dialog.getByRole('button', { name: 'Save for later' }).click();
  await expect.poll(() => page.evaluate(() => window.requests.at(-1)[2]?.state)).toBe('prepared');
  await expect(page.locator('#app-form-modal')).toBeHidden();
  await page.getByRole('button', { name: 'Open', exact: true }).click();
  await dialog.getByRole('button', { name: 'Open in MusicBrainz' }).click();
  await page.evaluate(() => { window.submitted.length = 0; });
  await dialog.getByRole('button', { name: 'Open the page again' }).click();
  expect(await page.evaluate(() => window.submitted.length)).toBe(1);
});

test('the list keeps its rows when its own tab is pressed again, and loads a tab chosen by key', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => { window.state.utility.activeTab = 'contributions'; return loadUtilityContributions(); });
  const list = page.locator('#detail');
  await expect(list.getByText('open album')).toBeVisible();
  await list.getByRole('tab', { name: 'To do' }).click();
  await expect(list.getByText('open album')).toBeVisible();
  await page.keyboard.press('ArrowRight');
  await expect(list.getByText('submitted album')).toBeVisible();
  await expect(list.getByRole('tab', { name: 'Submitted' })).toBeFocused();
  await expect(list.getByRole('button', { name: 'Not submitted' })).toBeVisible();
});
