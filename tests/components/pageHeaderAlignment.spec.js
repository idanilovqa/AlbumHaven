const { test, expect } = require('./sdk');

// Owner (11-08): every page header places its title and subtitle like the Gallery header. Admin and settings
// pages may add Back before the title, but the subtitle sits as close under the title, at the same sizes.
// The Gallery's header, then the settings pages' own headers.
const HEADERS = { fixture: 'GalleryBar/page-headers' };

async function measure(page) {
  return page.evaluate(() => Array.from(document.querySelectorAll('header.gallery-bar'), (header) => {
    const title = header.querySelector('.gallery-bar__title');
    const text = title.querySelector('[data-gallery-context-name]') || title;
    const summary = header.querySelector('.gallery-bar__summary');
    const range = document.createRange();
    const textBox = (node) => { range.selectNodeContents(node); return range.getBoundingClientRect(); };
    const titleText = textBox(text);
    const summaryText = textBox(summary);
    return {
      height: Math.round(header.getBoundingClientRect().height),
      titleTop: Math.round(titleText.top - header.getBoundingClientRect().top),
      gap: Math.round(summaryText.top - titleText.bottom),
      titleSize: getComputedStyle(text).fontSize,
      summarySize: getComputedStyle(summary).fontSize,
      textLeftAligned: Math.abs(summaryText.left - titleText.left) <= 1,
    };
  }));
}

for (const viewport of [{ name: 'desktop', width: 1280, height: 700 }, { name: 'mobile', width: 390, height: 844 }]) {
  test(`page headers place the subtitle under the title like the Gallery header (${viewport.name})`, async ({ mount }) => {
    const { page } = await mount('GalleryBar', { ...HEADERS, viewport: { width: viewport.width, height: viewport.height } });
    const [gallery, ...pages] = await measure(page);
    for (const header of pages) {
      expect(header.titleSize).toBe(gallery.titleSize);
      expect(header.summarySize).toBe(gallery.summarySize);
      expect(Math.abs(header.gap - gallery.gap), JSON.stringify({ gallery, header })).toBeLessThanOrEqual(1);
      expect(header.textLeftAligned).toBe(true);
      expect(header.height, 'same header height').toBe(gallery.height);
      expect(header.titleTop, 'same title position').toBe(gallery.titleTop);
    }
  });
}

test('desktop page headers keep Back before the title; a narrow-only Back takes no room', async ({ mount }) => {
  const { page } = await mount('GalleryBar', { ...HEADERS, viewport: { width: 1280, height: 700 } });
  const pageHeaders = page.locator('header.page-gallery-bar');
  const withBack = pageHeaders.nth(0);
  const back = withBack.getByRole('link', { name: 'Back to library' });
  await expect(back).toBeVisible();
  const backBox = await back.boundingBox();
  const titleBox = await withBack.locator('.gallery-bar__title').boundingBox();
  const summaryBox = await withBack.locator('.gallery-bar__summary').boundingBox();
  expect(backBox.x + backBox.width, 'Back ends before the title starts').toBeLessThanOrEqual(titleBox.x);
  expect(backBox.x + backBox.width, 'Back ends before the subtitle starts').toBeLessThanOrEqual(summaryBox.x);
  expect(backBox.y, 'Back overlaps the title line').toBeLessThan(titleBox.y + titleBox.height);
  // b0968c0e2: a Back that desktop hides no longer reserves a column before the title.
  const narrowOnly = pageHeaders.nth(2);
  await expect(narrowOnly.getByRole('link', { name: 'Back to Settings' })).toBeHidden();
  const plainTitleX = (await pageHeaders.nth(1).locator('.gallery-bar__title').boundingBox()).x;
  expect((await narrowOnly.locator('.gallery-bar__title').boundingBox()).x).toBe(plainTitleX);
  expect(titleBox.x, 'a visible Back moves the title right').toBeGreaterThan(plainTitleX);
});
