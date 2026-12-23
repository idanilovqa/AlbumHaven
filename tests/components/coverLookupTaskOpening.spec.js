const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.join(__dirname, '..', '..', 'music_app', 'static');

// Owner (round 13): opened from a notification card, the card's artbox shows the shared spinner from the click
// until Cover Look Up is on screen, and loses it when the opening fails.
for (const outcome of ['visible', 'failed']) {
  test(`a notification card's artbox spins from the click until Cover Look Up is ${outcome}`, async ({ page }) => {
    const origin = 'http://127.0.0.1:4399';
    await page.route(`${origin}/card`, route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><html><body>
        <button id="cover-lookup-drawer-button"></button><span id="cover-lookup-drawer-badge"></span>
        <section id="cover-lookup-drawer"><button id="cover-lookup-drawer-clear"></button><div id="cover-lookup-drawer-body"></div></section>
      </body></html>`,
    }));
    await page.goto(`${origin}/card`);
    for (const file of ['css/runtime/base-layout.css', 'css/runtime/cover-lookup-drawer-and-related.css', 'css/button-component.css']) {
      await page.addStyleTag({ path: path.join(staticRoot, file) });
    }
    await page.evaluate(() => {
      window.state = {
        coverLookup: {
          drawerOpen: true,
          elapsedTimer: 0,
          modal: { taskId: '' },
          pollingTimer: 0,
          tasks: [{
            id: 'lookup-1', status: 'completed', artist: 'Metallica', album: "Kill 'Em All", year: 1983, progress: 100,
            album_payload: { album_artist: 'Metallica', name: "Kill 'Em All", year: 1983 },
          }],
        },
        tagEditor: {},
        utility: {
          problemExclusionDrag: null,
          repairDragActive: false,
          repairDragChoice: 'ignore',
          repairDragClearOnClick: false,
          repairSuppressClick: false,
        },
      };
      window.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#039;');
      window.scheduleBrowserTimeout = (callback, delay) => window.setTimeout(callback, delay);
      window.closeTagEditorExceptionMenu = () => {};
      window.handleLibrarySettingsClick = () => {};
      window.closeUtilityLoopSettingMenu = () => {};
    });
    for (const file of ['js/button-component.js', 'js/runtime/album-artbox.js', 'js/runtime/cover-lookup-modal-and-drawer.js', 'js/runtime/bootstrap-utility-event-handlers.js']) {
      await page.addScriptTag({ path: path.join(staticRoot, file) });
    }
    await page.evaluate(() => {
      // The opening itself is held, so the test decides when Cover Look Up is on screen or fails.
      window.heldOpening = {};
      openCoverLookupModal = (_album, options) => new Promise((resolve, reject) => {
        Object.assign(window.heldOpening, { options, resolve, reject });
      });
      document.addEventListener('click', event => handleUtilityBootstrapClick(event));
      renderCoverLookupDrawer();
    });

    const card = page.locator('[data-open-cover-lookup-task="lookup-1"]');
    const spinner = card.locator('.ui-spinner');
    await expect(spinner).toHaveCount(0);
    await card.click();
    await expect(spinner).toBeVisible();
    await expect(card).toHaveAttribute('aria-busy', 'true');
    await expect(spinner).toHaveAttribute('role', 'status');
    // The spinner sits over the card's own artbox.
    const [cover, spin] = await Promise.all([
      card.locator('.cover-lookup-task-cover').boundingBox(),
      spinner.boundingBox(),
    ]);
    expect(spin.x).toBeGreaterThanOrEqual(cover.x);
    expect(spin.y).toBeGreaterThanOrEqual(cover.y);
    expect(spin.x + spin.width).toBeLessThanOrEqual(cover.x + cover.width);
    expect(spin.y + spin.height).toBeLessThanOrEqual(cover.y + cover.height);
    await expect(spinner).toHaveCSS('animation-name', /spin/);

    await page.evaluate(outcome => {
      if (outcome === 'visible') window.heldOpening.options.onVisible();
      else window.heldOpening.reject(new Error('opening failed'));
    }, outcome);
    await expect(spinner).toHaveCount(0);
    await expect(card).not.toHaveAttribute('aria-busy', /.*/);
  });
}
