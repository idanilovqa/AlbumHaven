const path = require('node:path');
const { test, expect } = require('@playwright/test');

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

async function mountStack(page, { phone = false, layout = 'classic_bar' } = {}) {
  await page.setViewportSize(phone ? { width: 390, height: 844 } : { width: 1100, height: 800 });
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/`, (route) => route.fulfill({ contentType: 'text/html', body: pageHtml({ phone, layout }) }));
  // Each selected cover is a distinct solid picture, so a swapped or misplaced cover changes pixels.
  await page.route(`${origin}/cover/**`, (route) => {
    const index = Number(new URL(route.request().url()).pathname.split('/').pop());
    route.fulfill({
      contentType: 'image/svg+xml',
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
  await page.evaluate(() => {
    const slots = [0, 1, 2].map((index) => ({ selectionId: `selection-${index}`, imageUrl: `/cover/${index}` }));
    window.renderShuffleStack = (activeIndex, previous = null) => {
      const coverElement = document.getElementById('track-modal-cover');
      const frontHtml = buildAlbumArtboxHtml({
        state: 'ready',
        label: 'Album cover',
        coverHtml: '<button class="track-modal-cover-button" type="button"><span class="track-modal-cover-visual"></span></button>',
      });
      coverElement.innerHTML = `<div class="track-modal-cover-shell">${buildAlbumDetailsCoverStackHtml({ frontHtml, slots, activeIndex, albumName: 'Album' })}</div>`;
      const image = previous?.rearImages?.[String(activeIndex)] || Object.assign(new Image(), { src: albumDetailsCoverPreviewUrl(slots[activeIndex]) });
      image.removeAttribute('loading');
      coverElement.querySelector('.track-modal-cover-visual').append(image);
      const stack = coverElement.querySelector('.album-details-cover-stack');
      bindAlbumDetailsCoverStackPointer(stack);
      return stack;
    };
    window.renderShuffleStack(0);
  });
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

for (const { name, phone, layout } of [
  { name: 'desktop', phone: false, layout: 'classic_bar' },
  { name: 'desktop stacked bar', phone: false, layout: 'stacked_bar' },
  { name: 'desktop editorial canvas', phone: false, layout: 'editorial_canvas' },
  { name: 'phone', phone: true, layout: 'classic_bar' },
  { name: 'phone editorial canvas', phone: true, layout: 'editorial_canvas' },
]) {
  test(`every cover ends the shuffle exactly on the settled stack (${name})`, async ({ page }) => {
    await mountStack(page, { phone, layout });
    await shuffle(page, { from: 0, to: 1, direction: 1 });
    await shuffle(page, { from: 1, to: 2, direction: 1 });
    await shuffle(page, { from: 2, to: 1, direction: -1 });
    await shuffle(page, { from: 1, to: 0, direction: -1 });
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
