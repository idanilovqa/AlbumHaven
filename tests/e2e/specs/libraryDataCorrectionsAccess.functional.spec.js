import { expect, test } from '../support/baseFixtures.js';
import { enrollMember } from '../actions/memberEnrollmentActions.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { LibrarySettings } from '../poms/librarySettings.js';
import { ROLE_PROFILES } from '../phase7/actions/capabilityProfiles.js';

// WRITE-IN-TAGS / CORR-01 (owner, 11-24..11-29): Library Data Corrections is the owner's setting. A member, even
// an Admin or a Musician, is never offered it and cannot read the library settings behind it; the owner's
// choice is unchanged. Its own case, so the member accounts never touch the corrections case's state.
test.use({ authenticateFreshBrowserSession: false, viewport: { width: 1440, height: 960 } });

const MEMBERS = ['Musician', 'Admin'].map((name) => ROLE_PROFILES.find((profile) => profile.name === name));

test('FTC-LIBRARY-CORRECTIONS-002 members are never offered Library Data Corrections and cannot read the library settings', { tag: '@area:tag-edit' }, async ({
  page, freshBrowserSession, galleryActions, librarySettingsActions, settingsModalAppBarActions, stepLogger,
}) => {
  test.setTimeout(300000);
  await galleryActions.goto('/');
  await galleryActions.waitForGalleryReady();
  await settingsModalAppBarActions.openSettings();
  await librarySettingsActions.open();
  const ownerChoice = (await librarySettingsActions.readDataCorrections()).options;
  await settingsModalAppBarActions.closeSettings();

  for (const profile of MEMBERS) {
    await stepLogger.step(`A ${profile.name} is offered no Library settings and is refused them`, async () => {
      const member = await enrollMember(page, freshBrowserSession, profile);
      await member.galleryActions.goto('/');
      await member.galleryActions.waitForGalleryReady();
      await member.settingsModalAppBarActions.openSettings();
      const settings = new LibrarySettings(member.page);
      await expect(settings.libraryIntegration).toHaveCount(0);
      await expect(settings.dataCorrectionsSection).toHaveCount(0);
      await member.settingsModalAppBarActions.closeSettings();
      const response = await authenticatedPageGet(member.page, '/library-settings');
      expect(response.status(), `${profile.name} read the library settings`).toBe(403);
    });
  }

  await stepLogger.step("The owner's choice is unchanged", async () => {
    // Enrolling left the owner's page in Users & access.
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await librarySettingsActions.open();
    expect((await librarySettingsActions.readDataCorrections()).options).toEqual(ownerChoice);
    await settingsModalAppBarActions.closeSettings();
  });
});
