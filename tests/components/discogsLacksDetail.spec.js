// "Discogs: Missing the edition" in a Problematic Files detail, on a PC and on a phone: the closest edition, the tracks
// that differ, the search and the buttons, all inside the detail's width.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const albumProblemDetailModules = require('../js/helpers/album-problem-detail-modules.js');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
// The page's own stylesheets, after the shared ones its partials link first.
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...read('music_app/templates/index.html').matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));
const LONG = 'The Song of a Lantern That Followed Us All the Way Home (Alternative Version)';
const LACKS = { album_key: 'lanterns', missing: 'edition', compared: 14, proposed: false, asked: ['the barcode 0123'], seen: [], closest: {
  id: 600, title: 'The Lanterns Followed Us', artist: 'Larkspur Profundo', year: '1995', fits: ['3 of your 4 tracks', 'Same artist'], differs: [],
  album_differs: ['It has 2 discs, your album 1'], discogs_url: 'https://www.discogs.com/release/600', tracks: [
    { position: '1-3', title: LONG, seconds: 200, remote_position: '', remote_title: '', remote_seconds: 0, change: 'absent' },
    { position: '1-4', title: 'Low Tide', seconds: 300, remote_position: '1-4', remote_title: 'Low Tide', remote_seconds: 95, change: 'length' },
    { position: '', title: '', seconds: 0, remote_position: '2-1', remote_title: LONG, remote_seconds: 120, change: 'missing' }] } };

async function mountDetail(page, { width, modalAttributes }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div>
    </body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: {} };
    window.AlbumHavenCapabilities = { allows: () => true };
    window.showToast = () => {};
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
  ` });
  for (const file of [
    'music_app/static/js/button-component.js',
    'music_app/static/js/navigation-tree.js',
    ...['album-artbox', ...albumProblemDetailModules].map((name) => `music_app/static/js/runtime/${name}.js`),
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
  await page.evaluate((lacks) => {
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
      key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
      name: 'The Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995,
      problem_reasons: ['Discogs: Missing the edition'], detail_loaded: true, discogs_lacks: lacks,
    });
  }, LACKS);
  return page.locator('#utility-problematic-detail');
}

for (const variant of [
  { name: 'the desktop Settings dialog', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'the mobile Settings page', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
]) {
  test(`the closest Discogs edition and its differing tracks fit in ${variant.name}, the solid button last`, async ({ page }) => {
    const detail = await mountDetail(page, variant);
    await expect(detail.locator('#problematic-discogs-suggestions .utility-detail-evidence .ui-status-badge')).toHaveText(['3 of your 4 tracks', 'Same artist']);
    await expect(detail.locator('#problematic-discogs-suggestions input')).toBeChecked();
    await expect(detail.locator('#problematic-discogs-tracks [data-cdt-row-key] [data-cdt-column="proposed"]'))
      .toHaveText(['Not on this edition', 'Another length', 'Track 2-1, not in your files']);
    const [keep, apply] = [detail.locator('[data-not-on-discogs]'), detail.locator('[data-discogs-apply]')];
    await expect(keep).toHaveText('Edition not on Discogs');
    await expect(apply).toBeEnabled();
    const [left, right] = [await keep.boundingBox(), await apply.boundingBox()];
    // On one line the solid button is the rightmost; where the two stand on two lines it is the last.
    expect(right.x >= left.x + left.width || right.y >= left.y + left.height).toBe(true);
    const past = await detail.evaluate((node) => {
      const edge = node.getBoundingClientRect().right;
      return [...node.querySelectorAll('*')].filter((part) => part.getBoundingClientRect().width > 1 && part.getBoundingClientRect().right > edge + 1)
        .map((part) => String(part.className) || part.tagName);
    });
    expect(past).toEqual([]);
  });
}
