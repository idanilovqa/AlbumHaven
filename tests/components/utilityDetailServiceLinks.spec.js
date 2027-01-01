// A Problematic Files detail links the pages its findings name (the album's release on MusicBrainz, the edition
// Discogs lists) once, at the top right of its header row; no link row follows the content.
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

const RELEASE = 'https://musicbrainz.org/release/0b6f1c1e-52a4-4a53-9c1d-6f0e6a4f7d21';
const DISCOGS = 'https://www.discogs.com/release/4410021';
const GAPS = { musicbrainz_edition_gaps: { musicbrainz_url: RELEASE, missing_discs: [],
  missing_tracks: [{ disc: 1, position: 4, title: 'Quiet Harbour Lamp', length_seconds: 201, disc_track_count: 9 }] } };
const MISSING = { musicbrainz_edition_missing: { source: 'discogs_edition', discogs_url: DISCOGS } };

async function mountDetail(page, { width, modalAttributes }, findings, reasons) {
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
    'music_app/static/js/runtime/utility-list-builders.js',
    // The album's connected resources, which its detail draws too.
    'music_app/static/js/runtime/problematic-detail-builders.js',
    'music_app/static/js/runtime/album-page-link.js',
    'music_app/static/js/runtime/musicbrainz-album-info.js',
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
  await page.evaluate(({ found, labels }) => {
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
      key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
      name: 'The Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995,
      problem_reasons: labels, detail_loaded: true, ...found,
    });
  }, { found: findings, labels: reasons });
}

const HOSTS = [
  { name: 'the desktop Settings dialog', width: 1440, modalAttributes: 'data-active-tab="problematic-files"' },
  { name: 'a 390 px phone', width: 390, modalAttributes: 'class="is-mobile-page" data-active-tab="problematic-files"' },
];
const DETAILS = [
  { name: 'both pages', findings: { ...GAPS, ...MISSING }, reasons: ['MBID: Missing tracks', 'MBID: Edition missing on MusicBrainz'],
    links: [['Open this edition on MusicBrainz', RELEASE], ['Open this edition on Discogs', DISCOGS]] },
  { name: 'only the MusicBrainz release', findings: GAPS, reasons: ['MBID: Missing tracks'],
    links: [['Open this edition on MusicBrainz', RELEASE]] },
  { name: 'only the Discogs edition', findings: MISSING, reasons: ['MBID: Edition missing on MusicBrainz'],
    links: [['Open this edition on Discogs', DISCOGS]] },
];

test('an album detail\'s buttons stand on one line, MusicBrainz first', async ({ page }) => {
  await mountDetail(page, HOSTS[0], GAPS, ['MBID: Missing tracks']);
  const row = await page.evaluate(() => {
    const actions = document.querySelector('.utility-detail-header-actions');
    const context = document.createElement('div');
    context.className = 'utility-detail-context-actions';
    context.innerHTML = ['Open folder', 'Fetch cover', 'Edit Tags'].map((ariaLabel) => ButtonComponent.renderActionButton({
      ariaLabel, icon: 'cover', presentation: 'bare', className: 'album-details-header__action' })).join('');
    actions.querySelector('.utility-detail-service-actions').innerHTML = buildDetailServiceLinksHtml({ name: 'Example' }, { search: true });
    actions.append(context);
    return [...actions.querySelectorAll('button')].map((button) => {
      const box = button.getBoundingClientRect();
      return { label: button.getAttribute('aria-label'), left: box.left, middle: box.top + box.height / 2 };
    });
  });
  expect(row.map((button) => button.label)).toEqual(['Find on MusicBrainz', 'Find on Discogs', 'Open folder', 'Fetch cover', 'Edit Tags']);
  row.slice(1).forEach((button, index) => {
    expect(button.left).toBeGreaterThan(row[index].left);
    expect(Math.abs(button.middle - row[index].middle)).toBeLessThanOrEqual(1);
  });
});

for (const host of HOSTS) {
  for (const shape of DETAILS) {
    test(`a detail with ${shape.name} links them at the top right of its header in ${host.name}`, async ({ page }) => {
      await mountDetail(page, host, shape.findings, shape.reasons);
      const detail = page.locator('#utility-problematic-detail');
      const links = detail.locator('a.ui-external-link');
      await expect(links).toHaveCount(shape.links.length);
      for (const [index, [label, href]] of shape.links.entries()) {
        await expect(links.nth(index)).toBeVisible();
        await expect(links.nth(index)).toHaveAttribute('aria-label', label);
        await expect(links.nth(index)).toHaveAttribute('href', href);
      }
      // Every link belongs to the header's one action row; the sections under it draw none.
      await expect(detail.locator('.utility-detail-header .utility-detail-service-actions a.ui-external-link'))
        .toHaveCount(shape.links.length);
      await expect(detail.locator('.utility-detected-actions')).toHaveCount(0);
      if (shape.findings.musicbrainz_edition_missing) {
        await expect(detail).toContainText('MusicBrainz lacks this edition; Discogs has it.');
      }
      const box = await page.evaluate(() => {
        const rect = (node) => node.getBoundingClientRect();
        const scope = document.getElementById('utility-problematic-detail');
        const header = rect(scope.querySelector('.utility-detail-header'));
        const title = rect(scope.querySelector('.utility-detail-title'));
        const summary = rect(scope.querySelector('.utility-detail-summary'));
        const found = [...scope.querySelectorAll('a.ui-external-link')].map(rect);
        const padding = parseFloat(getComputedStyle(scope.querySelector('.utility-detail-header')).paddingRight) || 0;
        return { header, title, summary, found, right: header.right - padding,
          viewport: document.documentElement.clientWidth, labels: rect(scope.querySelector('.utility-album-problem-labels')) };
      });
      for (const link of box.found) {
        expect(link.width).toBeGreaterThan(0);
        // In the header row with the title: at its top, beside the summary, never under the content.
        expect(link.top).toBeGreaterThanOrEqual(box.header.top - 0.5);
        expect(link.top).toBeLessThan(box.title.bottom);
        expect(link.bottom).toBeLessThanOrEqual(box.labels.top + 0.5);
        expect(link.left).toBeGreaterThanOrEqual(box.summary.right - 0.5);
        expect(link.right).toBeLessThanOrEqual(box.viewport);
      }
      // Right-aligned, side by side on one line.
      expect(Math.abs(box.found[box.found.length - 1].right - box.right)).toBeLessThanOrEqual(1);
      if (box.found.length > 1) {
        expect(Math.abs(box.found[0].top - box.found[1].top)).toBeLessThanOrEqual(0.5);
        expect(box.found[0].right).toBeLessThanOrEqual(box.found[1].left);
      }
    });
  }
}

// The gaps between a header's name, artist and year, top to bottom.
const headerGaps = () => {
  const [title, artist, year] = [...document.querySelectorAll('#utility-problematic-detail .utility-detail-summary > *')]
    .map((node) => node.getBoundingClientRect());
  return [artist.top - title.bottom, year.top - artist.bottom];
};

for (const host of HOSTS) {
  test(`a detail header's name, artist and year stand at one gap in ${host.name}`, async ({ page }) => {
    await mountDetail(page, host, GAPS, ['MBID: Missing tracks']);
    const summary = page.locator('#utility-problematic-detail .utility-detail-summary');
    await expect(summary.locator('.utility-detail-title .ui-text-link')).toHaveText('The Lanterns Followed Us');
    const labelled = await page.evaluate(headerGaps);
    expect(labelled[0]).toBeGreaterThan(0);
    expect(Math.abs(labelled[0] - labelled[1])).toBeLessThanOrEqual(0.5);

    // The header as an ordinary album's detail draws it, with its further lines and buttons.
    await page.evaluate(() => {
      document.getElementById('utility-problematic-detail').innerHTML = buildUtilityAlbumDetailHeaderHtml({
        cover: '<span></span>', title: 'The Lanterns Followed Us', artist: 'Larkspur Profundo', year: 1995,
        meta: '<div class="utility-detail-meta">Tracks: 9</div><div class="utility-detail-meta">File types: FLAC</div>',
        actions: `<div class="utility-detail-service-actions">${buildDetailServiceLinksHtml({ name: 'Example' }, { search: true })}</div>`,
      });
    });
    const ordinary = await page.evaluate(headerGaps);
    expect(Math.abs(ordinary[0] - ordinary[1])).toBeLessThanOrEqual(0.5);
    expect(Math.abs(ordinary[0] - labelled[0])).toBeLessThanOrEqual(0.5);
  });
}
