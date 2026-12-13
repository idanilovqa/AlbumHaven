import { expect, test } from '../support/baseFixtures.js';
import { GallerySplitAlbums } from '../poms/gallerySplitAlbums.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import { OwnedLibraryRootActions } from '../actions/ownedLibraryRootActions.js';
import { writeOwnedSourceAlbum } from '../helpers/librarySourceAlbums.js';

// Owner (ID-012, INT-015): a split release (two main artists, each with their own tracks) belongs to each
// artist's own discography, not Featured On. Album Types then shows a three-position "Split albums" switch,
// only for a discography that has one: every click moves Show -> Separate -> Hide -> Show, the middle position
// has its own themed colour, Hide looks disabled and removes the split album from the gallery.
const ALPHA = 'Split Switch Alpha';
const BETA = 'Split Switch Beta';
const ALBUM = 'Split Switch Release';

test('FTC-SPLIT-ALBUMS-001 a split release sits in both main discographies and the Split albums switch cycles Show Separate Hide', {
  tag: '@area:gallery-search',
}, async ({
  page, appBarActions, galleryActions, settingsModalAppBarActions, stepLogger, utilityIntegrationsActions, utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  const split = new GallerySplitAlbums(page);
  const roots = new OwnedLibraryRootActions({ settings: new SettingsIntegrations(page), appBarActions, galleryActions,
    settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions });
  try {
    await stepLogger.step('Add a New Arrivals folder holding one split release', async () => {
      await roots.addRoots([{ category: 'new_arrivals', folder: 'Split albums switch', write: ownedRoot => writeOwnedSourceAlbum(ownedRoot, {
        artist: `${ALPHA} / ${BETA}`, folder: `${ALPHA} and ${BETA}`, album: ALBUM,
        tracks: [{ artist: ALPHA, title: 'Alpha Side' }, { artist: BETA, title: 'Beta Side' }],
      }) }]);
    });

    await stepLogger.step('Both artists show the release in their own discography, not Featured On', async () => {
      for (const artist of [ALPHA, BETA]) {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
        await galleryActions.waitForAlbumVisible(ALBUM, { timeout: 60000 });
        await expect(split.card(ALBUM)).toHaveCount(1);
        await expect(split.sectionTitles.filter({ hasText: /^Featured On$/iu })).toHaveCount(0);
      }
    });

    await stepLogger.step('Every click moves the switch to its next position', async () => {
      await split.albumTypesTrigger.click();
      await expect(split.splitSwitch).toBeVisible();
      await expect(split.splitLabel).toHaveText('Show Split Albums');
      await expect(split.splitSwitch).toHaveAttribute('aria-valuenow', '2');
      const show = await split.readSwitchLook();
      await split.splitSwitch.click();
      await expect(split.splitLabel).toHaveText('Separate Split Albums');
      await expect(split.splitSwitch).toHaveAttribute('aria-valuenow', '1');
      await expect(split.card(ALBUM)).toHaveCount(1);
      const separate = await split.readSwitchLook();
      expect(separate.track, 'the middle position has its own themed colour').not.toBe(show.track);
      await split.splitSwitch.click();
      await expect(split.splitLabel).toHaveText('Hide Split Albums');
      await expect(split.splitSwitch).toHaveAttribute('aria-valuenow', '0');
      const hide = await split.readSwitchLook();
      expect(hide.track, 'Hide is neither the Show nor the middle colour').not.toBe(show.track);
      expect(hide.track, 'Hide is neither the Show nor the middle colour').not.toBe(separate.track);
      expect(hide.label, 'Hide looks disabled').not.toBe(show.label);
      await expect(split.card(ALBUM), 'Hide removes the split release').toHaveCount(0);
      await split.splitSwitch.click();
      await expect(split.splitLabel).toHaveText('Show Split Albums');
      await expect(split.card(ALBUM)).toHaveCount(1);
      await split.albumTypesTrigger.click();
      await expect(split.albumTypesMenu).toBeHidden();
    });

    await stepLogger.step('A discography without a split release has no Split albums switch', async () => {
      await galleryActions.goto('/?surface=albums&artist=Neal%20Morse');
      await galleryActions.waitForGalleryReady();
      await split.albumTypesTrigger.click();
      await expect(split.albumTypesMenu).toBeVisible();
      await expect(split.splitSwitch).toBeHidden();
      await split.albumTypesTrigger.click();
    });
  } finally {
    await roots.restore();
  }
});
