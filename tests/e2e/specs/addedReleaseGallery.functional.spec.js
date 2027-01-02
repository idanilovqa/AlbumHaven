import { randomUUID } from 'node:crypto';

import { expect, test } from '../support/baseFixtures.js';
import { runSetupSql } from '../helpers/legacyIgnoredRepairRule.js';

// One catalogue album of this test's own, 40 days ahead; deleting it also takes it out of the library.
const suffix = randomUUID().replaceAll('-', '').slice(0, 10);
const release = { artist: `Newcomer ${suffix}`, title: `Wanted ${suffix}` };

test.describe('albums added from the release catalogue', () => {
  test.beforeEach(async () => {
    await runSetupSql(`insert into integration.release_catalog
        (identity_key, artist, title, release_date, date_precision, release_type, genre, track_count, length_seconds)
      values ('${release.artist.toLowerCase()}|${release.title.toLowerCase()}', '${release.artist}', '${release.title}',
        current_date + 40, 'day', 'Album', 'Prog', 9, 2700)`);
  });
  test.afterEach(async () => {
    await runSetupSql(`delete from integration.release_catalog where artist = '${release.artist}'`);
  });

  test('FTC-RELEASES-001 an album added on Home is a gallery album until it is removed from its card', { tag: '@area:gallery-search' }, async ({
    galleryActions, page, searchToolbarActions, stepLogger, trackModalActions,
  }) => {
    const cards = galleryActions.galleryPage.albumCard;
    const card = page.locator('#artist-groups .album-card', { hasText: release.title });
    const homeCard = page.locator('.home-release-card', { hasText: release.title });
    const menu = page.locator('#home-release-context-menu');
    const treeArtist = page.locator(`[data-sidebar-artist="${release.artist}"]`).first();
    const details = trackModalActions.trackModal;

    await stepLogger.step('Home: right-click the upcoming release and add it to the library', async () => {
      await page.goto('/');
      await page.getByRole('tab', { name: 'Upcoming releases' }).click();
      await homeCard.click({ button: 'right' });
      await menu.getByText('Add to Library', { exact: true }).click();
      await expect(page.getByText('Added to your library.')).toBeVisible();
      // Owner (2026-12-29): on Home the date header says when; only the library's card counts down.
      await expect(homeCard.locator('.release-countdown')).toHaveCount(0);
    });

    await stepLogger.step('Search finds its card, with the artist, tracks and countdown, and no warning or Play', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(release.title, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(release.title);
      await expect(card).toHaveCount(1);
      await expect(card).toContainText(release.artist);
      await expect(card).toContainText('9 tracks');
      await expect(card.locator('.release-countdown')).toBeVisible();
      await expect(card).not.toContainText('Album not found');
      await expect(card.getByRole('button', { name: /^Play/ })).toHaveCount(0);
      await expect(treeArtist).toBeVisible();
    });

    await stepLogger.step('A click opens the release in Album Details with nothing to play', async () => {
      await card.locator('.album-open-trigger').first().click();
      await expect(details.dialog).toBeVisible();
      await expect(details.dialog).toContainText(release.title);
      await expect(details.dialog.getByRole('button', { name: /^Play/ })).toHaveCount(0);
      await details.closeButton.click();
      await expect(details.dialog).toBeHidden();
    });

    await stepLogger.step('Its menu offers Remove from Library alone, and the card and its artist leave the page', async () => {
      await card.click({ button: 'right' });
      await expect(menu).toBeVisible();
      await expect(menu.locator('button:visible')).toHaveText(['Remove from Library']);
      await expect(cards.contextMenu).toBeHidden();
      await menu.locator('button:visible').click();
      await expect(page.getByText('Removed from your library.')).toBeVisible();
      await expect(card).toHaveCount(0);
      await expect(treeArtist).toHaveCount(0);
    });
  });
});
