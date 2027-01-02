const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// Stars, Love and the table outline on the real album page: its own markup, styles, modules and click handlers.
const TITLES = ['Opening Theme', 'A Very Long Song Title That Has To Give Way Before The Controls Do', 'Short One'];

function albumFixture() {
  return {
    album_id: 41, key: 'artist::album', name: 'Test Album', album_artist: 'Test Artist', year: '1999',
    album_preference: { rating: 7, disc_ratings: [] }, total_duration_display: '14:09',
    tracks: TITLES.map((title, index) => ({
      path: `Artist/Album/0${index + 1}.flac`, title, track_number: index + 1, duration_seconds: 283,
      track_preference: { rating: index ? null : 4, love_tier: index ? 'off' : 'loved' },
    })),
    track_rows: TITLES.map((title, index) => ({
      path: `Artist/Album/0${index + 1}.flac`, title,
      track_preference: { rating: index ? null : 4, love_tier: index ? 'off' : 'loved' },
      track_stats: [{ scrobble_count: 1234, estimated: true, listens: 2500000, listens_estimated: true, popularity: 83 },
        { scrobble_count: 12, listens: 98765 }, { scrobble_count: 0 }][index],
    })),
  };
}

async function openAlbum(page, { width = 1280, height = 800, edge = 'enabled', mode = 'dark', refuse = false, owner = true, differs = false, composer = false } = {}) {
  const saves = [];
  const errors = await mountPageRuntime(page, ({ path, method, body }) => {
    if (method === 'POST' && ['/album-ratings', '/track-preferences'].includes(path)) {
      saves.push([path, body]);
      return refuse ? { ok: false, error: 'The library is read-only right now.' } : { ok: true };
    }
    return null;
  });
  await page.setViewportSize({ width, height });
  const album = differs ? { ...albumFixture(), track_rows: albumFixture().track_rows.map((row, index) => (index ? row : { ...row, lastfm_love_removed_on: '2026-12-20' })) } : albumFixture();
  if (composer) Object.assign(album.track_rows[1].track_stats, { listens_estimated: true, listens_composer: 98000 });
  await page.evaluate(([album, tableEdge, appearanceMode, mayRate]) => {
    document.documentElement.setAttribute('data-album-track-table-edge', tableEdge);
    document.documentElement.setAttribute('data-appearance-mode', appearanceMode);
    window.AlbumHavenCapabilities = { allows: () => mayRate, isCurrentLibraryOwner: () => mayRate };
    if (usesMobilePageLayout()) document.getElementById('track-modal').classList.add('is-mobile-page');
    initRatingsAndLove();
    openTrackModal(album);
  }, [album, edge, mode, owner]);
  await expect(page.locator('#track-modal-list [data-track-row-path]')).toHaveCount(3);
  return { errors, saves };
}

const rowOf = (page, index) => page.locator('#track-modal-list [data-track-row-path]').nth(index);

test("listens under a composer's name are marked with a dot and told apart on hover", async ({ page }) => {
  const { errors } = await openAlbum(page, { composer: true });
  await expect(rowOf(page, 1).locator('.album-track-table__composer-dot:visible')).toHaveCount(1);
  const listens = rowOf(page, 1).locator('.album-track-table__listens');
  await expect(listens).toHaveText('~98.8K');
  const note = "Public play counts for classical pieces may come partially from the composer's name, not the specific recording.\nThis performer: 765\nComposer's name: 98,000";
  await expect(listens).toHaveAttribute('data-hover-note', note);
  await listens.hover();
  await page.clock.runFor(300);
  const label = page.locator('.hover-label');
  await expect(label).toBeVisible();
  expect(await label.evaluate((element) => element.innerText)).toBe(note);
  await expect(rowOf(page, 0).locator('.album-track-table__composer-dot')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('every count explains itself in the app\'s own label, never the browser\'s', async ({ page }) => {
  const { errors } = await openAlbum(page);
  await page.evaluate(() => setTrackPopularityShown(true));
  const label = page.locator('.hover-label');
  const row = rowOf(page, 0);
  for (const [name, text] of [['plays', /^Estimated\. Last\.fm counts/], ['listens', /^Estimated at 2,500,000\./], ['popularity', /^Popularity 83 of 100/]]) {
    const count = row.locator(`.album-track-table__${name}`);
    await expect(count).not.toHaveAttribute('title');
    await count.hover();
    await expect(label).toBeHidden();
    await page.clock.runFor(300);
    await expect(label).toHaveText(text);
    const [box, own] = await Promise.all([label.boundingBox(), count.boundingBox()]);
    expect(box.y).toBeGreaterThanOrEqual(own.y + own.height);
    expect(box.x + box.width).toBeLessThanOrEqual(1280);
    // On top of the album's window, and on a surface of its own.
    expect(await label.evaluate((element) => {
      element.style.pointerEvents = 'auto';
      const { left, top, width, height } = element.getBoundingClientRect();
      const onTop = document.elementFromPoint(left + width / 2, top + height / 2) === element;
      element.style.pointerEvents = '';
      return [onTop, getComputedStyle(element).backgroundColor !== 'rgba(0, 0, 0, 0)'];
    })).toEqual([true, true]);
    await page.mouse.move(2, 2);
    await expect(label).toBeHidden();
  }
  expect(errors).toEqual([]);
});

test('Last.fm listens are a phone table\'s column, say when they are an estimate, and go when the device hides them', async ({ page }) => {
  const { errors } = await openAlbum(page, { width: 390 });
  const show = page.locator('#track-modal-list [data-open-track-field-menu]');
  const sheet = page.locator('#track-field-menu');
  const listens = (index) => rowOf(page, index).locator('.album-track-table__listens');
  await expect(show).toHaveValue('Last.fm listens');
  await expect(listens(0)).toBeVisible();
  await expect(listens(0)).toHaveText('~2.5M');
  await expect(listens(0)).toHaveAttribute('data-hover-note', /^Estimated at 2,500,000\. Last\.fm counts every song with this title as one/);
  await expect(listens(1)).toHaveText('98.8K');
  await expect(listens(1)).toHaveAttribute('data-hover-note', '98,765 plays by everyone on Last.fm');
  await expect(listens(2)).toHaveCount(0);
  await expect(rowOf(page, 0).locator('.album-track-table__plays')).toBeHidden();
  await expect(rowOf(page, 0).locator('.love-button')).toBeVisible();
  await expect(rowOf(page, 0).locator('.track-duration')).toHaveText('4:43');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);

  // Switched off on this device: the numbers go, the choice goes, and the table falls back to the plays.
  await page.evaluate(() => setTrackListensShown(false));
  await expect(listens(0)).toBeHidden();
  await expect(show).toHaveValue('My plays');
  await expect(rowOf(page, 0).locator('.album-track-table__plays')).toBeVisible();
  await show.click();
  await expect(sheet.locator('[data-track-field-choice="listens"]')).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem('albumhaven.trackTableListens.v1'))).toBe('off');
  expect(errors).toEqual([]);
});

// A wide table shows stars, plays and listens; a narrower one says the stars as a number; a phone shows one field.
for (const { width, stars, number, plays, listens } of [
  { width: 1600, stars: true, number: false, plays: true, listens: true },
  { width: 1280, stars: true, number: false, plays: true, listens: true },
  { width: 1000, stars: false, number: true, plays: true, listens: true },
  { width: 390, stars: false, number: false, plays: false, listens: true },
  { width: 320, stars: false, number: false, plays: false, listens: false },
]) {
  test(`Love and Length always fit beside the title at ${width}px`, async ({ page }) => {
    const { errors } = await openAlbum(page, { width });
    for (const index of [0, 1]) {
      const row = rowOf(page, index);
      await expect(row.locator('.love-button')).toBeVisible();
      await expect(row.locator('.track-duration')).toHaveText('4:43');
      await expect(row.locator('.stars')).toBeVisible({ visible: stars });
      await expect(row.locator('.rating-sheet-open')).toBeVisible({ visible: number });
      await expect(row.locator('.album-track-table__plays')).toBeVisible({ visible: plays });
      await expect(row.locator('.album-track-table__listens')).toBeVisible({ visible: listens });
      const boxes = await row.evaluate((node) => ['.album-track-table__title', '.love-button', '.track-duration'].map((selector) => {
        const { left, right } = node.querySelector(selector).getBoundingClientRect();
        return { left, right };
      }).concat([{ left: node.getBoundingClientRect().left, right: node.getBoundingClientRect().right }]));
      expect(boxes[0].right - boxes[0].left).toBeGreaterThan(80);
      expect(boxes[0].right).toBeLessThanOrEqual(boxes[1].left);
      expect(boxes[1].right).toBeLessThanOrEqual(boxes[2].left);
      expect(boxes[2].right).toBeLessThanOrEqual(boxes[3].right);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
  });
}

for (const { width, first } of [{ width: 390, first: 'Last.fm listens' }]) {
  test(`the field shown beside the title is picked above the ${width}px table and remembered`, async ({ page }) => {
    const { errors } = await openAlbum(page, { width });
    const show = page.locator('#track-modal-list [data-open-track-field-menu]');
    const sheet = page.locator('#track-field-menu');
    const plays = (index) => rowOf(page, index).locator('.album-track-table__plays');
    const rating = rowOf(page, 0).locator(width > 480 ? '.stars' : '.rating-sheet-open');
    await expect(show).toHaveValue(first);

    for (const [field, stored] of [['My plays', 'plays'], ['Rating', 'rating'], ['Nothing extra', 'none'], ['My plays', 'plays']]) {
      await show.click();
      await sheet.locator(`[data-track-field-choice="${stored}"]`).click();
      await expect(sheet).toBeHidden();
      await expect(show).toHaveValue(field);
      await expect(plays(0)).toBeVisible({ visible: stored === 'plays' });
      await expect(rating).toBeVisible({ visible: stored === 'rating' });
      await expect(rowOf(page, 0).locator('.love-button')).toBeVisible();
      await expect(rowOf(page, 0).locator('.track-duration')).toHaveText('4:43');
      expect(await page.evaluate(() => localStorage.getItem('albumhaven.trackTableField.v1'))).toBe(stored);
    }
    // Divided plays carry a tilde and say why; counted ones carry neither; a song never played shows nothing.
    await expect(plays(0)).toHaveText('~1,234');
    await expect(plays(0)).toHaveAttribute('data-hover-note', /^Estimated\. Last\.fm counts every song with this title as one/);
    await expect(plays(1)).toHaveText('12');
    await expect(plays(1)).not.toHaveAttribute('data-hover-note');
    await expect(plays(2)).toHaveCount(0);
    await show.click();
    await expect(sheet.locator('[aria-checked="true"]')).toHaveText('My plays');
    // Popularity is offered only on a device that asked for it.
    await expect(sheet.locator('[aria-checked="false"]')).toHaveText(['Last.fm listens', 'Rating', 'Nothing extra']);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
  });
}

test('an album opened from its gallery card gets its plays, listens and album listens when its details answer', async ({ page }) => {
  // A gallery card has the tracks but no track rows: the album draws at once and its details complete it in place.
  const details = { ...albumFixture(), album_popularity: { is_visible: true, scrobble_count: 7654321, estimated: true } };
  const { track_rows: _rows, ...card } = albumFixture();
  const errors = await mountPageRuntime(page, ({ path, method }) => (
    method === 'GET' && path === '/album-details' ? { ok: true, album: details } : null
  ));
  const drawn = await page.evaluate((album) => {
    window.AlbumHavenCapabilities = { allows: () => true, isCurrentLibraryOwner: () => true };
    initRatingsAndLove();
    openTrackModal(album);
    // Drawn from the card before the details can answer.
    const rows = [...document.querySelectorAll('#track-modal-list [data-track-row-path]')];
    rows.forEach((row, index) => { row.dataset.drawnRow = String(index); });
    window.drawnTableTop = document.querySelector('#track-modal-list .album-track-table__frame').getBoundingClientRect().top;
    return { rows: rows.length, numbers: document.querySelectorAll(
      '#track-modal-list .album-track-table__plays, #track-modal-list .album-track-table__listens, #track-modal-list .album-track-table__album-listens').length };
  }, card);
  expect(drawn).toEqual({ rows: 3, numbers: 0 });

  await expect(rowOf(page, 0).locator('.album-track-table__plays')).toHaveText('~1,234');
  await expect(rowOf(page, 1).locator('.album-track-table__plays')).toHaveText('12');
  await expect(rowOf(page, 2).locator('.album-track-table__plays')).toHaveCount(0);
  await expect(rowOf(page, 0).locator('[data-cdt-column="listens"] .album-track-table__listens')).toHaveText('~2.5M');
  await expect(rowOf(page, 1).locator('[data-cdt-column="listens"] .album-track-table__listens')).toHaveText('98.8K');
  await expect(rowOf(page, 2).locator('.album-track-table__listens')).toHaveCount(0);
  // Said once: above the table's right corner, not in the header.
  const albumListens = page.locator('#track-modal-list .album-track-table__album-listens');
  await expect(albumListens).toHaveText('~7.65M listens');
  await expect(albumListens).toBeVisible();
  await expect(page.locator('#track-modal .album-details-header')).not.toContainText('listens');
  expect(await page.evaluate(() => document.querySelector('#track-modal-list .album-track-table__frame').getBoundingClientRect().top - window.drawnTableTop)).toBe(0);
  // The rows drawn from the card are the rows completed: none was drawn again.
  expect(await page.locator('#track-modal-list [data-track-row-path]').evaluateAll(rows => rows.map(row => row.dataset.drawnRow)))
    .toEqual(['0', '1', '2']);
  expect(errors).toEqual([]);
});

for (const width of [1600, 1280, 390]) {
  test(`the ${width}px table's symbols and numbers share their lines, and the heart stands by the length`, async ({ page }) => {
    const { errors } = await openAlbum(page, { width });
    const measured = await page.evaluate(() => {
      const table = document.querySelector('#track-modal-list .album-track-table');
      table.querySelector('[data-album-listens]').innerHTML = buildAlbumListensHtml({ is_visible: true, scrobble_count: 3412345 });
      const inkOf = (node) => { const range = document.createRange(); range.selectNodeContents(node); return range.getBoundingClientRect(); };
      const middle = ({ top, bottom }) => (top + bottom) / 2;
      const header = table.querySelector('.compact-data-table-header');
      const cell = (row, key) => row.querySelector(`[data-cdt-column="${key}"]`);
      const row = table.querySelector('[data-track-row-path]');
      const heart = row.querySelector('.love-icon').getBoundingClientRect();
      const love = cell(header, 'love').getBoundingClientRect();
      const listens = table.querySelector('.album-track-table__album-listens');
      return {
        heartToLength: inkOf(row.querySelector('.track-duration')).left - heart.right,
        listensToHeart: heart.left - inkOf(row.querySelector('.album-track-table__listens')).right,
        // The header's symbol is 14px wide and ends 7px before its cell does.
        heartUnderHeader: (heart.left + heart.right) / 2 - (love.right - 14),
        headerMiddles: [...header.children].filter((node) => node.getBoundingClientRect().width).map((node) => middle(node.getBoundingClientRect()) - middle(header.getBoundingClientRect())),
        rowMiddles: ['.love-icon', '.track-duration', '.album-track-table__listens'].map((selector) => middle(row.querySelector(selector).getBoundingClientRect()) - middle(row.getBoundingClientRect())),
        listensRight: inkOf(listens.lastElementChild).right - inkOf(row.querySelector('.track-duration')).right,
        listensAboveTable: table.querySelector('.album-track-table__frame').getBoundingClientRect().top - listens.getBoundingClientRect().bottom,
      };
    });
    expect(measured.heartToLength).toBeGreaterThan(4);
    expect(measured.heartToLength).toBeLessThan(24);
    expect(measured.listensToHeart).toBeGreaterThan(measured.heartToLength + 4);
    expect(Math.abs(measured.heartUnderHeader)).toBeLessThanOrEqual(1);
    for (const off of [...measured.headerMiddles, ...measured.rowMiddles]) expect(Math.abs(off)).toBeLessThanOrEqual(1);
    expect(Math.abs(measured.listensRight)).toBeLessThanOrEqual(2);
    expect(measured.listensAboveTable).toBeGreaterThanOrEqual(0);
    expect(errors).toEqual([]);
  });
}

test.describe('drawn at four times the size', () => {
  test.use({ deviceScaleFactor: 4 });
  for (const width of [1600, 390]) {
    test(`the ${width}px table's Last.fm mark stands on the middle of the letters beside it`, async ({ page }) => {
      const { errors } = await openAlbum(page, { width });
      await page.evaluate(() => {
        document.querySelector('#track-modal-list [data-album-listens]').innerHTML = buildAlbumListensHtml({ is_visible: true, scrobble_count: 3412345 });
      });
      const places = ['.album-track-table__album-listens'];
      if (width > 390) places.push('.compact-data-table-header [data-cdt-column="listens"]');
      for (const place of places) {
        const image = (await page.locator(`#track-modal-list ${place}`).first().screenshot()).toString('base64');
        // Measured on the drawn pixels: a font's letters are not in the middle of their own line box.
        const middles = await page.evaluate(async (source) => {
          const picture = await createImageBitmap(await (await fetch(`data:image/png;base64,${source}`)).blob());
          const canvas = new OffscreenCanvas(picture.width, picture.height);
          const context = canvas.getContext('2d');
          context.drawImage(picture, 0, 0);
          const { data } = context.getImageData(0, 0, picture.width, picture.height);
          const rows = { mark: [], letters: [] };
          for (let at = 0; at < data.length; at += 4) {
            const [red, green, blue] = data.slice(at, at + 3);
            const row = Math.floor(at / 4 / picture.width);
            if (red > 150 && green < 70 && blue < 80) rows.mark.push(row);
            else if (Math.min(red, green, blue) > 110) rows.letters.push(row);
          }
          const middle = (list) => (list.length ? (list[0] + list[list.length - 1]) / 2 / 4 : NaN);
          return { mark: middle(rows.mark), letters: middle(rows.letters) };
        }, image);
        expect(Math.abs(middles.mark - middles.letters), `${place} ${JSON.stringify(middles)}`).toBeLessThanOrEqual(0.5);
      }
      expect(errors).toEqual([]);
    });
  }
});

test('a click rates the album and the song, and the same click again clears', async ({ page }) => {
  const { errors, saves } = await openAlbum(page);
  const album = page.locator('.track-modal-cover-rating');
  await expect(album.locator('.star.filled')).toHaveCount(7);

  const [cover, stars] = await Promise.all([page.locator('.track-modal-cover-shell').boundingBox(), album.boundingBox()]);
  expect(stars.y).toBeGreaterThanOrEqual(cover.y + cover.height);
  expect(stars.x).toBeGreaterThanOrEqual(cover.x);
  expect(stars.x + stars.width).toBeLessThanOrEqual(cover.x + cover.width + 1);

  await album.locator('[data-rating-choice="9"]').click();
  await expect(album.locator('.star.filled')).toHaveCount(9);
  await expect(album.getByRole('slider', { name: 'Album rating' })).toHaveAttribute('aria-valuetext', '9 out of 10');
  await album.locator('[data-rating-choice="9"]').click();
  await expect(album.locator('.star.filled')).toHaveCount(0);
  await rowOf(page, 1).locator('[data-rating-choice="3"]').click();
  await expect(rowOf(page, 1).locator('.star.filled')).toHaveCount(3);

  await expect.poll(() => saves.length).toBe(3);
  expect(saves).toEqual([
    ['/album-ratings', { album_key: 'artist::album', rating: 9 }],
    ['/album-ratings', { album_key: 'artist::album', rating: null }],
    ['/track-preferences', { track_ref: 'Artist/Album/02.flac', track_preference: { rating: 3, love_tier: 'off' } }],
  ]);
  expect(errors).toEqual([]);
});

test('the heart and the stars work from the keyboard', async ({ page }) => {
  const { saves } = await openAlbum(page);
  const heart = rowOf(page, 0).locator('.love-button');

  await heart.focus();
  await page.keyboard.press('Enter');
  await expect(heart).toHaveAttribute('data-love-tier', 'obsessed');
  await expect(heart.locator('.love-icon__flame')).toBeVisible();
  await rowOf(page, 0).getByRole('slider').focus();
  await page.keyboard.press('ArrowRight');
  await expect(rowOf(page, 0).locator('.star.filled')).toHaveCount(5);

  await expect.poll(() => saves.at(-1)?.[1].track_preference).toEqual({ rating: 5, love_tier: 'obsessed' });
});

// The first song is Loved here and its love was removed on Last.fm.
async function openAlbumWithDifferingLove(page, options) {
  const opened = await openAlbum(page, { ...options, differs: true });
  const heart = rowOf(page, 0).locator('.love-button');
  await expect(heart).toHaveAttribute('data-love-differs', '2026-12-20');
  return { ...opened, heart };
}

test('a love removed on Last.fm shows a half heart whose clicks cycle and whose love is sent again when whole', async ({ page }) => {
  const { saves, heart } = await openAlbumWithDifferingLove(page);
  const half = heart.locator('.love-icon__half');
  await expect(half).toBeVisible();
  expect(await heart.locator('.love-icon__heart').evaluate((path) => getComputedStyle(path).fill)).toBe('none');
  expect((await half.boundingBox()).width).toBeLessThan((await heart.locator('.love-icon__heart').boundingBox()).width * 0.6);

  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'obsessed');
  await expect(half).toBeVisible();
  await expect(heart.locator('.love-icon__flame')).toBeVisible();

  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'off');
  await expect(heart).not.toHaveAttribute('data-love-differs');
  await expect(half).toBeHidden();

  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'loved');
  await expect(half).toBeHidden();
  await expect.poll(() => saves.at(-1)?.[1].track_preference).toEqual({ rating: 4, love_tier: 'loved' });
});

for (const { choice, sent, tier } of [
  { choice: 'Love back on Last.fm', sent: { rating: 4, love_tier: 'loved', love_on_lastfm: true }, tier: 'loved' },
  { choice: 'Unlove here', sent: { rating: 4, love_tier: 'off' }, tier: 'off' },
]) {
  test(`hovering the half heart explains it and "${choice}" settles it`, async ({ page }) => {
    const { saves, heart } = await openAlbumWithDifferingLove(page);
    const popup = page.locator('#love-difference');

    await heart.hover();
    await page.clock.runFor(300); // the pointer rests on the heart
    await expect(popup).toBeVisible();
    await expect(popup.locator('.love-difference__note'))
      .toHaveText('Love differs from Last.fm. You removed it there by December 20. It is still Loved here.');
    const box = await popup.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize().width);

    await popup.getByRole('button', { name: choice }).click();

    await expect(popup).toBeHidden();
    await expect(heart).toHaveAttribute('data-love-tier', tier);
    await expect(heart).not.toHaveAttribute('data-love-differs');
    await expect(heart.locator('.love-icon__half')).toBeHidden();
    await expect.poll(() => saves.at(-1)?.[1].track_preference).toEqual(sent);
  });
}

test('a pointer that only passes over the half heart opens nothing', async ({ page }) => {
  const { heart } = await openAlbumWithDifferingLove(page);
  const popup = page.locator('#love-difference');

  await heart.hover();
  await page.clock.runFor(100);
  await page.mouse.move(2, 2);
  await page.clock.runFor(1000);
  await expect(popup).toBeHidden();

  await heart.hover();
  await page.clock.runFor(100);
  await expect(popup).toBeHidden();
  await page.clock.runFor(200);
  await expect(popup).toBeVisible();
});

test('the half heart\'s choices are reached and left with the keyboard', async ({ page }) => {
  const { saves, heart } = await openAlbumWithDifferingLove(page);
  const popup = page.locator('#love-difference');

  await heart.focus();
  await expect(popup).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(popup.getByRole('button', { name: 'Love back on Last.fm' })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(popup.getByRole('button', { name: 'Unlove here' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(popup).toBeHidden();
  await expect(heart).toBeFocused();
  expect(saves).toEqual([]);
});

test('a refused save returns the old stars and says why', async ({ page }) => {
  await openAlbum(page, { refuse: true });

  await page.locator('.track-modal-cover-rating [data-rating-choice="2"]').click();

  await expect(page.locator('#toast-layer')).toContainText('The library is read-only right now.');
  await expect(page.locator('.track-modal-cover-rating .star.filled')).toHaveCount(7);
});

test('a phone rates an album on ten stars a finger can hit', async ({ page }) => {
  const { errors, saves } = await openAlbum(page, { width: 320, height: 640 });

  await page.evaluate(() => openRatingSheet(document.querySelector('[data-rating-album]')));
  const sheet = page.getByRole('dialog', { name: 'Test Album', exact: true });
  await expect(sheet).toBeVisible();
  await expect(sheet.locator('.stars')).toHaveCSS('outline-style', 'none');
  const stars = await sheet.locator('.star').evaluateAll((nodes) => nodes.map((node) => {
    const { width, height, right } = node.getBoundingClientRect();
    return { width, height, right };
  }));
  expect(stars).toHaveLength(10);
  expect(Math.min(...stars.map((star) => star.width))).toBeGreaterThanOrEqual(24);
  expect(Math.min(...stars.map((star) => star.height))).toBeGreaterThanOrEqual(44);
  expect(Math.max(...stars.map((star) => star.right))).toBeLessThanOrEqual(320);

  await sheet.locator('[data-rating-choice="10"]').click();
  await expect(sheet).toBeHidden();
  await expect.poll(() => saves).toEqual([['/album-ratings', { album_key: 'artist::album', rating: 10 }]]);
  expect(errors).toEqual([]);
});

test('Back closes the phone rating panel and keeps the album open', async ({ page }) => {
  const { errors, saves } = await openAlbum(page, { width: 390, height: 700 });
  await page.evaluate(() => window.addEventListener('popstate', () => handleRatingSheetPopState()));
  const sheet = page.getByRole('dialog', { name: 'Test Album', exact: true });
  const entries = await page.evaluate(() => history.length);
  for (const leave of [() => page.evaluate(() => history.back()), () => sheet.getByRole('button', { name: 'Close' }).click(), () => page.keyboard.press('Escape')]) {
    await page.evaluate(() => openRatingSheet(document.querySelector('[data-rating-album]')));
    await expect(sheet).toBeVisible();
    await leave();
    await expect(sheet).toBeHidden();
    await expect.poll(() => page.evaluate(() => history.state?.ratingSheet ?? null)).toBe(null);
  }
  expect(await page.evaluate(() => history.length)).toBe(entries + 1);
  await expect(page.locator('#track-modal')).toBeVisible();
  expect(saves).toEqual([]);
  expect(errors).toEqual([]);
});

test('a viewer who may not rate sees the values and no controls', async ({ page }) => {
  await openAlbum(page, { owner: false });

  await expect(page.locator('.track-modal-cover-rating .star.filled')).toHaveCount(7);
  await expect(rowOf(page, 0).getByRole('img', { name: 'Loved' })).toBeVisible();
  await expect(rowOf(page, 1).locator('.love-button')).toHaveCount(0);
  await expect(page.locator('#track-modal :is([role="slider"], button.love-button, .rating-sheet-open)')).toHaveCount(0);
});

for (const mode of ['dark', 'light']) {
  test(`the ${mode} table without its outer edge keeps its rows, Play button and playing row`, async ({ page }) => {
    await openAlbum(page, { mode });
    const read = () => page.evaluate(() => {
      const table = document.querySelector('#track-modal-list .compact-data-table');
      const row = table.querySelector('[data-track-row-path]');
      const style = (node, names, pseudo) => { const s = getComputedStyle(node, pseudo); return names.map((name) => s[name]); };
      return {
        edge: style(table, ['borderTopColor', 'borderLeftColor', 'backgroundColor']),
        kept: [style(row, ['height', 'borderBottomColor']), style(row.querySelector('.album-track-table__spectrum'), ['animationName', 'display', 'content'], '::before'),
          style(row.querySelector('.play-track-button'), ['width', 'height', 'borderTopWidth', 'borderTopColor', 'backgroundColor', 'color'])],
      };
    });
    await page.evaluate(() => {
      const list = document.getElementById('track-modal-list');
      syncAlbumTrackTablePlayback(list, {
        trackPath: list.querySelector('[data-track-row-path]').dataset.trackRowPath, playing: true,
      });
    });
    const outlined = await read();
    await page.evaluate(() => document.documentElement.setAttribute('data-album-track-table-edge', 'disabled'));
    const open = await read();

    expect(open.edge).toEqual(['rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0)']);
    expect(outlined.edge).not.toContain('rgba(0, 0, 0, 0)');
    expect(open.kept).toEqual(outlined.kept);
    expect(outlined.kept[1][0]).not.toBe('none');
  });
}

test('a love Last.fm shares between recordings of one title says so and is removed here for that song only', async ({ page }) => {
  const errors = await mountPageRuntime(page, () => null);
  await page.evaluate((album) => {
    window.AlbumHavenCapabilities = { allows: () => true, isCurrentLibraryOwner: () => true };
    initRatingsAndLove();
    openTrackModal(album);
  }, { ...albumFixture(), track_rows: albumFixture().track_rows.map((row, index) => (index ? row : { ...row, lastfm_love_shared: true })) });
  const heart = rowOf(page, 0).locator('.love-button');
  const popup = page.locator('#love-difference');
  const note = 'Loved on Last.fm, which counts all songs with this title as one. Remove it here for this song only.';

  await heart.hover();
  await page.clock.runFor(300);
  await expect(popup).toBeVisible();
  await expect(popup.locator('.love-difference__note')).toHaveText(note);
  await expect(popup.getByRole('button')).toHaveCount(0);
  await expect(heart).toHaveAttribute('aria-label', new RegExp(`^${note.replace(/\./g, '\\.')}`));
  await expect(heart.locator('.love-icon__half')).toBeHidden();

  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'obsessed');
  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'off');
  await expect(heart).not.toHaveAttribute('data-love-shared');
  await expect(popup).toBeHidden();
  expect(errors).toEqual([]);
});

test('the popularity score can be picked for the track table and goes with the listens switch', async ({ page }) => {
  await openAlbum(page, { width: 390 });
  const show = page.locator('#track-modal-list [data-open-track-field-menu]');
  await page.evaluate(() => setTrackPopularityShown(true));
  await show.click();
  await page.locator('[data-track-field-choice="popularity"]').click();
  await expect(show).toHaveValue('Popularity');
  const score = rowOf(page, 0).locator('.album-track-table__popularity');
  await expect(score).toBeVisible();
  await expect(score).toHaveAccessibleName('Popularity 83 of 100');
  // The bar fills by the score.
  expect(await score.evaluate((bar) => getComputedStyle(bar).backgroundSize)).toMatch(/^83% 100%/);
  expect((await score.boundingBox()).width).toBe(36);
  await expect(rowOf(page, 1).locator('.album-track-table__popularity')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.evaluate(() => setTrackListensShown(false));
  await expect(score).toBeHidden();
  await expect(show).toHaveValue('My plays');
});

for (const width of [1280, 390]) {
  test(`album cards and artist headers fill in everyone's listens at ${width}px without moving`, async ({ page }) => {
    const asked = [];
    const errors = await mountPageRuntime(page, ({ path, query }) => {
      if (path !== '/lastfm-listens') return null;
      asked.push([query.getAll('album'), query.getAll('artist')]);
      return { ok: true, available: true, albums: { 41: { plays: 278664803, estimated: true } }, artists: { 'Test Artist': { plays: 1234567, estimated: false } } };
    });
    await page.setViewportSize({ width, height: 800 });
    await page.evaluate((width) => {
      const card = (albumId) => buildGalleryCardHtml({ identity: `a${albumId}`, title: 'Test Album', albumId, artist: 'Test Artist', year: '1999', trackCount: 12, lengthDisplay: '1:02:09', displayMode: 'cards' });
      document.body.insertAdjacentHTML('beforeend', `<div id="listens-probe" style="position:fixed;inset:0;z-index:9999;background:#111"><div class="artist-section">${buildFamilyArtistHeaderHtml({ artist: 'Test Artist', albumCount: 2 })}<div class="album-row" style="display:grid;grid-template-columns:repeat(2,${width === 390 ? 170 : 200}px);gap:8px">${card(41)}${card(42)}</div></div></div>`);
    }, width);
    const probe = page.locator('#listens-probe');
    const cards = probe.locator('.album-card');
    const before = await cards.evaluateAll((all) => all.map((card) => card.getBoundingClientRect().height));
    await page.clock.runFor(200);
    const card = cards.nth(0).locator('.gallery-listens');
    await expect(card).toHaveText('~279M listens');
    await expect(card.locator('[data-hover-note]')).toHaveAttribute('data-hover-note', '~278,664,803 listens by everyone on Last.fm (estimated from its songs)');
    await expect(cards.nth(0).locator('.track-count')).toHaveText('12 tracks');
    await expect(cards.nth(1).locator('.gallery-listens')).toBeHidden();
    const header = probe.locator('.family-artist-header');
    await expect(header.locator('.gallery-listens')).toHaveText('1.23M listens');
    await expect(header.locator(':scope > span:last-child')).toHaveText('2 albums');
    const [number, total, name] = await Promise.all([header.locator('.gallery-listens').boundingBox(), header.locator(':scope > span:last-child').boundingBox(), header.locator('h2').boundingBox()]);
    expect(number.x + number.width).toBeLessThanOrEqual(total.x);
    expect(Math.abs((number.y + number.height / 2) - (name.y + name.height / 2))).toBeLessThan(6);
    expect(await cards.evaluateAll((all) => all.map((element) => element.getBoundingClientRect().height))).toEqual(before);
    const [count, length] = await Promise.all([card.boundingBox(), cards.nth(0).locator('.album-length').boundingBox()]);
    expect(count.x + count.width <= length.x || count.y + count.height <= length.y + 1).toBe(true);
    // Shown whole, beside the track count.
    const shown = () => cards.nth(0).locator('.track-count-group').evaluate((group) => {
      const [box, number] = [group, group.querySelector('.gallery-listens')].map((element) => element.getBoundingClientRect());
      return { inside: number.right <= box.right + 0.5 && number.bottom <= box.bottom + 0.5, out: number.top >= box.bottom };
    });
    expect(await shown()).toEqual({ inside: true, out: false });
    await probe.locator('.album-row').evaluate((row) => { row.style.gridTemplateColumns = 'repeat(2, 120px)'; });
    // Too narrow for both: the number is whole or gone, never cut.
    const narrow = await shown();
    expect(narrow.inside).not.toBe(narrow.out);
    expect(asked).toEqual([[['41', '42'], ['Test Artist']]]);
    await page.evaluate(() => setTrackListensShown(false));
    await expect(probe.locator('.gallery-listens').filter({ hasText: 'listens' })).toHaveCount(0);
    expect(errors).toEqual([]);
  });
}

test('the docked mini player has the heart beside Play, and the smaller ones do not', async ({ page }) => {
  const { errors, saves } = await openAlbum(page);
  await page.evaluate(() => {
    document.body.insertAdjacentHTML('beforeend', `<div id="mini-probe" class="global-player is-compact is-docked-compact" style="z-index:9999;--compact-player-width:320px">
      <div class="compact-player-shell"><button class="compact-player-cover" type="button"></button>
        <button class="love-button compact-player-love" type="button" data-compact-player-love data-love-tier="off" hidden></button>
        <div class="compact-player-metadata"><span class="compact-player-metadata-row"><span>A Very Long Song Title That Has To Give Way</span></span></div>
        <div class="compact-player-transport"><button class="compact-player-play" type="button">Play</button></div></div></div>`);
    syncPlayerLove(document.querySelector('#mini-probe [data-compact-player-love]'), { path: 'Artist/Album/02.flac' });
  });
  const player = page.locator('#mini-probe');
  const heart = player.locator('[data-compact-player-love]');
  await expect(heart).toBeVisible();
  const [title, love, play] = await Promise.all(['.compact-player-metadata', '[data-compact-player-love]', '.compact-player-play']
    .map((part) => player.locator(part).boundingBox()));
  expect(title.x + title.width).toBeLessThanOrEqual(love.x);
  expect(love.x + love.width).toBeLessThanOrEqual(play.x);
  expect(Math.abs((love.y + love.height / 2) - (play.y + play.height / 2))).toBeLessThanOrEqual(2);

  await heart.click();
  await expect(heart).toHaveAttribute('data-love-tier', 'loved');
  await expect(rowOf(page, 1).locator('.love-button')).toHaveAttribute('data-love-tier', 'loved');
  await expect.poll(() => saves.at(-1)?.[1].track_preference.love_tier).toBe('loved');

  await player.evaluate((element) => element.classList.replace('is-docked-compact', 'is-rail-compact'));
  await expect(heart).toBeHidden();
  expect(errors).toEqual([]);
});
