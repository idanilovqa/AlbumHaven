// The library owner's manual MusicBrainz lookups (Delivery 2, S5).
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const albumProblemDetailModules = require('../js/helpers/album-problem-detail-modules.js');

const root = path.join(__dirname, '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const { renderActionButton } = require('../../music_app/static/js/button-component.js');
const indexTemplate = read('music_app/templates/index.html');
// The page's own stylesheets, after the shared ones its partials link first.
const stylesheets = [...['css/appearance-backgrounds.css', 'css/button-component.css', 'css/navigation-tree.css'].map((file) => [, file]),
  ...indexTemplate.matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));
const drawerRuntime = read('music_app/static/js/runtime/cover-lookup-modal-and-drawer.js');
const cardStart = drawerRuntime.indexOf('const NOTIFICATION_CARD_TITLES');
// The builder ends at its first closing brace line; line endings follow the checkout (CRLF on Windows).
const cardBuilder = drawerRuntime.slice(cardStart).match(/^[\s\S]*?\r?\n\}\r?\n/)[0];
const MBID = '6f3c2a1e-1111-4222-8333-444455556b51';

// The popup exactly as the template writes it, with the shared close button rendered.
function resultsModalMarkup() {
  const block = read('music_app/templates/partials/confirm-modals.html')
    .match(/<div class="confirm-modal musicbrainz-lookup-results-modal"[\s\S]*$/)[0];
  const glyph = block.match(/{% call action_button\('Close MusicBrainz lookup results'[\s\S]*?%}(<svg[\s\S]*?<\/svg>){% endcall %}/)[1];
  const close = renderActionButton({
    ariaLabel: 'Close MusicBrainz lookup results', className: 'musicbrainz-lookup-results-close',
    attributes: { 'data-close-musicbrainz-lookup-results': '1' },
  }).replace('<span class="action-button__icon" aria-hidden="true"></span>', glyph);
  return block.replace(/{% call action_button\('Close MusicBrainz lookup results'[\s\S]*?{% endcall %}/, close)
    .replace(' hidden>', '>');
}

async function mount(page, body, { width = 1440, height = 900 } = {}) {
  await page.setViewportSize({ width, height });
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    <script id="navigation-tree-item-template" type="text/plain">${read('music_app/templates/components/navigation-tree-item.html')}</script>
    ${body}</body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.addScriptTag({ content: `
    window.state = { status: { allowed_actions: { 'catalogue.enrichment.request': true } }, coverLookup: {}, utility: {} };
    window.showToast = () => {};
    // The cover URL helpers live in modal-and-overlay-helpers.js, not loaded here: no cover art.
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
  ` });
  for (const file of [
    'music_app/static/js/button-component.js',
    'music_app/static/js/navigation-tree.js',
    ...['album-artbox', ...albumProblemDetailModules, 'cover-lookup-notification-helpers', 'musicbrainz-lookups'].map((name) => `music_app/static/js/runtime/${name}.js`),
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
  await page.addScriptTag({ content: cardBuilder });
  // The server's lookup list said a lookup can run (lookups_available).
  await page.addScriptTag({ content: 'musicBrainzLookups.lookupsAvailable = true;' });
}

test('F1: the album menu ends after its longest item, every item on its own row, in full MusicBrainz wording', async ({ page }) => {
  await mount(page, '<div id="album-card-context-menu" class="album-card-context-menu" style="left: 495px; top: 313px;"></div>'
    + '<div id="artist-tree-context-menu" class="album-card-context-menu" style="left: 40px; top: 40px;">'
    + '<button type="button" class="album-card-context-menu-item">Scroll to this artist</button></div>');
  const geometry = await page.evaluate(() => {
    const menu = document.getElementById('album-card-context-menu');
    menu.innerHTML = [
      '<button type="button" class="album-card-context-menu-item">Open in File Explorer</button>',
      '<button type="button" class="album-card-context-menu-item">Edit Tags</button>',
      '<button type="button" class="album-card-context-menu-item">Mark as a version</button>',
      ...buildAlbumMenuMusicBrainzItems(),
    ].join('');
    const box = menu.getBoundingClientRect();
    const items = [...menu.querySelectorAll('button')].map((item) => {
      const range = document.createRange();
      range.selectNodeContents(item);
      const text = range.getBoundingClientRect();
      const rect = item.getBoundingClientRect();
      return { label: item.textContent, top: rect.top, left: rect.left, textLeft: text.left, textRight: text.right };
    });
    const tree = document.getElementById('artist-tree-context-menu').getBoundingClientRect();
    const treeItem = document.querySelector('#artist-tree-context-menu button');
    const range = document.createRange();
    range.selectNodeContents(treeItem);
    return { left: box.left, right: box.right, items, treeWidth: tree.width, treeTextWidth: range.getBoundingClientRect().width };
  });
  const longest = Math.max(...geometry.items.map((item) => item.textRight));
  expect(geometry.right - longest).toBeLessThanOrEqual(17);
  expect(geometry.right - longest).toBeGreaterThanOrEqual(15);
  for (const item of geometry.items) expect(item.textLeft - geometry.left).toBeCloseTo(17, 0);
  const tops = geometry.items.map((item) => item.top);
  expect(new Set(tops).size).toBe(tops.length);
  expect(geometry.items.map((item) => item.label).join('|')).not.toMatch(/\bMB\b/);
  // The artist-tree menu shares the component: its one short item keeps the 180px minimum.
  expect(geometry.treeWidth).toBeCloseTo(Math.max(180, geometry.treeTextWidth + 34), 0);
  await expect(page.locator('#album-card-context-menu .account-menu-separator')).toBeVisible();
});

test('the album menu holds MusicBrainz Info from its first frame, asks nothing and keeps its box', async ({ page }) => {
  await mount(page, '<div id="album-card-context-menu" class="album-card-context-menu" style="left: 495px; top: 313px;"></div>');
  const requests = [];
  page.on('request', (request) => requests.push(request.url()));
  const read = () => {
    const menu = document.getElementById('album-card-context-menu');
    const box = menu.getBoundingClientRect();
    return { labels: [...menu.querySelectorAll('button')].map((item) => item.textContent),
      box: [box.left, box.top, box.width, box.height] };
  };
  for (const [album, label] of [
    [{ key: 'k1', has_musicbrainz_id: true }, 'Edit MusicBrainz ID'], [{ key: 'k2' }, 'Add MusicBrainz Release Group ID'],
  ]) {
    await page.evaluate((shown) => {
      window.AlbumHavenCapabilities = { allows: (action) => action === 'library.album_identity.edit' };
      document.getElementById('album-card-context-menu').innerHTML = [
        '<button type="button" class="album-card-context-menu-item">Edit Tags</button>',
        ...buildAlbumMenuMusicBrainzItems(), ...buildAlbumMenuMusicBrainzInfoItems(shown),
      ].join('');
    }, album);
    const first = await page.evaluate(read);
    expect(first.labels).toEqual(['Edit Tags', 'Search MusicBrainz for the artist', 'Search MusicBrainz for the album', label]);
    await page.evaluate(() => new Promise((resolve) => { requestAnimationFrame(() => requestAnimationFrame(resolve)); }));
    expect(await page.evaluate(read)).toEqual(first);
  }
  expect(requests).toEqual([]);
});

// MusicBrainz Info in the shared form dialog: wide where its content needs the room, never scrolling sideways.
const LONG = 'The Unfinished Correspondence of Evening Lanterns and Other Harbour Songs (Deluxe Anniversary Edition)';
async function openInfoWindow(page, width, options = null) {
  const modal = read('music_app/templates/partials/app-form-modal.html').replace(/{%[^]*?%}|{{[^]*?}}/g, '');
  await mount(page, modal, { width, height: 844 });
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/dialog-component.css') });
  for (const file of ['runtime/browser-dialog-helpers.js', 'runtime/album-page-link.js', 'runtime/musicbrainz-album-info.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  await page.evaluate(({ long, plain }) => {
    if (plain) { void showAppFormDialog(plain); return; }
    const mbid = (n) => `0e2e0001-0000-4000-8000-0000000001${n}`;
    const info = { album: { album_key: 'k1', title: long, artist: 'Harbourline' }, revision: 'r1', unlinked: false,
      identity: { artist_mbid: mbid(10), name: `Harbourline and ${long}`, disambiguation: 'Swedish trio' },
      release: { state: 'release', release_group_mbid: mbid(11), release_mbid: mbid(12), title: long, year: 1998 },
      discogs_release: { id: 9100901, title: `${long}_${'Unbroken'.repeat(12)}`, year: 1998, labels: [{ name: 'Pier Records', catno: 'PR 7' }],
        formats: ['CD'], country: 'Sweden', matches_on: ['Track titles', 'Track lengths'] }, suggestions: [], sound: null,
      resources: [{ source: 'discogs', url: 'https://www.discogs.com/release/9100901', site: 'Discogs', title: long, how: 'found by the app', removable: false },
        { source: 'web', url: 'https://shop.example/lights', site: 'shop.example', title: 'Harbour Lights', how: 'added by you', removable: true }] };
    window.fetch = async () => ({ ok: true, status: 200, json: async () => info });
    void openMusicBrainzAlbumInfo('k1');
  }, { long: LONG, plain: options });
  const dialog = page.locator('#app-form-modal .confirm-modal-dialog');
  await expect(dialog).toBeVisible();
  return dialog;
}
const sideways = (page) => page.evaluate(() => [...document.querySelectorAll('#app-form-modal, #app-form-modal *')]
  // A table's header kept for screen readers alone is 1 px wide and cut off: nobody can scroll it.
  .filter((node) => node.clientWidth > 1 && node.scrollWidth > node.clientWidth + 1 && getComputedStyle(node).overflowX !== 'visible')
  .map((node) => node.id || node.className));

for (const width of [1440, 390]) {
  test(`MusicBrainz Info at ${width} px gives wide content its room and never scrolls sideways`, async ({ page }) => {
    const dialog = await openInfoWindow(page, width);
    // A stand-in for a later delivery's block: the shared table with two wide columns, as a table of resources is.
    await page.evaluate((long) => {
      document.querySelector('.musicbrainz-info').insertAdjacentHTML('beforeend', buildMusicBrainzIdentityTableHtml({
        rows: [1, 2, 3].map((n) => ({ mbid: `0e2e0001-0000-4000-8000-00000000020${n}`, name: `${long} ${n}`, facts: '1998',
          evidence: 'Title and 18 tracks agree', url: `https://musicbrainz.org/release-group/0e2e0001-0000-4000-8000-00000000020${n}` })),
        selectedMbid: null, ariaLabel: 'Stand-in resources', targetLabel: 'Resource / MBID', mobile: 'stack',
        inputName: 'stand-in', id: 'stand-in-resources', linkTitle: 'Open page' }));
    }, LONG);
    const box = await dialog.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    if (width === 1440) expect(box.width).toBe(1000);
    else expect(box.width).toBe(390);
    expect(await sideways(page)).toEqual([]);
    // Nothing inside reaches past the window's content.
    const past = await page.evaluate(() => {
      const edge = document.getElementById('app-form-content').getBoundingClientRect().right;
      return [...document.querySelectorAll('#app-form-content *')].filter((node) => node.getBoundingClientRect().right > edge + 1)
        .map((node) => node.className || node.tagName);
    });
    expect(past).toEqual([]);
    await expect(page.locator('#stand-in-resources')).toBeVisible();
    await expect(page.locator('#app-form-submit')).toBeVisible();
    await expect(page.locator('#app-form-cancel')).toBeVisible();
  });
}

for (const width of [1440, 390]) {
  test(`MusicBrainz Info at ${width} px: sections fold, a sheet's names share one column, a resource is one line`, async ({ page }) => {
    const dialog = await openInfoWindow(page, width);
    const discogs = dialog.locator('details.utility-section-fold').filter({ has: page.getByRole('heading', { name: 'Discogs', exact: true }) });
    await expect(discogs.locator('.fact-sheet__name')).toHaveText(['Release', 'Label', 'Format', 'Country', 'Matches on']);
    const lefts = await discogs.locator('.fact-sheet__value').evaluateAll((values) => values.map((value) => Math.round(value.getBoundingClientRect().left)));
    expect(new Set(lefts).size).toBe(1);
    // The chevron stands left of the name.
    const [chevron, name] = await discogs.locator('summary').evaluate((summary) => ['svg', 'h4'].map((part) => summary.querySelector(part).getBoundingClientRect().left));
    expect(chevron).toBeLessThan(name);
    await discogs.locator('summary').click();
    await expect(discogs.locator('.fact-sheet')).toBeHidden();

    const row = dialog.locator('[data-album-resource="1"]');
    const shown = await row.evaluate((node) => ['.ui-status-badge', '[data-album-resource-open]', '[data-album-resource-remove]'].map((part) => {
      const box = node.querySelector(part).getBoundingClientRect();
      return { left: box.left, middle: box.top + box.height / 2 };
    }));
    shown.slice(1).forEach((box, index) => {
      expect(box.left).toBeGreaterThan(shown[index].left);
      expect(Math.abs(box.middle - shown[0].middle)).toBeLessThanOrEqual(2);
    });
    await expect(row.locator('a')).toHaveCount(0);
    await expect(dialog.locator('[data-album-resource="0"] [data-album-resource-remove]')).toHaveCount(0);
  });
}

test('MusicBrainz Info at 375 px: each service has its own field, and its button goes under it', async ({ page }) => {
  const dialog = await openInfoWindow(page, 375);
  const fields = dialog.locator('[data-detail-link-field]');
  await expect(fields.locator('label')).toHaveText(['MusicBrainz release group or release', 'Discogs release', 'Another web page']);
  await expect(fields.locator('[data-detail-link-connect]')).toHaveCount(2);
  for (const kind of ['discogs-release', 'web-page']) {
    const field = dialog.locator(`[data-detail-link-field="${kind}"]`);
    await field.scrollIntoViewIfNeeded();
    const input = await field.locator('.musicbrainz-manual-field').boundingBox();
    const connect = await field.locator('[data-detail-link-connect]').boundingBox();
    expect(input.width).toBeGreaterThanOrEqual(200);
    expect(connect.x + connect.width).toBeLessThanOrEqual(375);
    expect(connect.width, 'as wide as its word').toBeLessThan(120);
  }
  expect(await sideways(page)).toEqual([]);

  const discogs = dialog.locator('[data-detail-link-field="discogs-release"]');
  await discogs.locator('input').fill('https://shop.example/lights');
  await expect(discogs.locator('[data-detail-link-helper]')).toHaveText('This is not a Discogs link. Paste it in the web page field.');
  await expect(discogs.locator('[data-detail-link-connect]')).toBeDisabled();
  await discogs.locator('input').fill('https://www.discogs.com/release/4411-Lights');
  await expect(discogs.locator('[data-detail-link-connect]')).toBeEnabled();
  await expect(discogs.locator('[data-detail-link-open] a')).toHaveAttribute('href', 'https://www.discogs.com/release/4411');
});

test('an ordinary form keeps the dialog\'s own width', async ({ page }) => {
  const dialog = await openInfoWindow(page, 1440, { title: 'Ordinary', contentHtml: '<p>One line.</p>' });
  expect((await dialog.boundingBox()).width).toBe(440);
});

test('G2: Problematic Files adds the lookups beside Assign MBID, and the pasted MBID uses the app field', async ({ page }) => {
  await mount(page, '<div id="utility-modal"><div id="utility-problematic-detail" style="width: 760px; padding: 16px;"></div></div>');
  await page.evaluate(() => {
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzArtistProblemDetail({
      key: 'musicbrainz-artist:7', local_artist_id: 7, name: 'Kestrel Arden', problem_reasons: ['MBID: Not found'],
      musicbrainz_detail: { local_artist_id: 7, local_artist_name: 'Kestrel Arden', problem_reason_code: 'musicbrainz_artist_not_found',
        unresolved_reason: 'MBID: Not found', local_album_count: 2, actions_available: true, artist_mbid: null },
      musicbrainz_ui: { manualValue: '' },
    });
  });
  const detail = page.locator('#utility-problematic-detail');
  const buttons = detail.locator('.utility-detected-actions button');
  await expect(buttons).toHaveText(['Search MusicBrainz for the artist', 'Assign MBID']);
  const field = await page.evaluate(() => {
    const control = document.querySelector('.musicbrainz-manual-field .search-field-control').getBoundingClientRect();
    const input = document.getElementById('musicbrainz-manual-artist').getBoundingClientRect();
    const link = document.querySelector('.search-field-action [aria-label="Open entered artist on MusicBrainz"]').getBoundingClientRect();
    const style = getComputedStyle(document.getElementById('musicbrainz-manual-artist'));
    return { control, input, link, inputBorder: style.borderTopWidth, inputBackground: style.backgroundColor };
  });
  // One field surface encloses the input and its open-link action.
  expect(field.link.right).toBeLessThanOrEqual(field.control.right);
  expect(field.link.left).toBeGreaterThanOrEqual(field.input.right - 1);
  expect(field.inputBorder).toBe('0px');
  expect(field.inputBackground).toBe('rgba(0, 0, 0, 0)');
  await expect(detail.getByLabel('MusicBrainz artist URL or MBID', { exact: true })).toHaveAttribute('placeholder', 'Paste artist URL or MBID');
});

test('G1: an album MusicBrainz has no release of shows its label and the album lookups', async ({ page }) => {
  await mount(page, '<div id="utility-modal"><div id="utility-problematic-detail" style="width: 760px; padding: 16px;"></div></div>');
  await page.evaluate(() => {
    window.state.coverLookup.optimisticAlbumCovers = {};
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzAlbumProblemDetail({
      key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
      name: '...And the Lanterns Followed Us', album_artist: 'Larkspur Profundo', year: 1995,
      problem_reasons: ['MBID: Album not found'], detail_loaded: false,
    });
  });
  const detail = page.locator('#utility-problematic-detail');
  await expect(detail.locator('.utility-detail-title')).toHaveText('...And the Lanterns Followed Us');
  await expect(detail.locator('.utility-album-problem-labels')).toHaveText('MBID: Album not found');
  await expect(detail.locator('.utility-detail-looked-at__detail')).toHaveText(['No release fits this album']);
  await expect(detail.locator('.utility-detected-actions button'))
    .toHaveText(['Look up again']);
  const searches = detail.locator('.utility-detail-search a');
  await expect(searches).toHaveText(['MusicBrainz', 'Discogs', 'Google', 'Yandex']);
  for (const link of await searches.all()) {
    await expect(link).toHaveAttribute('href', /^https:\/\//);
    await expect(link).toHaveAttribute('target', '_blank');
  }
  await expect(detail.locator('[data-musicbrainz-lookup-album="lanterns"]')).toHaveCount(1);
});

test('H1: a MusicBrainz lookup batch is the same card as a cover lookup, titled by its kind', async ({ page }) => {
  await mount(page, '<aside class="cover-lookup-drawer is-open" style="position: static;"><div class="cover-lookup-drawer-pinned" id="cards"></div></aside>', { width: 480, height: 640 });
  await page.evaluate(() => {
    document.getElementById('cards').innerHTML = buildMusicBrainzLookupCardHtml({
      batch_id: 4, started_at: '2026-11-16T10:00:00Z', finished_at: '2026-11-16T10:04:12Z',
      total: 15, matched: 12, not_matched: 3, albums: 15, artists: 0,
    }) + buildNotificationTaskCardHtml({
      kind: 'cover', stateClass: 'is-completed', openAttributes: 'data-open-cover-lookup-task="t1"',
      openLabel: 'Open Cover Look Up: Drifts',
      coverHtml: '<span class="cover-lookup-task-cover is-placeholder" aria-hidden="true"></span>', subject: 'Drifts',
      byline: 'Mura · 2015', statusLabel: 'Art chosen', elapsedHtml: '', actionsHtml: '', progress: 100,
    });
  });
  const cards = page.locator('.cover-lookup-task-card');
  await expect(cards.nth(0).locator('.cover-lookup-task-title')).toHaveText('MusicBrainz lookup');
  await expect(cards.nth(0).locator('.cover-lookup-task-byline')).toHaveText('12 releases matched, 3 not matched');
  await expect(cards.nth(0).locator('.cover-lookup-task-status-label')).toHaveText('15 looked up');
  await expect(cards.nth(0).getByRole('button', { name: 'Delete notification' })).toBeVisible();
  await expect(cards.nth(1).locator('.cover-lookup-task-title')).toHaveText('Cover lookups');
  await expect(cards.nth(1).locator('.cover-lookup-task-byline')).toHaveText('Drifts · Mura · 2015');
  const [lookup, cover] = await cards.evaluateAll((nodes) => nodes.map((node) => {
    const box = node.getBoundingClientRect();
    return [box.width, box.height, getComputedStyle(node.querySelector('.cover-lookup-task-progress span')).backgroundColor];
  }));
  expect(lookup).toEqual(cover);
});

test('H2: the results popup has the modal header and close button, and navigation-tree rows', async ({ page }) => {
  await mount(page, resultsModalMarkup());
  await page.evaluate((mbid) => {
    renderMusicBrainzLookupResults({
      matched: 1, not_matched: 2, finished_at: '2026-11-16T10:04:12Z', items: [
        { request_id: 1, target_kind: 'album', album_key: 'k1', album_title: 'Orvalium', artist_name: 'Drift Theatre',
          year: 2005, outcome: 'matched', result_mbid: mbid, result_entity: 'release' },
        { request_id: 2, target_kind: 'album', album_key: 'k2', album_title: '…Фонарь Ветров…', artist_name: 'K.L.(Кирилл Лунин)',
          outcome: 'not_matched', problem_label: 'Release not found on MusicBrainz' },
        { request_id: 3, target_kind: 'artist', local_artist_id: 7, artist_name: 'Kestrel Arden', outcome: 'not_matched',
          problem_label: 'MBID: Not found', problem_occurrence_id: 19 },
      ],
    });
  }, MBID);
  const dialog = page.getByRole('dialog', { name: 'MusicBrainz lookup' });
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('#musicbrainz-lookup-results-summary'))
    .toHaveText('1 matched, 2 not matched. Not matched items are in Problematic Files.');
  const close = dialog.getByRole('button', { name: 'Close MusicBrainz lookup results' });
  await expect(close).toHaveClass(/action-button/);
  const rows = dialog.locator('.navigation-tree-item--wide');
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText('MBID 6f3c2a1e…6b51');
  await expect(rows.nth(2)).toContainText('MBID: Not found');
  await expect(dialog.getByRole('button', { name: 'Open Problematic Files' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Close', exact: true })).toBeVisible();
  // The rows are the Problematic Files rows: same height, artwork size and padding.
  const geometry = await rows.evaluateAll((nodes) => nodes.map((node) => {
    const style = getComputedStyle(node);
    const art = node.querySelector('.navigation-tree-artwork').getBoundingClientRect();
    return [Math.round(node.getBoundingClientRect().height), style.paddingLeft, art.width, art.height];
  }));
  for (const row of geometry) expect(row).toEqual([60, '10px', 40, 40]);
  const header = await page.evaluate(() => {
    const title = document.getElementById('musicbrainz-lookup-results-title').getBoundingClientRect();
    const button = document.querySelector('.musicbrainz-lookup-results-close').getBoundingClientRect();
    return { titleTop: title.top, buttonTop: button.top, buttonRight: button.right,
      dialogRight: document.querySelector('.musicbrainz-lookup-results-dialog').getBoundingClientRect().right };
  });
  expect(header.buttonRight).toBeLessThanOrEqual(header.dialogRight);
  expect(Math.abs(header.buttonTop - header.titleTop)).toBeLessThan(12);
});
