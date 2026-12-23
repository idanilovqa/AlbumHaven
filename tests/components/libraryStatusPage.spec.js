const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '../..');
const template = fs.readFileSync(path.join(root, 'music_app/templates/index.html'), 'utf8');
const loaderStart = template.indexOf('<section class="library-loader');
const loaderMarkup = template.slice(
  loaderStart,
  template.indexOf('<div class="albums-scroll"', loaderStart),
).replace(/{%[\s\S]*?%}/g, '');

async function mountStatusComponent(page, status) {
  // Component-only inputs: no production app, API, scanner, or database is replaced.
  await page.setContent(`<!doctype html><html><body>
    <button id="open-status">Open status component</button>
    <main>
      <section data-gallery-bar-instance="gallery" aria-label="Library controls">Retained library</section>
      ${loaderMarkup}
      <div id="albums-scroll">Previously scanned album</div>
    </main>
  </body></html>`);
  for (const file of [
    'app-chrome.css', 'button-component.css', 'gallery-main.css', 'mobile-layout.css',
    'runtime/cover-lookup-drawer-and-related.css', 'runtime/alert-components.css',
  ]) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.evaluate(() => {
    window.escapeHtml = value => String(value ?? '')
      .replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
    window.appBootstrap = {
      getInitialView: () => ({ album_count: 1, query: '', selected_artist: '' }),
    };
  });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/gallery-main-components.js') });
  for (const file of [
    'core-state-and-helpers.js', 'view-value-helpers.js', 'loader-status-helpers.js',
    'markup-format-helpers.js', 'alert-components.js',
  ]) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate((input) => {
    state.status = input;
    renderLibraryLoader(input, { scanPageVisible: false });
    document.getElementById('open-status').addEventListener('click', () => {
      renderLibraryLoader(input, { scanPageVisible: true });
    });
    // The component host owns navigation. Exercise the production mount/unmount
    // functions rather than duplicating their GalleryBar replacement logic.
    document.addEventListener('click', (event) => {
      if (!event.target.closest('[data-close-scan-page]')) return;
      unmountLibraryStatusBar();
      renderLibraryLoader(input, { scanPageVisible: false });
    });
  }, status);
}

test('gallery resize and search updates preserve the Library Status bar', async ({ page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await mountStatusComponent(page, {
    scan_in_progress: false, covers_in_progress: false, relations_in_progress: false,
    scan_outcome: 'failed', scan_total: 10, scan_processed: 4, last_error: 'Scan interrupted',
  });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/gallery-main-interactions.js') });
  await page.evaluate(() => {
    // Supply the retained gallery model; exercise the real chrome and status-bar owners together.
    window.updateGalleryMainControls = () => {};
    window.getFilteredGalleryMainModel = () => ({ totals: { artistCount: 1, albumCount: 1 }, groups: [] });
    window.getGalleryMainContextSections = () => [];
    window.hasGalleryArtistFamily = () => false;
    window.resolveGallerySummaryTotals = (_view, totals) => totals;
    window.resolveGalleryBarContext = () => ({ kind: 'gallery', artistCount: 1, albumCount: 1 });
    window.addEventListener('resize', updateGalleryMainChrome);
  });
  await page.getByRole('button', { name: 'Open status component', exact: true }).click();
  const status = page.getByRole('region', { name: 'Library Status Page controls', exact: true });
  await expect(status).toBeVisible();
  await page.evaluate(() => {
    window.dispatchEvent(new Event('resize'));
    state.ui.searchDraftQuery = 'retained search';
    state.view.query = 'retained search';
    syncGalleryBarSearchVisibility();
  });
  await expect(status).toBeVisible();
  await expect(page.locator('[data-close-scan-page]')).toBeVisible();
  expect(errors).toEqual([]);
});

for (const outcome of ['failed', 'cancelled']) {
  test(`Library Status component retains a usable catalog after a ${outcome} scan`, async ({ page }) => {
    const diagnostic = 'Cannot publish <img src=x onerror="window.scanErrorExecuted=true"> & retry';
    await mountStatusComponent(page, {
      scan_in_progress: false,
      covers_in_progress: false,
      relations_in_progress: false,
      scan_outcome: outcome,
      scan_total: 10,
      scan_processed: 4,
      last_error: outcome === 'failed' ? diagnostic : null,
    });
    const galleryBar = page.getByRole('region', { name: 'Library controls', exact: true });
    const retainedBar = await galleryBar.elementHandle();
    const statusBar = page.getByRole('region', { name: 'Library Status Page controls', exact: true });
    await expect(galleryBar).toBeVisible();
    await expect(statusBar).toHaveCount(0);
    await page.getByRole('button', { name: 'Open status component', exact: true }).click();
    await expect(statusBar).toBeVisible();
    await expect(galleryBar).toHaveCount(0);
    await expect(page.locator('#library-loader-title')).toHaveText('Your local library is ready.');
    await expect(page.getByRole('button', { name: /^Cancel (?:Full )?Scan$/ })).toBeHidden();
    await expect(page.locator('[data-scan-stage="discover"]')).toHaveClass(/is-complete/);
    for (const stage of ['metadata', 'covers', 'relations']) {
      await expect(page.locator(`[data-scan-stage="${stage}"]`)).toHaveClass(/is-future/);
    }
    await page.getByRole('button', { name: 'Back to previous library view', exact: true }).click();
    await expect(statusBar).toHaveCount(0);
    await expect(galleryBar).toBeVisible();
    // Read-only identity observation proves restoration, not a lookalike header.
    expect(await retainedBar.evaluate(node => node.isConnected)).toBe(true);
    await retainedBar.dispose();
    await expect(page.locator('#albums-scroll')).toBeVisible();
    await page.getByRole('button', { name: 'Open status component', exact: true }).click();
    const error = page.locator('#library-loader .on-page-alert--error');
    if (outcome === 'failed') {
      // RED until the latest scan failure has durable component presentation.
      await expect(error).toBeVisible();
      await expect(error).toContainText('Last scan error');
      await expect(error).toContainText(diagnostic);
      await expect(error.locator('img')).toHaveCount(0);
      expect(await page.evaluate(() => window.scanErrorExecuted)).toBeUndefined();
      // Explicit component inputs exercise replacement of a previous failure,
      // including a new scan whose status still carries the old diagnostic.
      await page.evaluate(() => {
        state.status = { ...state.status, scan_in_progress: true, scan_outcome: 'running' };
        renderLibraryLoader(state.status, { scanPageVisible: true });
      });
      await expect(error).toHaveCount(0);
      await page.evaluate(() => {
        state.status = { ...state.status, scan_in_progress: false, scan_outcome: 'completed', last_error: null };
        renderLibraryLoader(state.status, { scanPageVisible: true });
      });
      await expect(error).toHaveCount(0);
      await page.evaluate((message) => {
        state.view.album_count = 0;
        state.status = { ...state.status, scan_outcome: 'failed', last_error: message };
        renderLibraryLoader(state.status, { scanPageVisible: true });
      }, diagnostic);
      await expect(error).toBeVisible();
      await expect(error).toContainText(diagnostic);
    } else {
      await expect(error).toHaveCount(0);
    }
  });
}

// Owner (11-07): the gallery's Searching screen was black in the blue palette. It must use the main surface of
// the viewer's palette, on desktop and mobile, in every palette.
const { palettes } = require('../../music_app/static/js/appearance-palettes.js');
const paletteList = Array.isArray(palettes) ? palettes : Object.entries(palettes).map(([id, palette]) => ({ id, ...palette }));
for (const viewport of [{ name: 'desktop', width: 1280, height: 800 }, { name: 'mobile', width: 390, height: 844 }]) {
  test(`gallery Searching and Nothing found states sit on the palette's main surface (${viewport.name})`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mountStatusComponent(page, { scan_in_progress: false, covers_in_progress: false, relations_in_progress: false });
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css/appearance-backgrounds.css') });
    const toRgb = (hex) => {
      const value = hex.replace('#', '');
      return `rgb(${[0, 2, 4].map((offset) => parseInt(value.slice(offset, offset + 2), 16)).join(', ')})`;
    };
    for (const palette of paletteList) {
      const backgrounds = await page.evaluate(({ id, main }) => {
        document.documentElement.dataset.appearancePalette = id;
        document.documentElement.style.setProperty('--appearance-main-surface', main);
        state.view.query = 'hans';
        state.ui.pendingViewTransition = true;
        state.ui.pendingGallerySearch = true;
        renderLibraryLoader({ transition_in_progress: true }, { scanPageVisible: false });
        const loaderEl = document.getElementById('library-loader');
        const searching = { cls: loaderEl.classList.contains('is-searching'), bg: getComputedStyle(loaderEl).backgroundColor, title: loaderEl.textContent };
        state.ui.pendingViewTransition = false;
        state.ui.pendingGallerySearch = false;
        renderLibraryLoader({ transition_in_progress: false }, { scanPageVisible: false });
        return { searching, nothingFound: getComputedStyle(loaderEl).backgroundColor };
      }, palette);
      expect(backgrounds.searching.cls, palette.id).toBe(true);
      expect(backgrounds.searching.title, palette.id).toContain('Searching');
      expect(backgrounds.searching.bg, `${palette.id} Searching surface`).toBe(toRgb(palette.main));
      // The settled state is transparent over the gallery's main surface; it never paints its own black.
      expect(['rgba(0, 0, 0, 0)', toRgb(palette.main)], `${palette.id} Nothing found surface`).toContain(backgrounds.nothingFound);
    }
  });
}

// Owner (11-28): the automatic artist-relations setup reports through the relations status fields, so the page's
// existing step 4 shows its progress; a relations-only run marks steps 1-3 as not needed (as a cover-only run does)
// and the page names the relations work rather than a library scan.
test('a relations-only run lights step 4 with its progress and marks steps 1-3 not needed', async ({ page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await mountStatusComponent(page, {
    scan_in_progress: false, covers_in_progress: false, scan_outcome: 'completed',
    relations_in_progress: true, relations_phase: 'Building legacy relations', relations_source: 'setup',
    relations_processed: 2, relations_total: 6,
  });

  await page.getByRole('button', { name: 'Open status component', exact: true }).click();
  const statePage = page.getByRole('region', { name: 'Library State', exact: true });
  await expect(statePage.getByRole('heading', { level: 2 })).toHaveText('Refreshing artist relations');
  await expect(statePage.getByText('Scanning the library')).toHaveCount(0);
  await expect(statePage.locator('#library-loader-status')).toHaveText('Building legacy relations · 2 of 6 steps');
  const steps = statePage.getByRole('list', { name: 'Scan phases' });
  for (const stage of ['discover', 'metadata', 'covers']) {
    const item = steps.locator(`[data-scan-stage="${stage}"]`);
    await expect(item).toHaveClass(/\bis-inactive\b/);
    await expect(item).not.toHaveClass(/\bis-complete\b/);
    await expect(item).toContainText('Not needed for this relations update');
  }
  const relations = steps.locator('[data-scan-stage="relations"]');
  await expect(relations).toHaveClass(/\bis-current\b/);
  await expect(relations).toContainText('Refresh artist relations');
  await expect(relations).toContainText('2 of 6 steps');
  expect(errors).toEqual([]);
});

test('an ordinary relations refresh keeps counting artists in step 4', async ({ page }) => {
  await mountStatusComponent(page, {
    scan_in_progress: false, covers_in_progress: false, scan_outcome: 'completed',
    relations_in_progress: true, relations_phase: 'Building artist families', relations_source: 'local',
    relations_processed: 40, relations_total: 120,
  });

  await page.getByRole('button', { name: 'Open status component', exact: true }).click();
  await expect(page.locator('[data-scan-stage="relations"]')).toContainText('40 of 120 artists');
});
