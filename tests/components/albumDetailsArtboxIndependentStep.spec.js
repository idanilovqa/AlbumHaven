const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner report 2026-12-11 (Dragonland - Holy War, main artbox with one cover, second artbox with three): stepping the
// second artbox's stack swapped, blanked and reloaded the main artbox's picture. Each artbox owns its own stack and
// shown cover: stepping one never redraws, reloads, blanks or changes the other. Album Details renders here through
// its real owners (renderTrackModalRelease, the shared cover stack, the second artbox and the gallery click handler).

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-artbox-independent.test';
const colors = { main: '#c0392b', 'main-1': '#d35400', 'main-2': '#f1c40f', a: '#2e86c1', b: '#28b463', c: '#8e44ad' };

async function mountAlbumDetails(page, { mainCovers, secondCovers, phone = false }) {
  await page.setViewportSize(phone ? { width: 390, height: 844 } : { width: 1100, height: 900 });
  const cover = '<div class="track-modal-cover" id="track-modal-cover"></div>';
  const body = phone
    ? `<div class="track-modal-body"><div class="mobile-album-overview"><div class="mobile-album-overview__rail"></div>${cover}</div><div class="track-modal-main"></div></div>`
    : `<div class="track-modal-body">${cover}<div class="track-modal-main"></div></div>`;
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html><body>
      <div class="track-modal${phone ? ' is-mobile-page' : ''}" id="track-modal"${phone ? ' data-mobile-album-layout="classic_bar"' : ''}><div class="track-modal-dialog" role="dialog" aria-modal="true">
        ${body}
      </div></div></body></html>`,
  }));
  // Each cover is a distinct solid picture, so a swapped cover changes the picture.
  await page.route(`${origin}/art/**`, (route) => {
    const name = new URL(route.request().url()).pathname.split('/').pop();
    route.fulfill({
      contentType: 'image/svg+xml',
      body: `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="480"><rect width="480" height="480" fill="${colors[name]}"/></svg>`,
    });
  });
  await page.goto(`${origin}/`);
  for (const css of [
    'css/button-component.css',
    'css/runtime/base-layout.css',
    'css/runtime/album-artbox-and-gallery-card.css',
    'css/runtime/album-details-components.css',
    'css/runtime/track-modal-and-lightbox.css',
    'css/mobile-layout.css',
  ]) await page.addStyleTag({ path: path.join(staticRoot, css) });
  await page.addScriptTag({ content: 'var state = { ui: {}, modalReleases: [], modalReleaseIndex: 0, coverLookup: { modal: {} } };' });
  for (const script of [
    'js/runtime/markup-format-helpers.js',
    'js/button-component.js',
    'js/runtime/album-artbox.js',
    'js/runtime/album-details-components.js',
    'js/runtime/album-additional-artbox.js',
    'js/runtime/tag-editor-and-optimistic-updates.js',
    'js/runtime/bootstrap-gallery-event-handlers.js',
  ]) await page.addScriptTag({ path: path.join(staticRoot, script) });
  await page.evaluate(({ mainCovers, secondCovers }) => {
    // The page's cover helpers: the album cover and each second-artbox cover at its own address.
    window.getTrackModalElements = () => ({
      overlay: document.getElementById('track-modal'),
      cover: document.getElementById('track-modal-cover'),
    });
    window.buildAlbumDisplayCoverUrl = (source) => (String(source?.key || '').endsWith('::artbox-1')
      ? `/art/${source.cover_ref}` : '/art/main');
    window.albumHasDisplayCover = () => true;
    window.coverSourceBadgeSitsBeneathArt = () => false;
    window.handleAlbumDisplayCoverImageError = () => {};
    window.overlayClickStartedOnOverlay = () => false;
    window.loadGalleryCoverPreviewImage = async (image, src) => {
      image.src = src;
      await image.decode();
      return true;
    };
    const album = {
      key: 'dragonland::holy-war',
      name: 'Holy War',
      selected_covers_loaded: true,
      selected_covers: mainCovers.map((name) => ({ selection_id: name, image_url: `/art/${name}`, preview_url: `/art/${name}` })),
      additional_artworks: secondCovers.map((name, index) => ({ slot: 1, position: index + 1, source_kind: 'local', cover_ref: name })),
    };
    state.modalReleases = [album];
    document.addEventListener('click', handleGalleryBootstrapClick);
    renderTrackModalRelease(album, { coverOnly: true });
  }, { mainCovers, secondCovers });
  await page.evaluate(() => Promise.all([...document.querySelectorAll('#track-modal-cover img')]
    .map((image) => image.decode())));
  // The first render's entrance settle (180ms) is over before any step.
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished)));
}

const MAIN = '#track-modal-cover > .track-modal-cover-shell:not(.track-modal-additional-artbox)';
const SECOND = '#track-modal-cover > .track-modal-additional-artbox';

// Remembers the artbox that must stay as it is: its shell, its front picture and every change made inside it.
async function watchArtbox(page, selector) {
  await page.evaluate((shellSelector) => {
    const shell = document.querySelector(shellSelector);
    const image = shell.querySelector('.album-details-cover-stack__front img, .track-modal-cover-button img');
    window.watchedArtbox = { shell, image, src: image.getAttribute('src'), mutations: 0 };
    new MutationObserver((records) => { window.watchedArtbox.mutations += records.length; })
      .observe(shell, { subtree: true, childList: true, attributes: true, characterData: true });
  }, selector);
}

// The watched artbox right now: the same shell and picture, still decoded and shown, and nothing inside it changed.
function readWatchedArtbox(selector) {
  const watched = window.watchedArtbox;
  const shell = document.querySelector(selector);
  const image = shell?.querySelector('.album-details-cover-stack__front img, .track-modal-cover-button img');
  return {
    sameShell: shell === watched.shell,
    sameImage: image === watched.image,
    src: image?.getAttribute('src') || '',
    decoded: Boolean(image?.isConnected && image.complete && image.naturalWidth > 0),
    loading: Boolean(image?.closest('.track-modal-cover-visual')?.classList.contains('is-loading')),
    mutations: watched.mutations,
    // A stack put back on the page replays its entrance settle, a 2px drop of every cover.
    animations: shell?.getAnimations({ subtree: true }).length ?? -1,
  };
}

// Clicks one artbox's stack arrow and reads the other artbox in the same task, before any later frame could restore it.
async function stepAndReadOther(page, steppedSelector, step, otherSelector) {
  return page.evaluate(({ steppedSelector, step, otherSelector, read }) => {
    const button = document.querySelector(`${steppedSelector} [data-album-details-cover-step="${step}"]`);
    button.click();
    // eslint-disable-next-line no-new-func
    return new Function('selector', `return (${read})(selector);`)(otherSelector);
  }, { steppedSelector, step, otherSelector, read: readWatchedArtbox.toString() });
}

async function expectStepsLeaveOtherArtbox(page, { stepped, other, activeIndexes, src }) {
  const steppedStack = page.locator(`${stepped} .album-details-cover-stack`);
  for (const [step, activeIndex] of activeIndexes) {
    const atClick = await stepAndReadOther(page, stepped, step, other);
    await expect(steppedStack).toHaveAttribute('data-album-details-cover-active-index', String(activeIndex));
    await expect(steppedStack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
    const settled = await page.evaluate(
      // eslint-disable-next-line no-new-func
      ({ selector, read }) => new Function('selector', `return (${read})(selector);`)(selector),
      { selector: other, read: readWatchedArtbox.toString() },
    );
    for (const [moment, artbox] of [['at the click', atClick], ['after the shuffle', settled]]) {
      expect(artbox, `step ${step} to cover ${activeIndex + 1}, ${moment}`).toEqual({
        sameShell: true, sameImage: true, src, decoded: true, loading: false, mutations: 0, animations: 0,
      });
    }
  }
}

const STEPS = [[1, 1], [1, 2], [-1, 1], [-1, 0], [-1, 2], [1, 0]];

test('stepping a three-cover second artbox leaves the one-cover main artbox exactly as it is', async ({ page }) => {
  await mountAlbumDetails(page, { mainCovers: ['main'], secondCovers: ['a', 'b', 'c'] });
  await expect(page.locator(`${MAIN} .album-details-cover-stack`)).toHaveCount(0);
  await expect(page.locator(`${SECOND} .album-details-cover-stack`)).toHaveAttribute('data-album-details-cover-count', '3');
  // Every second-artbox picture has decoded, so each rear card could be brought forward at once.
  await expect.poll(() => page.locator(`${SECOND} img`).evaluateAll((images) => images
    .every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
  await watchArtbox(page, MAIN);
  await expectStepsLeaveOtherArtbox(page, { stepped: SECOND, other: MAIN, activeIndexes: STEPS, src: '/art/main' });
  // The second artbox itself showed each of its own covers in turn and ends on its first.
  await expect(page.locator(`${SECOND} .album-details-cover-stack__front img`)).toHaveAttribute('src', '/art/a');
  await expect(page.locator(`${SECOND} .album-details-cover-stack__rear img`)).toHaveCount(2);
});

test('stepping a three-cover main artbox leaves the second artbox exactly as it is', async ({ page }) => {
  await mountAlbumDetails(page, { mainCovers: ['main', 'main-1', 'main-2'], secondCovers: ['a', 'b', 'c'] });
  await expect(page.locator(`${MAIN} .album-details-cover-stack`)).toHaveAttribute('data-album-details-cover-count', '3');
  await expect.poll(() => page.locator('#track-modal-cover img').evaluateAll((images) => images
    .every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
  await watchArtbox(page, SECOND);
  await expectStepsLeaveOtherArtbox(page, { stepped: MAIN, other: SECOND, activeIndexes: STEPS, src: '/art/a' });
});

// FTC-COVERS-073 (2026-12-13): the open album's details loaded again after this tab's own second-artbox Save (the live
// change's status poll redraws Album Details for the same album) must leave a one-cover second artbox's picture as it
// is, as the album cover keeps its own. A new image put the same cover back: a reload, and a step in the album cover
// then found a picture other than the one shown.
test('drawing the same album again keeps a one-cover second artbox\'s picture, then steps leave it as it is', async ({ page }) => {
  await mountAlbumDetails(page, { mainCovers: ['main', 'main-1', 'main-2'], secondCovers: ['a'] });
  await expect(page.locator(`${SECOND} .album-details-cover-stack`)).toHaveCount(0);
  await expect.poll(() => page.locator('#track-modal-cover img').evaluateAll((images) => images
    .every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
  const keptImage = await page.evaluate((selector) => {
    window.keptSecondPicture = document.querySelector(selector).querySelector('.track-modal-cover-button img');
    renderTrackModalRelease(state.modalReleases[0], { coverOnly: true });
    const image = document.querySelector(selector).querySelector('.track-modal-cover-button img');
    return { same: image === window.keptSecondPicture, src: image.getAttribute('src'), decoded: image.complete && image.naturalWidth > 0 };
  }, SECOND);
  expect(keptImage, 'the redraw keeps the second artbox\'s picture').toEqual({ same: true, src: '/art/a', decoded: true });
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished)));
  await watchArtbox(page, SECOND);
  await expectStepsLeaveOtherArtbox(page, { stepped: MAIN, other: SECOND, activeIndexes: STEPS, src: '/art/a' });
});

// Owner report 2026-12-11: with both artboxes multi-cover and Album Details scrolled a little, a shuffle in the second
// artbox moved the first slightly up and down ("this feeling of jitter"). A shuffle moves only the pictures inside the
// stepped artbox: on every frame both artbox shells and every scroll position (the cover column, the Album Details
// body, dialog and overlay, and the page) stay where they were.
async function recordStepFrames(page, steppedSelector, step) {
  return page.evaluate(({ steppedSelector, step, shellSelectors }) => new Promise((resolve) => {
    const box = (selector) => {
      const bounds = document.querySelector(selector).getBoundingClientRect();
      return { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height };
    };
    const scrolls = () => ['#track-modal-cover', '.track-modal-body', '.track-modal-dialog', '#track-modal']
      .map((selector) => document.querySelector(selector))
      .concat(document.scrollingElement)
      .map((element) => [element.scrollTop, element.scrollLeft]);
    const read = () => ({ shells: shellSelectors.map(box), scrolls: scrolls() });
    const frames = [read()];
    document.querySelector(`${steppedSelector} [data-album-details-cover-step="${step}"]`).click();
    frames.push(read());
    let settledFrames = 0;
    const tick = () => {
      frames.push(read());
      const shuffling = document.querySelector(`${steppedSelector} .album-details-cover-stack`)
        ?.classList.contains('is-shuffling');
      settledFrames = shuffling ? 0 : settledFrames + 1;
      if (settledFrames >= 3 || frames.length > 400) resolve(frames);
      else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }), { steppedSelector, step, shellSelectors: [MAIN, SECOND] });
}

for (const [label, stepped] of [['the second', SECOND], ['the main', MAIN]]) {
  test(`while Album Details is scrolled, stepping ${label} of two multi-cover artboxes moves nothing outside its pictures`, async ({ page }) => {
    await mountAlbumDetails(page, { mainCovers: ['main', 'main-1', 'main-2'], secondCovers: ['a', 'b', 'c'] });
    await expect.poll(() => page.locator('#track-modal-cover img').evaluateAll((images) => images
      .every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
    const column = page.locator('#track-modal-cover');
    const scrollable = await column.evaluate((node) => node.scrollHeight - node.clientHeight);
    expect(scrollable, 'the cover column scrolls to the second artbox').toBeGreaterThan(40);
    // Scrolled a little, as the owner had it, and to the end, where the second artbox shows whole.
    for (const scrollTop of [37, scrollable]) {
      await column.evaluate((node, top) => { node.scrollTop = top; }, scrollTop);
      await expect.poll(() => column.evaluate((node) => node.scrollTop)).toBe(scrollTop);
      await expectStepsMoveNothingElse(page, stepped);
    }
  });
}

async function expectStepsMoveNothingElse(page, stepped) {
    for (const [step, activeIndex] of STEPS) {
      const frames = await recordStepFrames(page, stepped, step);
      await expect(page.locator(`${stepped} .album-details-cover-stack`))
        .toHaveAttribute('data-album-details-cover-active-index', String(activeIndex));
      const [before] = frames;
      frames.forEach((frame, index) => {
        expect(frame, `step ${step} to cover ${activeIndex + 1}, frame ${index} of ${frames.length}`).toEqual(before);
      });
    }
}

// Owner 2026-12-11: "can the square size of front art in multi-cover artbox be the same as in 1 cover artbox? it is
// slightly smaller now". In one Album Details, the front cover of a multi-cover artbox is the very square a one-cover
// artbox shows, for the album cover and the second artbox alike; the rear cards peek around it.
const FRONT_ART = '.album-artbox';
async function frontSquare(page, selector) {
  return page.locator(`${selector} ${FRONT_ART}`).first().evaluate((node) => {
    const bounds = node.closest('.album-details-cover-stack__front, .track-modal-cover-shell').querySelector('.album-artbox')
      .getBoundingClientRect();
    return { width: Math.round(bounds.width * 100) / 100, height: Math.round(bounds.height * 100) / 100 };
  });
}

for (const phone of [false, true]) {
  for (const [label, mainCovers, secondCovers] of [
    ['a multi-cover album cover beside a one-cover second artbox', ['main', 'main-1', 'main-2'], ['a']],
    ['a one-cover album cover beside a multi-cover second artbox', ['main'], ['a', 'b', 'c']],
  ]) {
    test(`the front cover of ${label} is the one-cover square (${phone ? 'phone' : 'desktop'})`, async ({ page }) => {
      await mountAlbumDetails(page, { mainCovers, secondCovers, phone });
      const [main, second] = [await frontSquare(page, MAIN), await frontSquare(page, SECOND)];
      expect(main.width).toBeGreaterThan(100);
      expect(main.height).toBe(main.width);
      expect(second, 'both artboxes show the same front square').toEqual(main);
    });
  }
}
