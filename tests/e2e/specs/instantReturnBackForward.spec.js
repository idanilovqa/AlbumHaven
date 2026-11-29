// Back and Forward to the library in an ordinary browser (IAR-W27): the page loads again and then
// returns to the place it was left at, also offline from the kept copy; after signing out none of
// it is shown. The case signs in on its own session, so signing out never touches another test's.
import { expect, test } from '../support/baseFixtures.js';
import { authenticateProductionContext } from '../support/performanceAuthentication.js';
import { primeCopy, visibleAlbumNames } from '../helpers/instantReturnHelpers.js';

test.use({ reuseAuthentication: false, serviceWorkers: 'allow' });

// How many Back steps lead from the current history entry to the last library entry before it.
async function backStepsToLibrary(page) {
  // parity-check: allow-read-only-measurement-evaluate: reads the tab's history entries without moving through them.
  return page.evaluate(() => {
    const entries = navigation.entries();
    const current = navigation.currentEntry.index;
    for (let index = current - 1; index >= 0; index -= 1) {
      const url = new URL(entries[index].url);
      if (url.pathname === '/' && url.searchParams.get('surface') === 'albums') return current - index;
    }
    return 0;
  });
}

test('FTC-IAR-W27 Back or Forward to the library loads the page again and then shows the same view, scroll position and open album in the browser, also offline from the kept copy, and after signing out none of that place or library is shown', {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions, trackModalActions }) => {
  test.setTimeout(4 * 60 * 1000);
  const { galleryPage } = galleryActions;
  const { trackModal } = trackModalActions;
  const signInForm = page.getByRole('form', { name: 'Album Haven sign in' });
  let loads = 0;
  page.on('load', () => { loads += 1; });

  // The place as the listener sees it: the view's name, the album at the top and where its card
  // starts in the window, and the album open over it.
  const readPlace = async () => {
    const [top] = await visibleAlbumNames(galleryPage);
    const box = await galleryPage.albumCard.cardByAlbumName(top).first().boundingBox();
    return {
      view: String(await galleryPage.galleryContextName.textContent() || '').trim(),
      top,
      topCardY: Math.round(box.y),
    };
  };
  const expectReturnedTo = async (place, album) => {
    await galleryActions.waitForGalleryReady();
    await expect(trackModal.dialog).toBeVisible();
    await expect(trackModal.title).toContainText(album);
    await expect(trackModal.trackRows.first()).toBeVisible();
    await expect.poll(async () => (await visibleAlbumNames(galleryPage))[0], { timeout: 15_000 }).toBe(place.top);
    const returned = await readPlace();
    expect(returned.view, 'the same view').toBe(place.view);
    expect(Math.abs(returned.topCardY - place.topCardY), 'the top album where it was, not clipped').toBeLessThanOrEqual(2);
  };

  await authenticateProductionContext(page);
  await primeCopy(page, galleryActions);

  // A place deep in the library, with an album open.
  const { clientHeight, maxScrollTop } = await galleryActions.readGalleryScrollState();
  const below = Math.min(3 * clientHeight, maxScrollTop - clientHeight);
  expect(below, 'the library reaches well below the first screen').toBeGreaterThan(clientHeight);
  await galleryActions.scrollGalleryBy(below);
  await expect.poll(() => galleryActions.readGalleryScrollTop()).toBeGreaterThanOrEqual(below - 1);
  const place = await readPlace();
  await galleryActions.clickAlbumDetailsByAlbumName(place.top);
  await trackModalActions.waitForLoadedSummary();
  const album = place.top;

  // Online: away to another page, then Back loads the library again and returns to the place.
  await page.goto('/account');
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
  let loadsBefore = loads;
  await page.goBack({ waitUntil: 'domcontentloaded' });
  await expectReturnedTo(place, album);
  expect(loads, 'Back loads the page again').toBeGreaterThan(loadsBefore);
  await expect(galleryPage.appCopyOfflineNotice).toBeHidden();

  // Forward, then Back offline: the kept copy returns to the same place.
  await page.goForward({ waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
  await context.setOffline(true);
  loadsBefore = loads;
  await page.goBack({ waitUntil: 'domcontentloaded' });
  await expectReturnedTo(place, album);
  expect(loads, 'Back offline loads the kept page again').toBeGreaterThan(loadsBefore);
  await expect(galleryPage.appCopyMarker).toHaveAttribute('content', 'cache');
  await expect(galleryPage.appCopyOfflineNotice).toBeVisible();
  await context.setOffline(false);

  // Forward to the account page and sign out: Back to the library shows the sign-in page, nothing else.
  await page.goForward({ waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(signInForm).toBeVisible();
  const steps = await backStepsToLibrary(page);
  expect(steps, 'the library is still in this tab\'s history').toBeGreaterThan(0);
  for (let step = 0; step < steps; step += 1) await page.goBack({ waitUntil: 'domcontentloaded' });
  await expect(signInForm).toBeVisible();
  await expect(galleryPage.albumCard.visibleTitles).toHaveCount(0);
  await expect(trackModal.dialog).toHaveCount(0);
});
