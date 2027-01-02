const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://mobile-album-edition.test';
const styles = ['button-component.css', 'gallery-main.css', 'runtime/alert-components.css', 'runtime/album-details-components.css',
  'runtime/track-modal-and-lightbox.css', 'runtime/hover-label.css', 'mobile-layout.css'];

// The real runtime bundle on a page of its own: its start-up needs the gallery scroller, its later requests get 404s.
async function openPage(page, body) {
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/`, (route) => route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head>
    <style>body{margin:0;--muted:rgb(150, 150, 150);color:rgb(255, 255, 255);background:#000;font-family:sans-serif}</style></head><body>
    <div id="albums-scroll" hidden><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>${body}</body></html>` }));
  await page.goto(`${origin}/`);
  for (const file of styles) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  for (const file of ['button-component.js', 'runtime-bundle.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
}

// The album as an unwritten correction sends it: the tag's title still has the edition, the shown one does not.
async function openAlbum(page, layout, edition, title = 'Quiet Harbour') {
  await openPage(page, `<main class="shell-main-surface" id="shell-main-surface">
      <header class="gallery-bar mobile-page-header" id="mobile-page-header"><button id="mobile-settings-button" hidden></button>
        <button class="mobile-bar-action" id="mobile-back-button">Back</button>
        <div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title"></h1><p class="gallery-bar__summary" id="mobile-page-summary"></p></div>
        <div class="gallery-bar__actions" id="mobile-settings-actions" hidden></div></header>
      <div class="mobile-page-outlet" id="mobile-page-outlet"><section id="track-modal" class="track-modal is-mobile-page"><div class="track-modal-dialog">
        <div class="track-modal-header"></div><div class="track-modal-tabs" id="track-modal-tabs" hidden></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover">
          <div class="track-modal-cover-shell" style="width:100px;height:100px;background:#345"></div></div><div id="track-modal-list"></div></div></div></section></div>
    </main><button id="mobile-library-button" hidden></button>`);
  await page.evaluate(({ layout, edition, title }) => {
    document.documentElement.setAttribute('data-album-details-layout', layout);
    const album = { key: 'quiet', name: `${title} (${edition})`, display_title: title, display_edition: edition,
      album_artist: 'Example Band', year: '1994', total_duration_display: '41m 12s', tracks: [] };
    mobilePageState.pages = [mobilePageDescriptor('album', album)];
    syncMobilePageShell();
    syncMobileAlbumComposition(album);
    state.modalReleases = [album];
    state.modalReleaseIndex = 0;
    renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') });
  }, { layout, edition, title });
  // Classic names the album in the page's header, the other layouts beside or under the cover.
  return page.locator(layout === 'classic_bar' ? '#mobile-page-title' : '#mobile-album-identity-title');
}

// The edition is named by the album's tab, so the title never names it again.
for (const width of [320, 390]) for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} names the album without its edition, and its one tab names the edition, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, 'Deluxe Edition');
    await expect(title).toBeVisible();
    await expect(title).toHaveText('Quiet Harbour');
    await expect(page.locator('#mobile-page-header, .mobile-album-identity').filter({ hasText: 'Deluxe' })).toHaveCount(0);
    const tabs = page.locator('#track-modal-tabs [role="tab"]');
    await expect(tabs).toHaveText(['Deluxe Edition - 1994']);
    await expect(tabs).toBeVisible();
    await expect(tabs).toHaveAttribute('aria-selected', 'true');
    // A name shown whole needs no label that repeats it, and no tab has the browser's own tooltip.
    await tabs.hover();
    await expect(tabs).not.toHaveAttribute('title');
    await expect(page.locator('.hover-label')).toBeHidden();
    const box = await tabs.evaluate((tab) => {
      const own = tab.getBoundingClientRect(); const list = tab.parentElement;
      return { left: own.left, right: own.right, sideways: list.scrollWidth - list.clientWidth, pageCut: document.documentElement.scrollWidth > innerWidth };
    });
    expect(box.left, 'the tab starts inside the screen').toBeGreaterThanOrEqual(0);
    expect(box.right, 'the tab ends inside the screen').toBeLessThanOrEqual(width);
    expect(box.sideways, 'nothing of the tab is reached only by scrolling sideways').toBeLessThanOrEqual(0);
    expect(box.pageCut).toBe(false);
  });
}

// The label's box inside the screen, and none of its words cut.
const wholeInScreen = (label) => label.evaluate((node) => {
  const box = node.getBoundingClientRect();
  return { inside: box.left >= 0 && box.top >= 0 && box.right <= innerWidth && box.bottom <= innerHeight,
    cut: node.scrollWidth > node.clientWidth || node.scrollHeight > node.clientHeight };
});

// 60 characters: too long for a phone's width.
const LONG_EDITION = 'Thirtieth Anniversary Super Deluxe Collector Edition Remixed';

for (const width of [320, 390]) {
  test(`a long edition's one tab ends in an ellipsis on one line inside the screen, and the app's label holds the name, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    expect(LONG_EDITION).toHaveLength(60);
    await openAlbum(page, 'classic_bar', LONG_EDITION);
    const tab = page.locator('#track-modal-tabs [role="tab"]');
    await expect(tab).toHaveText(`${LONG_EDITION} - 1994`);
    await expect(tab).toBeVisible();
    await expect(page.locator('.hover-label')).toBeHidden();
    await tab.hover();
    const label = page.locator('.hover-label');
    await expect(label).toBeVisible();
    await expect(label).toHaveText(`${LONG_EDITION} - 1994`);
    await expect(tab, "the browser's own tooltip is never used").not.toHaveAttribute('title');
    expect(await wholeInScreen(label), 'the whole name is inside the screen').toEqual({ inside: true, cut: false });
    const box = await tab.evaluate((node) => {
      const own = node.getBoundingClientRect(); const style = getComputedStyle(node); const list = node.parentElement;
      const range = document.createRange(); range.selectNodeContents(node);
      return { left: own.left, right: own.right, cut: node.scrollWidth > node.clientWidth, ends: style.textOverflow, lines: new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size,
        sideways: list.scrollWidth - list.clientWidth, pageCut: document.documentElement.scrollWidth > innerWidth };
    });
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right, 'the tab ends inside the screen').toBeLessThanOrEqual(width);
    expect(box).toMatchObject({ cut: true, ends: 'ellipsis', lines: 1, pageCut: false });
    expect(box.sideways, 'the row does not scroll sideways').toBeLessThanOrEqual(0);
  });
}

// A finger's events as the browser sends them: down, and for a lift the pointer leaving to nowhere, then the click.
const finger = (locator, type, init = {}) => locator.evaluate((node, { type, init }) => {
  const Kind = type.startsWith('pointer') ? PointerEvent : MouseEvent;
  return node.dispatchEvent(new Kind(type, { bubbles: true, cancelable: true, pointerType: 'touch', ...init }));
}, { type, init });

test('a long hold on a cut edition tab shows its whole name; a short tap and a tab that fits show nothing', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openAlbum(page, 'classic_bar', LONG_EDITION);
  const [tab, label] = [page.locator('#track-modal-tabs [role="tab"]'), page.locator('.hover-label')];
  // parity-check: allow-read-only-measurement-evaluate -- counts the clicks that reach the row of tabs
  await page.evaluate(() => { window.tabClicks = 0; document.getElementById('track-modal-tabs').addEventListener('click', () => { window.tabClicks += 1; }); });
  const clicks = () => page.evaluate(() => window.tabClicks);

  // A short tap: nothing shows, then or later, and the tap reaches the tab.
  await finger(tab, 'pointerdown');
  await finger(tab, 'pointerout');
  await finger(tab, 'click');
  await page.waitForTimeout(700);
  await expect(label).toBeHidden();
  expect(await clicks(), 'the tap reaches the row of tabs').toBe(1);

  // A hold: nothing before its time, then the whole name, inside the screen.
  await finger(tab, 'pointerdown');
  await page.waitForTimeout(250);
  await expect(label).toBeHidden();
  await expect(label).toBeVisible();
  await expect(label).toHaveText(`${LONG_EDITION} - 1994`);
  expect(await wholeInScreen(label)).toEqual({ inside: true, cut: false });
  await expect(tab).not.toHaveAttribute('title');
  expect(await tab.evaluate((node) => getComputedStyle(node).userSelect), 'the hold selects no text').toBe('none');
  // Lifting the finger keeps the label, and the release switches no tab.
  await finger(tab, 'pointerout');
  await finger(tab, 'click');
  await expect(label).toBeVisible();
  expect(await clicks(), "the release's click never reaches the row of tabs").toBe(1);
  // The next press anywhere takes it away.
  await finger(page.locator('#track-modal-cover'), 'pointerdown');
  await expect(label).toBeHidden();

  // Where the browser calls the hold first, its own menu stays closed and the label shows at once.
  await finger(tab, 'pointerdown');
  expect(await finger(tab, 'contextmenu'), "the browser's menu is stopped").toBe(false);
  await expect(label).toBeVisible();
  // A scroll takes it away.
  await page.evaluate(() => document.dispatchEvent(new Event('scroll')));
  await expect(label).toBeHidden();

  // A finger that leaves before the time shows nothing.
  await finger(tab, 'pointerdown');
  await page.waitForTimeout(200);
  await finger(tab, 'pointerout');
  await page.waitForTimeout(600);
  await expect(label).toBeHidden();

  // A name that fits shows nothing, however long the hold.
  await openAlbum(page, 'classic_bar', 'Deluxe Edition');
  await finger(tab, 'pointerdown');
  await page.waitForTimeout(800);
  await expect(label).toBeHidden();
});

// The album's page is drawn again whenever its details answer or change, which makes its tabs anew.
const redrawTabs = (page) => page.evaluate(() => renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') }));

test('a redraw of the tabs under a held finger keeps the hold, and a redraw under its label keeps the label', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openAlbum(page, 'classic_bar', LONG_EDITION);
  const [tab, label] = [page.locator('#track-modal-tabs [role="tab"]'), page.locator('.hover-label')];
  // parity-check: allow-read-only-measurement-evaluate -- counts the clicks that reach the row of tabs
  await page.evaluate(() => { window.tabClicks = 0; document.getElementById('track-modal-tabs').addEventListener('click', () => { window.tabClicks += 1; }); });

  // The finger is down, the tabs are made anew before the hold's time: the name still comes, under the new tab.
  await finger(tab, 'pointerdown');
  await page.waitForTimeout(200);
  await redrawTabs(page);
  await expect(label).toBeHidden();
  await expect(label).toBeVisible();
  await expect(label).toHaveText(`${LONG_EDITION} - 1994`);
  expect(await wholeInScreen(label)).toEqual({ inside: true, cut: false });
  const under = await page.evaluate(() => [document.querySelector('#track-modal-tabs [role="tab"]').getBoundingClientRect().bottom,
    document.querySelector('.hover-label').getBoundingClientRect().top]);
  expect(under[1], 'the label sits under the tab now on the page').toBeGreaterThanOrEqual(under[0]);

  // Made anew again while the name shows: it stays, and the release is still no tap.
  await redrawTabs(page);
  await expect(label).toBeVisible();
  await expect(label).toHaveText(`${LONG_EDITION} - 1994`);
  await finger(tab, 'pointerout');
  await finger(tab, 'click');
  await expect(label).toBeVisible();
  expect(await page.evaluate(() => window.tabClicks), "the release's click never reaches the row of tabs").toBe(0);

  // A redraw that names another edition takes the label away, and so does one that leaves no tab.
  await page.evaluate(() => { state.modalReleases = [{ ...state.modalReleases[0], name: 'Quiet Harbour (Another Very Long Edition Name That Is Cut By Its Tab Too)',
    display_edition: 'Another Very Long Edition Name That Is Cut By Its Tab Too' }]; });
  await redrawTabs(page);
  await expect(label).toBeHidden();
  await finger(tab, 'pointerdown');
  await expect(label).toBeVisible();
  await page.evaluate(() => { state.modalReleases = [{ ...state.modalReleases[0], name: 'Quiet Harbour', display_edition: '' }]; });
  await redrawTabs(page);
  await expect(tab).toHaveCount(0);
  await redrawTabs(page);
  await expect(label).toBeHidden();
  await page.waitForTimeout(700);
  await expect(label).toBeHidden();
});

test('a name a hold brought stays while a mouse passes elsewhere and the focus moves; the next press takes it', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openAlbum(page, 'classic_bar', LONG_EDITION);
  const [tab, label] = [page.locator('#track-modal-tabs [role="tab"]'), page.locator('.hover-label')];
  await finger(tab, 'pointerdown');
  await expect(label).toBeVisible();
  await finger(tab, 'pointerout');
  await finger(tab, 'click');
  // A mouse that rests on the page and is moved over other parts of it.
  const cover = await page.locator('#track-modal-cover').boundingBox();
  await page.mouse.move(cover.x + 20, cover.y + 20);
  await page.mouse.move(cover.x + 60, cover.y + 60, { steps: 4 });
  await page.mouse.move(200, 20, { steps: 4 });
  await expect(label).toBeVisible();
  // The focus moving from one control to another.
  await page.locator('#mobile-back-button').focus();
  await page.locator('#track-modal-tabs [role="tab"]').focus();
  await page.locator('#mobile-back-button').focus();
  await expect(label).toBeVisible();
  await expect(label).toHaveText(`${LONG_EDITION} - 1994`);
  await finger(page.locator('#track-modal-cover'), 'pointerdown');
  await expect(label).toBeHidden();
  // A mouse's own label still goes when the mouse leaves.
  await tab.hover();
  await expect(label).toBeVisible();
  await page.mouse.move(cover.x + 60, cover.y + 60, { steps: 4 });
  await expect(label).toBeHidden();
});

test('a tab that carries the version menu answers no hold, and every edition tab uses the app\'s label', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openAlbum(page, 'classic_bar', 'Deluxe Edition');
  const marks = await page.evaluate((long) => {
    const release = (key, edition) => ({ key, name: 'Quiet Harbour', edition, album_artist: 'Example Band', year: '1994', tracks: [] });
    state.modalReleases = [{ ...release('first', ''), tabLabel: 'Original - 1994' }, release('second', long)];
    state.modalReleaseIndex = 0;
    renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') });
    return [...document.querySelectorAll('#track-modal-tabs [role="tab"]')].map((tab) => ({ label: tab.hasAttribute('data-hover-label'),
      hold: tab.hasAttribute('data-hover-label-hold'), menu: Boolean(tab.dataset.versionContextKey), title: tab.getAttribute('title') }));
  }, LONG_EDITION);
  expect(marks).toEqual([{ label: true, hold: true, menu: false, title: null }, { label: true, hold: false, menu: true, title: null }]);
  const second = page.locator('#track-modal-tabs [role="tab"]').nth(1);
  await finger(second, 'pointerdown');
  await page.waitForTimeout(700);
  await expect(page.locator('.hover-label')).toBeHidden();
});

test('with several editions the row scrolls sideways and shows the selected tab when the album opens', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openAlbum(page, 'classic_bar', 'Deluxe Edition');
  const shown = await page.evaluate((long) => {
    const release = (key, edition) => ({ key, name: 'Quiet Harbour', edition, album_artist: 'Example Band', year: '1994', tracks: [] });
    state.modalReleases = [{ ...release('first', ''), tabLabel: 'Original - 1994' }, release('second', long), release('third', `${long} Two`)];
    state.modalReleaseIndex = 2;
    renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') });
    const list = document.querySelector('#track-modal-tabs .in-page-tabs');
    const [tab, row] = [list.querySelector('[aria-selected="true"]').getBoundingClientRect(), list.getBoundingClientRect()];
    return { tabs: list.children.length, scrolls: list.scrollWidth > list.clientWidth, scrolled: list.scrollLeft, startsInRow: tab.left >= row.left - 1 && tab.left < row.right,
      shrunk: [...list.children].some((node) => node.scrollWidth > node.clientWidth), titled: [...list.children].some((node) => node.title) };
  }, LONG_EDITION);
  expect(shown).toMatchObject({ tabs: 3, scrolls: true, startsInRow: true, shrunk: false, titled: false });
  expect(shown.scrolled, 'the row was scrolled to the selected tab').toBeGreaterThan(0);

  // A short tab at the row's end is brought whole into the row.
  const short = await page.evaluate(() => {
    state.modalReleases = [...state.modalReleases, { key: 'fourth', name: 'Quiet Harbour', edition: 'Live', album_artist: 'Example Band', year: '1994', tracks: [] }];
    state.modalReleaseIndex = 3;
    renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') });
    const list = document.querySelector('#track-modal-tabs .in-page-tabs');
    const [tab, row] = [list.querySelector('[aria-selected="true"]').getBoundingClientRect(), list.getBoundingClientRect()];
    return { tabs: list.children.length, whole: tab.left >= row.left - 1 && tab.right <= row.right + 1 };
  });
  expect(short).toEqual({ tabs: 4, whole: true });
});

test('a phone list row shortens a long title before its edition', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openPage(page, '<main id="list"></main>');
  await page.evaluate(() => {
    document.getElementById('list').innerHTML = buildGalleryCardHtml({ identity: 'c', renderKey: 'c', albumKey: 'a', albumVersionKey: 'v', albumFallback: '{}',
      title: 'Lanterns Over the Northern Gate and the Slow Cold Sea', edition: 'Deluxe Edition', artist: 'Example Band', year: '1994', trackCount: 9,
      lengthDisplay: '36m 12s', displayMode: 'list', artboxHtml: '' });
  });
  const [name, edition] = [page.locator('.gallery-card__title-name'), page.locator('.gallery-card__edition')];
  await expect(edition).toHaveText('(Deluxe Edition)');
  const cut = (locator) => locator.evaluate((node) => node.scrollWidth > node.clientWidth);
  expect(await cut(name)).toBe(true);
  expect(await cut(edition)).toBe(false);
  const [left, right] = [await name.boundingBox(), await edition.boundingBox()];
  expect(Math.abs(left.y - right.y)).toBeLessThan(2);
  expect(right.x + right.width).toBeLessThanOrEqual(390);
});
