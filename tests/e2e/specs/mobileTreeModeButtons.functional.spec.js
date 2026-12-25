import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

// Owner rule: the drawer's mode buttons only switch which tree is shown; the gallery loads only when an item is
// chosen from the tree.
const LOADS = new Set(['/view-data', '/library/loose-tracks']);

test.describe('phone navigation tree mode buttons', () => {
  test.use({ hasTouch: true, viewport: { width: 375, height: 812 } });

  test('FTC-MOBILE-TREE-MODE-001 mode buttons switch the tree without loading; choosing an artist loads the gallery once', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const rail = mobileLayout.artistRail;
    const loads = [];
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (LOADS.has(url.pathname)) loads.push(`${url.pathname}${url.search}`);
    });
    let cardsBefore = [];
    let galleryMutations;

    // The gallery mutation count starts at the end of the first step and is read in each mode step.
    try {
      await stepLogger.step('Open an artist gallery and the library drawer', async () => {
        await galleryActions.goto('/?surface=albums&artist=Metallica');
        await galleryActions.waitForGalleryReady();
        await expect(mobileLayout.galleryContextName).toHaveText('Metallica');
        cardsBefore = await mobileLayout.readGalleryCardKeys();
        expect(cardsBefore.length).toBeGreaterThan(0);
        await mobileLayout.libraryButton.click();
        await expect(rail).toHaveAttribute('aria-hidden', 'false');
        // Count gallery DOM changes while the mode buttons are used.
        galleryMutations = await mobileLayout.startGalleryMutationCount();
        loads.length = 0;
      });

      for (const [mode, shownTree, hiddenTree] of [
        ['collections', mobileLayout.collectionsTree, mobileLayout.artistsTree],
        ['artists', mobileLayout.artistsTree, mobileLayout.collectionsTree],
      ]) {
        await stepLogger.step(`The ${mode} mode button only switches the shown tree`, async () => {
          await mobileLayout.navigationModeButton(mode).click();
          // The kept follow-on side panel (#159 merge, 6de0470d4) shows one tree element named by data-navigation-tree.
          await expect(mobileLayout.artistList).toHaveAttribute('data-navigation-tree', mode === 'collections' ? 'custom-collections' : mode);
          await expect(mobileLayout.navigationModeButton(mode)).toHaveAttribute('aria-pressed', 'true');
          await expect(shownTree).toBeVisible();
          await expect(hiddenTree).toBeHidden();
          await expect(rail).toHaveAttribute('aria-hidden', 'false');
          await expect(mobileLayout.nonAlbumPage).toBeHidden();
          // A mode button that started a gallery load would hold the gallery not-ready until it finishes.
          await galleryActions.waitForGalleryReady();
          expect(loads, 'a mode button never loads a gallery or Loose Tracks').toEqual([]);
          expect(await mobileLayout.readGalleryMutationCount(galleryMutations)).toBe(0);
          expect(await mobileLayout.readGalleryCardKeys()).toEqual(cardsBefore);
          await expect(mobileLayout.galleryContextName).toHaveText('Metallica');
        });
      }
    } finally {
      await mobileLayout.stopGalleryMutationCount(galleryMutations);
    }

    await stepLogger.step('Choosing an artist from the tree loads its gallery exactly once', async () => {
      const target = mobileLayout.railArtistNamed('Mastodon').first();
      await target.scrollIntoViewIfNeeded();
      await target.click();
      await expect(mobileLayout.galleryContextName).toHaveText('Mastodon');
      await galleryActions.waitForGalleryReady();
      await expect(mobileLayout.galleryTracklistOpeners.first()).toBeVisible();
      const galleryLoads = loads.filter((entry) => entry.startsWith('/view-data') && new URLSearchParams(entry.split('?')[1]).get('artist') === 'Mastodon');
      expect(galleryLoads, JSON.stringify(loads)).toHaveLength(1);
      expect(loads.filter((entry) => entry.startsWith('/library/loose-tracks?') && !entry.includes('artist='))).toEqual([]);
    });
  });
});
