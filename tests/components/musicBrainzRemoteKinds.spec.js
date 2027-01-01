const fs = require('node:fs');
const path = require('node:path');
const { expect, test } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const indexTemplate = read('music_app/templates/index.html');
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...indexTemplate.matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));
const LENGTHS = { field: 'track length', missing: 2, total: 9, rows: [
  { disc_number: 1, track_number: 3, title_here: 'Quiet Harbour Lamp', title_musicbrainz: 'Quiet Harbour Lamp', length_here: 201 },
  { disc_number: 1, track_number: 7, title_here: 'Paper Boats at Dusk', title_musicbrainz: 'Paper Boats at Dusk (reprise for two harps and a lantern)', length_here: 344 }] };
const COPIED = { album_key: 'lanterns', release_mbid: '0b6f1c1e-52a4-4a53-9c1d-6f0e6a4f7d21', tracks: [
  { disc: 1, position: 5, title: 'Interlude', length_s: 162, local_s: 100 }, { disc: 1, position: 8, title: 'Interlude', length_s: 162, local_s: 171 }] };
const HOSTS = [
  { name: 'desktop', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'phone-390', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
];

async function openDetail(page, host) {
  await page.setViewportSize({ width: host.width, height: 900 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${host.modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div>
    </body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: {} };
    window.showToast = () => {};
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
  ` });
  for (const file of ['button-component.js', 'navigation-tree.js', 'runtime/markup-format-helpers.js', 'runtime/alert-components.js',
    'appearance-palettes.js', 'appearance-backgrounds.js', 'runtime/album-artbox.js', 'runtime/compact-data-table.js',
    'runtime/utility-list-builders.js', 'runtime/problematic-detail-builders.js', 'runtime/album-page-link.js', 'runtime/musicbrainz-album-info.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  await page.evaluate((found) => {
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
      key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
      name: 'The Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995,
      problem_reasons: ['MBID: Remote info update needed'], detail_loaded: true, ...found,
    });
  }, { musicbrainz_remote_reasons: ['genre'], musicbrainz_remote_lengths: LENGTHS, musicbrainz_copied_lengths: COPIED });
}

// Each kind of the label's problems stands under its own heading, clear of the block above it.
for (const host of HOSTS) {
  test(`the kinds of remote info an album lacks stand apart under their headings, ${host.name}`, async ({ page }) => {
    await openDetail(page, host);
    const kinds = page.locator('[data-musicbrainz-remote-kind]');
    await expect(kinds.getByRole('heading')).toHaveText(['Genre', 'Missing track lengths', 'Repeated track lengths']);
    await expect(kinds.first()).toContainText('MusicBrainz has no genre for this album.');
    const boxes = await kinds.evaluateAll((nodes) => nodes.map((node) => {
      const { top } = node.querySelector('h4').getBoundingClientRect();
      return { top, bottom: node.lastElementChild.getBoundingClientRect().bottom };
    }));
    for (let index = 1; index < boxes.length; index += 1) {
      expect(boxes[index].top - boxes[index - 1].bottom, `the gap above heading ${index + 1}`).toBeGreaterThanOrEqual(18);
    }
  });
}

// On a phone each track is one cell: number and title on one line, then each length with its column's name.
test('a phone names each track length and keeps the number beside the title', async ({ page }) => {
  await openDetail(page, HOSTS[1]);
  for (const [kind, rows] of [
    ['lengths', ['3. Quiet Harbour LampLength here: 3:21 · On MusicBrainz: No length',
      '7. Paper Boats at DuskTitle on MusicBrainz: Paper Boats at Dusk (reprise for two harps and a lantern)Length here: 5:44 · On MusicBrainz: No length']],
    ['copied', ['5. InterludeOn MusicBrainz: 2:42 · Your file: 1:40', '8. InterludeOn MusicBrainz: 2:42 · Your file: 2:51']],
  ]) {
    const table = page.locator(`[data-musicbrainz-remote-kind="${kind}"]`).getByRole('table');
    const cells = table.locator('.compact-data-table-row > :visible');
    await expect(cells).toHaveText(rows);
    for (const cell of await cells.all()) {
      const drawn = await cell.evaluate((node) => {
        const title = node.querySelector('.utility-track-problem-file');
        const words = document.createRange();
        words.selectNodeContents(title);
        const table = node.closest('[role="table"]');
        const box = node.getBoundingClientRect();
        const texts = [...node.querySelectorAll('span')].map((span) => span.getBoundingClientRect());
        return {
          titleLines: new Set([...words.getClientRects()].map((line) => Math.round(line.top))).size,
          cut: texts.some((text) => text.right > box.right + 0.5 || text.left < box.left - 0.5 || text.bottom > box.bottom + 0.5),
          scrolls: table.scrollWidth > table.clientWidth, right: box.right,
        };
      });
      expect(drawn).toEqual({ titleLines: 1, cut: false, scrolls: false, right: expect.any(Number) });
      expect(drawn.right).toBeLessThanOrEqual(390);
    }
  }
});
