import { expect, test } from '../support/baseFixtures.js';
import { LibraryHomeFromSettings } from '../poms/libraryHomeFromSettings.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

// The window loses and regains focus while the page stays visible (another window or a system overlay).
async function refocusWindowWithoutHiding(page) {
  const other = await page.context().newPage();
  try {
    await other.bringToFront();
  } finally {
    await page.bringToFront();
    await other.close();
  }
}

const PAGES = [
  { section: 'users', title: 'Users & access', next: 'server' },
  { section: 'server', title: 'Server', next: 'account' },
  { section: 'account', title: 'Password', next: 'users' },
];

test.describe('in-library Settings navigation', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-SETTINGS-NAV-001 one tap after app refocus opens Settings navigation on every Admin and account page', { tag: '@area:settings' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const settings = new LibraryHomeFromSettings(page);
    const mobileLayout = new MobileLayoutPage(page);

    await stepLogger.step('Open the Admin Panel inside the library page', async () => {
      await galleryActions.goto('/?surface=albums');
      await mobileLayout.settingsButton.click();
      await mobileLayout.adminLink.click();
      await expect(settings.settingsHost).toBeVisible();
      await expect(settings.pageTitle).toHaveText('Users & access');
    });

    for (const { section, title, next } of PAGES) {
      await stepLogger.step(`${title}: one tap after refocus opens a usable menu`, async () => {
        await expect(settings.pageTitle).toHaveText(title);
        await expect(settings.nav).toBeHidden();
        await refocusWindowWithoutHiding(page);
        expect(await settings.readVisibilityState()).toBe('visible');

        await settings.navToggle.tap();
        await expect(settings.nav).toBeVisible();
        await expect(settings.navToggle).toHaveAttribute('aria-expanded', 'true');
        await expect(settings.navBackButton).toBeFocused();
        await expect(settings.navSection(section)).toHaveAttribute('aria-current', 'page');

        await settings.navSection(next).tap();
        await expect(settings.nav).toBeHidden();
        await expect(settings.pageTitle).toHaveText(PAGES.find(entry => entry.section === next).title);
        await expect(settings.navSection(next)).toHaveAttribute('aria-current', 'page');
      });
    }
  });
});
