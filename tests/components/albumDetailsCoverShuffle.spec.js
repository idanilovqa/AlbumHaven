const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner 2026-12-05: "when the animation of moving covers in 3-cover artbox is done, the cover that moves behind does
// not arrive at proper place, and then the image is replaced and it looks like all covers jump slightly".
// The last frame of the shuffle must be the settled stack: same boxes, same transforms, same pixels.

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-cover-shuffle.test';
const colors = ['#c0392b', '#2e86c1', '#28b463'];
const DURATION = 1100;

function pageHtml({ phone, layout }) {
  const cover = '<div class="track-modal-cover" id="track-modal-cover"></div>';
  const rows = Array.from({ length: 12 }, (_, index) => `<div class="compact-data-table-row" style="height:32px">Track ${index + 1}</div>`).join('');
  const main = `<div class="track-modal-main"><div class="track-modal-list" id="track-modal-list"><div class="album-track-table">${rows}</div></div></div>`;
  const body = phone
    ? `<div class="track-modal-body"><div class="mobile-album-overview"><div class="mobile-album-overview__rail"></div>${cover}</div>${main}</div>`
    : `<div class="track-modal-body">${cover}${main}</div>`;
  return `<!doctype html><html data-album-details-layout="${layout}"><head></head><body>
    <div class="track-modal${phone ? ' is-mobile-page' : ''}" id="track-modal"${phone ? ` data-mobile-album-layout="${layout}"` : ''}>
      <div class="track-modal-dialog" role="dialog" aria-modal="true">
        <div class="track-modal-header"><header class="album-details-header" data-album-details-layout="${layout}"><div class="album-details-header__identity"><h3 class="album-details-header__primary">Album</h3></div></header></div>
        ${body}
      </div>
    </div>
  </body></html>`;
}

async function mountStack(page, { phone = false, layout = 'classic_bar', secondArtbox = false, noStore = false, galleryFront = false } = {}) {
  await page.setViewportSize(phone ? { width: 390, height: 844 } : { width: 1100, height: 800 });
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/`, (route) => route.fulfill({ contentType: 'text/html', body: pageHtml({ phone, layout }) }));
  // Each selected cover is a distinct solid picture, so a swapped or misplaced cover changes pixels.
  await page.route(`${origin}/cover/**`, (route) => {
    const index = Number(new URL(route.request().url()).pathname.split('/').pop());
    route.fulfill({
      contentType: 'image/svg+xml',
      // As a picture the gallery's cover cache loaded: the browser holds no response a new image could reuse.
      headers: noStore ? { 'Cache-Control': 'no-store' } : {},
      body: `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="480"><rect width="480" height="480" fill="${colors[index]}"/><rect x="40" y="40" width="160" height="160" fill="#fff"/></svg>`,
    });
  });
  await page.goto(`${origin}/`);
  for (const css of [
    'css/button-component.css',
    'css/runtime/base-layout.css',
    'css/runtime/album-artbox-and-gallery-card.css',
    'css/runtime/album-details-components.css',
    'css/runtime/track-modal-and-lightbox.css',
    'css/runtime/compact-data-table.css',
    'css/runtime/album-track-table.css',
    'css/mobile-layout.css',
  ]) await page.addStyleTag({ path: path.join(staticRoot, css) });
  for (const script of [
    'js/runtime/markup-format-helpers.js',
    'js/button-component.js',
    'js/runtime/album-artbox.js',
    'js/runtime/album-details-components.js',
  ]) await page.addScriptTag({ path: path.join(staticRoot, script) });
  // Renders the stack as Album Details does; a cover brought forward keeps the decoded rear picture.
  await page.evaluate(async ({ withSecondArtbox, withGalleryFront }) => {
    const slots = [0, 1, 2].map((index) => ({ selectionId: `selection-${index}`, imageUrl: `/cover/${index}` }));
    // The album's own cover shows at its display address, which its rear card loads at once (no lazy image).
    if (withGalleryFront) slots[0].previewUrl = '/cover/0?display=1';
    window.renderShuffleStack = (activeIndex, previous = null, { keepPictures = false, frontImage = null } = {}) => {
      const coverElement = document.getElementById('track-modal-cover');
      const frontHtml = buildAlbumArtboxHtml({
        state: 'ready',
        label: 'Album cover',
        coverHtml: '<button class="track-modal-cover-button" type="button"><span class="track-modal-cover-visual"></span></button>',
      });
      const html = `<div class="track-modal-cover-shell">${buildAlbumDetailsCoverStackHtml({ frontHtml, slots, activeIndex, albumName: 'Album' })}</div>`;
      // As Album Details writes a shuffled stack: its rear cards keep the pictures the stack showed.
      if (keepPictures && typeof writeAlbumDetailsCoverMarkup === 'function') {
        writeAlbumDetailsCoverMarkup(coverElement, html, (rear) => albumDetailsShuffleKeptPicture(previous, rear));
      } else {
        coverElement.innerHTML = html;
      }
      // An album with a second artbox (Dragonland - Holy War): the cover column scrolls to it.
      if (withSecondArtbox) {
        coverElement.insertAdjacentHTML('beforeend', `<div class="track-modal-cover-shell track-modal-additional-artbox" data-artbox-slot="1">${buildAlbumArtboxHtml({
          state: 'ready',
          label: 'Second artbox',
          coverHtml: '<button class="track-modal-cover-button" type="button"><span class="track-modal-cover-visual"></span></button>',
        })}</div>`);
      }
      const image = frontImage || previous?.rearImages?.[String(activeIndex)] || Object.assign(new Image(), { src: albumDetailsCoverPreviewUrl(slots[activeIndex]) });
      image.removeAttribute('loading');
      coverElement.querySelector('.track-modal-cover-visual').append(image);
      const stack = coverElement.querySelector('.album-details-cover-stack');
      if (keepPictures) keepAlbumDetailsCoverStackPictures(previous, stack);
      bindAlbumDetailsCoverStackPointer(stack);
      return stack;
    };
    // As the gallery's cover cache shows a picture: from a blob, so no image holds its address.
    const frontImage = withGalleryFront ? new Image() : null;
    if (frontImage) frontImage.src = URL.createObjectURL(await (await fetch(albumDetailsCoverPreviewUrl(slots[0]))).blob());
    window.renderShuffleStack(0, null, { frontImage });
  }, { withSecondArtbox: secondArtbox, withGalleryFront: galleryFront });
  await page.evaluate(() => Promise.all([...document.querySelectorAll('#track-modal-cover img')].map((image) => image.decode())));
  // The first render's entrance settle (180ms) is over before the shuffle starts.
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished)));
}

// Every cover the viewer sees, by its saved index: its box on screen, its transform, and its paint order.
function readCovers() {
  const stack = document.querySelector('.album-details-cover-stack');
  const cover = (element) => {
    const bounds = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return {
      box: { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height },
      transform: style.transform,
      opacity: Number(style.opacity),
    };
  };
  const covers = {};
  covers[stack.getAttribute('data-album-details-cover-active-index')] = { ...cover(stack.querySelector('.album-details-cover-stack__front')), layer: 'front' };
  stack.querySelectorAll('.album-details-cover-stack__rear').forEach((rear, order) => {
    covers[rear.getAttribute('data-album-details-cover-index')] = { ...cover(rear), layer: `rear-${order}` };
  });
  const ghost = stack.querySelector('.album-details-cover-stack__ghost');
  return { covers, ghost: ghost ? cover(ghost) : null };
}

function matrix(transform) {
  if (!transform || transform === 'none') return [1, 0, 0, 1, 0, 0];
  return transform.slice(transform.indexOf('(') + 1, -1).split(',').map(Number);
}

function expectSameCover(actual, expected, label) {
  for (const key of ['x', 'y', 'width', 'height']) {
    expect(Math.abs(actual.box[key] - expected.box[key]), `${label} ${key}`).toBeLessThanOrEqual(0.5);
  }
  const [a, b] = [matrix(actual.transform), matrix(expected.transform)];
  a.slice(0, 4).forEach((value, index) => expect(Math.abs(value - b[index]), `${label} matrix[${index}]`).toBeLessThanOrEqual(0.002));
  a.slice(4).forEach((value, index) => expect(Math.abs(value - b[index + 4]), `${label} translation`).toBeLessThanOrEqual(0.5));
  expect(actual.opacity, `${label} opacity`).toBe(expected.opacity);
  expect(actual.layer, `${label} paint order`).toBe(expected.layer);
}

async function shuffle(page, { from, to, direction }) {
  await page.evaluate(({ from: fromIndex, to: toIndex, direction: dir }) => {
    const stack = document.querySelector('.album-details-cover-stack');
    if (Number(stack.getAttribute('data-album-details-cover-active-index')) !== fromIndex) throw new Error('unexpected start');
    const previous = captureAlbumDetailsCoverStack(stack);
    const next = window.renderShuffleStack(toIndex, previous);
    if (!animateAlbumDetailsCoverShuffle(previous, next, dir)) throw new Error('the shuffle did not start');
    document.getAnimations().forEach((animation) => animation.pause());
  }, { from, to, direction });
  const clip = await page.locator('#track-modal-cover').evaluate((element) => {
    const bounds = element.getBoundingClientRect();
    return { x: Math.max(0, bounds.x - 40), y: Math.max(0, bounds.y - 40), width: bounds.width + 80, height: bounds.height + 80 };
  });
  // The last frame the viewer sees.
  await page.evaluate((time) => document.getAnimations().forEach((animation) => { animation.currentTime = time; }), DURATION - 0.01);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const lastFrame = await page.evaluate(readCovers);
  // The final keyframes are painted as plain styles: a running animation's compositor layer rasterises edges,
  // shadows and nearby text slightly differently, which no layout could avoid and is not the jump the owner saw.
  await page.evaluate(async () => {
    window.frozenShuffle = document.getAnimations().map((animation) => {
      const element = animation.effect.target;
      const { offset, easing, composite, computedOffset, ...frame } = animation.effect.getKeyframes().at(-1);
      animation.cancel();
      return { element, frame, cssText: element.style.cssText };
    });
    window.frozenShuffle.forEach(({ element, frame }) => Object.assign(element.style, frame, { transition: 'none' }));
    // The rear cards' pictures load during the 1100ms; a paused test reaches the last frame sooner.
    await Promise.all([...document.querySelectorAll('#track-modal-cover img')].map((image) => image.decode()));
    await new Promise((resolve) => setTimeout(resolve, 400));
  });
  const lastPixels = await page.screenshot({ clip, animations: 'allow' });
  // The swap to the settled stack.
  await page.evaluate(async () => {
    // Restored without a transition: the frozen styles are a test device, not a style change the page makes.
    window.frozenShuffle.forEach(({ element, cssText }) => { element.style.cssText = cssText; element.style.transition = 'none'; });
    window.frozenShuffle.forEach(({ element }) => getComputedStyle(element).transform);
    window.frozenShuffle.forEach(({ element, cssText }) => { element.style.cssText = cssText; });
    await new Promise((resolve) => setTimeout(resolve, 400));
  });
  await expect(page.locator('.album-details-cover-stack__ghost')).toHaveCount(0);
  await expect(page.locator('.album-details-cover-stack')).not.toHaveClass(/\bis-shuffling\b/);
  expect(await page.evaluate(() => document.getAnimations().map((animation) => `${animation.constructor.name} ${animation.transitionProperty || animation.animationName || ''} on ${animation.effect?.target?.className}`)), 'no animation replays after the swap').toEqual([]);
  const settled = await page.evaluate(readCovers);
  const settledPixels = await page.screenshot({ clip, animations: 'allow' });

  expect(Object.keys(settled.covers).sort()).toEqual(['0', '1', '2']);
  for (const index of Object.keys(settled.covers)) {
    expectSameCover(lastFrame.covers[index], settled.covers[index], `cover ${index}`);
  }
  // The leaving cover's stand-in (the old front, a larger box scaled down) is drawn on the rear card it became,
  // and is no longer seen.
  const tucked = settled.covers[String(from)];
  for (const key of ['x', 'y', 'width', 'height']) {
    expect(Math.abs(lastFrame.ghost.box[key] - tucked.box[key]), `leaving stand-in ${key}`).toBeLessThanOrEqual(0.5);
  }
  expect(lastFrame.ghost.opacity).toBeLessThan(0.001);
  expect(await pixelDifference(page, lastPixels, settledPixels), 'the swap changes no pixel').toEqual({ count: 0 });
}

// Compares two screenshots pixel by pixel in the page; reports where they differ.
async function pixelDifference(page, first, second) {
  return page.evaluate(async ([a, b]) => {
    const read = async (base64) => {
      const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${base64}`)).blob());
      const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
      const context = canvas.getContext('2d');
      context.drawImage(bitmap, 0, 0);
      return context.getImageData(0, 0, bitmap.width, bitmap.height);
    };
    const [x, y] = [await read(a), await read(b)];
    if (x.width !== y.width || x.height !== y.height) return { count: -1 };
    let count = 0; let maxDelta = 0; const bounds = [Infinity, Infinity, -Infinity, -Infinity];
    for (let i = 0; i < x.data.length; i += 4) {
      const delta = Math.max(...[0, 1, 2, 3].map((k) => Math.abs(x.data[i + k] - y.data[i + k])));
      if (!delta) continue;
      count += 1; maxDelta = Math.max(maxDelta, delta);
      const px = (i / 4) % x.width; const py = Math.floor(i / 4 / x.width);
      bounds[0] = Math.min(bounds[0], px); bounds[1] = Math.min(bounds[1], py); bounds[2] = Math.max(bounds[2], px); bounds[3] = Math.max(bounds[3], py);
    }
    return count ? { count, maxDelta, bounds } : { count };
  }, [first.toString('base64'), second.toString('base64')]);
}

for (const { name, phone, layout, secondArtbox = false } of [
  { name: 'desktop', phone: false, layout: 'classic_bar' },
  { name: 'desktop stacked bar', phone: false, layout: 'stacked_bar' },
  { name: 'desktop editorial canvas', phone: false, layout: 'editorial_canvas' },
  { name: 'phone', phone: true, layout: 'classic_bar' },
  { name: 'phone editorial canvas', phone: true, layout: 'editorial_canvas' },
  { name: 'desktop with a second artbox', phone: false, layout: 'classic_bar', secondArtbox: true },
]) {
  test(`every cover ends the shuffle exactly on the settled stack (${name})`, async ({ page }) => {
    await mountStack(page, { phone, layout, secondArtbox });
    await shuffle(page, { from: 0, to: 1, direction: 1 });
    await shuffle(page, { from: 1, to: 2, direction: 1 });
    await shuffle(page, { from: 2, to: 1, direction: -1 });
    await shuffle(page, { from: 1, to: 0, direction: -1 });
  });
}

// Starts the 0 -> 1 shuffle (cover 0 leaves to the right, over the track table) and holds it paused.
async function startPausedShuffle(page) {
  await page.evaluate(() => {
    const previous = captureAlbumDetailsCoverStack(document.querySelector('.album-details-cover-stack'));
    const stack = window.renderShuffleStack(1, previous);
    if (!animateAlbumDetailsCoverShuffle(previous, stack, 1)) throw new Error('the shuffle did not start');
    document.getAnimations().forEach((animation) => animation.pause());
  });
}

async function seekShuffle(page, time) {
  await page.evaluate((at) => document.getAnimations().forEach((animation) => { animation.currentTime = at; }), time);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

async function pixelAt(page, x, y) {
  const shot = await page.screenshot({ clip: { x, y, width: 1, height: 1 }, animations: 'allow' });
  return page.evaluate(async (base64) => {
    const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${base64}`)).blob());
    const context = new OffscreenCanvas(1, 1).getContext('2d');
    context.drawImage(bitmap, 0, 0);
    const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
    return { r, g, b };
  }, shot.toString('base64'));
}

// Owner 2026-12-07: "the animation on multicover artbox in the newly added artbox (battle for ivory planes) shows
// OVER the playtable. but on Holy Wars it shows behind playtable. should be over the table everywhere".
// Holy War also has a second artbox, which makes the cover column a scroll container.
for (const { name, layout, secondArtbox } of [
  { name: 'one artbox', layout: 'classic_bar', secondArtbox: false },
  { name: 'a second artbox', layout: 'classic_bar', secondArtbox: true },
  { name: 'a second artbox, stacked bar', layout: 'stacked_bar', secondArtbox: true },
  { name: 'a second artbox, editorial canvas', layout: 'editorial_canvas', secondArtbox: true },
]) {
  test(`the leaving cover swings out over the track table (${name})`, async ({ page }) => {
    await mountStack(page, { layout, secondArtbox });
    await startPausedShuffle(page);
    // The farthest point of the swing, read from the leaving cover's own box.
    let widest = { time: 0, right: -Infinity };
    for (let time = 100; time <= 500; time += 20) {
      await seekShuffle(page, time);
      const right = await page.evaluate(() => document.querySelector('.album-details-cover-stack__ghost').getBoundingClientRect().right);
      if (right > widest.right) widest = { time, right };
    }
    await seekShuffle(page, widest.time);
    const geometry = await page.evaluate(() => {
      const ghost = document.querySelector('.album-details-cover-stack__ghost').getBoundingClientRect();
      const column = document.getElementById('track-modal-cover').getBoundingClientRect();
      const table = document.getElementById('track-modal-list').getBoundingClientRect();
      return { ghost: { top: ghost.top, bottom: ghost.bottom, right: ghost.right }, columnRight: column.right, tableLeft: table.left };
    });
    expect(geometry.ghost.right - 30, 'the swing reaches over the table').toBeGreaterThan(geometry.tableLeft + 10);
    // A point over the track table, inside the leaving (red) cover's lower half.
    const x = Math.round((Math.max(geometry.columnRight, geometry.tableLeft) + geometry.ghost.right) / 2);
    const y = Math.round(geometry.ghost.top + (geometry.ghost.bottom - geometry.ghost.top) * 0.7);
    const pixel = await pixelAt(page, x, y);
    expect(pixel.r, `the leaving cover is drawn over the table at ${x},${y}: ${JSON.stringify(pixel)}`).toBeGreaterThan(140);
    expect(pixel.g).toBeLessThan(90);
    expect(pixel.b).toBeLessThan(90);
  });
}

// Owner 2026-12-07: "animation could be slightly smoother - when front cover disappears to be behind it like it
// blinks". Where the leaving (red) cover passes behind the rising (blue) cover, the blue must take over gradually.
for (const secondArtbox of [false, true]) {
  test(`the leaving cover passes behind the stack without a blink (${secondArtbox ? 'a second artbox' : 'one artbox'})`, async ({ page }) => {
    await mountStack(page, { secondArtbox });
    await startPausedShuffle(page);
    await seekShuffle(page, 0);
    // Near the front cover's right edge, below its centre: the leaving cover covers it from the start until well
    // after it has tucked behind (clear of the arrows and the pictures' white squares).
    const point = await page.evaluate(() => {
      const front = document.querySelector('.album-details-cover-stack__front:not(.album-details-cover-stack__ghost)').getBoundingClientRect();
      return { x: Math.round(front.right - 24), y: Math.round(front.top + front.height * 0.72) };
    });
    const frames = [];
    for (let time = 150; time <= 520; time += 1000 / 60) {
      await seekShuffle(page, time);
      const pixel = await pixelAt(page, point.x, point.y);
      // The rising cover is #2e86c1 (blue 193); the leaving cover's blue is about 36 under its dimming filter.
      frames.push({ time: Math.round(time), red: Math.max(0, Math.min(1, (193 - pixel.b) / (193 - 36))) });
    }
    expect(frames[0].red, `the leaving cover starts in front: ${JSON.stringify(frames)}`).toBeGreaterThan(0.9);
    expect(frames.at(-1).red, `the leaving cover ends behind: ${JSON.stringify(frames)}`).toBeLessThan(0.1);
    const steps = frames.slice(1).map((frame, index) => Math.abs(frame.red - frames[index].red));
    expect(Math.max(...steps), `no single frame swaps the covers: ${JSON.stringify(frames)}`).toBeLessThanOrEqual(0.5);
  });
}

test('reduced motion switches covers without a shuffle', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mountStack(page);
  const started = await page.evaluate(() => {
    const previous = captureAlbumDetailsCoverStack(document.querySelector('.album-details-cover-stack'));
    const stack = window.renderShuffleStack(1, previous);
    return animateAlbumDetailsCoverShuffle(previous, stack, 1) || document.getAnimations().length > 0;
  });
  expect(started).toBe(false);
  await expect(page.locator('.album-details-cover-stack__ghost')).toHaveCount(0);
});

// Owner 2026-12-09: after a save, Album Details loaded the album's details again and its artboxes showed an empty
// card, then the cover drawn in. A stack drawn again for the same album keeps each rear card's decoded picture and
// loads nothing again; a card that now shows another cover keeps its picture until the new one has decoded.
test('a stack drawn again for the same album keeps its rear pictures and loads none of them again', async ({ page }) => {
  await mountStack(page);
  const coverRequests = [];
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/cover/')) coverRequests.push(request.url());
  });
  const kept = await page.evaluate(() => {
    const pictures = collectAlbumDetailsRearPictures(document.querySelector('.album-details-cover-stack'));
    const stack = window.renderShuffleStack(0);
    keepAlbumDetailsRearPictures(pictures, stack);
    return [...stack.querySelectorAll('.album-details-cover-stack__rear')].map((rear) => {
      const image = rear.querySelector('img');
      const index = rear.getAttribute('data-album-details-cover-index');
      return { index, same: image === pictures[index].image, decoded: image.complete && image.naturalWidth > 0 };
    });
  });
  expect(kept).toEqual([
    { index: '1', same: true, decoded: true },
    { index: '2', same: true, decoded: true },
  ]);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  expect(coverRequests, 'no rear picture is fetched again').toEqual([]);

  // The second rear card now shows another selected cover: its old picture stays until the new one decodes.
  const keptAtOnce = await page.evaluate(() => {
    const pictures = collectAlbumDetailsRearPictures(document.querySelector('.album-details-cover-stack'));
    const stack = window.renderShuffleStack(0);
    const rear = stack.querySelector('.album-details-cover-stack__rear[data-album-details-cover-index="2"]');
    rear.setAttribute('data-album-details-cover-selection', 'selection-other');
    rear.querySelector('img').setAttribute('src', '/cover/0');
    keepAlbumDetailsRearPictures(pictures, stack);
    const image = rear.querySelector('img');
    return image === pictures['2'].image && image.complete && image.naturalWidth > 0;
  });
  expect(keptAtOnce, 'the card keeps its decoded picture while the new one loads').toBe(true);
  await expect.poll(() => page.evaluate(() => {
    const image = document.querySelector('.album-details-cover-stack__rear[data-album-details-cover-index="2"] img');
    return image.getAttribute('src') === '/cover/0' && image.complete && image.naturalWidth > 0;
  })).toBe(true);
});

// Owner 2026-12-09: "I see a blink on the front cover, as it reloads." A shuffle moves the pictures the stack shows:
// its new rear cards never fetch them again, even when the browser holds no response for them.
test('a shuffle fetches none of the pictures the stack shows again', async ({ page }) => {
  await mountStack(page, { noStore: true, galleryFront: true });
  const coverRequests = [];
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/cover/')) coverRequests.push(request.url());
  });
  const kept = await page.evaluate(() => {
    const previous = captureAlbumDetailsCoverStack(document.querySelector('.album-details-cover-stack'));
    const shown = { 0: previous.frontImage, ...previous.rearImages };
    const stack = window.renderShuffleStack(1, previous, { keepPictures: true });
    const front = stack.querySelector('.track-modal-cover-visual img');
    return [{ index: '1', same: front === shown[1] }, ...[...stack.querySelectorAll('.album-details-cover-stack__rear')].map((rear) => {
      const index = rear.getAttribute('data-album-details-cover-index');
      return { index, same: rear.querySelector('img') === shown[index] };
    })];
  });
  expect(kept).toEqual([
    { index: '1', same: true },
    { index: '0', same: true },
    { index: '2', same: true },
  ]);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.waitForTimeout(200);
  expect(coverRequests, 'no shown picture is fetched again').toEqual([]);
});

// Owner 2026-11-16: "When clicking through the triple cover arrows I noticed that track number # in the playtable
// header gets brushed-highlighted"; retest: "If I click on arrows quickly they still highlight #". Quick clicks on the
// arrows (double and triple clicks) select no text anywhere, and leave no focused arrow behind to ring.
test('quick clicks on the cover arrows select no text and leave no focus ring', async ({ page }) => {
  await mountStack(page);
  await page.locator('.album-track-table').evaluate((table) => {
    table.insertAdjacentHTML('afterbegin', '<div class="compact-data-table-header" role="row" style="height:32px"><div role="columnheader" data-cdt-column="number">#</div><div role="columnheader" data-cdt-column="title">Track</div></div>');
  });
  const arrows = page.locator('[data-album-details-cover-step]');
  await expect(arrows).toHaveCount(2);
  for (const arrow of [arrows.last(), arrows.first()]) {
    await arrow.dblclick();
    await arrow.click({ clickCount: 3 });
    const state = await page.evaluate(() => ({
      selection: String(window.getSelection()),
      focusedArrow: Boolean(document.activeElement?.closest?.('[data-album-details-cover-step]')),
      focusVisible: Boolean(document.querySelector('[data-album-details-cover-step]:focus-visible')),
    }));
    expect(state, 'quick arrow clicks select nothing and focus no arrow').toEqual({ selection: '', focusedArrow: false, focusVisible: false });
  }
});
