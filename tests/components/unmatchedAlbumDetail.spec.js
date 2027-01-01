// The Problematic Files detail of an album matched with no release: the compare table, the suggestions to pick from and
// the buttons at its end, drawn with the app's own stylesheets on a computer and on a phone. Invented albums.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
// The page's own stylesheets, after the shared ones its partials link first.
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...read('music_app/templates/index.html').matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));
const RELEASE = '11111111-1111-4111-8111-111111111111';
const OTHER = '22222222-2222-4222-8222-222222222222';
const SONGS = ['Cedar Lantern', 'Harbour Bell', 'Winter Mile'];
const suggestion = (mbid, title, finding, changes) => ({
  reference: `https://musicbrainz.org/release/${mbid}`, url: `https://musicbrainz.org/release/${mbid}`, release_mbid: mbid, title, artist: 'Harbourline',
  year: '1998', track_count: 3, evidence: ['All 3 lengths', 'Artist', 'Year'], titles_proven_by: { site: 'Discogs', url: 'https://www.discogs.com/release/77' },
  comparison: { finding, paired: 3, lengths: 3, rows: SONGS.map((song, index) => ({ key: `file-${index}`, position: String(index + 1), title: song, seconds: 200,
    remote_title: changes[index]?.field === 'title' ? changes[index].new : song, remote_seconds: 200, change: changes[index] || null })) } });
const MATCHES = [
  suggestion(RELEASE, 'Harbour Lights', 'rename', { 1: { field: 'title', old: 'Harbour Bell', new: 'Bell of the Harbour' } }),
  suggestion(OTHER, 'Harbour Lights (Tour Edition)', 'reorder', { 1: { field: 'position', old: '2', new: '3' }, 2: { field: 'position', old: '3', new: '2' } }),
];
const ICON = '/static/images/icons/bandcamp-button-circle-aqua-64.png';
const RESEARCH = { verdict: 'not_sure', provider: 'claude', searches: 4, reason: 'A review names the demo.', check_note: null, replacements: [],
  pages: [{ url: 'https://harbourline.bandcamp.com/album/lights', site: 'Bandcamp', icon: ICON, fit: { title: 'Harbour Lights Rehearsals and Other Early Recordings', artist: 'Harbourline',
    files: 3, listed: 4, same: 2, by_title: 0, apart: [{ title: 'Winter Mile', seconds: 73 }], apart_count: 1, has_lengths: true, from_search: false } }],
  related: [{ url: 'https://a-site-with-a-rather-long-name.example/harbourline', site: 'a-site-with-a-rather-long-name.example' }, { url: 'https://harbourline.bandcamp.com/music', site: 'Bandcamp', icon: ICON }] };

async function mount(page, { width, modalAttributes }) {
  await page.setViewportSize({ width, height: 1000 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div></body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.evaluate(([matches, research]) => {
    const album = { key: 'musicbrainz-album:lights', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lights', name: 'Harbour Lights',
      album_artist: 'Harbourline', year: 1998, problem_reasons: ['MBID: Album not found'], detail_loaded: true, musicbrainz_resources: [], musicbrainz_matches: matches, musicbrainz_research: research };
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: { problematicFiles: [album], selectedProblematicKey: album.key } };
    window.AlbumHavenCapabilities = { allows: () => true };
    window.showToast = () => {};
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
    window.musicBrainzCorrectionListItems = () => [];
    window.getUtilityModalElements = () => ({ overlay: { hidden: false }, detail: document.getElementById('utility-problematic-detail') });
    window.renderProblematicFiles = () => { window.getUtilityModalElements().detail.innerHTML = buildMusicBrainzAlbumProblemDetail(album); };
  }, [MATCHES, RESEARCH]);
  for (const file of ['button-component', 'navigation-tree', 'runtime/markup-format-helpers', 'runtime/alert-components', 'runtime/album-artbox', 'runtime/compact-data-table',
    'runtime/album-details-components', 'runtime/problematic-detail-builders', 'runtime/album-research', 'runtime/utility-list-builders', 'runtime/album-page-link', 'runtime/unmatched-album-detail',
    'runtime/musicbrainz-album-info', 'runtime/musicbrainz-contributions']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', `${file}.js`) });
  }
  await page.evaluate(() => {
    document.addEventListener('change', (event) => handleMusicBrainzArtistProblemEvent(event));
    window.renderProblematicFiles();
  });
}

for (const host of [
  { name: 'the desktop Settings dialog', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a 390 px phone', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
]) {
  test(`an unmatched album's picked suggestion is compared with its tracks in ${host.name}`, async ({ page }) => {
    await mount(page, host);
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.getByText('Track title: Harbour Bell → Bell of the Harbour', { exact: true })).toBeVisible();
    await expect(detail.getByText('Position: 2 → 3', { exact: true })).toHaveCount(0);

    await detail.getByText('Harbour Lights (Tour Edition)', { exact: true }).click();
    await expect(detail.locator('[data-detail-suggestion]:checked')).toHaveAttribute('value', `https://musicbrainz.org/release/${OTHER}`);
    await expect(detail.getByText('Position: 2 → 3', { exact: true })).toBeVisible();
    await expect(detail.getByText(/^Track title:/)).toHaveCount(0);
    const wider = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(wider).toBeLessThanOrEqual(0);
  });

  test(`an unmatched album's buttons end with the solid Apply in ${host.name}`, async ({ page }) => {
    await mount(page, host);
    const buttons = page.locator('#utility-problematic-detail .utility-detected-actions button');
    await expect(buttons).toHaveText(['Fix titles on MusicBrainz', 'Add to MusicBrainz', 'Apply']);
    const [fix, add, apply] = await buttons.evaluateAll((all) => all.map((button) => {
      const box = button.getBoundingClientRect();
      return { left: box.left, top: box.top, right: box.right, fill: getComputedStyle(button).backgroundColor };
    }));
    expect(apply.left >= add.right || apply.top > add.top).toBe(true);
    expect(apply.right).toBeGreaterThanOrEqual(Math.max(fix.right, add.right));
    expect(apply.fill).not.toBe(add.fill);
    expect(add.fill).toBe(fix.fill);
    await expect(page.locator('#utility-problematic-detail').getByRole('link', { name: /^Search (MusicBrainz|Discogs|Google|Yandex) for Harbourline Harbour Lights$/ })).toHaveCount(4);
  });
}

for (const width of [1440, 375]) {
  test(`suggested web pages and every page looked at are opened by their site's badge at ${width} px`, async ({ page }) => {
    await mount(page, { width, modalAttributes: `${width < 720 ? 'class="is-mobile-page" ' : ''}data-active-tab="problematic-files"` });
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.getByRole('status').filter({ hasText: 'No certain match' })).toContainText('A review names the demo.');
    const pages = detail.getByRole('table', { name: 'Suggested web pages' });
    await expect(pages).toContainText('\u201cWinter Mile\u201d differs by 1:13');
    await expect(pages).toContainText('2 of 3 lengths');
    await expect(pages.locator('input')).toHaveCount(0);
    const badges = [pages.getByRole('link', { name: /^Open Harbour Lights Rehearsals .* on Bandcamp$/ }),
      detail.locator('.utility-detail-looked-at').getByRole('link', { name: 'a-site-with-a-rather-long-name.example' }),
      detail.locator('.utility-detail-looked-at').getByRole('link', { name: 'Bandcamp' })];
    for (const badge of badges) {
      await expect(badge).toBeVisible();
      await expect(badge).toHaveAttribute('href', /^https:/);
      await badge.scrollIntoViewIfNeeded();
      const box = await badge.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      await badge.hover();
      expect(await badge.evaluate((node) => getComputedStyle(node).backgroundColor)).toBe('rgba(0, 0, 0, 0)');
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}
