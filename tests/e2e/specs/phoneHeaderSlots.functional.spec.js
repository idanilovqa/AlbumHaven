import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { LIBRARY_WIDE_LOOSE_TRACKS } from '../helpers/looseTracksScenario.js';

// Owner rule: every piece of the shared GalleryBar has its own place and order and looks the same on every page.
for (const width of [360, 390, 412]) {
  test.describe(`phone header slots at ${width}px`, () => {
    test.use({ hasTouch: true, viewport: { width, height: 844 } });

    test(`FTC-PHONE-HEADER-SLOTS-001 the hamburger and main text keep one place on Home, an artist, Loose Tracks and Settings at ${width}px`, { tag: '@area:gallery-search' }, async ({
      artistPageSettingsActions,
      galleryActions,
      page,
      stepLogger,
    }) => {
      const mobileLayout = new MobileLayoutPage(page);
      const slots = {};
      await stepLogger.step('Home', async () => {
        await galleryActions.goto('/');
        await expect(mobileLayout.home).toBeVisible();
        await expect(mobileLayout.libraryButton).toBeVisible();
        slots.home = await mobileLayout.readHeaderSlots();
      });
      await stepLogger.step('An artist page', async () => {
        await galleryActions.goto('/?surface=albums&artist=Metallica');
        await expect(mobileLayout.galleryContextName).toHaveText('Metallica');
        slots.artist = await mobileLayout.readHeaderSlots();
      });
      await stepLogger.step('Loose Tracks from the drawer', async () => {
        await mobileLayout.openLooseTracksFromDrawer();
        await expect(mobileLayout.pageTitle).toHaveText('Loose Tracks');
        // The looseTracks scenario seeds real loose tracks: the slots are read on a populated page.
        await expect(mobileLayout.pageSummary).toHaveText(`${LIBRARY_WIDE_LOOSE_TRACKS.titles.length} tracks`);
        await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE_LOOSE_TRACKS);
        slots.looseTracks = await mobileLayout.readHeaderSlots();
      });
      for (const tab of ['problematic-files', 'rules']) {
        await stepLogger.step(`Settings: ${tab}`, async () => {
          await galleryActions.goto(`/?mobile_page=utilities&utility_tab=${tab}`);
          await expect(mobileLayout.settingsSectionsButton).toBeVisible();
          await expect(mobileLayout.pageTitle).not.toBeEmpty();
          slots[tab] = await mobileLayout.readHeaderSlots();
        });
      }
      await stepLogger.step('Every page puts each header piece in the same place', async () => {
        const reference = slots.artist;
        const backs = Object.values(slots).filter((entry) => entry.back);
        for (const [name, entry] of Object.entries(slots)) {
          const label = `${name}: ${JSON.stringify(entry)}`;
          expect(entry.menu, label).toEqual(reference.menu);
          expect(entry.menuIcon, label).toEqual(reference.menuIcon);
          expect(entry.baseline, label).toBe(reference.baseline);
          if (entry.back) {
            expect(entry.back, label).toEqual(backs[0].back);
            // The Back slot follows the hamburger; the main text follows the Back slot.
            expect(entry.back.x, label).toBeGreaterThanOrEqual(entry.menu.x + entry.menu.width);
            expect(entry.textX, label).toBe(backs[0].textX);
          } else {
            expect(entry.textX, label).toBe(reference.textX);
          }
        }
      });
    });
  });
}
