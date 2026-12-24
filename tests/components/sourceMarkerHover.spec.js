const { test, expect } = require('./sdk');

// Owner (sandbox2, 11-25): the Hoard / New Arrivals hover markers expand as if lagged, and their background dims to
// grey on hover. Opening and closing must follow the marker's own width from the first frame to the last, and the
// marker keeps its background and source-colored border while hovered.

const MOTION = { browserContext: { reducedMotion: 'no-preference' } };

async function mountGalleryCard(mount) {
  const { page, root } = await mount('GalleryCard', MOTION);
  await root.evaluate((element) => {
    document.documentElement.setAttribute('data-library-source-icons', 'true');
    element.innerHTML = `<main class="album-row" style="display:grid;grid-template-columns:240px;padding:20px">${buildGalleryCardHtml({
      identity: 'card', renderKey: 'card', albumKey: 'album', title: 'Album', artist: 'Artist', year: '2026',
      trackCount: 2, lengthDisplay: '4m', displayMode: 'cards', sourceCategories: ['hoard', 'new_arrivals'],
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;width:240px;height:240px">Art</span>',
    })}</main>`;
  });
  // Hovering the card shows its markers; hovering a marker expands it.
  await page.hover('.album-card .album-card__artbox-trigger');
  return page;
}

async function mountAlbumArtbox(mount) {
  const { page, root } = await mount('GalleryCard', MOTION);
  await root.evaluate((element) => {
    element.innerHTML = `<section id="track-modal" style="position:static"><div id="track-modal-cover" class="track-modal-cover">
      <div class="track-modal-cover-shell" style="position:relative;width:320px;height:320px;background:#345">${
        buildAlbumCoverSourceMarkersHtml({ root_provenance: { categories: ['hoard', 'new_arrivals'] } })}</div></div></section>`;
  });
  await page.hover('.track-modal-cover-shell');
  return page;
}

const surfaces = {
  'Gallery card': { mount: mountGalleryCard, marker: category => `.gallery-card__source-actions--artwork .gallery-source-action--${category}` },
  'Album Details art': { mount: mountAlbumArtbox, marker: category => `.album-details-source-marker--${category}` },
};

// The marker's width at fixed points of its running transitions, read by pausing them (no wall-clock timing).
async function widthsDuringTransition(page, selector, startTransition) {
  await startTransition();
  return page.evaluate((selector) => {
    const marker = document.querySelector(selector);
    const animations = marker.getAnimations({ subtree: true });
    if (!animations.length) return null;
    // Timed by the width transition itself; a delayed text-wrap step may run on after it.
    const sizing = animations.filter(animation => ['max-width', 'width'].includes(animation.transitionProperty));
    if (!sizing.length) return null;
    const duration = Math.max(...sizing.map(animation => animation.effect.getComputedTiming().endTime));
    animations.forEach(animation => animation.pause());
    const widths = [0.25, 0.5, 0.75].map((fraction) => {
      animations.forEach((animation) => { animation.currentTime = duration * fraction; });
      return marker.getBoundingClientRect().width;
    });
    animations.forEach(animation => animation.finish());
    return widths;
  }, selector);
}

for (const [surface, { mount: openSurface, marker }] of Object.entries(surfaces)) {
  for (const category of ['hoard', 'new_arrivals']) {
    test(`${surface} ${category} marker widens and narrows smoothly with its own width`, async ({ mount }) => {
      const page = await openSurface(mount);
      const selector = marker(category);
      const locator = page.locator(selector);
      await expect(locator).toBeVisible();
      await page.waitForTimeout(400);
      const collapsed = (await locator.boundingBox()).width;

      const opening = await widthsDuringTransition(page, selector, () => locator.hover());
      await page.waitForTimeout(400);
      const expanded = (await locator.boundingBox()).width;
      expect(expanded).toBeGreaterThan(collapsed + 30);
      const closing = await widthsDuringTransition(page, selector, () => page.mouse.move(2, 2));

      const span = expanded - collapsed;
      for (const [name, widths, from, to] of [['opening', opening, collapsed, expanded], ['closing', closing, expanded, collapsed]]) {
        expect(widths, `${name} runs a transition`).not.toBeNull();
        const progress = widths.map(width => (width - from) / (to - from));
        // Every sampled point is part-way, and each later point is further along: no stall, no jump.
        for (const value of progress) {
          expect(value, `${name} progress ${progress.join(', ')} of ${span}px`).toBeGreaterThan(0.05);
          expect(value, `${name} progress ${progress.join(', ')} of ${span}px`).toBeLessThan(0.98);
        }
        expect(progress[1]).toBeGreaterThan(progress[0]);
        expect(progress[2]).toBeGreaterThan(progress[1]);
      }
    });

    test(`${surface} ${category} marker keeps its background and border while hovered`, async ({ mount }) => {
      const page = await openSurface(mount);
      const locator = page.locator(marker(category));
      await expect(locator).toBeVisible();
      await page.waitForTimeout(400);
      const colors = () => locator.evaluate((node) => {
        const style = getComputedStyle(node);
        return { background: style.backgroundColor, border: style.borderTopColor };
      });
      const resting = await colors();
      await locator.hover();
      await page.waitForTimeout(400);
      expect(await colors()).toEqual(resting);
    });
  }
}
