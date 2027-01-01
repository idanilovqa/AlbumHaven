// A wrong cover's detail in Problematic Files: the verdict, the suggested cover with its picture, the searches, what
// was looked at and the one action, all from the parts every detail shares. And the compact notice whose Undo stands
// at its right edge whatever the length of its text.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const indexTemplate = read('music_app/templates/index.html');
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...indexTemplate.matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));
const PICTURE = 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="400" height="400"%3E%3Crect width="400" height="400" fill="teal"/%3E%3C/svg%3E';
const RELEASE = '0b6f1c1e-52a4-4a53-9c1d-6f0e6a4f7d21';

async function mount(page, { width, modalAttributes }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    <div id="utility-modal" ${modalAttributes}><div id="utility-problematic-detail" style="padding: 16px;"></div></div>
    <div id="notice" style="padding: 16px;"></div></body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: {} }, coverLookup: { optimisticAlbumCovers: {} }, utility: {} };
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
    window.buildRemoteCoverLookupImageUrl = (url) => url;
  ` });
  for (const file of ['button-component.js', 'navigation-tree.js', ...['markup-format-helpers', 'alert-components', 'album-artbox', 'compact-data-table',
    'utility-list-builders', 'problematic-detail-builders', 'album-page-link', 'musicbrainz-album-info'].map((name) => `runtime/${name}.js`)]) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
}

const HOSTS = [
  { name: 'the desktop Settings dialog', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a 390 px phone', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
];

for (const host of HOSTS) {
  test(`a wrong cover's detail shows every part in order and fits ${host.name}`, async ({ page }) => {
    await mount(page, host);
    await page.evaluate(({ picture, release }) => {
      document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
        key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
        name: 'The Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995, detail_loaded: true,
        problem_reasons: ['Cover looks wrong'], cover_doubt: 'The picture names another album. Its lettering differs.',
        cover_suggestion: { checked_at: '2031-03-04T12:00:00+00:00', places: ['the web'], cover: { id: `release:${release}`, url: picture,
          source: 'Cover Art Archive', width: 1400, height: 1400, year: 1995, page_url: `https://musicbrainz.org/release/${release}` } },
      });
    }, { picture: PICTURE, release: RELEASE });
    const detail = page.locator('#utility-problematic-detail');
    const parts = [detail.getByText('The picture names another album. Its lettering differs.'), detail.locator('.utility-detail-suggestion img'),
      detail.getByText('Search for it:'), detail.getByText('What was looked at (3)'), detail.getByRole('button', { name: 'Open Cover Look Up' })];
    let below = -1;
    for (const part of parts) {
      await expect(part).toBeVisible();
      const { y } = await part.boundingBox();
      expect(y).toBeGreaterThan(below);
      below = y;
    }
    const art = await detail.locator('.utility-detail-suggestion img').boundingBox();
    expect([Math.round(art.width), Math.round(art.height)]).toEqual([72, 72]);
    await expect(detail.getByText('Cover of your release')).toBeVisible();
    expect(await detail.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
    await detail.getByText('What was looked at (3)').click();
    await expect(detail.getByText('The cover you have')).toBeVisible();
  });

  test(`Undo stands right of a cover notice's text, short or long, in ${host.name}`, async ({ page }) => {
    await mount(page, host);
    for (const message of ['Put in.', 'It names another artist, and the photograph is that of a later edition. '.repeat(5)]) {
      const { text, undo, notice } = await page.evaluate((words) => {
        document.getElementById('notice').innerHTML = buildOnPageAlertHtml({ severity: 'info', role: 'status', title: 'Cover replaced', message: words,
          compact: 'wrapped', actionsPlacement: 'inline', actionsHtml: ButtonComponent.renderButton({ label: 'Undo', variant: 'secondary', size: 'small' }) });
        const box = (selector) => { const { left, right, top, bottom } = document.querySelector(selector).getBoundingClientRect(); return { left, right, top, bottom }; };
        return { text: box('#notice .on-page-alert__message'), undo: box('#notice button'), notice: box('#notice .on-page-alert') };
      }, message);
      expect(undo.left).toBeGreaterThanOrEqual(text.right);
      expect(undo.top).toBeGreaterThanOrEqual(notice.top);
      expect(undo.bottom).toBeLessThanOrEqual(notice.bottom);
      expect(notice.right).toBeLessThanOrEqual(host.width);
    }
  });
}
