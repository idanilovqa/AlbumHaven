const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { applyFixtureAppearance } = require('./appearanceFixture.js');

const repositoryRoot = path.resolve(__dirname, '../..');

// The Gallery bar's album view buttons (Rows, No info, Cards): one closed button that unfolds
// into the view choices. Built and styled by the app's own markup, stylesheets and component.
async function mountGalleryViewCluster(page) {
  await page.setViewportSize({ width: 1200, height: 240 });
  await page.setContent(`<!doctype html><html data-appearance-mode="light" data-appearance-palette="fixture"><body>
    <main class="shell-main-surface"><div class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery"></div></main>
  </body></html>`);
  // index.html's order: page stylesheets, then appearance-bootstrap.html.
  for (const stylesheet of ['runtime/base-layout.css', 'app-chrome.css', 'gallery-main.css',
    'runtime/trigger-anchor.css', 'appearance-backgrounds.css', 'button-component.css', 'unfolding-action-button.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }
  await applyFixtureAppearance(page, { palette_id: 'paper', panel_index: 0 });
  await page.addStyleTag({ content: 'body { margin: 0; } .shell-main-surface { position: fixed; left: 40px; top: 20px; width: 720px; padding: 0; }' });
  await page.evaluate(() => {
    window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
    window.state = { view: { selected_artist: '14 Bis', query: '', surface: { active: 'albums' } } };
  });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/unfolding-action-button.js') });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime/gallery-main-components.js') });
  await page.evaluate(() => {
    document.querySelector('[data-gallery-bar]').innerHTML = buildGalleryBarHtml({
      contextKind: 'artist', artist: '14 Bis', albumCount: 4, artist_musicbrainz: { country: 'BR', genres: ['MPB'] },
    });
    const cluster = document.querySelector('[data-gallery-view-cluster]');
    // As updateGalleryMainControls does on a desktop-width window: Rows is a phone-only choice.
    cluster.querySelector('[data-gallery-view-choice="list"]').hidden = window.innerWidth > 900;
    cluster.querySelectorAll('[data-gallery-view-choice]').forEach((button) => {
      button.dataset.actionValue = button.dataset.galleryViewChoice;
      button.removeAttribute('data-gallery-bar-action');
    });
    window.selectedViews = [];
    UnfoldingActionButton.mount(cluster, {
      label: 'Gallery view', direction: 'left', onSelect: view => window.selectedViews.push(view),
    }).select('cards');
  });
  return page.locator('[data-gallery-view-cluster]');
}

const box = locator => locator.evaluate((element) => {
  const rect = element.getBoundingClientRect();
  const style = getComputedStyle(element);
  return {
    left: rect.left, right: rect.right, top: rect.top, width: rect.width, height: rect.height,
    border: `${style.borderTopWidth} ${style.borderTopStyle} ${style.borderTopColor}`,
    visibility: style.visibility, opacity: style.opacity,
  };
});

test('Gallery album view buttons unfold into the view choices and fold back on a choice', async ({ page }) => {
  const cluster = await mountGalleryViewCluster(page);
  const choice = view => cluster.locator(`[data-gallery-view-choice="${view}"]`);
  const cards = choice('cards');
  const covers = choice('covers');

  // Closed: one 34 px button with the component's thin border; the other choice is folded away.
  const closed = await box(cluster);
  expect(closed).toMatchObject({ width: 34, height: 34 });
  expect(closed.border).toMatch(/^1px solid /);
  expect(await box(cards)).toMatchObject({ width: 32, height: 32, visibility: 'visible', opacity: '1' });
  expect(await box(covers)).toMatchObject({ width: 0, visibility: 'hidden' });
  await expect(choice('list')).toBeHidden();
  await expect(cards).toHaveAttribute('aria-expanded', 'false');

  await cards.click();
  await expect(cluster).toHaveClass(/\bis-open\b/);
  // Two visible choices of 32 px inside one 1 px border; the group unfolds to the left.
  await expect.poll(async () => (await box(cluster)).width).toBe(66);
  const open = await box(cluster);
  // Still one 1 px border, in the ink colour while focus is inside (the component's :focus-within).
  expect(open).toMatchObject({ height: 34, right: closed.right, border: expect.stringMatching(/^1px solid /) });
  for (const button of [cards, covers]) {
    const choiceBox = await box(button);
    // Each choice is drawn by the component, never with the browser's default button border.
    expect(choiceBox).toMatchObject({ width: 32, height: 32, visibility: 'visible', opacity: '1', border: expect.stringMatching(/^0px none /) });
    expect(choiceBox.left).toBeGreaterThanOrEqual(open.left);
    expect(choiceBox.right).toBeLessThanOrEqual(open.right);
    await expect(button).toHaveAttribute('aria-expanded', 'true');
  }
  await expect(page).toHaveScreenshot('gallery-view-cluster-open.png', {
    animations: 'disabled', clip: { x: closed.right - 140, y: 0, width: 180, height: 80 },
  });

  await covers.click();
  await expect(cluster).not.toHaveClass(/\bis-open\b/);
  expect(await page.evaluate(() => window.selectedViews)).toEqual(['covers']);
  await expect(covers).toHaveClass(/\bis-active\b/);
  await expect(covers).toHaveAttribute('aria-pressed', 'true');
  await expect(cards).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(async () => (await box(cluster)).width).toBe(34);
  expect(await box(cluster)).toMatchObject({ right: closed.right, border: open.border });
  expect(await box(covers)).toMatchObject({ width: 32, visibility: 'visible' });
  expect(await box(cards)).toMatchObject({ width: 0, visibility: 'hidden' });
  await expect(covers).toBeFocused();

  // Escape folds an open group without changing the view.
  await covers.click();
  await expect(cluster).toHaveClass(/\bis-open\b/);
  await page.keyboard.press('Escape');
  await expect(cluster).not.toHaveClass(/\bis-open\b/);
  expect(await page.evaluate(() => window.selectedViews)).toEqual(['covers']);
});
