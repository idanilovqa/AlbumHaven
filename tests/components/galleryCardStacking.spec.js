const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');

// Two real gallery cards placed the way a pinch places them: left/top, the second over the first one's lower right.
async function mountOverlappingCards(page) {
  await page.setViewportSize({ width: 600, height: 700 });
  await page.setContent('<main id="gallery-fixture"></main>');
  await page.evaluate(() => {
    window.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
  for (const filename of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js', 'saved-lists.js', 'modal-and-overlay-helpers.js']) {
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', filename) });
  }
  for (const stylesheet of ['runtime/alert-components.css', 'runtime/album-artbox-and-gallery-card.css',
    'runtime/non-album-and-player.css', 'gallery-main.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }
  await page.evaluate(() => {
    const card = index => buildGalleryCardHtml({
      identity: `card-${index}`, renderKey: `card-${index}`, albumKey: `album-${index}`,
      albumVersionKey: `version-${index}`, albumFallback: '{}', title: `Album ${index}`, artist: 'Artist',
      year: '1975', trackCount: 10, lengthDisplay: '48m',
      artboxHtml: buildAlbumArtboxHtml({
        state: 'ready', coverHtml: '<span style="display:block;width:100%;aspect-ratio:1;background:#345"></span>',
        actionHtml: buildSmallAlertHtml({ severity: 'warning', message: 'Problems', presentation: 'badge' }),
      }),
    });
    const row = document.createElement('div');
    row.className = 'album-row';
    row.style.cssText = 'position: relative; display: block; height: 650px';
    row.innerHTML = card(0) + card(1);
    document.getElementById('gallery-fixture').append(row);
    // Placed the way a pinch places them: left/top, the second card over the first one's lower right.
    [[20, 20], [140, 140]].forEach(([left, top], index) => {
      Object.assign(row.children[index].style, { position: 'absolute', left: `${left}px`, top: `${top}px`, width: '260px', height: 'auto' });
    });
  });

}

// A pinch moves cards through one another (owner 2026-12-15, production phone: a card's alert drew over the card
// in front of it). A card passes behind or over another whole: none of its pieces cuts through another card.
test('an overlapping gallery card covers every piece of the card behind it, its alert included', async ({ page }) => {
  await mountOverlappingCards(page);
  const back = page.locator('.album-card').nth(0);
  const front = page.locator('.album-card').nth(1);
  const backAlert = back.locator('.album-artbox__action .small-alert');
  await expect(backAlert).toBeVisible();
  const [alertBox, frontBox] = await Promise.all([backAlert.boundingBox(), front.boundingBox()]);
  // The fixture only proves something while the back card's alert sits under the front card.
  expect(alertBox.x).toBeGreaterThan(frontBox.x);
  expect(alertBox.y).toBeGreaterThan(frontBox.y);

  // Every point of the back card's alert that the front card covers shows the front card.
  const owners = await page.evaluate(({ x, y, width, height }) => {
    const cards = [...document.querySelectorAll('.album-card')];
    const found = new Set();
    for (let dx = 2; dx < width - 1; dx += 3) {
      for (let dy = 2; dy < height - 1; dy += 3) {
        found.add(cards.indexOf(document.elementFromPoint(x + dx, y + dy)?.closest('.album-card')));
      }
    }
    return [...found];
  }, alertBox);
  expect(owners).toEqual([1]);
});

// A card being one layer must not trap what opens from it: the card context menu still draws over every card.
test('the album card context menu draws over the cards it opens across', async ({ page }) => {
  await mountOverlappingCards(page);
  const cards = page.locator('.album-card');
  // The front card holds an expanded alert, the one card raised above its neighbours.
  await cards.nth(1).locator('.small-alert').evaluate(alert => alert.classList.add('is-expanded'));
  const menuBox = await page.evaluate(() => {
    const menu = ensureAlbumCardContextMenu();
    menu.innerHTML = '<button type="button" class="album-card-context-menu-item" style="display:block;width:100%;height:240px">Mark as a version</button>';
    menu.hidden = false;
    placePointerMenu(menu, 100, 120);
    const box = menu.getBoundingClientRect();
    return { x: box.x, y: box.y, width: box.width, height: box.height };
  });
  const hits = await page.evaluate(({ x, y, width, height }) => {
    const menu = document.getElementById('album-card-context-menu');
    const found = new Set();
    for (let dx = 2; dx < width - 1; dx += 4) {
      for (let dy = 2; dy < height - 1; dy += 4) found.add(menu.contains(document.elementFromPoint(x + dx, y + dy)));
    }
    return [...found];
  }, menuBox);
  // The menu spans both cards, so this proves it over the back card, the front card and its expanded alert.
  const [back, front] = await Promise.all([cards.nth(0).boundingBox(), cards.nth(1).boundingBox()]);
  expect(menuBox.x).toBeLessThan(front.x);
  expect(menuBox.x + menuBox.width).toBeGreaterThan(front.x);
  expect(menuBox.y).toBeLessThan(front.y);
  expect(menuBox.y + menuBox.height).toBeGreaterThan(front.y);
  expect(menuBox.x).toBeGreaterThan(back.x);
  expect(hits).toEqual([true]);
});
