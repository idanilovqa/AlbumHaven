const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { applyFixtureAppearance } = require('./appearanceFixture');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
// settings-navigation.css also takes the browser's own margin off the page, as on every Settings page.
const STYLES = ['settings-navigation.css', 'admin-members.css', 'account.css', 'button-component.css', 'admin-server.css', 'runtime/compact-data-table.css', 'gallery-main.css', 'mobile-layout.css'];

// What partials/section-heading.html, compact-data-table.html, switch.html, usage-tile.html and step-flow.html render.
const chevron = '<svg class="utility-section-fold__chevron" viewBox="0 0 16 16"><path d="m5 4 6 4-6 4z"/></svg>';
const fold = (title, body) => `<details class="utility-section-fold" open><summary class="utility-section-heading">${chevron}<h3 class="utility-detail-section-title">${title}</h3><span class="gallery-divider__line"></span></summary><div class="utility-section-fold__body">${body}</div></details>`;
const toggle = '<label class="gallery-switch gallery-switch--bare"><span class="gallery-switch__control"><input class="gallery-switch__input" type="checkbox" aria-label="Search albums not found"><span class="gallery-switch__track"><span class="gallery-switch__knob"></span></span></span></label>';
const cell = (role, key, content, visibility = '') => `<div role="${role}" data-cdt-column="${key}"${visibility ? ` data-cdt-visibility="${visibility}"` : ''}${role === 'columnheader' && visibility === 'mobile' ? ' class="sr-only"' : ''}>${content}</div>`;
const table = `<div class="compact-data-table" role="table" data-cdt-density="default" data-cdt-mobile="grouped" data-cdt-frame="outline" style="--cdt-columns: minmax(180px, 1.7fr) 64px 72px 112px minmax(130px, 1fr) 48px; --cdt-mobile-columns: minmax(0, 1fr) 48px">
  <div role="row" class="compact-data-table-header">${cell('columnheader', 'group', 'Group')}${['Albums', 'Searched', 'Not searched yet', 'Cost to search the rest'].map((label, index) => cell('columnheader', `n${index}`, label, 'desktop')).join('')}${cell('columnheader', 'search', '<span id="search-header">Search</span>')}${cell('columnheader', 'numbers', 'Numbers and cost', 'mobile')}</div>
  <div role="rowgroup"><div role="row" class="compact-data-table-row">${cell('cell', 'group', '<strong>Albums not found</strong><small>No match on MusicBrainz or Discogs.</small>')}${['1097', '840', '257', 'about $38.55 to $128.50'].map((value, index) => cell('cell', `n${index}`, value, 'desktop')).join('')}${cell('cell', 'search', toggle)}${cell('cell', 'numbers', '<small id="phone-numbers">1097 albums: 840 searched, 257 not yet.</small>', 'mobile')}</div></div></div>`;
const step = (name, count) => `<li class="step-flow__step"><span class="step-flow__icon"><svg viewBox="0 0 24 24"><path d="M4 6h16"/></svg></span><strong class="step-flow__name">${name}</strong><span class="step-flow__count">${count}</span><span class="step-flow__note">wait here</span></li>`;
const flow = `<ol class="step-flow">${['In line', 'MusicBrainz', 'Discogs', "Artist's links", 'Album list', 'Deezer', 'Paid search', 'YouTube'].map((name, index) => step(name, index * 100)).join('')}</ol>`;
const tile = (tone, state) => `<div class="usage-tile usage-tile--${tone}" data-usage-state="${state}" style="--usage-share: 40%"><span class="usage-tile__label">Key</span><strong class="usage-tile__amount">$80.00</strong><span class="usage-tile__meter"></span><span class="usage-tile__note">spent</span></div>`;

async function mount(page, width) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<main class="settings-host"><section class="account-main"><section class="account-section ai-enhancement">${fold('Spent this month', `<div class="usage-tiles">${tile('claude', 'open')}${tile('openai', 'open')}${tile('claude', 'absent')}</div>`)}${fold('How an album is searched', flow)}${fold('What the paid search covers', table)}</section></section></main>`);
  for (const name of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', name) });
  await applyFixtureAppearance(page, { palette_id: 'steelblue', panel_index: 0 });
}
const boxes = locator => locator.evaluateAll(elements => elements.map((element) => {
  const { left, right, top, bottom } = element.getBoundingClientRect();
  return { left, right, top, bottom };
}));

test('a section folds by its heading, with the chevron left of its name', async ({ page }) => {
  await mount(page, 1200);
  const section = page.locator('.utility-section-fold').first();
  const [mark] = await boxes(section.locator('.utility-section-fold__chevron'));
  const [title] = await boxes(section.locator('.utility-detail-section-title'));
  expect(mark.right).toBeLessThan(title.left);
  await expect(section.locator('.usage-tiles')).toBeVisible();
  await section.locator('summary').click();
  await expect(section.locator('.usage-tiles')).toBeHidden();
  await expect(section.getByText('Spent this month')).toBeVisible();
});

test('the switches start where the header Search does, and a phone keeps the numbers', async ({ page }) => {
  await mount(page, 1200);
  const aligned = async () => {
    const [header] = await boxes(page.locator('#search-header'));
    const [track] = await boxes(page.locator('.gallery-switch__track'));
    expect(Math.abs(header.left - track.left)).toBeLessThanOrEqual(1);
  };
  await aligned();
  await expect(page.locator('#phone-numbers')).toBeHidden();
  await mount(page, 390);
  await aligned();
  await expect(page.locator('#phone-numbers')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
});

test('the steps run left to right on a computer and down on a phone, each with its count', async ({ page }) => {
  await mount(page, 1200);
  let steps = await boxes(page.locator('.step-flow__step'));
  for (let index = 1; index < steps.length; index += 1) {
    expect(steps[index].left).toBeGreaterThan(steps[index - 1].right);
    expect(Math.abs(steps[index].top - steps[0].top)).toBeLessThanOrEqual(1);
  }
  await mount(page, 390);
  steps = await boxes(page.locator('.step-flow__step'));
  for (let index = 1; index < steps.length; index += 1) expect(steps[index].top).toBeGreaterThan(steps[index - 1].bottom);
  await expect(page.locator('.step-flow__count').last()).toBeVisible();
});

test('each provider has its own colour, and a missing key is an empty outline', async ({ page }) => {
  await mount(page, 1200);
  const borders = await page.locator('.usage-tile').evaluateAll(tiles => tiles.map((element) => {
    const style = getComputedStyle(element);
    return [style.borderTopColor, style.borderTopStyle];
  }));
  expect(borders[0][0]).not.toBe(borders[1][0]);
  expect(borders.map(([, style]) => style)).toEqual(['solid', 'solid', 'dashed']);
  await expect(page.locator('.usage-tile[data-usage-state="absent"] .usage-tile__meter')).toBeHidden();
});
