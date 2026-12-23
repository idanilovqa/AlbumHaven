const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.resolve(__dirname, '../../music_app/static');
const PHONE = { width: 390, height: 844 };

// FTC-MOBILE-DISMISS-001 waits for the drawer to rest before its tap. This asks the other moment: a tap over an
// album while the Artists drawer is still sliding in, with the real drawer module and the real shell CSS.
async function mountShell(page) {
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
    <body><div class="shell-layout" id="app-shell">
      <header class="app-bar"><button id="artists-drawer-button" data-toggle-artists-drawer="1">Artists</button></header>
      <aside id="shell-navigation-rail" class="shell-navigation-rail"><div id="artist-tree-expanded"><div id="sidebar-list"></div></div></aside>
      <button id="shell-navigation-rail-backdrop" class="shell-navigation-rail-backdrop" hidden aria-label="Close"></button>
      <main class="shell-main-surface"><button id="album" style="position:fixed;left:300px;top:300px;width:80px;height:80px">Album</button></main>
    </div></body></html>`);
  for (const css of ['css/app-chrome.css', 'css/mobile-layout.css']) await page.addStyleTag({ path: path.join(root, css) });
  await page.evaluate(() => { window.state = { ui: {}, view: {} }; });
  await page.addScriptTag({ path: path.join(root, 'js/runtime/shell-navigation-drawer.js') });
  await page.evaluate(() => {
    window.events = [];
    const album = document.getElementById('album');
    for (const type of ['pointerdown', 'pointerup', 'touchstart', 'touchend', 'click']) {
      album.addEventListener(type, () => window.events.push(type));
    }
    // As bootstrap-event-handlers.js routes clicks.
    document.addEventListener('click', (event) => { handleArtistsDrawerClick(event); });
    syncArtistsDrawerVisibility();
  });
}

test.use({ viewport: PHONE, hasTouch: true, isMobile: true });

for (const delayMs of [0, 30, 90, 150, 400]) {
  test(`a tap over an album ${delayMs} ms into the drawer's slide only closes the drawer`, async ({ page }) => {
    await mountShell(page);
    const atTap = await page.evaluate(async (delay) => {
      openArtistsDrawer();
      await new Promise((resolve) => setTimeout(resolve, delay));
      const rail = document.getElementById('shell-navigation-rail');
      const backdrop = document.getElementById('shell-navigation-rail-backdrop');
      const hit = document.elementFromPoint(340, 340);
      return {
        transform: getComputedStyle(rail).transform,
        sliding: rail.getAnimations().some((animation) => animation.playState === 'running'),
        backdropShown: !backdrop.hidden && getComputedStyle(backdrop).display !== 'none',
        hit: hit?.id || hit?.className || hit?.tagName,
      };
    }, delayMs);
    await page.touchscreen.tap(340, 340);
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const after = await page.evaluate(() => ({
      open: Boolean(state.ui.artistsDrawerOpen),
      albumEvents: window.events.slice(),
    }));
    console.log(`[mid-slide ${delayMs} ms] at tap ${JSON.stringify(atTap)} after ${JSON.stringify(after)}`);
    expect(after.albumEvents, 'the album underneath gets nothing').toEqual([]);
    expect(after.open, 'the tap closes the drawer').toBe(false);
  });
}
