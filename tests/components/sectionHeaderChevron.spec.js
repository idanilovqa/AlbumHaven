// A section that opens and closes has its chevron left of its name, on the name's line, in both shared section
// headers: the detail panel's (Problematic Files' "Move Album", the ignored problems' groups) and the track table's
// (Album Details' discs, the Edits Queue's kinds). Nothing in the header moves when the section opens or closes.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const indexTemplate = read('music_app/templates/index.html');
// The page's own stylesheets, after the shared ones its partials link first.
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...indexTemplate.matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));

const HOSTS = [
  { name: 'desktop (1440 px)', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a phone (390 px)', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
];

async function mount(page, { width, modalAttributes }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div>
    </body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: { collapsedSections: {} } };
    window.showToast = () => {};
  ` });
  for (const file of [
    'music_app/static/js/button-component.js',
    'music_app/static/js/navigation-tree.js',
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/album-artbox.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/album-track-table.js',
    'music_app/static/js/runtime/utility-list-builders.js',
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
}

// The header's boxes as the page lays them out.
const boxes = (header) => header.evaluate((node) => {
  const box = (element) => { const { left, right, top, bottom } = element.getBoundingClientRect(); return { left, right, top, bottom }; };
  return { header: box(node), chevron: box(node.querySelector('.utility-section-chevron')),
    title: box(node.querySelector('.utility-detail-section-title')) };
});

for (const host of HOSTS) {
  test(`on ${host.name} a detail section's chevron stands left of its name on one line, open and closed, and nothing moves between the two`, async ({ page }) => {
    await mount(page, host);
    const draw = (collapsed) => page.evaluate((closed) => {
      state.utility.collapsedSections = { moves: closed };
      document.getElementById('utility-problematic-detail').innerHTML = buildUtilityCollapsibleSection(
        'moves', 'Move Album', '<div style="height: 40px;">Lantern Quay</div>');
    }, collapsed);
    const header = page.locator('#utility-problematic-detail [data-utility-section-toggle="moves"]');
    const content = page.locator('#utility-problematic-detail .utility-section-content');

    await draw(false);
    await expect(header).toHaveAttribute('aria-expanded', 'true');
    await expect(content).toBeVisible();
    const open = await boxes(header);
    await draw(true);
    await expect(header).toHaveAttribute('aria-expanded', 'false');
    await expect(content).toBeHidden();
    const closed = await boxes(header);

    for (const [state, found] of [['open', open], ['closed', closed]]) {
      // Left of the name, with a gap, and at the header's own left edge.
      expect(found.chevron.right, `${state}: the chevron ends before the name starts`).toBeLessThanOrEqual(found.title.left);
      expect(found.title.left - found.chevron.right, `${state}: a small gap, not the header's width`).toBeLessThanOrEqual(16);
      expect(found.chevron.left - found.header.left, `${state}: the chevron starts the header`).toBeLessThanOrEqual(2);
      // On the name's line: their middles agree.
      expect(Math.abs((found.chevron.top + found.chevron.bottom) / 2 - (found.title.top + found.title.bottom) / 2),
        `${state}: the chevron is on the name's line`).toBeLessThanOrEqual(2);
      expect(found.title.right, `${state}: the name is not cut`).toBeLessThanOrEqual(found.header.right);
    }
    // Opening or closing moves neither the chevron's box nor the name.
    expect(closed.title).toEqual(open.title);
    expect(closed.header).toEqual(open.header);
    expect(Math.abs(closed.chevron.left - open.chevron.left)).toBeLessThanOrEqual(2);

    // The whole header is the click target, by mouse and by keyboard.
    await expect(header).toHaveJSProperty('tagName', 'BUTTON');
    await header.focus();
    await expect(header).toBeFocused();
  });

  test(`on ${host.name} the track table's section header and the detail section's header both begin with the chevron`, async ({ page }) => {
    await mount(page, host);
    await page.evaluate(() => {
      document.getElementById('utility-problematic-detail').innerHTML = [
        buildUtilityCollapsibleSection('moves', 'Move Album', '<div>Lantern Quay</div>'),
        `<div class="album-track-table">${buildAlbumTrackCollapsibleSectionHtml({
          headingHtml: buildAlbumTrackSectionHeadingHtml('Disc 2', '5 tracks'), bodyHtml: '<div>Paper Lamps</div>' })}</div>`,
      ].join('');
    });
    const detail = await boxes(page.locator('[data-utility-section-toggle="moves"]'));
    const table = await page.locator('.album-track-table__disc--collapsible > summary').evaluate((node) => {
      const title = node.querySelector('.album-track-table__disc-title').getBoundingClientRect();
      const mark = getComputedStyle(node, '::before');
      return { content: mark.content, markWidth: parseFloat(mark.width) || 0,
        lead: title.left - node.getBoundingClientRect().left - parseFloat(getComputedStyle(node).paddingLeft) };
    });
    // The track table draws its chevron before the name, so the name starts after it.
    expect(table.content).not.toBe('none');
    expect(table.markWidth).toBeGreaterThan(0);
    expect(table.lead).toBeGreaterThanOrEqual(table.markWidth);
    // The detail section does the same: chevron first, then the name.
    expect(detail.chevron.right).toBeLessThanOrEqual(detail.title.left);
  });
}
