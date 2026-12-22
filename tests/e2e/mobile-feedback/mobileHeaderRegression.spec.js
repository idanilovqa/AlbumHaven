import { test } from '../fixtures/mobileFeedbackTest.js';
import { MobileHeaderRegressionPage } from '../poms/mobileHeaderRegressionPage.js';

test('FTC-PHONE-FEEDBACK-031 Home Top tracks row lines up under the Recent tab at narrow phone widths', async ({ page, app, snapshot }) => {
  const header = new MobileHeaderRegressionPage(page);
  for (const width of [320, 390, 430]) {
    await page.setViewportSize({ width, height: 844 });
    await header.expectHomeSectionsUnderRecent();
    await snapshot(`home-sections-under-recent-${width}`);
  }
});

test('FTC-PHONE-FEEDBACK-032 Gallery sticky artist follows complete plain and wrapped label occlusion in both scroll directions', async ({ page, app, snapshot }) => {
  const header = new MobileHeaderRegressionPage(page);
  await page.setViewportSize({ width: 320, height: 844 });
  await header.libraryButton.click();
  await header.allArtists.click();
  await header.selectView('cards');
  await header.selectColumns(2);
  // Independent deterministic fixture ordering, never the current header as an oracle.
  await header.expectLabelBoundary('Northlight', 'Mira Vale', false, snapshot);
  await header.expectLabelBoundary('Northlight & The Lumen Trio', 'Northlight & Orion Field', true, snapshot);
});
