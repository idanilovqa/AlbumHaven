const { test, expect } = require('./sdk');

async function mountLibrarySourceCard(mount, { icons = true, colors = false, outline = false, theme = 'black' } = {}) {
  const { page, root } = await mount('GalleryCard', { theme, browserContext: { reducedMotion: 'no-preference' } });
  await root.evaluate((element, settings) => {
    for (const [name, value] of Object.entries(settings)) document.documentElement.setAttribute(`data-library-source-${name}`, String(value));
    element.innerHTML = `<main class="album-row" style="display:grid;grid-template-columns:240px;padding:40px">${buildGalleryCardHtml({
      title: 'Source Album', albumKey: 'source-album', sourceCategories: ['main', 'hoard', 'new_arrivals'], hasDuplicateFiles: true,
      artboxHtml: '<span class="album-artbox album-artbox--ready">Album artwork</span>',
    })}</main>`;
  }, { icons, 'card-colors': colors, 'hover-outline-colors': outline });
  const card = page.locator('.album-card');
  const artwork = card.locator('.gallery-card__source-actions--artwork');
  return {
    page,
    card,
    art: page.getByRole('button', { name: 'Open Source Album tracklist' }),
    hoard: artwork.getByRole('button', { name: 'Hoard', exact: true }),
    arrivals: artwork.getByRole('button', { name: 'New Arrivals', exact: true }),
    duplicate: page.getByRole('button', { name: 'Duplicate files', exact: true }),
  };
}

test('artwork hover reveals icons but only the individual action expands its label', async ({ mount }) => {
  const card = await mountLibrarySourceCard(mount);
  const width = (locator) => locator.evaluate((node) => node.getBoundingClientRect().width);
  await card.art.hover();
  await expect(card.card.locator('.gallery-card__source-actions--artwork')).toHaveCSS('opacity', '1');
  // Collapsed, each marker is the SmallAlert's 30px icon pill.
  await expect.poll(() => width(card.hoard)).toBe(30);
  await expect.poll(() => width(card.duplicate)).toBe(30);
  await card.hoard.hover();
  await expect.poll(() => width(card.hoard)).toBeGreaterThan(60);
  await expect(card.hoard.locator('.small-alert__text')).toBeVisible();
  await expect.poll(() => width(card.arrivals)).toBe(30);
  await card.duplicate.hover();
  await expect.poll(() => width(card.duplicate)).toBeGreaterThan(60);
});

test('disabling source icons preserves the independently focusable duplicate warning', async ({ mount }) => {
  const card = await mountLibrarySourceCard(mount, { icons: false, outline: true });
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
  test(`mixed sources keep the neutral Main segment in the ${mode} colored frame`, async ({ mount }) => {
    const card = await mountLibrarySourceCard(mount, { colors: true, outline: true, theme: mode === 'light' ? 'paper' : 'black' });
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
    await card.page.screenshot({ path: `test-results/library-source-${mode}.png` });
  });
}
