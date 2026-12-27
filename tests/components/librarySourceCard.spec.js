const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountLibrarySourceCard } = require('./helpers/librarySourceCard');

test('artwork hover reveals icons but only the individual action expands its label', async ({ page }) => {
  const card = await mountLibrarySourceCard(page);
  const width = (locator) => locator.evaluate((node) => node.getBoundingClientRect().width);
  await card.art.hover();
  await expect(card.card.locator('.gallery-card__source-actions--artwork')).toHaveCSS('opacity', '1');
  // Collapsed, each marker is the SmallAlert's 30px icon pill.
  await expect.poll(() => width(card.hoard)).toBe(30);
  // The duplicate warning at rest is the glyph, a triangle alone in its 24px box.
  await expect.poll(() => width(card.duplicate)).toBe(24);
  await card.hoard.hover();
  await expect.poll(() => width(card.hoard)).toBeGreaterThan(60);
  await expect(card.hoard.locator('.small-alert__text')).toBeVisible();
  await expect.poll(() => width(card.arrivals)).toBe(30);
  await card.duplicate.hover();
  await expect.poll(() => width(card.duplicate)).toBeGreaterThan(60);
});

test('disabling source icons preserves the independently focusable duplicate warning', async ({ page }) => {
  const card = await mountLibrarySourceCard(page, { icons: false, outline: true });
  await card.art.hover();
  await expect(card.hoard).toBeHidden();
  await expect(card.arrivals).toBeHidden();
  await card.duplicate.focus();
  await expect(card.duplicate).toBeFocused();
  await expect(card.card.locator('.gallery-card__source-overlay')).toHaveCSS('opacity', '1');
  await expect(card.duplicate).toHaveAttribute('data-open-tracklist', '1');
  await expect(card.card).toHaveAttribute('data-library-sources', 'main hoard new_arrivals');
});

for (const mode of ['dark', 'light']) {
  test(`mixed sources keep the neutral Main segment in the ${mode} colored frame`, async ({ page }) => {
    const card = await mountLibrarySourceCard(page, { colors: true, outline: true, mode });
    await card.art.hover();
    await expect.poll(() => card.art.evaluate(element => getComputedStyle(element, '::after').opacity)).toBe('1');
    const colors = await card.card.evaluate(element => {
      const style = getComputedStyle(element);
      const frame = getComputedStyle(element.querySelector('.cover'), '::after');
      return { card: style.backgroundImage, frame: frame.backgroundImage };
    });
    expect(colors.card).toContain('conic-gradient');
    expect(colors.frame).toContain('conic-gradient');
    expect(colors.frame).toContain(mode === 'light' ? 'rgb(0, 0, 0)' : 'rgb(255, 255, 255)');
    expect(colors.frame).toContain('33.3333%');
    expect(colors.frame).toContain('66.6667%');
    await page.screenshot({ path: `test-results/library-source-${mode}.png` });
  });
}
