const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');
const baseLayoutCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'runtime',
  'base-layout.css',
);
const albumTrackTableCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'runtime',
  'album-track-table.css',
);
const compactDataTableCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'runtime',
  'compact-data-table.css',
);
const albumDetailsComponentsCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'runtime',
  'album-details-components.css',
);
const trackModalCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'runtime',
  'track-modal-and-lightbox.css',
);
const buttonComponentCssPath = path.join(
  repositoryRoot,
  'music_app',
  'static',
  'css',
  'button-component.css',
);
const componentUrl = 'http://album-track-table-component.test/album-track-table';
const detailsComponentUrl = 'http://album-track-table-component.test/album-details';

for (const width of [390, 960]) {
  test(`a covered track names the original band after its title, dimmed, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent('<style>:root { --muted: rgb(120, 130, 140); color: rgb(240, 240, 240); }</style><div id="table"></div>');
    await page.addStyleTag({ path: compactDataTableCssPath });
    await page.addStyleTag({ path: albumTrackTableCssPath });
    await page.evaluate(() => {
      window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
      window.ButtonComponent = { renderIconSvg: () => '' };
    });
    for (const file of ['compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
      await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
    }
    const render = (coverOfArtist, coveredTitle = 'Steel Gate') => page.evaluate(([band, title]) => {
      document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
        { title, ...(band ? { coverOfArtist: band } : {}), duration: '3:42' },
        { title: 'Own Song', duration: '2:10' },
      ] }] });
    }, [coverOfArtist, coveredTitle]);
    // The same row without the band: two rows of one table can differ by a pixel where a browser rounds each
    // row's place, so the row is measured against itself.
    await render('');
    const plainHeight = (await page.locator('.album-track-table__row').first().boundingBox()).height;
    await render('Ironvale');
    const [covered, own] = [0, 1].map((index) => page.locator('.album-track-table__row').nth(index));
    const credit = covered.locator('.album-track-table__cover-of');
    await expect(credit).toBeVisible();
    await expect(credit).toHaveText('(Ironvale cover)');
    await expect(credit).toHaveCSS('color', 'rgb(120, 130, 140)');
    await expect(covered.locator('.album-track-table__title')).not.toHaveCSS('color', 'rgb(120, 130, 140)');
    const boxes = await covered.locator('.album-track-table__title').evaluate((title) => {
      const range = document.createRange();
      range.selectNodeContents(title.firstChild);
      return { text: range.getBoundingClientRect().toJSON(), credit: title.querySelector('.album-track-table__cover-of').getBoundingClientRect().toJSON() };
    });
    expect(boxes.credit.left, 'right after the title').toBeGreaterThan(boxes.text.right);
    expect(boxes.credit.left - boxes.text.right).toBeLessThan(16);
    expect(Math.abs(boxes.credit.bottom - boxes.text.bottom), 'on the title\'s line').toBeLessThanOrEqual(2);
    await expect(own.locator('.album-track-table__cover-of')).toHaveCount(0);
    expect((await covered.boundingBox()).height, 'the band adds no height to its row').toBe(plainHeight);

    // Beside a title that leaves it no room on a phone the line wraps: the band is whole, inside its row.
    await render('The Ironvale Street Orchestra', 'A Song Whose Title Fills The Whole Line');
    const whole = await covered.evaluate((row) => {
      const cell = row.querySelector('.album-track-table__title').getBoundingClientRect();
      const drawn = row.getBoundingClientRect();
      return [...row.querySelector('.album-track-table__cover-of').getClientRects()].every((line) => (
        line.right <= cell.right + 0.5 && line.bottom <= cell.bottom + 0.5 && line.bottom <= drawn.bottom && line.top >= drawn.top));
    });
    expect(whole, 'no part of the band is cut off').toBe(true);
  });
}

for (const width of [390, 960]) {
  test(`long track artist credits pan without moving the row at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent('<div id="table"></div>');
    await page.addStyleTag({ path: compactDataTableCssPath });
    await page.addStyleTag({ path: albumTrackTableCssPath });
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/runtime/running-line.css') });
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/runtime/hover-label.css') });
    await page.evaluate(() => {
      window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
      window.ButtonComponent = { renderIconSvg: () => '' };
    });
    for (const file of ['running-line.js', 'hover-label.js', 'compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
      await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
    }
    await page.evaluate(() => {
      document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
        { title: 'Track with guests', secondaryArtist: 'Featured guest artist and orchestra with a very long complete credit '.repeat(5), duration: '3:42' },
        { title: 'Short credit', secondaryArtist: 'Guest', duration: '2:10' },
      ] }] });
    });
    await page.evaluate(() => syncAlbumTrackCreditMotion(document.getElementById('table')));
    const rows = page.locator('.album-track-table__row');
    const before = await rows.first().boundingBox();
    const credit = page.locator('.album-track-table__secondary').first();
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'running-line-pan');
    await credit.locator('span').evaluate(node => {
      const animation = node.getAnimations()[0];
      animation.pause();
      // RunningLine sizes the duration from the overflow; 90% of one pass sits in the end hold.
      animation.currentTime = animation.effect.getComputedTiming().duration * 0.9;
    });
    const boxes = await credit.evaluate(node => ({ outer: node.getBoundingClientRect().toJSON(), inner: node.firstElementChild.getBoundingClientRect().toJSON() }));
    expect(boxes.inner.left).toBeLessThan(boxes.outer.left);
    expect(boxes.inner.right).toBeCloseTo(boxes.outer.right, 0);
    expect(await rows.first().boundingBox()).toEqual(before);
    const short = page.locator('.album-track-table__secondary').last();
    await expect(short.locator('span')).toHaveCSS('animation-name', 'none');
    expect(await short.locator('span').evaluate(node => node.getAnimations().length)).toBe(0);
    await short.evaluate(node => { node.style.width = '10px'; });
    await expect(short.locator('span')).toHaveCSS('animation-name', 'running-line-pan');
    await short.evaluate(node => { node.style.width = ''; });
    await expect(short.locator('span')).toHaveCSS('animation-name', 'none');
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'none');
    // A credit that stands still and is cut off shows whole in the app's own label, never in the browser's tooltip.
    await credit.hover();
    const label = page.getByRole('tooltip');
    await expect(label).toBeVisible();
    await expect(label).toHaveText('Featured guest artist and orchestra with a very long complete credit '.repeat(5).trim());
    await expect(credit).not.toHaveAttribute('title');
    expect(await rows.first().boundingBox(), 'the label moves no row').toEqual(before);
    await page.mouse.move(0, 0);
    await expect(label).toBeHidden();
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'running-line-pan');
    await page.evaluate(() => disposeAlbumTrackCreditMotion(document.getElementById('table')));
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'none');
    await page.setViewportSize({ width: width + 20, height: 720 });
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'none');
    // Turning off album table motion (the Currently playing animation setting) also stops credit panning.
    await page.evaluate(() => {
      document.getElementById('table').querySelector('.album-track-table').dataset.playingAnimation = 'disabled';
      syncAlbumTrackCreditMotion(document.getElementById('table'));
    });
    await expect(credit).toHaveClass(/is-credit-overflowing/);
    await expect(credit.locator('span')).toHaveCSS('animation-name', 'none');
  });
}

test('INT-036: credits that arrive after the rows render join those same rows in place', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/runtime/running-line.css') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime/running-line.js') });
  const longCredit = `feat. ${'Featured guest artist and orchestra with a very long complete credit '.repeat(3).trim()}`;
  await page.evaluate(() => {
    document.getElementById('table-host').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
      { path: 'one.flac', title: 'Credit One', duration: '3:42' },
      { path: 'two.flac', title: 'Credit Two', duration: '2:10' },
      { path: 'three.flac', title: 'Plain Three', duration: '2:10' },
    ] }] });
    document.querySelectorAll('[data-track-row-path]').forEach((row, index) => { row.dataset.renderedRow = String(index); });
  });
  const rows = page.locator('[data-track-row-path]');
  const before = await rows.evaluateAll(nodes => nodes.map(node => ({ path: node.dataset.trackRowPath, top: node.getBoundingClientRect().top, height: node.getBoundingClientRect().height })));
  await page.evaluate(credit => applyAlbumTrackRows(document.getElementById('table-host'), [
    { path: 'one.flac', title: 'Credit One', secondary_artist: credit },
    { path: 'two.flac', title: 'Credit Two', secondary_artist: 'feat. Kim' },
    { path: 'three.flac', title: 'Plain Three', secondary_artist: null },
  ]), longCredit);
  const after = await rows.evaluateAll(nodes => nodes.map(node => ({ path: node.dataset.trackRowPath, rendered: node.dataset.renderedRow, top: node.getBoundingClientRect().top, height: node.getBoundingClientRect().height })));
  // The same row elements, in the same order and place; only the credit lines are new.
  expect(after.map(row => [row.path, row.rendered])).toEqual([['one.flac', '0'], ['two.flac', '1'], ['three.flac', '2']]);
  after.forEach((row, index) => {
    expect(Math.abs(row.top - before[index].top), `${row.path} top (px)`).toBeLessThanOrEqual(0.5);
    expect(Math.abs(row.height - before[index].height), `${row.path} height (px)`).toBeLessThanOrEqual(0.5);
  });
  await expect(rows.nth(0).locator('.album-track-table__title')).toHaveText(`Credit One${longCredit}`);
  await expect(rows.nth(0).locator('.album-track-table__secondary > span')).toHaveCSS('animation-name', 'running-line-pan');
  await expect(rows.nth(1).locator('.album-track-table__secondary > span')).toHaveCSS('animation-name', 'none');
  await expect(rows.nth(2).locator('.album-track-table__secondary')).toHaveCount(0);
});

async function mountAlbumTrackTable(page) {
  await page.route(componentUrl, (route) => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html>
      <html>
        <head>
          <style>
            :root {
              --appearance-play: #34ca78;
              --appearance-player-accent: #55c7ff;
              --accent: #60a5fa;
              --appearance-card: #101a29;
              --appearance-ink: #f8fafc;
            }
            body { margin: 40px; background: #080d16; }
          </style>
        </head>
        <body>
          <div class="album-track-table">
            <button
              class="play-track-button album-track-table__play"
              type="button"
              aria-label="Play track"
            >
              <span aria-hidden="true">▶</span>
            </button>
          </div>
        </body>
      </html>`,
  }));

  await page.goto(componentUrl);
  await page.addStyleTag({ path: baseLayoutCssPath });
  await page.addStyleTag({ path: albumTrackTableCssPath });
}

async function mountAlbumDetailsComponents(page) {
  await page.setViewportSize({ width: 960, height: 720 });
  await page.route(detailsComponentUrl, (route) => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html>
      <html>
        <head>
          <style>
            :root {
              --appearance-interaction-outline: #72baff;
              --appearance-waveform-edge: #55c7ff;
              --appearance-accent: #55c7ff;
              --appearance-line: #526172;
              --appearance-control: #182231;
              --appearance-hover: #293a50;
              --appearance-card: #101a29;
              --appearance-ink: #f3f6fa;
              --appearance-muted: #9aa9bc;
              --panel: #101a29;
              --text: #f3f6fa;
              --muted: #9aa9bc;
              --border: #526172;
            }
            * { box-sizing: border-box; }
            body { margin: 0; padding: 32px; background: #080d16; color: var(--text); font: 14px Arial, sans-serif; }
            .track-modal-cover { min-height: 360px; border-radius: 10px; background: #182231; }
            .play-track-button { width: 28px; height: 28px; border: 1px solid #748399; border-radius: 50%; background: transparent; color: white; }
          </style>
        </head>
        <body>
          <div class="track-modal-dialog">
            <header class="track-modal-header">
              <div class="album-details-header" data-album-details-layout="editorial_canvas">
                <div class="album-details-header__identity">
                  <h2 id="album-title" class="album-details-header__primary">The Whirlwind</h2>
                  <div class="album-details-header__secondary">Transatlantic · 2009 · ALBUM</div>
                </div>
                <div class="album-details-header__actions">
                  <button class="ui-button ui-button--icon action-button" type="button" aria-label="Edit album tags"><span class="action-button__content">◇</span></button>
                  <button class="ui-button ui-button--icon action-button" type="button" aria-label="Open album folder"><span class="action-button__content">□</span></button>
                  <button class="ui-button ui-button--icon action-button" type="button" aria-label="Close"><span class="action-button__content">×</span></button>
                </div>
              </div>
            </header>
            <div class="track-modal-body">
              <div class="track-modal-cover" aria-hidden="true"></div>
              <main class="track-modal-main"><div class="track-modal-list" id="table-host"></div></main>
            </div>
          </div>
        </body>
      </html>`,
  }));

  await page.goto(detailsComponentUrl);
  for (const cssPath of [
    baseLayoutCssPath,
    buttonComponentCssPath,
    compactDataTableCssPath,
    albumTrackTableCssPath,
    albumDetailsComponentsCssPath,
    trackModalCssPath,
  ]) await page.addStyleTag({ path: cssPath });
  await page.addScriptTag({
    content: `function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'); }`,
  });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app', 'static', 'js', 'button-component.js') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app', 'static', 'js', 'runtime', 'album-details-components.js') });
  await page.locator('.album-details-header__actions').evaluate(host => {
    host.innerHTML = buildAlbumDetailsHeaderActionsHtml();
  });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app', 'static', 'js', 'runtime', 'compact-data-table.js') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app', 'static', 'js', 'runtime', 'player-track-source.js') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app', 'static', 'js', 'runtime', 'album-track-table.js') });
  await page.locator('#table-host').evaluate((host) => {
    host.innerHTML = buildAlbumTrackTableHtml({
      groups: [{ discNumber: 1, tracks: [
        { path: 'one.flac', title: 'Overture', trackNumber: 1, duration: '8:11' },
        { path: 'two.flac', title: 'Heart Like a Whirlwind', trackNumber: 2, duration: '5:11', isProblematic: true },
        { path: 'three.flac', title: 'Higher Than the Morning', trackNumber: 3, duration: '5:29' },
        { path: 'four.flac', title: 'The Darkness in the Light', trackNumber: 4, duration: '5:43' },
        { path: 'five.flac', title: 'Swing High, Swing Low', trackNumber: 5, duration: '3:48' },
      ] }],
      totalLength: '2h 14m',
    });
  });
}

test('drag selection ends when the pointer is released outside the shared table', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  await page.locator('#table-host').evaluate((host) => {
    window.__trackSelectionController = new TrackSelectionController(host);
  });
  const rows = page.locator('[data-track-row-path]');
  const first = await rows.nth(0).boundingBox();
  const second = await rows.nth(1).boundingBox();
  const fourth = await rows.nth(3).boundingBox();
  const table = await page.locator('.album-track-table').boundingBox();

  await page.mouse.move(first.x + first.width / 2, first.y + first.height / 2);
  await page.mouse.down();
  await page.mouse.move(second.x + second.width / 2, second.y + second.height / 2);
  await page.mouse.move(Math.max(1, table.x - 8), second.y + second.height / 2);
  await page.mouse.up();
  await page.mouse.move(fourth.x + fourth.width / 2, fourth.y + fourth.height / 2);

  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(2);
  await expect(rows.nth(0)).toHaveClass(/album-track-table__row--selected/);
  await expect(rows.nth(1)).toHaveClass(/album-track-table__row--selected/);
  await expect(rows.nth(3)).not.toHaveClass(/album-track-table__row--selected/);
});

for (const width of [960, 390]) {
  test(`explicit bonus duration summaries remain visible in the shared frame at ${width}px`, async ({ page }, testInfo) => {
    await mountAlbumDetailsComponents(page);
    await page.setViewportSize({ width, height: 844 });
    await page.locator('#table-host').evaluate((host) => {
      host.innerHTML = buildAlbumTrackTableHtml({
        groups: [
          { discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: [{ path: 'main', title: 'Main track', duration: '3:00' }] },
          { discNumber: 2, discLabel: 'Bonus Disc', isBonus: true, tracks: [{ path: 'bonus', title: 'Bonus track', duration: '22:30' }] },
        ],
        totalLength: '25m 30s', mainLength: '3:00', bonusLength: '22:30',
      });
    });
    const frame = page.locator('.album-track-table__frame');
    for (const text of ['Total Length: 25m 30s', 'Total Main Album Length: 3:00', 'Bonus Disc Length: 22:30']) {
      const summary = frame.getByText(text, { exact: true });
      await expect(summary).toBeVisible();
      const bounds = await summary.evaluate(element => {
        const range = document.createRange();
        range.selectNodeContents(element);
        const textBox = range.getBoundingClientRect();
        const frameBox = element.closest('.album-track-table__frame').getBoundingClientRect();
        return { left: textBox.left, right: textBox.right, frameLeft: frameBox.left, frameRight: frameBox.right };
      });
      expect(bounds.left).toBeGreaterThanOrEqual(bounds.frameLeft);
      expect(bounds.right).toBeLessThanOrEqual(bounds.frameRight);
      const masks = await summary.evaluate(element => {
        const values = [];
        for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
          values.push(getComputedStyle(ancestor).maskImage);
          if (ancestor.classList.contains('album-track-table__frame')) break;
        }
        return values;
      });
      expect(masks.every(mask => mask === 'none')).toBe(true);
    }
    const decoration = await frame.locator(':scope > .album-track-table__total').evaluate(element => {
      const style = getComputedStyle(element, '::before');
      return { mask: style.maskImage, pointerEvents: style.pointerEvents };
    });
    expect(decoration.mask).toContain('linear-gradient');
    expect(decoration.pointerEvents).toBe('none');
    await expect(frame.getByRole('table')).toHaveCount(2);
    await expect(frame.locator('.compact-data-table-header')).toHaveCount(1);
    // INT-038 (ef3feea3e): with more than one disc every disc is headed, the main disc included.
    await expect(frame.getByRole('heading')).toHaveText(['CD 1', 'Bonus Disc']);
    const wrappedLines = await frame.locator('.album-track-table__total > div').evaluateAll(lines => lines.filter(line => {
      const range = document.createRange();
      range.selectNodeContents(line);
      return new Set(Array.from(range.getClientRects(), rect => Math.round(rect.top))).size !== 1;
    }).length);
    expect(wrappedLines, 'every duration stays on its label line').toBe(0);
    await frame.screenshot({ path: testInfo.outputPath('duration-summaries.png') });
  });
}

for (const scenario of [
  { setting: false, motion: 'no-preference' },
  { setting: true, motion: 'reduce' },
  { setting: false, motion: 'reduce' },
  { setting: true, motion: 'no-preference' },
]) {
  test(`playing motion independently honors setting ${scenario.setting} and OS ${scenario.motion}`, async ({ page }) => {
    await mountAlbumDetailsComponents(page);
    await page.emulateMedia({ reducedMotion: scenario.motion });
    await page.locator('#table-host').evaluate((host, setting) => {
      host.innerHTML = buildAlbumTrackTableHtml({
        groups: [{ tracks: [{ path: 'playing', title: 'Playing track', isCurrent: true, isPlaying: true }] }],
        playingAnimation: setting,
      });
    }, scenario.setting);
    const row = page.locator('.album-track-table__row');
    await expect(row).toHaveClass(/album-track-table__row--playing/);
    await expect(row).toHaveCSS('outline-style', 'solid');
    await expect(row).toHaveCSS('outline-width', '1px');
    const spectrum = row.locator('.album-track-table__spectrum');
    if (scenario.setting && scenario.motion === 'no-preference') {
      await expect(spectrum).toBeVisible();
      const turns = await spectrum.evaluate(element => ['::before', '::after'].map(pseudo => getComputedStyle(element, pseudo).animationName));
      expect(turns).toEqual(['album-track-perimeter-spectrum', 'album-track-perimeter-spectrum']);
    } else {
      await expect(spectrum).toBeHidden();
    }
    if (!scenario.setting || scenario.motion === 'reduce') {
      expect(await row.evaluate(element => element.getAnimations({ subtree: true })
        .filter(animation => animation.playState === 'running').length)).toBe(0);
    }
  });
}

test('long album track titles preserve all four usable columns with combined number and Play inside a narrow dialog', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  await page.setViewportSize({ width: 390, height: 844 });
  const row = page.locator('[data-track-row-path="two.flac"]');
  await row.locator('.album-track-table__title').evaluate(element => { element.textContent = 'A very long album track title that must yield to the duration and problem controls '.repeat(4); });
  const table = page.getByRole('table', { name: /Album tracks/ });
  const dialog = page.locator('.track-modal-dialog');
  const [tableBox, dialogBox, rowBox] = await Promise.all([table.boundingBox(), dialog.boundingBox(), row.boundingBox()]);
  expect(rowBox.x + rowBox.width).toBeLessThanOrEqual(tableBox.x + tableBox.width + 1);
  expect(rowBox.x + rowBox.width).toBeLessThanOrEqual(dialogBox.x + dialogBox.width + 1);
  await expect(row.locator('[role="cell"]')).toHaveCount(4);
  for (const name of ['Play track', 'Open this track in Problematic Files']) {
    const button = row.getByRole('button', { name, exact: true });
    await expect(button).toBeVisible();
    const box = await button.boundingBox();
    expect(box.x + box.width).toBeLessThanOrEqual(tableBox.x + tableBox.width + 1);
    await button.click();
  }
  const duration = await row.locator('[data-cdt-column="duration"]').boundingBox();
  expect(duration.x + duration.width).toBeLessThanOrEqual(tableBox.x + tableBox.width + 1);
  const title = row.locator('.album-track-table__title');
  await expect(title).toHaveCSS('text-overflow', 'ellipsis');
  expect(await title.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true);
});

test('a non-Latin title shows its Latin form after a dot on the same line, dimmed; Latin and Cyrillic titles show none', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  await page.locator('#table-host').evaluate((host) => {
    host.innerHTML = buildAlbumTrackTableHtml({
      groups: [{ discNumber: 1, tracks: [
        { path: 'one.flac', title: '夜明け', titleTransliteration: 'Ouka shou', trackNumber: 1, duration: '3:20' },
        { path: 'two.flac', title: 'Kiss', trackNumber: 2, duration: '2:11' },
        { path: 'three.flac', title: 'Кино', trackNumber: 3, duration: '4:02' },
      ] }],
      totalLength: '9m 33s',
    });
  });
  const title = page.locator('[data-track-row-path="one.flac"] .album-track-table__title');
  const latin = title.locator('.album-track-table__transliteration');
  await expect(title).toHaveText('夜明け•Ouka shou');
  await expect(latin).toBeVisible();
  await expect(latin.locator('[aria-hidden="true"]')).toHaveText('•');
  await expect(latin).toHaveCSS('color', 'rgb(154, 169, 188)');
  const [titleBox, latinBox] = await Promise.all([title.boundingBox(), latin.boundingBox()]);
  expect(Math.abs((latinBox.y + latinBox.height / 2) - (titleBox.y + titleBox.height / 2))).toBeLessThanOrEqual(2);
  expect(latinBox.x + latinBox.width).toBeLessThanOrEqual(titleBox.x + titleBox.width + 1);
  for (const path of ['two.flac', 'three.flac']) {
    await expect(page.locator(`[data-track-row-path="${path}"] .album-track-table__transliteration`)).toHaveCount(0);
  }
});

test('on a phone a Latin form stays on the title\'s line after its dot and the credit takes the next line, dimmed', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/mobile-layout.css') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#table-host').evaluate((host) => {
    host.innerHTML = buildAlbumTrackTableHtml({
      groups: [{ discNumber: 1, tracks: [
        { path: 'one.flac', title: '夜明けの歌', titleTransliteration: 'Yoake no uta', secondaryArtist: 'Aster Lane, feat. Mira Vale', trackNumber: 1, duration: '3:20' },
        { path: 'two.flac', title: 'Kiss', secondaryArtist: 'feat. Kim', trackNumber: 2, duration: '2:11' },
        { path: 'three.flac', title: '雲の上', titleTransliteration: 'Kumo no ue', trackNumber: 3, duration: '4:02' },
        // The server's own joins: " / feat." after the other credits, and a MusicBrainz "A feat. B".
        { path: 'four.flac', title: 'Glow', secondaryArtist: 'Aster Lane / feat. Juniper Coast', trackNumber: 4, duration: '3:00' },
        { path: 'five.flac', title: 'Ember', secondaryArtist: 'Orion Field feat. Kim', trackNumber: 5, duration: '3:00' },
        { path: 'six.flac', title: 'Defeat. Again', secondaryArtist: 'Defeat. Kim', trackNumber: 6, duration: '3:00' },
      ] }],
      totalLength: '9m 33s',
    });
  });
  const row = page.locator('[data-track-row-path="one.flac"]');
  const title = row.locator('.album-track-table__title');
  const latin = title.locator('.album-track-table__transliteration');
  const credit = title.locator('.album-track-table__secondary');
  await expect(latin).toBeVisible();
  await expect(latin.locator('[aria-hidden="true"]')).toBeVisible();
  // No parentheses.
  expect(await latin.evaluate((node) => [getComputedStyle(node, '::before').content, getComputedStyle(node, '::after').content]))
    .toEqual(['none', 'none']);
  await expect(credit).toHaveText('Aster Lane, feat. Mira Vale');
  await expect(credit).toHaveCSS('color', 'rgb(154, 169, 188)');
  await expect(credit).toHaveCSS('font-weight', '400');
  // The featured artist: dimmed like the line, at its weight, told apart by an underline alone.
  const guest = credit.locator('.album-track-table__credit-guest');
  await expect(guest).toHaveText('Mira Vale');
  await expect(guest).toHaveCSS('color', 'rgb(154, 169, 188)');
  await expect(guest).toHaveCSS('font-weight', '400');
  await expect(guest).toHaveCSS('text-decoration-line', 'underline');
  // The Latin form starts on the title's own line (it may wrap on, never start a line of its own); the credit
  // follows below it, all inside the row.
  const titleLine = await title.evaluate((node) => { const range = document.createRange(); range.setStart(node.firstChild, 0); range.setEnd(node.firstChild, node.firstChild.length); return range.getBoundingClientRect(); });
  const latinFirstLine = await latin.evaluate((node) => node.getClientRects()[0].toJSON());
  expect(latinFirstLine.top).toBeLessThan(titleLine.bottom);
  expect(latinFirstLine.left).toBeGreaterThanOrEqual(titleLine.right - 1);
  const [latinBox, creditBox, rowBox] = await Promise.all([latin.boundingBox(), credit.boundingBox(), row.boundingBox()]);
  expect(creditBox.y).toBeGreaterThanOrEqual(latinBox.y + latinBox.height - 1);
  expect(creditBox.y + creditBox.height).toBeLessThanOrEqual(rowBox.y + rowBox.height);
  const shortLatin = await page.locator('[data-track-row-path="three.flac"] .album-track-table__transliteration')
    .evaluate((node) => node.getClientRects().length);
  expect(shortLatin).toBe(1);
  for (const [name, guests] of [['two.flac', 'Kim'], ['four.flac', 'Juniper Coast'], ['five.flac', 'Kim']]) {
    await expect(page.locator(`[data-track-row-path="${name}"] .album-track-table__credit-guest`)).toHaveText(guests);
  }
  await expect(page.locator('[data-track-row-path="six.flac"] .album-track-table__credit-guest')).toHaveCount(0);
});

test('search-match hover retains its accent treatment through the table cascade', async ({ page }) => {
  await mountAlbumDetailsComponents(page);
  const row = page.locator('[data-track-row-path="two.flac"]');
  await row.evaluate(element => {
    element.classList.add('album-track-table__row--search-match');
    const expected = document.createElement('div');
    expected.id = 'expected-match-hover';
    expected.style.background = 'color-mix(in srgb, var(--album-track-accent) 15%, transparent)';
    element.parentElement.appendChild(expected);
  });
  const expected = await page.locator('#expected-match-hover').evaluate(element => getComputedStyle(element).backgroundColor);
  await row.hover();
  await expect(row).toHaveCSS('background-color', expected);
});

test('per-track Play hover uses the player Play color without shifting layout', async ({ page }) => {
  await mountAlbumTrackTable(page);

  const playButton = page.getByRole('button', { name: 'Play track', exact: true });
  await expect(playButton).toBeVisible();
  await expect(playButton).toHaveCSS('outline-style', 'none');

  const beforeHoverBox = await playButton.boundingBox();
  expect(beforeHoverBox).not.toBeNull();

  await playButton.hover();

  await expect(playButton).toHaveCSS('outline-style', 'solid');
  await expect(playButton).toHaveCSS('outline-width', '2px');
  await expect(playButton).toHaveCSS('outline-offset', '2px');
  await expect(playButton).toHaveCSS('outline-color', 'rgb(52, 202, 120)');

  const afterHoverBox = await playButton.boundingBox();
  expect(afterHoverBox).toEqual(beforeHoverBox);
});

test('playing album rows use the player accent color', async ({ page }) => {
  await mountAlbumTrackTable(page);
  const table = page.locator('.album-track-table');
  await table.evaluate((element) => {
    element.innerHTML = '<div class="compact-data-table-row album-track-table__row album-track-table__row--playing"><span>Track</span></div>';
  });
  await expect(table.locator('.album-track-table__row')).toHaveCSS('--album-track-accent', '#55c7ff');
});
test('Album Details header actions show no edge on hover while keyboard focus keeps its outline without shifting layout', async ({ page }) => {
  await mountAlbumDetailsComponents(page);

  const action = page.getByRole('button', { name: 'Edit album tags', exact: true });
  const restingBox = await action.boundingBox();
  expect(restingBox).not.toBeNull();
  await expect(action).toHaveCSS('border-color', 'rgba(0, 0, 0, 0)');

  await action.hover();
  await expect(action).toHaveCSS('outline-style', 'none');
  await expect(action).toHaveCSS('border-color', 'rgba(0, 0, 0, 0)');
  expect(await action.boundingBox()).toEqual(restingBox);

  await page.mouse.move(0, 0);
  await page.keyboard.press('Tab');
  await expect(action).toBeFocused();
  await expect(action).toHaveCSS('outline-width', '1px');
  await expect(action).toHaveCSS('outline-color', 'rgb(114, 186, 255)');
  expect(await action.boundingBox()).toEqual(restingBox);
});

test('problem status uses a hidden header track immediately before Length', async ({ page }) => {
  await mountAlbumDetailsComponents(page);

  const table = page.getByRole('table', { name: /Album tracks/ });
  const problemHeader = table.locator('[data-cdt-column="problem"][aria-hidden="true"]');
  const problemRow = table.locator('[data-cdt-row-key="two.flac"]');
  const cleanRow = table.locator('[data-cdt-row-key="one.flac"]');
  const problemCell = problemRow.locator('[data-cdt-column="problem"]');
  const problemButton = problemCell.getByRole('button', { name: 'Open this track in Problematic Files', exact: true });
  const problemDuration = problemRow.locator('[data-cdt-column="duration"]');
  const cleanDuration = cleanRow.locator('[data-cdt-column="duration"]');

  await expect(problemHeader).toHaveCount(1);
  await expect(table.getByRole('columnheader', { name: 'Problem' })).toHaveCount(0);
  await expect(problemButton).toBeVisible();
  const [problemBox, durationBox, cleanDurationBox] = await Promise.all([
    problemCell.boundingBox(),
    problemDuration.boundingBox(),
    cleanDuration.boundingBox(),
  ]);
  expect(problemBox).not.toBeNull();
  expect(durationBox).not.toBeNull();
  expect(cleanDurationBox).not.toBeNull();
  expect(problemBox.x + problemBox.width).toBeLessThanOrEqual(durationBox.x);
  expect(durationBox.x).toBeCloseTo(cleanDurationBox.x, 1);
});

for (const [device, width] of [['web', 960], ['phone', 390]]) {
  test(`the album's own "!" stands above the first row at the table's right end and never flashes on a tap, ${device}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent('<style>body { margin: 0; }</style><main id="mobile-page-outlet"><div id="table"></div></main>');
    // alert-components.css, which every page loads, switches the tap colour off for the whole document.
    for (const file of [path.join(repositoryRoot, 'music_app/static/css/runtime/alert-components.css'),
      compactDataTableCssPath, albumTrackTableCssPath, trackModalCssPath,
      path.join(repositoryRoot, 'music_app/static/css/mobile-layout.css')]) await page.addStyleTag({ path: file });
    await page.evaluate(() => {
      window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
      window.ButtonComponent = { renderIconSvg: () => '' };
    });
    for (const file of ['compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
      await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
    }
    const render = (reasons) => page.evaluate((labels) => {
      document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({
        groups: [{ tracks: [{ title: 'Steel Gate', path: '/m/1.flac', duration: '3:42' }] }],
        albumProblem: { reasons: labels, trackPath: '/m/1.flac' },
      });
    }, reasons);
    await render(['Missing year', 'Missing cover art']);
    const mark = page.locator('.album-track-table__header .track-problem-link');
    await expect(mark).toHaveCount(1);
    await expect(mark).toHaveAttribute('title', 'Missing year, Missing cover art. Open this album in Problematic Files');
    const [box, table, row] = await Promise.all([mark, page.locator('.album-track-table'), page.locator('.album-track-table__row')]
      .map((part) => part.boundingBox()));
    expect(box.y + box.height).toBeLessThanOrEqual(row.y);
    expect(table.x + table.width - box.x - box.width).toBeLessThanOrEqual(4);
    expect(box.width).toBeCloseTo(box.height, 0);
    if (device === 'phone') await expect(mark).toHaveCSS('-webkit-tap-highlight-color', 'rgba(0, 0, 0, 0)');
    await render([]);
    await expect(page.locator('.album-track-table__header')).toHaveCount(0);
  });
}

test('Editorial table aligns left while its final 1px outline fades into the original footer', async ({ page }) => {
  await mountAlbumDetailsComponents(page);

  const title = page.getByRole('heading', { name: 'The Whirlwind', exact: true });
  const table = page.getByRole('table', { name: /Album tracks/ });
  const total = page.locator('.album-track-table__total');
  const [titleBox, tableBox] = await Promise.all([title.boundingBox(), table.boundingBox()]);
  expect(titleBox).not.toBeNull();
  expect(tableBox).not.toBeNull();
  expect(tableBox.x).toBeCloseTo(titleBox.x, 1);

  const edge = await table.evaluate((element) => {
    const tableEdge = getComputedStyle(element, '::after');
    return {
      width: tableEdge.width,
      right: tableEdge.right,
      backgroundImage: tableEdge.backgroundImage,
    };
  });
  expect(edge.width).toBe('1px');
  expect(edge.right).toBe('-1px');
  // The edge sits on the table's border: the album's own table never scrolls on its own, so nothing clips it.
  await expect(table).toHaveAttribute('data-cdt-overflow', 'none');
  await expect(table).toHaveCSS('overflow-x', 'visible');
  expect(edge.backgroundImage).toContain('linear-gradient');
  expect(edge.backgroundImage).toContain('/ 0.75)');
  await expect(total).toHaveCSS('border-right-width', '1px');
  expect(await total.evaluate((element) => getComputedStyle(element, '::after').content)).toBe('none');
});


test('decoded Album Details artwork stays square and visible while only tracks scroll at short desktop heights', async ({ page }) => {
  const art = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360"><rect width="480" height="360" fill="teal"/></svg>');
  for (const { height, trackCount } of [{ height: 960, trackCount: 5 }, { height: 400, trackCount: 30 }]) {
    await page.setViewportSize({ width: 1440, height });
    await page.route('http://album-track-table-component.test/artwork', route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><html><head><style>:root{--panel:#101a29;--border:#526172;--text:#f3f6fa;--muted:#9aa9bc}*{box-sizing:border-box}body{margin:0}</style></head><body>
        <div id="track-modal" class="track-modal"><div class="track-modal-dialog">
          <header class="track-modal-header"><div class="album-details-header"><h2>Natural Filename Order Fixture</h2></div></header>
          <div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover">
          <div class="track-modal-cover-shell"><div class="album-artbox album-artbox--ready" data-album-artbox-state="ready">
            <button class="track-modal-cover-button" data-open-lightbox="1"><span class="track-modal-cover-visual"><img alt="Album cover" src="${art}"></span></button>
            <span class="album-artbox__overlay"><button class="action-button" aria-label="Cover Look Up"></button><button class="action-button" aria-label="Fast fetch cover"></button></span>
          </div></div>
          </div><main class="track-modal-main"><div class="track-modal-list" id="table-host"></div></main></div>
        </div></div></body></html>`,
    }));
    await page.goto('http://album-track-table-component.test/artwork');
    for (const cssPath of [baseLayoutCssPath, buttonComponentCssPath, compactDataTableCssPath, albumTrackTableCssPath, albumDetailsComponentsCssPath, trackModalCssPath,
      path.join(repositoryRoot, 'music_app/static/css/runtime/album-artbox-and-gallery-card.css')]) await page.addStyleTag({ path: cssPath });
    await page.addScriptTag({ content: `function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'); }` });
    for (const file of ['button-component.js', 'runtime/compact-data-table.js', 'runtime/player-track-source.js', 'runtime/album-track-table.js']) await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js', file) });
    await page.locator('#table-host').evaluate((host, count) => {
      host.innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: Array.from({ length: count }, (_, i) => ({ path: `track-${i}`, title: `Track ${i + 1}`, trackNumber: i + 1, duration: '3:00' })) }], totalLength: '15m' });
    }, trackCount);
    const image = page.locator('#track-modal-cover .track-modal-cover-visual > img');
    await expect(image).toHaveCount(1);
    await expect(image).toBeVisible();
    const geometry = await image.evaluate(img => {
      const rect = img.getBoundingClientRect(), cover = img.closest('.track-modal-cover').getBoundingClientRect();
      const list = document.querySelector('.track-modal-list'), dialog = document.querySelector('.track-modal-dialog');
      return { width: rect.width, height: rect.height, coverHeight: cover.height, complete: img.complete, naturalWidth: img.naturalWidth,
        naturalHeight: img.naturalHeight, objectFit: getComputedStyle(img).objectFit,
        listScroll: list.scrollHeight > list.clientHeight, listOverflow: getComputedStyle(list).overflowY,
        dialogOverflow: getComputedStyle(dialog).overflowY, dialogBottom: dialog.getBoundingClientRect().bottom };
    });
    expect(geometry.complete).toBe(true);
    expect(geometry.naturalWidth).toBe(480);
    expect(geometry.naturalHeight).toBe(360);
    expect(geometry.objectFit).toBe('fill');
    expect(geometry.width).toBeGreaterThan(0);
    expect(geometry.width).toBeCloseTo(geometry.height, 0);
    expect(geometry.height).toBeLessThanOrEqual(geometry.coverHeight);
    const overlayGeometry = await page.locator('.album-artbox').evaluate((artbox) => {
      const artboxRect = artbox.getBoundingClientRect();
      const imageRect = artbox.querySelector('img').getBoundingClientRect();
      const overlayRect = artbox.querySelector('.album-artbox__overlay').getBoundingClientRect();
      return {
        artboxIsSquare: Math.abs(artboxRect.width - artboxRect.height) < 1,
        overlayInsideImage: overlayRect.right <= imageRect.right + 1
          && overlayRect.bottom <= imageRect.bottom + 1,
      };
    });
    expect(overlayGeometry.artboxIsSquare).toBe(true);
    expect(overlayGeometry.overlayInsideImage).toBe(true);
    expect(geometry.dialogBottom).toBeLessThanOrEqual(height);
    expect(geometry.dialogOverflow).toBe('hidden');
    if (height === 400) {
      expect(geometry.listScroll).toBe(true);
      expect(geometry.listOverflow).toBe('auto');
    }
    await page.unroute('http://album-track-table-component.test/artwork');
  }
});

for (const width of [340, 760]) {
  test(`Loose Tracks keep #, Track and Length in view and show File path only with room in a ${width}px table`, async ({ page }) => {
    await mountAlbumDetailsComponents(page);
    await page.setViewportSize({ width: 1280, height: 844 });
    await page.locator('#table-host').evaluate((host, hostWidth) => {
      host.style.width = `${hostWidth}px`;
      host.innerHTML = buildAlbumTrackTableHtml({
        showPath: true,
        forceGroupLabels: true,
        collapsibleGroups: true,
        ariaLabel: 'Loose tracks',
        groups: [{ discLabel: 'Non-album rarity', tracks: [{
          path: 'D:/Music/A very long artist folder name/A very long album folder name/01 - A very long loose track title.flac',
          displayPath: 'A very long artist folder name/A very long album folder name/01 - A very long loose track title.flac',
          title: 'A very long loose track title that should truncate', trackNumber: 1, duration: '12:34',
        }] }],
        totalLength: '12m 34s',
      });
    }, width);
    const table = page.getByRole('table', { name: /Loose tracks/ });
    const row = table.locator('.album-track-table__row').first();
    const tableBox = await table.boundingBox();
    for (const column of ['number', 'title', 'duration']) {
      const cell = row.locator(`[data-cdt-column="${column}"]`);
      await expect(cell).toBeVisible();
      const box = await cell.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(tableBox.x - 0.5);
      expect(box.x + box.width).toBeLessThanOrEqual(tableBox.x + tableBox.width + 0.5);
    }
    await expect(row.locator('[data-cdt-column="duration"]')).toHaveText('12:34');
    await expect(table.locator('[data-cdt-column="problem"]')).toHaveCount(0);
    const pathCell = row.locator('[data-cdt-column="path"]');
    if (width < 520) await expect(pathCell).toBeHidden();
    else await expect(pathCell).toBeVisible();
    const scroll = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(scroll).toBeLessThanOrEqual(0);
  });
}

// Owner (2026-11-24): a search that matched a CD name opens Album Details on that CD. The CD heading and its
// first matched tracks come into view, unclipped and below anything pinned over the track area.
for (const pinned of [false, true]) {
  test(`a CD the search matched scrolls into view below ${pinned ? 'a pinned page header' : 'the album header'}`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 600 });
    await page.route('http://album-track-table-component.test/matched-cd', route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><html><head><style>:root{--panel:#101a29;--border:#526172;--text:#f3f6fa;--muted:#9aa9bc}*{box-sizing:border-box}body{margin:0}
        .pinned-header{position:sticky;top:0;z-index:3;height:64px;background:#101a29}</style></head><body>
        <div id="track-modal" class="track-modal"><div class="track-modal-dialog">
          <header class="track-modal-header"><div class="album-details-header"><h2>Watcher Pirate Copies</h2></div></header>
          <div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover"></div>
          <main class="track-modal-main"><div class="track-modal-list" id="table-host">${pinned ? '<div class="pinned-header">Pinned</div>' : ''}<div id="tracks"></div></div></main></div>
        </div></div></body></html>`,
    }));
    await page.goto('http://album-track-table-component.test/matched-cd');
    for (const cssPath of [baseLayoutCssPath, buttonComponentCssPath, compactDataTableCssPath, albumTrackTableCssPath, albumDetailsComponentsCssPath, trackModalCssPath]) {
      await page.addStyleTag({ path: cssPath });
    }
    await page.addScriptTag({ content: `function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'); }` });
    for (const file of ['button-component.js', 'runtime/compact-data-table.js', 'runtime/player-track-source.js', 'runtime/album-track-table.js']) await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js', file) });
    await page.locator('#tracks').evaluate((host) => {
      const tracks = (disc, count, match) => Array.from({ length: count }, (_, i) => ({
        path: `cd${disc}-${i}`, title: `CD ${disc} Track ${i + 1}`, trackNumber: i + 1, duration: '3:00', isSearchMatch: match,
      }));
      host.innerHTML = buildAlbumTrackTableHtml({ multiDisc: true, groups: [
        { discNumber: 1, discLabel: 'CD 1 • Moscow Club 2014', tracks: tracks(1, 30, false) },
        { discNumber: 2, discLabel: 'CD 2 • V-ROX Festival 2015', discMatchesSearch: true, tracks: tracks(2, 16, true) },
      ] });
    });
    const list = page.locator('.track-modal-list');
    const disc = page.locator('[data-disc-search-match="true"]');
    await expect(disc).toHaveCount(1);
    const heading = disc.locator('.album-track-table__disc-heading');
    await expect(heading).toHaveText('CD 2 • V-ROX Festival 2015');
    await expect(heading).not.toBeInViewport();

    await disc.evaluate(node => revealAlbumTrackTableDisc(node));

    const geometry = await page.evaluate(() => {
      const list = document.querySelector('.track-modal-list').getBoundingClientRect();
      const pinnedBottom = document.querySelector('.pinned-header')?.getBoundingClientRect().bottom ?? list.top;
      const headingNode = document.querySelector('[data-disc-search-match="true"] .album-track-table__disc-heading');
      const heading = headingNode.getBoundingClientRect();
      const matches = [...document.querySelectorAll('[data-disc-search-match="true"] [data-track-search-match="true"]')]
        .slice(0, 2).map(row => row.getBoundingClientRect());
      const hit = document.elementFromPoint(heading.left + 4, heading.top + 2);
      return { listTop: list.top, listBottom: list.bottom, pinnedBottom, headingTop: heading.top, matches,
        headingUncovered: headingNode.contains(hit) };
    });
    expect(geometry.headingUncovered).toBe(true);
    expect(Math.abs(geometry.headingTop - geometry.pinnedBottom)).toBeLessThanOrEqual(1);
    expect(geometry.headingTop).toBeGreaterThanOrEqual(geometry.listTop);
    for (const row of geometry.matches) {
      expect(row.top).toBeGreaterThan(geometry.headingTop);
      expect(row.bottom).toBeLessThanOrEqual(geometry.listBottom);
    }
    await expect(page.getByText('CD 2 Track 1', { exact: true })).toBeInViewport({ ratio: 1 });

    // Already in view: a second reveal leaves the scroll where it is.
    const scrollTop = await list.evaluate(node => node.scrollTop);
    await disc.evaluate(node => revealAlbumTrackTableDisc(node));
    expect(await list.evaluate(node => node.scrollTop)).toBe(scrollTop);
  });
}

test('a phone pinch size grows the whole track table at the page width, ellipsizing titles and keeping lengths whole', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await page.setContent('<style>body { margin: 0; }</style><div id="mobile-page-outlet"><div id="table"></div></div>');
  await page.addStyleTag({ path: compactDataTableCssPath });
  await page.addStyleTag({ path: albumTrackTableCssPath });
  await page.evaluate(() => {
    window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.ButtonComponent = { renderIconSvg: () => '' };
  });
  for (const file of ['compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate(() => {
    document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
      { title: 'A title long enough to need an ellipsis once the rows grow on a phone', secondaryArtist: 'Guest', duration: '12:42' },
      { title: 'Short', duration: '2:10' },
    ] }] });
  });
  const measure = () => page.evaluate(() => {
    const table = document.querySelector('.album-track-table');
    const row = document.querySelector('.album-track-table__row');
    const title = row.querySelector('.album-track-table__title');
    const duration = row.querySelector('[data-cdt-column="duration"]');
    const box = element => element.getBoundingClientRect();
    return { table: box(table).width, tableRight: box(table).right, row: box(row).height,
      durationRight: box(duration).right, durationClipped: duration.scrollWidth > duration.clientWidth,
      titleEllipsized: title.scrollWidth > title.clientWidth && getComputedStyle(title).textOverflow === 'ellipsis',
      fontSize: Number.parseFloat(getComputedStyle(title).fontSize) * Number(getComputedStyle(table).zoom || 1) };
  });
  const base = await measure();
  await page.evaluate(() => document.documentElement.style.setProperty('--album-track-table-scale', '1.6'));
  const large = await measure();
  expect(large.table).toBeCloseTo(base.table, 0);
  expect(large.tableRight).toBeLessThanOrEqual(390);
  expect(large.row).toBeGreaterThan(base.row * 1.5);
  expect(large.durationRight).toBeLessThanOrEqual(large.tableRight);
  expect(large.durationClipped).toBe(false);
  expect(large.titleEllipsized).toBe(true);
  await page.setContent('<div id="table"></div>');
});

// Album Details: the "Local only" badge is centred on its title's text line, and another edition's icon on its section
// heading, on a phone and on a desktop, with or without a translation and a credit below the title.
for (const width of [390, 960]) {
  test(`a "Local only" badge and an edition heading's icon sit centred on their line at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent('<div id="table"></div>');
    for (const css of [baseLayoutCssPath, compactDataTableCssPath, albumTrackTableCssPath,
      path.join(repositoryRoot, 'music_app/static/css/runtime/alert-components.css'), buttonComponentCssPath]) await page.addStyleTag({ path: css });
    await page.evaluate(() => {
      window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    });
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
    for (const file of ['markup-format-helpers.js', 'alert-components.js', 'running-line.js', 'compact-data-table.js',
      'player-track-source.js', 'album-track-table.js']) {
      await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
    }
    await page.evaluate(() => {
      document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
        { path: 'a', title: 'Prologue', duration: '1:04', localOnly: true },
        { path: 'b', title: 'Harbour Lights', duration: '3:10', localOnly: true, titleTranslation: 'Lights of the Harbour',
          secondaryArtist: 'feat. Guest Singer' },
        // A long title ellipsizes before its badge, which stays in view.
        { path: 'd', title: 'A very long local title that cannot fit beside its badge '.repeat(4), duration: '9:59', localOnly: true },
        { path: 'c', title: 'Night Ferry', duration: '3:18', section: 'BONUS FROM ANOTHER EDITION',
          editionReleaseMbid: '00000000-0000-4000-8000-0000000000c4' },
      ] }] });
    });
    const offsets = await page.evaluate(() => [...document.querySelectorAll('.album-track-table__title-line')].map((line) => {
      const range = document.createRange();
      const ownText = line.querySelector('.album-track-table__title-text');
      range.selectNodeContents(ownText.firstChild);
      const text = range.getBoundingClientRect();
      const badge = line.lastElementChild.getBoundingClientRect();
      return { centre: (badge.top + badge.bottom) / 2 - (text.top + text.bottom) / 2, after: badge.left - ownText.getBoundingClientRect().right,
        inside: badge.right <= line.closest('[data-cdt-column="title"]').getBoundingClientRect().right + 0.5,
        clipped: ownText.scrollWidth > ownText.clientWidth };
    }));
    expect(offsets).toHaveLength(3);
    expect(offsets.map((offset) => offset.clipped)).toEqual([false, false, true]);
    // The edition's icon sits on its heading, after the heading's text and centred on it; the song has none.
    const heading = await page.evaluate(() => {
      const line = document.querySelector('.album-track-table__section-heading');
      const title = line.querySelector('.album-track-table__section-title').getBoundingClientRect();
      const icon = line.querySelector('.ui-external-link').getBoundingClientRect();
      return { centre: (icon.top + icon.bottom) / 2 - (title.top + title.bottom) / 2, after: icon.left - title.right,
        songIcons: document.querySelectorAll('[data-track-row-path="c"] .ui-external-link').length };
    });
    expect(Math.abs(heading.centre)).toBeLessThanOrEqual(0.5);
    expect(heading.after).toBeGreaterThan(0);
    expect(heading.songIcons).toBe(0);
    for (const offset of offsets) {
      expect(Math.abs(offset.centre)).toBeLessThanOrEqual(0.5);
      expect(offset.after).toBeGreaterThan(0);
      expect(offset.inside).toBe(true);
    }
  });
}

// Album Details: a set on the album's Discogs release is headed "EXTRA - [Discogs badge] (<edition>)": the badge the
// album art shows stands for the word Discogs, centred on the heading's text and opening that release in a new tab.
for (const width of [390, 960]) {
  test(`an EXTRA - Discogs heading carries the cover's Discogs badge for its release at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent('<div id="table"></div>');
    for (const css of [baseLayoutCssPath, compactDataTableCssPath, albumTrackTableCssPath,
      path.join(repositoryRoot, 'music_app/static/css/runtime/alert-components.css'), buttonComponentCssPath,
      path.join(repositoryRoot, 'music_app/static/css/runtime/album-details-components.css')]) await page.addStyleTag({ path: css });
    await page.evaluate(() => {
      window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    });
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
    for (const file of ['markup-format-helpers.js', 'alert-components.js', 'running-line.js', 'compact-data-table.js',
      'player-track-source.js', 'album-details-components.js', 'album-track-table.js']) {
      await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', file) });
    }
    await page.evaluate(() => {
      document.getElementById('table').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [
        { path: 'a', title: 'Harbour Lights', duration: '3:10' },
        { path: 'b', title: 'Night Ferry', duration: '3:18', section: 'EXTRA - Discogs (Live at Lantern Hall)',
          editionDiscogsReleaseId: '900006' },
      ] }] });
    });
    const heading = page.locator('.album-track-table__section-heading');
    await expect(heading).toHaveText('EXTRA -Discogs(Live at Lantern Hall)');
    await expect(heading.locator('.album-track-table__section-title')).toHaveText(['EXTRA -', '(Live at Lantern Hall)']);
    const link = heading.locator('a.ui-external-link--discogs');
    await expect(link).toHaveCount(1);
    await expect(link).toBeVisible();
    await expect(link).toHaveText('Discogs');
    await expect(link).toHaveAttribute('href', 'https://www.discogs.com/release/900006');
    await expect(link).toHaveAttribute('target', '_blank');
    const placed = await page.evaluate(() => {
      const line = document.querySelector('.album-track-table__section-heading');
      const [title, edition] = [...line.querySelectorAll('.album-track-table__section-title')].map((part) => part.getBoundingClientRect());
      const badge = line.querySelector('.ui-external-link').getBoundingClientRect();
      const icon = line.querySelector('.ui-external-link__icon').getBoundingClientRect();
      return { centre: (badge.top + badge.bottom) / 2 - (title.top + title.bottom) / 2, after: badge.left - title.right,
        before: edition.left - badge.right, oneLine: Math.abs(edition.top - title.top) <= 0.5,
        icon: icon.width > 0 && icon.height > 0,
        songLinks: document.querySelectorAll('[data-track-row-path="b"] .ui-external-link').length };
    });
    expect(Math.abs(placed.centre)).toBeLessThanOrEqual(0.5);
    expect(placed.after).toBeGreaterThan(0);
    expect(placed.before).toBeGreaterThan(0);
    expect(placed.oneLine).toBe(true);
    expect(placed.icon).toBe(true);
    expect(placed.songLinks).toBe(0);
  });
}
