// The album label row of a Problematic Files detail starts at the left edge of the header's info block (the
// column holding Year and Tracks), never under the cover, in every header variant.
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

async function mountDetail(page, { width, modalAttributes }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div>
    </body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: {} };
    window.showToast = () => {};
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
  ` });
  for (const file of [
    'music_app/static/js/button-component.js',
    'music_app/static/js/navigation-tree.js',
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/album-artbox.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/problematic-album-helpers.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/problematic-detail-builders.js',
    'music_app/static/js/runtime/album-research.js',
    'music_app/static/js/runtime/album-page-link.js',
    'music_app/static/js/runtime/unmatched-album-detail.js',
    'music_app/static/js/runtime/musicbrainz-album-info.js',
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
  await page.evaluate(() => {
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
      key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
      name: 'The Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995,
      problem_reasons: ['MBID: Album not found'], detail_loaded: false,
    });
  });
}

for (const variant of [
  { name: 'the desktop Settings dialog', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a narrow Settings dialog', width: 700, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'the mobile Settings page', width: 420, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
]) {
  test(`album labels start at the info block's left edge in ${variant.name}`, async ({ page }) => {
    await mountDetail(page, variant);
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.locator('.utility-album-problem-labels')).toHaveText('MBID: Album not found');
    const edges = await page.evaluate(() => {
      const left = (selector) => document.querySelector(selector).getBoundingClientRect().left;
      return {
        label: left('#utility-problematic-detail .utility-album-problem-labels > *'),
        info: left('#utility-problematic-detail .utility-detail-summary'),
        coverRight: document.querySelector('#utility-problematic-detail .utility-detail-cover').getBoundingClientRect().right,
      };
    });
    expect(Math.abs(edges.label - edges.info)).toBeLessThanOrEqual(0.5);
    expect(edges.label).toBeGreaterThan(edges.coverRight);
  });
}

// A file nothing can be played from: its row holds its one label and, in the values column, the sentence that says
// what is wrong with it, whole and beside (or on a phone below) the label.
for (const variant of [
  { name: 'a desktop', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a phone', width: 420, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
]) {
  test(`a damaged and an empty file say what is wrong beside their label on ${variant.name}`, async ({ page }) => {
    await mountDetail(page, variant);
    await page.evaluate(() => {
      const row = (name, reason, sentence) => ({
        path: name, filename: `${name}.mp3`, file_type: 'MP3', reasons: [reason], current_values: [], problem_sentence: sentence,
        ignorable_reasons: [{ reason, field: 'problem-file', path: name, row_key: `${name}::key` }],
      });
      document.getElementById('utility-problematic-detail').innerHTML = buildDetectedProblemsHtml({
        key: 'loose', name: 'Loose Tracks', problem_reasons: [], album_problem_rows: [], allowed_actions: {},
        tracks: [{ path: 'zeros', title: 'zeros' }, { path: 'empty', title: 'empty' }],
        track_problem_rows: [
          row('zeros', 'Broken Files', 'The file is damaged.'),
          row('empty', 'Broken Files', 'The file is empty.'),
        ],
      });
    });
    const rows = page.locator('#utility-problematic-detail [data-problematic-track-path][data-cdt-row-key]');
    await expect(rows).toHaveCount(2);
    for (const [index, reason, sentence] of [
      [0, 'Broken Files', 'The file is damaged.'], [1, 'Broken Files', 'The file is empty.'],
    ]) {
      await expect(rows.nth(index).locator('.alert-label')).toHaveText([reason]);
      const text = rows.nth(index).locator('[data-problem-sentence]');
      await expect(text).toBeVisible();
      await expect(text).toHaveText(sentence);
      const boxes = await rows.nth(index).evaluate((row) => {
        const box = (selector) => row.querySelector(selector).getBoundingClientRect();
        const [label, words, whole] = [box('.alert-label'), box('[data-problem-sentence]'), row.getBoundingClientRect()];
        return { apart: words.left >= label.right || words.top >= label.bottom, inside: words.right <= whole.right + 0.5 };
      });
      expect(boxes).toEqual({ apart: true, inside: true });
    }
  });
}
