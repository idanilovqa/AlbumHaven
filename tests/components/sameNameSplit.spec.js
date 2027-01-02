// MusicBrainz Delivery 2, item 3 (b3-3):
// the artist tree draws each same-name identity the server labels as "Name (Qualifier)" with the
// qualifier dimmed. The labels themselves come from the browse SQL (tested on PostgreSQL in
// tests/py/test_isolated_postgres_live.py); these cases render the trees those rules produce.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repoRoot = path.resolve(__dirname, '../..');
const staticRoot = path.join(repoRoot, 'music_app/static');
const template = fs.readFileSync(path.join(repoRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');

async function renderTree(page, { tree, split }) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.setContent(`<style>:root { --text: rgb(20, 20, 20); --muted: rgb(120, 120, 120); } body { color: var(--text); }</style>
    <script id="navigation-tree-item-template" type="text/plain">${template}</script><nav id="sidebar" style="width:260px"></nav>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css/navigation-tree.css') });
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c])); window.state = { view: {} };' });
  for (const file of ['js/navigation-tree.js', 'js/runtime/view-state-helpers.js', 'js/runtime/browser-navigation-helpers.js',
    'js/runtime/render-markup-helpers.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate(({ tree, split }) => {
    applyArtistLabels({ split_artists: split });
    document.getElementById('sidebar').innerHTML = buildSidebarHtml({ surface: 'albums' }, tree, {});
  }, { tree, split });
}

async function rowParts(page, artist) {
  const parts = await page.evaluate((key) => {
    const found = document.querySelector(`#sidebar [data-navigation-tree-key="${CSS.escape(key)}"]`);
    if (!found) return null;
    const label = found.querySelector('.navigation-tree-label');
    const secondary = found.querySelector('.navigation-tree-label-secondary');
    return {
      nameColor: getComputedStyle(label).color,
      secondary: secondary?.textContent.trim() || '',
      secondaryColor: secondary ? getComputedStyle(secondary).color : '',
      height: found.getBoundingClientRect().height,
    };
  }, `artist:${artist}`);
  expect(parts, artist).not.toBeNull();
  return { parts };
}

function labelRows(page) {
  // Artist rows only; the tree's leading "All artists" row is not a split name.
  return page.evaluate(() => [...document.querySelectorAll('#sidebar [data-navigation-tree-key^="artist:"] .navigation-tree-label')]
    .map((label) => label.textContent.replace(/\s+/g, ' ').trim()));
}

test('same-name split: an identity shows its full country name where known, else its MusicBrainz area, dimmed; one with neither shows its type; a code with no English name shows as the code', async ({ page }) => {
  await renderTree(page, {
    tree: [
      { artist: 'Avelok (Poland)', artist_display: 'Avelok (Poland)', count: 4 },
      { artist: 'Avelok (Spain)', artist_display: 'Avelok (Spain)', count: 3 },
      { artist: 'Avelok (Band)', artist_display: 'Avelok (Band)', count: 2 },
      { artist: 'Avion (QZ)', artist_display: 'Avion (QZ)', count: 2 },
      { artist: 'Avion (Finland)', artist_display: 'Avion (Finland)', count: 1 },
      { artist: 'Avion (Crale)', artist_display: 'Avion (Crale)', count: 1 },
      { artist: 'Avlen', artist_display: 'Avlen', count: 16 },
    ],
    split: { 'Avelok (Poland)': 'Poland', 'Avelok (Spain)': 'Spain', 'Avelok (Band)': 'Band', 'Avion (QZ)': 'QZ', 'Avion (Finland)': 'Finland', 'Avion (Crale)': 'Crale' },
  });
  expect(await labelRows(page)).toEqual(['Avelok (Poland)', 'Avelok (Spain)', 'Avelok (Band)', 'Avion (QZ)', 'Avion (Finland)', 'Avion (Crale)', 'Avlen']);
  const { parts: spain } = await rowParts(page, 'Avelok (Spain)');
  expect(spain.secondary).toBe('(Spain)');
  expect(spain.secondaryColor).toBe('rgb(120, 120, 120)');
  expect(spain.nameColor).not.toBe(spain.secondaryColor);
  // No country but an area MusicBrainz gives: the area, dimmed the same way.
  const { parts: area } = await rowParts(page, 'Avion (Crale)');
  expect(area.secondary).toBe('(Crale)');
  expect(area.secondaryColor).toBe('rgb(120, 120, 120)');
  // Neither a country nor an area: the type, dimmed the same way.
  const { parts: noCountry } = await rowParts(page, 'Avelok (Band)');
  expect(noCountry.secondary).toBe('(Band)');
  expect(noCountry.secondaryColor).toBe('rgb(120, 120, 120)');
  // Negative: a code with no English name is shown as the code, still dimmed, never dropped.
  const { parts: unknown } = await rowParts(page, 'Avion (QZ)');
  expect(unknown.secondary).toBe('(QZ)');
  // Negative: a name MusicBrainz does not split has no dimmed part.
  const { parts: avlen } = await rowParts(page, 'Avlen');
  expect(avlen.secondary).toBe('');
  // Every row keeps the tree's one-line height.
  expect(spain.height).toBe(avlen.height);
});

test('same-name split: two identities from one country show Person and Band; the disambiguation only when the type is the same too', async ({ page }) => {
  await renderTree(page, {
    tree: [
      { artist: 'Alder Keeper (Band)', artist_display: 'Alder Keeper (Band)', count: 7 },
      { artist: 'Alder Keeper (Person)', artist_display: 'Alder Keeper (Person)', count: 21 },
      { artist: 'Arv (norwegian metal band)', artist_display: 'Arv (norwegian metal band)', count: 1 },
      { artist: 'Arv (UK prog rock band)', artist_display: 'Arv (UK prog rock band)', count: 2 },
    ],
    split: { 'Alder Keeper (Band)': 'Band', 'Alder Keeper (Person)': 'Person',
      'Arv (norwegian metal band)': 'norwegian metal band', 'Arv (UK prog rock band)': 'UK prog rock band' },
  });
  expect(await labelRows(page)).toEqual(['Alder Keeper (Band)', 'Alder Keeper (Person)', 'Arv (norwegian metal band)', 'Arv (UK prog rock band)']);
  for (const [label, secondary] of [['Alder Keeper (Band)', '(Band)'], ['Alder Keeper (Person)', '(Person)']]) {
    const { parts } = await rowParts(page, label);
    expect(parts.secondary).toBe(secondary);
    expect(parts.secondaryColor).toBe('rgb(120, 120, 120)');
  }
  // Negative: two bands (the same type) are told apart by MusicBrainz's disambiguation.
  const { parts: arv } = await rowParts(page, 'Arv (UK prog rock band)');
  expect(arv.secondary).toBe('(UK prog rock band)');
});

test('same-name split: the plain name row lists only the undecided albums and is gone once every album is matched', async ({ page }) => {
  await renderTree(page, {
    tree: [
      { artist: 'Avelok', artist_display: 'Avelok', count: 1 },
      { artist: 'Avelok (Poland)', artist_display: 'Avelok (Poland)', count: 4 },
      { artist: 'Avelok (Spain)', artist_display: 'Avelok (Spain)', count: 3 },
    ],
    split: { 'Avelok (Poland)': 'Poland', 'Avelok (Spain)': 'Spain' },
  });
  expect(await labelRows(page)).toEqual(['Avelok', 'Avelok (Poland)', 'Avelok (Spain)']);
  const { parts: plain } = await rowParts(page, 'Avelok');
  expect(plain.secondary).toBe('');
  await expect(page.locator('#sidebar').getByText('1', { exact: true })).toHaveCount(1);
  // Every album matched: the server sends no plain row, and none is drawn.
  await renderTree(page, {
    tree: [
      { artist: 'Avelok (Poland)', artist_display: 'Avelok (Poland)', count: 5 },
      { artist: 'Avelok (Spain)', artist_display: 'Avelok (Spain)', count: 3 },
    ],
    split: { 'Avelok (Poland)': 'Poland', 'Avelok (Spain)': 'Spain' },
  });
  expect(await labelRows(page)).toEqual(['Avelok (Poland)', 'Avelok (Spain)']);
});
