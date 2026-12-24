const { test, expect } = require('./sdk');

// The app's own shell: app bar, side panel, main surface and player.
async function openArtistTree(mount) {
  const { page } = await mount('NavigationTree', {
    fixture: 'NavigationTree/shell', modules: ['js/runtime/shell-navigation-drawer.js'], viewport: { width: 1200, height: 800 },
    browserContext: { reducedMotion: 'no-preference' }, backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await page.evaluate(() => {
    document.querySelector('.global-player').dataset.identity = 'persistent';
    state.ui.artistTreeFolded = false;
  });
  return page;
}

test('folding Artist Tree reclaims layout width and preserves the persistent player node', async ({ mount }) => {
  const page = await openArtistTree(mount);
  await page.evaluate(() => {
    window.__artistTreeResizeWidths = [];
    window.__artistTreeSettlementWidths = [];
    window.addEventListener('resize', () => {
      window.__artistTreeResizeWidths.push(
        document.getElementById('shell-main-surface').getBoundingClientRect().width,
      );
    });
    window.addEventListener('album-haven:artist-tree-settled', () => {
      window.__artistTreeSettlementWidths.push(
        document.getElementById('shell-main-surface').getBoundingClientRect().width,
      );
    });
  });

  const header = await page.locator('.shell-navigation-rail-header').evaluate(element => {
    const title = element.querySelector('h2');
    const icon = element.querySelector('svg');
    const titleBox = title.getBoundingClientRect();
    const iconBox = icon.getBoundingClientRect();
    return { marginBottom: getComputedStyle(title).marginBottom, centerOffset: Math.abs(titleBox.y + titleBox.height / 2 - iconBox.y - iconBox.height / 2) };
  });
  expect(header.marginBottom).toBe('0px');
  expect(header.centerOffset).toBeLessThanOrEqual(1);
  await page.screenshot({ path: test.info().outputPath('artist-tree-header.png') });

  const before = await page.locator('#shell-main-surface').boundingBox();
  const expandedBrandX = await page.locator('.app-bar-brand-mark').evaluate(
    element => element.getBoundingClientRect().x,
  );
  const expandedTreeControlCenterX = await page.locator('#artist-tree-fold-button').evaluate((element) => {
    const box = element.getBoundingClientRect();
    return box.x + (box.width / 2);
  });
  const player = await page.locator('.global-player').elementHandle();
  // Owner 2026-11-17: the logo must not move while the tree folds (it used to ride the shrinking column).
  const foldingBrandX = await page.evaluate(() => {
    toggleArtistTreeFold();
    return document.querySelector('.app-bar-brand-mark').getBoundingClientRect().x;
  });
  expect(foldingBrandX).toBeCloseTo(expandedBrandX, 5);
  await expect.poll(async () => Math.round((await page.locator('#shell-main-surface').boundingBox()).x)).toBe(64);
  await expect.poll(() => page.evaluate(() => window.__artistTreeSettlementWidths.length)).toBe(1);
  const after = await page.locator('#shell-main-surface').boundingBox();
  const resizeWidth = await page.evaluate(() => window.__artistTreeSettlementWidths[0]);

  expect(before.x).toBe(320);
  expect(before.x - after.x).toBe(256);
  expect(Math.round(resizeWidth)).toBe(Math.round(after.width));
  expect(await page.evaluate(() => window.__artistTreeResizeWidths.length)).toBe(0);
  await expect(page.locator('#artist-tree-expanded')).toBeHidden();
  await expect(page.locator('#sidebar-list')).toBeHidden();
  await expect(page.locator('#artist-tree-fold-button')).toBeHidden();
  await expect(page.locator('#shell-navigation-compact')).toBeVisible();
  await expect(page.locator('#shell-navigation-compact button')).toHaveCount(2);
  await expect(page.locator('#shell-navigation-compact').getByRole('button', { name: 'Artist Tree', exact: true })).toBeVisible();
  await expect(page.locator('#shell-navigation-compact').getByRole('button', { name: 'Custom Collections', exact: true })).toBeVisible();
  await expect(page.locator('#artist-tree-navigation-button svg')).toBeVisible();
  const foldedBrandX = await page.locator('.app-bar-brand-mark').evaluate(
    element => element.getBoundingClientRect().x,
  );
  const foldedTreeControlCenterX = await page.locator('#artist-tree-navigation-button').evaluate((element) => {
    const box = element.getBoundingClientRect();
    return box.x + (box.width / 2);
  });
  expect(foldedBrandX).toBeCloseTo(expandedBrandX, 5);
  expect(foldedTreeControlCenterX).toBeCloseTo(expandedTreeControlCenterX, 5);

  await page.evaluate(() => {
    document.addEventListener('click', handleArtistsDrawerClick);
    document.documentElement.dataset.compactPlayerMotion = 'slow';
  });
  await page.locator('#artist-tree-navigation-button').click();
  // The folded Artist Tree button is the Artists view button: it leaves its folded place in step with the edge,
  // toward that button's place in the tree, and nowhere else.
  const compactControlOffStep = () => page.evaluate((folded) => {
    const center = (element) => { const box = element.getBoundingClientRect(); return box.x + (box.width / 2); };
    const progress = (document.getElementById('shell-navigation-rail').getBoundingClientRect().width - 64) / 256;
    const target = center(document.querySelector('.library-navigation-mode-rail [data-library-navigation-mode="artists"]'));
    return Math.abs(center(document.getElementById('artist-tree-navigation-button')) - (folded + ((target - folded) * progress)));
  }, foldedTreeControlCenterX);
  expect(await compactControlOffStep()).toBeLessThanOrEqual(1);
  await page.waitForTimeout(300);
  expect(await compactControlOffStep()).toBeLessThanOrEqual(1);
  const expandingGeometry = await page.evaluate(() => {
    const brandBox = document.querySelector('.app-bar-brand-mark').getBoundingClientRect();
    const controlBox = document.getElementById('artist-tree-fold-button').getBoundingClientRect();
    return {
      brandX: brandBox.x,
      treeControlCenterX: controlBox.x + (controlBox.width / 2),
    };
  });
  expect(expandingGeometry.brandX).toBeCloseTo(foldedBrandX, 5);
  expect(expandingGeometry.treeControlCenterX).toBeCloseTo(foldedTreeControlCenterX, 5);
  const expansionFrame = await page.locator('#shell-navigation-rail').evaluate((rail) => ({
    isExpanding: rail.classList.contains('is-expanding'),
    isTransitioning: rail.classList.contains('is-transitioning'),
    overflowY: getComputedStyle(rail).overflowY,
    expandedTreeHidden: document.getElementById('artist-tree-expanded').hidden,
    artistListHidden: document.getElementById('sidebar-list').hidden,
    compactNavigationHidden: document.getElementById('shell-navigation-compact').hidden,
    expandedTreeDisplay: getComputedStyle(document.getElementById('artist-tree-expanded')).display,
    expandedTreeWidth: document.getElementById('artist-tree-expanded').getBoundingClientRect().width,
  }));
  expect(expansionFrame).toEqual({
    isExpanding: true,
    isTransitioning: true,
    overflowY: 'hidden',
    expandedTreeHidden: false,
    artistListHidden: false,
    compactNavigationHidden: false,
    expandedTreeDisplay: 'flex',
    expandedTreeWidth: 292,
  });
  await page.waitForTimeout(600);
  const lateExpansionFrame = await page.locator('#shell-navigation-rail').evaluate((rail) => ({
    isExpanding: rail.classList.contains('is-expanding'),
    treeOpacity: Number(getComputedStyle(document.getElementById('artist-tree-expanded')).opacity),
  }));
  expect(lateExpansionFrame.isExpanding).toBe(true);
  expect(lateExpansionFrame.treeOpacity).toBeGreaterThan(0);
  await expect.poll(() => page.evaluate(() => window.__artistTreeSettlementWidths.length)).toBe(2);
  await expect(page.locator('#artist-tree-expanded')).toBeVisible();
  await expect(page.locator('#sidebar-list')).toBeVisible();
  await expect(page.locator('#shell-navigation-compact')).toBeHidden();
  const expanded = await page.locator('#shell-main-surface').boundingBox();
  const expandedResizeWidth = await page.evaluate(() => window.__artistTreeSettlementWidths[1]);
  expect(Math.round(expandedResizeWidth)).toBe(Math.round(expanded.width));
  expect(await page.evaluate(() => window.__artistTreeResizeWidths.length)).toBe(0);
  expect(await player.evaluate(element => element.isConnected && element.dataset.identity === 'persistent')).toBe(true);
});

test('the view buttons travel in step with the moving edge', async ({ mount }) => {
  // Owner 2026-11-17: expanding "does not feel like expansion and movement of the buttons happen at the same
  // time". A separate button animation ran ahead of the edge whenever the gallery layout slowed the frames.
  const page = await openArtistTree(mount);
  await page.evaluate(() => {
    document.documentElement.dataset.shellMotion = 'instant';
    state.ui.artistTreeFolded = true;
    syncArtistTreeFoldVisibility();
    getComputedStyle(document.documentElement).getPropertyValue('--compact-rail-width');
    delete document.documentElement.dataset.shellMotion;
    document.documentElement.dataset.compactPlayerMotion = 'slow';
  });
  const samples = await page.evaluate(async () => {
    const rail = document.getElementById('shell-navigation-rail');
    const compact = [...document.querySelectorAll('#shell-navigation-compact [data-library-navigation-mode]')];
    const start = compact.map(button => button.getBoundingClientRect().top);
    toggleArtistTreeFold();
    const targets = [...document.querySelectorAll('.library-navigation-mode-rail [data-library-navigation-mode]')]
      .map(button => button.getBoundingClientRect().top);
    const frames = [];
    while (rail.classList.contains('is-expanding')) {
      // Busy frames like the gallery's re-layout: the buttons must still match the edge.
      const until = performance.now() + 40;
      while (performance.now() < until);
      await new Promise(resolve => requestAnimationFrame(resolve));
      if (!rail.classList.contains('is-expanding')) break;
      const progress = (rail.getBoundingClientRect().width - 64) / 256;
      frames.push(compact.map((button, i) => ({
        expected: start[i] + ((targets[i] - start[i]) * progress),
        actual: button.getBoundingClientRect().top,
        progress,
      })));
    }
    return frames.flat();
  });
  expect(samples.some(sample => sample.progress > 0.1 && sample.progress < 0.9)).toBe(true);
  for (const sample of samples) expect(Math.abs(sample.actual - sample.expected)).toBeLessThanOrEqual(1);
});
