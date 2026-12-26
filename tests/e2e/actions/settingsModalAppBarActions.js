import { expect } from '../helpers/clockExpect.js';

export class SettingsModalAppBarActions {
  constructor(settingsModalAppBar) {
    this.settingsModalAppBar = settingsModalAppBar;
  }

  async prepareToOpenSettings() {
    await this.settingsModalAppBar.settingsButton.click({ trial: true });
  }

  async openSettings() {
    await this.openAccountMenu();
    await this.settingsModalAppBar.settingsMenuItem.click();
    await this.waitForOpen();
  }

  async openAccountMenu() {
    await this.settingsModalAppBar.settingsButton.click();
    await expect(this.settingsModalAppBar.accountMenu).toBeVisible();
  }

  async openAdminPanel() {
    await this.openAccountMenu();
    await this.settingsModalAppBar.adminPanelMenuItem.click();
  }

  async signOut() {
    await this.openAccountMenu();
    await this.settingsModalAppBar.signOutMenuItem.click();
  }

  async pressSpaceOnFocusedSettingsOpener(options = {}) {
    await this.waitForClosed(options);
    await this.settingsModalAppBar.settingsButton.focus();
    await expect(this.settingsModalAppBar.settingsButton).toBeFocused();
    await this.settingsModalAppBar.settingsButton.press('Space');
    await expect(this.settingsModalAppBar.accountMenu).toBeVisible();
    await expect(this.settingsModalAppBar.settingsMenuItem).toBeFocused();
    await this.settingsModalAppBar.settingsMenuItem.press('Space');
    await this.waitForOpen(options);
    await expect(this.settingsModalAppBar.accountMenu).toBeHidden();
    await options.afterSpace?.();
  }

  async closeSettings(options = {}) {
    await this.settingsModalAppBar.closeButton.click({ timeout: options.timeout || 30000 });
    await this.waitForClosed(options);
  }

  async pressSpaceOnFocusedSettingsClose(options = {}) {
    await this.waitForOpen(options);
    await this.settingsModalAppBar.closeButton.focus();
    await expect(this.settingsModalAppBar.closeButton).toBeFocused();
    await this.settingsModalAppBar.closeButton.press('Space');
    await this.waitForClosed(options);
    await options.afterSpace?.();
  }

  async waitForOpen(options = {}) {
    await this.settingsModalAppBar.waitForPageCondition((selectors) => {
      const isVisible = (element) => Boolean(element && (
        element.offsetWidth
        || element.offsetHeight
        || element.getClientRects().length
      ));
      return isVisible(document.querySelector(selectors.modal))
        && isVisible(document.querySelector(selectors.dialog))
        && isVisible(document.querySelector(selectors.tabs))
        && isVisible(document.querySelector(selectors.body))
        // The body paints hidden (visibility only) until the tab's render clears this.
        && !document.querySelector(selectors.modal).hasAttribute('data-utility-tab-pending');
    }, { timeout: options.timeout || 60000 }, {
      modal: this.settingsModalAppBar.modalSelector,
      dialog: '#utility-modal [role="dialog"][aria-label="Settings"]',
      tabs: '#utility-modal [role="tablist"][aria-label="Settings sections"]',
      body: this.settingsModalAppBar.modalBodySelector,
    });
  }

  async waitForClosed(options = {}) {
    await this.settingsModalAppBar.waitForHidden(this.settingsModalAppBar.modal, { timeout: options.timeout || 60000 });
  }
}
