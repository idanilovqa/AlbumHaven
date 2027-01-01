const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { expandTemplate } = require('./templateSource.js');
const { applyFixtureAppearance } = require('./appearanceFixture.js');

// Server settings, Languages not translated: the page's own section, with its own search field, list and pills.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app', 'static');
const template = name => fs.readFileSync(path.join(root, 'music_app/templates', name), 'utf8').replace(/\r\n/g, '\n');
const LANGUAGES = [['rus', 'Russian'], ['ukr', 'Ukrainian'], ['bel', 'Belarusian'], ['bul', 'Bulgarian'], ['srp', 'Serbian'],
  ['jpn', 'Japanese'], ['zho', 'Chinese'], ['kor', 'Korean'], ['ell', 'Greek'], ['ara', 'Arabic'], ['heb', 'Hebrew'], ['tha', 'Thai'],
  ['deu', 'German'], ['fra', 'French'], ['spa', 'Spanish'], ['ita', 'Italian'], ['por', 'Portuguese'], ['nld', 'Dutch'],
  ['pol', 'Polish'], ['swe', 'Swedish'], ['nor', 'Norwegian'], ['dan', 'Danish']].map(([code, name]) => ({ code, name }));
const DARK = { palette_id: null, panel_index: 0 };
const LIGHT = { palette_id: 'paper', panel_index: 0 };

// The search_input macro's body as this page calls it.
function searchField(call) {
  const argument = name => call.match(new RegExp(`${name}='([^']*)'`))?.[1] || '';
  const values = { input_id: call.match(/search_input\('([^']+)'/)[1], name: argument('name'), value: '', placeholder: argument('placeholder'),
    label: argument('label'), button_label: argument('button_label'), button_type: argument('button_type'), choices_id: argument('choices_id'),
    'suggestions_id or choices_id': argument('choices_id') };
  return template('partials/search-input.html').match(/\{% macro search_input\([^\n]*-%\}\n([\s\S]*?)\{%- endmacro %\}/)[1]
    .replace(/\{% if suggestions_id %\}<div[^\n]*\n/, '')
    .replace(/\{% if caller is defined %\}[\s\S]*?\{% endif %\}/, '')
    .replace(/\{% (?:if [^%]*|endif) %\}/g, '')
    .replace(/\{\{ ([^}]+) \}\}/g, (_all, name) => values[name]);
}

function sectionMarkup() {
  const [section] = template('admin-server.html').match(/<section class="[^"]*" data-title-languages [\s\S]*?<\/section>/);
  return section
    .replace(/\{\{ ui_section_heading\('([^']+)', '([^']+)'\) \}\}/, '<h2 class="utility-section-heading" id="$2"><span class="utility-detail-section-title">$1</span></h2>')
    .replace(/\{\{ on_page_alert\([^\n]*\) \}\}/, '<div class="on-page-alert on-page-alert--error" role="alert" data-title-languages-error hidden><div class="on-page-alert__content"><p class="on-page-alert__message"></p></div></div>')
    .replace(/\{\{ (search_input\([^\n]*\)) \}\}/, (_all, call) => searchField(call));
}

async function mount(page, { width = 1280, excluded = [], preferences = DARK, host = 'admin-server.html' } = {}) {
  await page.setViewportSize({ width, height: 800 });
  // The page opened by itself, or inside the library's document, each with that document's own stylesheets.
  const styles = [...expandTemplate(host).matchAll(/(?:href="\/static\/|filename=')(css\/[^"'?{]+\.css)/g)].map(match => match[1]);
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body>
    <main class="settings-host settings-shell"><div class="settings-outlet shell-main-surface"><section class="albums-scroll settings-main account-main server-settings-main">
    <div class="server-preview-settings">${sectionMarkup()}</div></section></div></main></body></html>`);
  for (const file of new Set(styles)) await page.addStyleTag({ path: path.join(staticRoot, file) });
  await applyFixtureAppearance(page, preferences);
  for (const file of ['button-component.js', 'runtime/trigger-anchor.js', 'runtime/search-input.js', 'admin-server.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(({ languages, left }) => {
    window.saved = [];
    window.failNext = false;
    let current = left;
    const answer = (body, ok = true) => ({ ok, status: ok ? 200 : 503, json: async () => body });
    const request = async (url, options = {}) => {
      if (url === '/admin/server/title-translations') return answer({ languages, excluded: current });
      if (url !== '/admin/server/title-translations/languages') return answer({ revision: 1, mode: 'album_folders' });
      if (window.failNext) {
        window.failNext = false;
        return answer({ detail: 'The languages could not be saved.' }, false);
      }
      await new Promise(resolve => setTimeout(resolve, 40));
      current = JSON.parse(options.body).excluded;
      window.saved.push(current);
      return answer({ languages, excluded: current });
    };
    // The page's other settings: elements of their own, out of sight.
    const form = { dataset: { csrfToken: 'csrf' }, addEventListener() {}, querySelector: () => document.createElement('input'),
      querySelectorAll: () => [document.createElement('input'), document.createElement('input')] };
    window.AlbumHavenMountAdminServer({ querySelector: selector => (selector === '[data-admin-server]' ? form
      : selector === '[data-title-languages]' ? document.querySelector(selector) : null) }, { request, confirm: async () => false });
  }, { languages: LANGUAGES, left: excluded });
  await expect(page.getByRole('combobox', { name: 'Add a language' })).toBeEnabled();
}

const pills = page => page.locator('[data-title-languages-chosen] .ui-metadata-pill');
const saved = page => page.evaluate(() => window.saved);

for (const [name, options] of [
  ['a PC in the dark theme', {}],
  ['a PC inside the library', { host: 'index.html' }],
  ['a phone in the light theme', { width: 375, preferences: LIGHT }],
]) {
  test(`a language is found by its name, kept from translation and taken back on ${name}`, async ({ page }) => {
    await mount(page, options);
    await expect(page.getByText('None: titles in every language are translated.')).toBeVisible();
    const field = page.getByRole('combobox', { name: 'Add a language' });
    const list = page.getByRole('listbox', { name: 'Add a language' });
    await field.click();
    await expect(list.getByRole('option')).toHaveCount(LANGUAGES.length);
    // The list is joined to its field, no wider, opaque, and inside the window.
    const [control, box] = [await page.locator('.search-field-control').boundingBox(), await list.boundingBox()];
    expect(Math.abs(box.x - control.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(box.width - control.width)).toBeLessThanOrEqual(1);
    expect(Math.abs(box.y - (control.y + control.height))).toBeLessThanOrEqual(1.5);
    expect(box.x + box.width).toBeLessThanOrEqual(options.width || 1280);
    expect(await list.evaluate(element => getComputedStyle(element).backgroundColor)).toMatch(/^(rgb\(|color\(srgb [^/]+\)$|oklch\([^/]+\)$)/);

    await field.pressSequentially('RUS');
    await expect(list.getByRole('option')).toHaveText(['Russian', 'Belarusian']);
    await expect(list.getByRole('option', { name: 'Russian', exact: true })).toHaveAttribute('aria-selected', 'true');
    await field.press('Enter');
    await expect(list).toBeHidden();
    await expect(field).toHaveValue('');
    await expect(field).toBeFocused();
    await expect(pills(page)).toHaveText([/^Russian/]);

    // One that is chosen is not offered again; the last of the list is reached by scrolling it.
    await field.click();
    await expect(list.getByRole('option')).toHaveCount(LANGUAGES.length - 1);
    await list.getByRole('option', { name: 'Danish' }).click();
    await expect(pills(page)).toHaveText([/^Russian/, /^Danish/]);
    await expect.poll(async () => (await saved(page)).at(-1)).toEqual(['rus', 'dan']);

    await page.getByRole('button', { name: 'Remove Russian' }).click();
    await expect(pills(page)).toHaveText([/^Danish/]);
    await expect.poll(async () => (await saved(page)).at(-1)).toEqual(['dan']);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  });
}

test('the list is used from the keyboard, and a name that is not there offers nothing', async ({ page }) => {
  await mount(page);
  const field = page.getByRole('combobox', { name: 'Add a language' });
  const list = page.getByRole('listbox', { name: 'Add a language' });
  await field.focus();
  await expect(list).toBeHidden();
  await field.press('ArrowDown');
  await field.press('ArrowDown');
  await expect(list.getByRole('option', { name: 'Ukrainian' })).toHaveAttribute('aria-selected', 'true');
  await field.press('Escape');
  await expect(list).toBeHidden();
  await field.pressSequentially('klingon');
  await expect(list.getByRole('option')).toHaveText(['No match']);
  await field.press('Enter');
  await list.getByRole('option').click({ force: true });
  await expect(pills(page)).toHaveCount(0);
  await field.press('Tab');
  expect(await saved(page)).toEqual([]);
});

test('languages that could not be saved go back to what the server has, and the page says so', async ({ page }) => {
  await mount(page, { excluded: ['rus'] });
  await expect(pills(page)).toHaveText([/^Russian/]);
  await page.evaluate(() => { window.failNext = true; });
  await page.getByRole('button', { name: 'Remove Russian' }).click();
  await expect(page.getByRole('alert')).toContainText('The languages could not be saved.');
  await expect(pills(page)).toHaveText([/^Russian/]);
  expect(await saved(page)).toEqual([]);
});
