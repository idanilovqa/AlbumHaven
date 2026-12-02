import { test, expect } from '../fixtures/mobileFeedbackTest.js';
import { MobileTouchFeedbackPage } from '../poms/mobileTouchFeedbackPage.js';

// After an Android update the new app loads the page Update was pressed on from its address alone:
// cookies and local storage remain, but none of the old page's history or session storage.
test('Album Details opened at phone width is open again for the same album on a fresh load of its address', async ({ page, context, app }) => {
  await app.search('Sixteen Horizons');
  await app.openAlbumBody('Sixteen Horizons');
  await expect(app.albumRows).toHaveCount(16);
  await expect(app.pageTitle).toHaveText('Sixteen Horizons');
  const kept = new URL(page.url());
  expect(kept.searchParams.get('mobile_page')).toBe('album');
  const album = kept.searchParams.get('mobile_album');
  expect(album).toBeTruthy();

  await page.close();
  const fresh = await context.newPage();
  await fresh.goto(kept.toString());
  const reopened = new MobileTouchFeedbackPage(fresh);
  await expect(reopened.albumPage).toBeVisible();
  await expect(reopened.pageTitle).toHaveText('Sixteen Horizons');
  await expect(reopened.trackTable).toBeVisible();
  await expect(reopened.albumRows).toHaveCount(16);
  const address = new URL(fresh.url());
  expect(address.searchParams.get('mobile_page')).toBe('album');
  expect(address.searchParams.get('mobile_album')).toBe(album);
});
