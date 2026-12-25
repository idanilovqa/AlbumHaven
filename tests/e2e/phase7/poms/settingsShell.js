import { expect } from '@playwright/test';

export class SettingsShell {
  constructor(page) {
    this.page = page;
    this.navigation = page.getByRole('complementary', { name: 'Settings navigation' });
    this.items = this.navigation.getByRole('navigation').locator('a, button');
    this.users = this.navigation.getByRole('link', { name: 'Users', exact: true });
    this.server = this.navigation.getByRole('link', { name: 'Server', exact: true });
    this.myAccount = this.navigation.getByRole('link', { name: 'My account', exact: true });
    this.signOut = this.navigation.getByRole('button', { name: 'Sign Out', exact: true });
    this.library = page.getByRole('link', { name: 'Back to library', exact: true });
    this.cancel = page.getByRole('link', { name: 'Cancel', exact: true });
    this.changePassword = page.getByRole('button', { name: 'Change password', exact: true });
    this.alert = page.getByRole('alert');
    this.passwordChanged = page.getByRole('status').filter({ hasText: 'Your password was changed.' });
  }

  async expectOwnerNavigation(active) {
    await expect(this.navigation.getByRole('heading', { name: 'Admin', exact: true })).toBeVisible();
    await expect(this.items).toHaveCount(4);
    await expect(this.items.nth(0)).toHaveAccessibleName('Users');
    await expect(this.items.nth(1)).toHaveAccessibleName('Server');
    await expect(this.items.nth(2)).toHaveAccessibleName('My account');
    await expect(this.items.nth(3)).toHaveAccessibleName('Sign Out');
    const activeLink = active === 'users' ? this.users : active === 'server' ? this.server : this.myAccount;
    await expect(activeLink).toHaveAttribute('aria-current', 'page');
    for (const link of [this.users, this.server, this.myAccount]) {
      if (link !== activeLink) await expect(link).not.toHaveAttribute('aria-current', 'page');
    }
  }

  async geometry() {
    // parity-check: allow-read-only-measurement-evaluate -- observe sidebar geometry and icons without mutating the DOM
    return this.navigation.evaluate((nav) => {
      const rect = (node) => {
        const { x, y, width, height } = node.getBoundingClientRect();
        return { x, y, width, height };
      };
      return {
        bounds: rect(nav),
        heading: rect(nav.querySelector('h2')),
        logo: rect(document.querySelector('.app-bar-brand-art')),
        entries: Array.from(nav.querySelectorAll('nav a, nav button'), (entry) => ({
          text: entry.textContent.trim(),
          bounds: rect(entry),
          icons: Array.from(entry.querySelectorAll('[aria-hidden="true"]'), (icon) => icon.outerHTML),
        })),
      };
    });
  }

  async retain() {
// parity-check: allow-read-only-measurement-evaluate -- holds the document to compare its identity later; reads nothing else
    const document = await this.page.evaluateHandle(() => window.document);
    const sidebar = await this.navigation.elementHandle();
    const geometry = await this.geometry();
    return {
      assertUnchanged: async () => {
        // parity-check: allow-read-only-measurement-evaluate -- retained Document identity proves no full document navigation
        expect(await document.evaluate((original) => original === window.document)).toBe(true);
        // parity-check: allow-read-only-measurement-evaluate -- compare original sidebar node with the current shared component
        expect(await sidebar.evaluate((original) => original.isConnected && original === document.querySelector('[data-settings-nav]'))).toBe(true);
        expect(await this.geometry()).toEqual(geometry);
      },
      dispose: async () => { await document.dispose(); await sidebar.dispose(); },
    };
  }
}

export async function retainPlayingDocument(page, player) {
// parity-check: allow-read-only-measurement-evaluate -- holds the document to compare its identity later; reads nothing else
  const document = await page.evaluateHandle(() => window.document);
  const playerElement = await player.elementHandle();
  return {
    assertUnchanged: async () => {
      // parity-check: allow-read-only-measurement-evaluate -- verify navigation did not replace the playing document
      expect(await document.evaluate((original) => original === window.document)).toBe(true);
      // parity-check: allow-read-only-measurement-evaluate -- verify the same bottom player stays mounted
      expect(await playerElement.evaluate((original) => original.isConnected && original === document.querySelector('.global-player'))).toBe(true);
    },
    dispose: async () => { await document.dispose(); await playerElement.dispose(); },
  };
}
