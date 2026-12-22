import { test, expect } from '../fixtures/mobileFeedbackTest.js';
import { MobileHeaderPage } from '../poms/mobileHeaderPage.js';

for (const palette of ['black', 'parchment-pine']) {
  test(`FTC-PHONE-FEEDBACK-030 mobile Home tabs and long Gallery headers use compact aligned rows in ${palette}`, async ({ page, app, snapshot }) => {
    const header = new MobileHeaderPage(page);
    await header.usePalette(palette);
    await header.expectHomeTabsTogether();
    await snapshot(`90-compact-home-header-${palette}`);
    await header.browseArtist('Northlight & The Lumen Trio');
    await expect(header.galleryContextName).toContainText('Northlight & The Lumen Trio');
    for (const width of [390, 320, 430]) {
      await page.setViewportSize({ width, height: 844 });
      await header.expectCompactGalleryRows();
    }
    await page.setViewportSize({ width: 390, height: 844 });
    const long = await header.expectCompactGalleryRows();
    expect(long.controlsBelow || long.nameWraps, "the long name needs the buttons' room").toBe(true);
    await snapshot(`91-compact-long-gallery-header-${palette}`);
    // A name that fits keeps the buttons at the top of the header.
    await header.browseArtist('Echo Harbor');
    await expect(header.galleryContextName).toHaveText('Echo Harbor');
    expect(await header.expectCompactGalleryRows(), 'a short name keeps the buttons on the title line')
      .toEqual({ controlsBelow: false, nameWraps: false });
  });
}
