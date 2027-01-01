// MusicBrainz Delivery 2, S6: the approved Series pieces render as the round-2 mockups do.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repoRoot = path.resolve(__dirname, '../..');
const staticRoot = path.join(repoRoot, 'music_app/static');

async function loadAlbumDetailsComponents(page) {
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  for (const file of ['gallery-main-components.js', 'alert-components.js', 'album-details-components.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  for (const css of ['css/runtime/non-album-and-player.css', 'css/runtime/album-details-components.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, css) });
  }
}

const ALBUM = { musicbrainz_series: [{ mbid: '520f6fcd-251d-46cd-83a9-0bc725d42333', name: 'Cendrel Projects' }] };

// The label on its own line, each series under it, indented, one per line, across the panel's
// full width; a name plain like the text around it, with no hover fill, underlined only on hover.
test('web album details show the Series label on its own line and the name under it, indented, under the cover', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.setContent('<html data-appearance-palette="solid-black"><body style="--text:#eee;--muted:#999"><div id="track-modal"><div id="track-modal-cover" style="width:280px"><div class="cover" style="height:280px"></div></div><div id="track-modal-list"></div></div></body></html>');
  await loadAlbumDetailsComponents(page);
  // The shared text link and the theme's hover fills, as production loads them.
  for (const css of ['css/button-component.css', 'css/appearance-backgrounds.css']) await page.addStyleTag({ path: path.join(staticRoot, css) });
  await page.evaluate((album) => syncAlbumDetailsSeries(album, {
    cover: document.getElementById('track-modal-cover'), list: document.getElementById('track-modal-list'), mobile: false,
  }), ALBUM);
  const block = page.locator('#track-modal-cover > [data-album-details-series="series"]');
  await expect(block).toBeVisible();
  await expect(block).toHaveText('Series: Cendrel Projects');
  await expect(block.locator('.section-split-label')).toHaveCount(0);
  const link = block.getByRole('button', { name: 'Cendrel Projects' });
  await expect(link).toHaveAttribute('title', 'Show all albums in this series');
  await expect(link).toHaveAttribute('data-open-series', '520f6fcd-251d-46cd-83a9-0bc725d42333');
  const cover = await page.locator('#track-modal-cover .cover').boundingBox();
  const label = await block.locator('.album-details-series__label').boundingBox();
  const linkBox = await link.boundingBox();
  expect(label.y).toBeGreaterThanOrEqual(cover.y + cover.height + 14 - 1);
  // Below the label, indented from its start.
  expect(linkBox.y).toBeGreaterThanOrEqual(label.y + label.height - 1);
  expect(linkBox.x).toBeGreaterThan(label.x + 8);
  // Plain text at rest; hover adds only the underline and the pointer, never a fill.
  const look = () => link.evaluate((node) => { const style = getComputedStyle(node);
    return { background: style.backgroundColor, underline: style.textDecorationLine, cursor: style.cursor, color: style.color }; });
  const rest = await look();
  expect(rest.background).toBe('rgba(0, 0, 0, 0)');
  expect(rest.underline).toBe('none');
  await link.hover();
  await expect.poll(async () => (await look()).underline).toBe('underline');
  expect(await look()).toMatchObject({ background: 'rgba(0, 0, 0, 0)', cursor: 'pointer' });
});

// X5 (no comma; each list its own line): Series and Featured In alike, every
// name under its label at one indent, using the panel's width; a wrapped name continues one indent deeper.
test('web album details put each series on its own line under its label, and indent a wrapped name further', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.setContent('<div id="track-modal"><div id="track-modal-cover" style="width:280px"><div class="cover" style="height:280px"></div></div><div id="track-modal-list"></div></div>');
  await loadAlbumDetailsComponents(page);
  const series = ['Cendrel Projects', 'Spirit of the Seasons'];
  const featured = ['Kestova Award for Northern Album of the Year', 'Example Press: The Hundred Greatest Albums of All Time, Ranked', 'Short List'];
  await page.evaluate(([one, other]) => syncAlbumDetailsSeries({ musicbrainz_series: [
    ...one.map((name, index) => ({ mbid: `00000000-0000-4000-8000-00000000000${index}`, name, kind: 'series' })),
    ...other.map((name, index) => ({ mbid: `00000000-0000-4000-8000-00000000001${index}`, name, kind: 'featured_in' })),
  ] }, { cover: document.getElementById('track-modal-cover'), list: document.getElementById('track-modal-list'), mobile: false }),
  [series, featured]);
  const blocks = page.locator('[data-album-details-series]');
  await expect(blocks).toHaveCount(2);
  await expect(blocks.nth(0)).toHaveAttribute('data-album-details-series', 'series');
  const starts = [];
  for (const [kind, label, names] of [['series', 'Series:', series], ['featured_in', 'Featured In:', featured]]) {
    const block = page.locator(`[data-album-details-series="${kind}"]`);
    await expect(block.locator('.album-details-series__label')).toHaveText(label);
    await expect(block.locator('.album-details-series__link')).toHaveText(names);
    const geometry = await block.evaluate((element) => {
      const box = element.getBoundingClientRect();
      const label = element.querySelector('.album-details-series__label').getBoundingClientRect();
      const names = element.querySelector('.album-details-series__names');
      const links = [...element.querySelectorAll('.album-details-series__link')].map((link) => {
        const range = document.createRange();
        range.selectNodeContents(link);
        return { display: getComputedStyle(link).display,
          lines: [...range.getClientRects()].map((rect) => ({ left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom })) };
      });
      const loose = [...names.childNodes].filter((node) => node.nodeType === Node.TEXT_NODE).map((node) => node.textContent);
      return { box: { left: box.left, right: box.right }, label: { left: label.left, bottom: label.bottom }, links, loose,
        clipped: element.scrollWidth > element.clientWidth };
    });
    expect(geometry.loose.join('')).toBe('');
    geometry.links.forEach((link, index) => {
      expect(link.display).toBe('block');
      expect(link.lines[0].top).toBeGreaterThanOrEqual(geometry.label.bottom - 1);
      expect(link.lines[0].left).toBeGreaterThan(geometry.label.left + 8);
      starts.push(link.lines[0].left);
      if (index) expect(link.lines[0].top).toBeGreaterThanOrEqual(geometry.links[index - 1].lines.at(-1).bottom - 1);
      for (const line of link.lines.slice(1)) expect(line.left).toBeGreaterThan(link.lines[0].left + 8);
    });
    // The names use the panel's width: a long name's first line reaches well past the panel's middle.
    if (kind === 'featured_in') {
      expect(Math.max(...geometry.links.map((link) => link.lines[0].right))).toBeGreaterThan((geometry.box.left + geometry.box.right) / 2 + 60);
      expect(geometry.links[1].lines.length).toBeGreaterThan(1);
    }
    expect(geometry.clipped).toBe(false);
    for (const link of geometry.links) for (const line of link.lines) expect(line.right).toBeLessThanOrEqual(geometry.box.right + 0.5);
  }
  for (const start of starts) expect(Math.abs(start - starts[0])).toBeLessThanOrEqual(1);
});

for (const [name, viewport, mobile] of [['a PC', { width: 1440, height: 900 }, false], ['a phone', { width: 390, height: 844 }, true]]) {
  test(`Album Details on ${name} offers no way into Contribute to a user who may contribute`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.setContent('<div id="track-modal"><div id="track-modal-cover"></div><div id="track-modal-list"><table><tr><td>Track</td></tr></table></div></div>');
    await loadAlbumDetailsComponents(page);
    await page.addScriptTag({ content: 'window.AlbumHavenCapabilities = { allows: () => true };' });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/musicbrainz-contributions.js') });
    await page.evaluate(([album, onPhone]) => syncAlbumDetailsSeries({ ...album, key: 'harbour' }, {
      cover: document.getElementById('track-modal-cover'), list: document.getElementById('track-modal-list'), mobile: onPhone,
    }), [ALBUM, mobile]);
    await expect(page.locator('#track-modal [data-album-details-series]')).toBeVisible();
    await expect(page.locator('#track-modal [data-contribute]')).toHaveCount(0);
    await expect(page.locator('#track-modal').getByRole('button', { name: /MusicBrainz/ })).toHaveCount(0);
    await expect(page.locator('#track-modal')).not.toContainText('MusicBrainz');
  });
}

test('4A: on a phone the SERIES block follows the track table, and an album of no series shows none', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.setContent('<div id="track-modal"><div id="track-modal-cover"></div><div id="track-modal-list"><table><tr><td>Track</td></tr></table></div></div>');
  await loadAlbumDetailsComponents(page);
  const place = (album) => page.evaluate((value) => syncAlbumDetailsSeries(value, {
    cover: document.getElementById('track-modal-cover'), list: document.getElementById('track-modal-list'), mobile: true,
  }), album);
  await place(ALBUM);
  await expect(page.locator('#track-modal-list + [data-album-details-series]')).toBeVisible();
  await expect(page.locator('#track-modal-cover [data-album-details-series]')).toHaveCount(0);
  await place({});
  await expect(page.locator('[data-album-details-series]')).toHaveCount(0);
});

// Series is a library navigation mode, shown in both rails between Artists and Custom Collections.
async function loadModeRails(page) {
  const template = fs.readFileSync(path.join(repoRoot, 'music_app/templates/index.html'), 'utf8');
  const nav = (marker) => {
    const at = template.indexOf(marker);
    return template.slice(template.lastIndexOf('<nav', at), template.indexOf('</nav>', at) + 6);
  };
  // Render the rails' Jinja calls as the action_button partial does for presentation='bare'.
  const html = (block) => block.replace(/\{% call action_button\('([^']*)', class_name='([^']*)'(?:, id='([^']*)')?, title='[^']*', attributes=\{([^}]*)\}, presentation='bare'\) %\}([\s\S]*?)\{% endcall %\}/g,
    (_m, label, cls, id, attrs, body) => `<button type="button" class="action-button action-button--bare ${cls}"${id ? ` id="${id}"` : ''} aria-label="${label}" ${
      [...attrs.matchAll(/'([^']+)': '([^']*)'/g)].map(([, k, v]) => `${k}="${v}"`).join(' ')}>${body}</button>`).replace(/\{#[\s\S]*?#\}/g, '');
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.setContent(`<aside class="sidebar shell-navigation-rail" style="width:280px"><div class="library-navigation-body navigation-tree-shell">
    ${html(nav('class="library-navigation-mode-rail'))}</div></aside>
    <aside class="sidebar shell-navigation-rail is-folded" style="width:64px">${html(nav('id="shell-navigation-compact"')).replace(' hidden>', '>')}</aside>`);
  for (const css of ['css/button-component.css', 'css/runtime/base-layout.css', 'css/navigation-tree.css', 'css/app-chrome.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, css) });
  }
}

test('both rails stack Artists, Series, Custom Collections and the saved lists alike; Series has the Linked sleeves icon', async ({ page }) => {
  await loadModeRails(page);
  for (const rail of ['.library-navigation-mode-rail', '#shell-navigation-compact']) {
    const buttons = page.locator(`${rail} [data-library-navigation-mode]`);
    await expect(buttons).toHaveCount(5);
    expect(await buttons.evaluateAll((items) => items.map((item) => item.dataset.libraryNavigationMode)))
      .toEqual(['artists', 'series', 'custom-collections', 'playlists', 'album-tops']);
    const boxes = await buttons.evaluateAll((items) => items.map((item) => item.getBoundingClientRect().toJSON()));
    // One column of equal buttons, Series directly below Artists.
    for (const box of boxes.slice(1)) {
      expect(Math.abs(box.width - boxes[0].width)).toBeLessThanOrEqual(0.5);
      expect(Math.abs((box.x + box.width / 2) - (boxes[0].x + boxes[0].width / 2))).toBeLessThanOrEqual(1);
    }
    expect(boxes[1].y).toBeGreaterThanOrEqual(boxes[0].y + boxes[0].height);
    expect(boxes[2].y).toBeGreaterThanOrEqual(boxes[1].y + boxes[1].height);
    await expect(page.locator(`${rail} [data-library-navigation-mode="series"] svg rect`)).toHaveCount(3);
  }
});

// 4B (two groups under collapsible headings, no "All…" rows) and 5B (the
// tree's right-click menu marks a series).
const TREE = [
  { mbid: '520f6fcd-251d-46cd-83a9-0bc725d42333', name: 'Cendrel project', count: 10, kind: 'series', owner_kind: null },
  { mbid: '00000000-0000-4000-8000-0000000001b1', name: 'Drift Theatre Archive Tapes', count: 3, kind: 'series', owner_kind: null },
  { mbid: 'd5471f85-4b54-45da-9de7-c9ad9843c4bd', name: '1001 Albums You Must Hear Before You Die', count: 6, kind: 'featured_in', owner_kind: null },
  { mbid: '00000000-0000-4000-8000-0000000001b2', name: 'Pitchfork: 10/10', count: 6, kind: 'featured_in', owner_kind: 'featured_in' },
];

async function loadSeriesTree(page) {
  await page.setViewportSize({ width: 1440, height: 900 });
  const template = fs.readFileSync(path.join(repoRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  await page.setContent(`<aside class="sidebar shell-navigation-rail" style="width:240px"><div id="sidebar-list" class="artist-list"></div></aside>
    <script id="navigation-tree-item-template" type="text/plain">${template}</script>`);
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c])); window.state = { view: {}, ui: {} };' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/navigation-tree.js') });
  for (const file of ['view-state-helpers.js', 'browser-navigation-helpers.js', 'view-value-helpers.js', 'markup-format-helpers.js',
    'render-markup-helpers.js', 'modal-and-overlay-helpers.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  // The tree's right-click menu is the app's context menu, styled by its owner.
  for (const css of ['css/runtime/base-layout.css', 'css/navigation-tree.css', 'css/app-chrome.css',
    'css/runtime/album-artbox-and-gallery-card.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, css) });
  }
  const render = (collapsed) => page.evaluate(({ tree, groups }) => {
    state.ui.seriesTree = tree;
    document.getElementById('sidebar-list').innerHTML = buildSeriesSidebarHtml({ selected_series: tree[2].mbid }, groups);
  }, { tree: TREE, groups: collapsed });
  return render;
}

test('4B: the series sit under a "Series" heading, Featured In under its own, both dimmed and collapsible, never "All" rows', async ({ page }) => {
  const render = await loadSeriesTree(page);
  await render({});
  const list = page.locator('#sidebar-list');
  // Each kind has its subsection heading, under the panel's own "Series".
  await expect(list.locator('.artist-name-label')).toHaveText(['Series', 'Cendrel project', 'Drift Theatre Archive Tapes',
    'Featured In', '1001 Albums You Must Hear Before You Die', 'Pitchfork: 10/10']);
  await expect(list).not.toContainText('All series');
  await expect(list).not.toContainText('All Featured In');
  const headings = list.locator('button[data-series-tree-group]');
  await expect(headings).toHaveCount(2);
  await expect(headings.nth(0)).toHaveAttribute('data-series-tree-group', 'series');
  await expect(headings.nth(1)).toHaveAttribute('data-series-tree-group', 'featured_in');
  for (const index of [0, 1]) await expect(headings.nth(index)).toHaveAttribute('aria-expanded', 'true');
  await expect(headings.locator('.navigation-tree-count')).toHaveCount(0);
  await expect(list.locator('[aria-current="true"]')).toHaveText(/1001 Albums/);
  // Headings are dimmed beside the series rows, and start at the rows' left edge.
  const heading = await headings.first().evaluate((element) => ({ color: getComputedStyle(element).color, left: element.getBoundingClientRect().left }));
  const row = await list.locator('a[data-sidebar-series]').first().evaluate((element) => ({ color: getComputedStyle(element).color, left: element.getBoundingClientRect().left }));
  expect(heading.color).not.toBe(row.color);
  expect(Math.abs(heading.left - row.left)).toBeLessThanOrEqual(1);
  // NavigationTree's separator stands between the series and Featured In.
  await expect(list.locator('[role="separator"]')).toHaveCount(1);

  // A collapsed Featured In keeps its heading and hides its series.
  await render({ featured_in: true });
  await expect(list.locator('.artist-name-label')).toHaveText(['Series', 'Cendrel project', 'Drift Theatre Archive Tapes', 'Featured In']);
  await expect(list.locator('[data-series-tree-group="featured_in"]')).toHaveAttribute('aria-expanded', 'false');

  // A collapsed Series keeps its heading and hides its series; Featured In stays.
  await render({ series: true });
  await expect(list.locator('.artist-name-label')).toHaveText(['Series', 'Featured In',
    '1001 Albums You Must Hear Before You Die', 'Pitchfork: 10/10']);
  await expect(list.locator('[data-series-tree-group="series"]')).toHaveAttribute('aria-expanded', 'false');

  // Where NavigationTree draws a separator, it sits between the last series and Featured In.
  await page.evaluate(() => { window.NavigationTree.renderSeparator = () => '<div role="separator" style="height:1px"></div>'; });
  await render({});
  const lastSeries = await list.locator('a[data-sidebar-series]').nth(1).boundingBox();
  const separator = await list.locator('[role="separator"]').boundingBox();
  const featured = await list.locator('[data-series-tree-group="featured_in"]').boundingBox();
  expect(separator.y).toBeGreaterThanOrEqual(lastSeries.y + lastSeries.height);
  expect(featured.y).toBeGreaterThanOrEqual(separator.y + separator.height);
});

test('5B: a series menu offers Mark as Series and Mark as Featured In, the current kind disabled, never Hidden', async ({ page }) => {
  await loadSeriesTree(page);
  // The Series tree's rows come from /series-tree (state.ui.seriesTree) while no series is open.
  await page.evaluate((tree) => { state.ui.seriesTree = tree; showSeriesTreeContextMenu(120, 300, tree[0].mbid); }, TREE);
  const menu = page.locator('#artist-tree-context-menu');
  await expect(menu).toBeVisible();
  await expect(menu.getByRole('button')).toHaveText(['Mark as Series', 'Mark as Featured In']);
  await expect(menu.getByRole('button', { name: 'Mark as Series', exact: true })).toBeDisabled();
  await expect(menu.getByRole('button', { name: 'Mark as Featured In', exact: true })).toBeEnabled();
  await expect(menu).not.toContainText(/Hidden|Hide/);
  // The tree's menu is the app's dark anchored menu, at the pointer.
  const box = await menu.boundingBox();
  expect(Math.abs(box.x - 120)).toBeLessThanOrEqual(1);
  expect(Math.abs(box.y - 300)).toBeLessThanOrEqual(1);
  // A library owner's choice brings the MusicBrainz default back.
  await page.evaluate((tree) => showSeriesTreeContextMenu(120, 300, tree[3].mbid), TREE);
  await expect(menu.getByRole('button')).toHaveText(['Mark as Series', 'Mark as Featured In', 'Use MusicBrainz default']);
  await expect(menu.getByRole('button', { name: 'Mark as Featured In', exact: true })).toBeDisabled();
});

test('the Series mode switches only the tree; the gallery header, URL and history stay and no row is selected unless the gallery shows that series', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const template = fs.readFileSync(path.join(repoRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  const index = fs.readFileSync(path.join(repoRoot, 'music_app/templates/index.html'), 'utf8');
  const foldArrow = index.slice(index.indexOf("id='artist-tree-fold-button'")).match(/<svg[\s\S]*?<\/svg>/)[0];
  await page.setContent(`<div id="app-shell"><aside id="shell-navigation-rail" class="sidebar shell-navigation-rail" style="width:240px">
      <div id="artist-tree-expanded"><button id="artist-tree-fold-button" class="action-button shell-navigation-rail-toggle" aria-label="Collapse Artist Tree">${foldArrow}</button>
      <h2 id="library-navigation-heading">Artists</h2>
      <div id="sidebar-list" class="artist-list navigation-tree"></div></div>
      <nav id="shell-navigation-compact" hidden><button id="artist-tree-navigation-button"></button></nav></aside>
    <main><div data-gallery-bar-instance="gallery"><h1 class="gallery-bar__name">Mavra</h1></div></main></div>
    <script id="navigation-tree-item-template" type="text/plain">${template}</script>`);
  await page.addScriptTag({ content: `window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));
    window.state = { view: { selected_artist: 'Mavra', selected_series: '', visible_library_categories: ['main_library'] },
      ui: { artistTreeFolded: false, shellLayoutPreferences: {}, libraryNavigationMode: 'artists' } };` });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/navigation-tree.js') });
  for (const file of ['view-state-helpers.js', 'browser-navigation-helpers.js', 'view-value-helpers.js', 'markup-format-helpers.js',
    'render-markup-helpers.js', 'shell-navigation-drawer.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  for (const css of ['css/runtime/base-layout.css', 'css/navigation-tree.css', 'css/app-chrome.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, css) });
  }
  // The artist tree as the runtime draws it; the Series tree from the real builder.
  await page.evaluate((tree) => {
    window.__fetched = [];
    window.fetch = async (url) => { window.__fetched.push(String(url)); return { ok: true, json: async () => ({ series_sidebar: tree }) }; };
  }, TREE);
  await page.addScriptTag({ content: `window.fetchAndRender = () => { window.__navigated = true; };
    window.renderSidebar = () => { document.getElementById('sidebar-list').innerHTML = state.ui.libraryNavigationMode === 'series'
      ? buildSeriesSidebarHtml(state.view)
      : NavigationTree.renderItem({ label: 'Mavra', key: 'artist:Mavra', selected: state.view.selected_artist === 'Mavra',
          attributes: { 'data-sidebar-artist': 'Mavra', 'data-nav': '1' } }); };
    renderSidebar();` });
  const before = await page.evaluate(() => ({ href: location.href, length: history.length }));
  const header = page.locator('[data-gallery-bar-instance="gallery"] .gallery-bar__name');

  await page.evaluate(() => setLibraryNavigationMode('series'));
  const list = page.locator('#sidebar-list');
  await expect(page.locator('#library-navigation-heading')).toHaveText('Series');
  await expect(list.locator('.artist-name-label')).toHaveText(['Series', 'Cendrel project', 'Drift Theatre Archive Tapes',
    'Featured In', '1001 Albums You Must Hear Before You Die', 'Pitchfork: 10/10']);
  await expect(header).toHaveText('Mavra');
  await expect(list.locator('[aria-current], .is-selected')).toHaveCount(0);
  // Each subsection heading carries the artist tree's fold arrow, pointing down while its group is open.
  const arrows = list.locator('.navigation-tree-group-heading__chevron svg');
  await expect(arrows).toHaveCount(2);
  // A section title is a little smaller than its entries and starts left of them.
  const looks = await list.locator('.navigation-tree-item').evaluateAll((items) => items.map((item) => ({
    heading: item.matches('.navigation-tree-group-heading'), size: parseFloat(getComputedStyle(item).fontSize),
    left: item.querySelector('.artist-name-label').getBoundingClientRect().left })));
  const [title, entry] = [looks.find((item) => item.heading), looks.find((item) => !item.heading)];
  expect(title.size / entry.size).toBeCloseTo(0.875, 2);
  expect(entry.left - title.left).toBeGreaterThanOrEqual(6);
  expect(await arrows.first().evaluate((svg) => getComputedStyle(svg).transform)).not.toBe('none');

  await page.evaluate(() => setLibraryNavigationMode('artists'));
  await expect(page.locator('#library-navigation-heading')).toHaveText('Artists');
  await expect(list.locator('.artist-name-label')).toHaveText(['Mavra']);
  await expect(header).toHaveText('Mavra');
  expect(await page.evaluate(() => ({ href: location.href, length: history.length }))).toEqual(before);
  expect(await page.evaluate(() => window.__navigated === true)).toBe(false);
  // Only the tree was read; never a gallery.
  expect(await page.evaluate(() => window.__fetched)).toEqual(['/series-tree?category=main_library']);

  // "Harbour X": from a gallery already showing series X, row X is highlighted.
  await page.evaluate((tree) => {
    state.view = { ...state.view, selected_artist: '', selected_series: tree[0].mbid };
    setLibraryNavigationMode('series');
  }, TREE);
  await expect(list.locator('[aria-current="true"]')).toHaveText(new RegExp(TREE[0].name));
  await expect(list.locator('[aria-current], .is-selected')).toHaveCount(1);
});
