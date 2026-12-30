import { expect } from '@playwright/test';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';

export class SettingsIntegrations {
  constructor(page) {
    this.page = page;
    this.detail = page.locator('#utility-problematic-detail');
    this.picker = page.getByRole('dialog', { name: 'Choose library folder', exact: true });
    this.pickerPath = this.picker.locator('#app-form-content > p');
    this.guide = page.getByRole('dialog', { name: 'Foobar2000 setup instructions', exact: true });
    this.watcherWarning = page.locator('#toast-layer .system-warning-notification').filter({ hasText: 'Library watcher needs attention' });
    this.dismissWatcherWarning = this.watcherWarning.getByRole('button', { name: 'Dismiss', exact: true });
    // The page's actions live in the Settings dialog's always-visible footer, shared with Appearance.
    this.footer = page.locator('#utility-modal-footer');
    this.save = this.footer.getByRole('button', { name: 'Save', exact: true });
    this.error = this.detail.locator('[data-on-page-alert="error"]');
    this.search = page.locator('#utility-problematic-search');
    this.visibleNavigation = page.locator('[data-utility-integration-key]:visible');
    this.searchEmpty = page.locator('[data-integration-search-empty]');
    this.playbackStatistics = this.detail.getByRole('heading', { name: 'Playback statistics', exact: true });
    this.importButton = this.detail.getByRole('button', { name: 'Import', exact: true });
    this.playlistImport = page.getByRole('dialog', { name: 'Import playlist', exact: true });
    this.playlistImportNotFound = this.playlistImport.locator('summary');
    this.foobarDatabase = this.detail.getByRole('textbox', { name: 'Database', exact: true });
    this.foobarStatistics = this.detail.getByRole('textbox', { name: 'Playback statistics', exact: true });
    this.instructions = this.detail.getByRole('button', { name: 'Setup instructions' });
    this.guideFiles = this.guide.getByRole('listitem').getByRole('button');
    this.guideClose = this.guide.getByRole('button', { name: 'Close', exact: true });
    this.mobileSubsectionButton = page.locator('#mobile-settings-section-button');
    this.mobileSubsectionMenu = page.getByRole('group', { name: 'Settings subsections', exact: true });
  }
  navigation(label) { return this.page.locator('[data-utility-integration-key]').filter({ hasText: new RegExp(`^${label}$`, 'u') }); }
  async openNavigationSection(label) {
    // A phone shows the button a moment after the page opens; asked too early, its hidden list would be clicked.
    await expect(this.mobileSubsectionButton.or(this.navigation(label)).filter({ visible: true }).first()).toBeVisible();
    if (await this.mobileSubsectionButton.isVisible()) {
      await this.mobileSubsectionButton.click();
      await expect(this.mobileSubsectionMenu).toBeVisible();
      await this.mobileSubsectionMenu.getByRole('button', { name: label, exact: true }).click();
      await expect(this.mobileSubsectionMenu).toBeHidden();
    } else {
      await this.navigation(label).click();
    }
  }
  async choosePlaylist(name, text) {
    const chooser = this.page.waitForEvent('filechooser');
    await this.importButton.click();
    await (await chooser).setFiles({ name, mimeType: 'audio/x-mpegurl', buffer: Buffer.from(text) });
  }
  async isRetainedField(handle) {
    // parity-check: allow-read-only-measurement-evaluate -- search must retain the actual unsaved input, not mount a lookalike
    return handle.evaluate(node => node.isConnected);
  }
  section(title) { return this.detail.locator('.library-settings-section').filter({ has: this.page.getByRole('heading', { name: title, exact: true }) }); }
  roots(title) { return this.section(title).getByRole('textbox'); }
  async rootValues(title) {
    const roots = this.roots(title);
    const values = [];
    for (let index = 0; index < await roots.count(); index += 1) {
      values.push(await roots.nth(index).inputValue());
    }
    return values;
  }
  policyTrigger(label) { return this.detail.getByRole('button', { name: label, exact: true }); }
  policyMenu(label) { return this.page.getByRole('menu', { name: label, exact: true }); }
  async setMovePolicyEnabled(label, enabled) {
    const toggle = this.detail.getByRole('switch', { name: label === 'Library destination' ? 'Auto Move rated albums to Main library' : 'Move New Arrivals to Hoard', exact: true });
    const expected = enabled ? 'true' : 'false';
    if (await toggle.getAttribute('aria-checked') !== expected) await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', expected);
  }
  async enableMovePolicy(label) {
    await this.setMovePolicyEnabled(label, true);
    await expect(this.policyMenu(label)).toHaveCount(0);
  }
  async choosePolicy(label, value) {
    const trigger = this.policyTrigger(label);
    await this.enableMovePolicy(label);
    await expect(this.policyMenu(label)).toHaveCount(0);
    await trigger.click();
    const menu = this.policyMenu(label);
    await expect(menu).toBeVisible();
    await expect(menu).toHaveClass(/gallery-anchored-menu/u);
    const triggerBox = await trigger.boundingBox();
    const menuBox = await menu.boundingBox();
    expect(triggerBox).not.toBeNull();
    expect(menuBox).not.toBeNull();
    expect(menuBox.width).toBeGreaterThanOrEqual(triggerBox.width - 1);
    expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(this.page.viewportSize().width);
    // parity-check: allow-read-only-measurement-evaluate -- read whether any rendered choice text is clipped
    const clipped = await menu.getByRole('menuitemradio').evaluateAll((rows) => rows
      .filter((row) => [row, ...row.querySelectorAll('*')].some((node) => node.clientWidth > 0 && node.scrollWidth > node.clientWidth + 1))
      .map((row) => row.textContent.trim()));
    expect(clipped).toEqual([]);
    if (label === 'Library destination') {
      await expect(menu.getByRole('menuitemradio', { name: /Choose a Main Library root/u })).toHaveCount(0);
    }
    await menu.getByRole('menuitemradio', { name: value, exact: true }).click();
    await expect(menu).toBeHidden();
    await expect(trigger).toBeFocused();
    await expect(trigger).toContainText(value);
  }
  async add(title) { await this.section(title).getByRole('button', { name: 'Add path', exact: true }).click(); }
  async removeLast(title) { await this.section(title).getByRole('button', { name: new RegExp(`^Remove ${title} path `, 'u') }).last().click(); }
  async chooseLast(title, folder, cancel = false) {
    await this.section(title).getByRole('button', { name: new RegExp(`^Choose ${title} folder `, 'u') }).last().click();
    await expect(this.picker).toBeVisible();
    await this.picker.getByRole('button', { name: 'settings-root-picker-fixture', exact: true }).click();
    await this.picker.getByRole('button', { name: folder, exact: true }).click();
    const escapedFolder = folder.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
    await expect(this.pickerPath).toHaveText(new RegExp(`[\\\\/]${escapedFolder}$`, 'u'));
    await this.picker.getByRole('button', { name: cancel ? 'Cancel' : 'Choose folder', exact: true }).click();
    await expect(this.picker).toBeHidden();
    if (!cancel) await expect(this.roots(title).last()).toHaveValue(new RegExp(`[\\\\/]${escapedFolder}$`, 'u'));
  }
  /** The app-owned folder the picker opens on, read from the picker's own path line. */
  async readPickerBase(title) {
    await this.section(title).getByRole('button', { name: new RegExp(`^Choose ${title} folder `, 'u') }).last().click();
    await expect(this.picker).toBeVisible();
    await this.picker.getByRole('button', { name: 'settings-root-picker-fixture', exact: true }).click();
    await expect(this.pickerPath).toHaveText(/[\\/]settings-root-picker-fixture$/u);
    const base = String(await this.pickerPath.textContent()).trim();
    await this.picker.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(this.picker).toBeHidden();
    return base;
  }
  async acknowledgeUnavailableRootWarning() {
    await expect(this.watcherWarning).toBeVisible();
    await this.dismissWatcherWarning.click();
    await expect(this.watcherWarning).toBeHidden();
  }
  async readWatcherWarningPlacement() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the real alert and Save hit targets without changing application state
    return this.watcherWarning.evaluate(warning => {
      const save = document.querySelector('[data-save-library-settings="1"]');
      const dismiss = warning.querySelector('[data-watcher-dismiss="1"]');
      const alertBox = warning.getBoundingClientRect(), saveBox = save.getBoundingClientRect();
      const ownsCenter = node => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
      };
      return {
        separate: alertBox.right <= saveBox.left || alertBox.left >= saveBox.right
          || alertBox.bottom <= saveBox.top || alertBox.top >= saveBox.bottom,
        insideViewport: alertBox.left >= 0 && alertBox.top >= 0 && alertBox.right <= innerWidth && alertBox.bottom <= innerHeight,
        saveOwnsHit: ownsCenter(save), dismissOwnsHit: ownsCenter(dismiss),
      };
    });
  }
  async saveResult() {
    const [response] = await Promise.all([
      this.page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/library-settings'),
      this.save.click(),
    ]);
    return { status: response.status(), payload: await response.json() };
  }
  async readSettings() {
    const response = await authenticatedPageGet(this.page, '/library-settings');
    expect(response.ok()).toBe(true);
    return (await response.json()).settings;
  }
  async guideGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the real reading modal and its sole content scroller
    return this.guide.evaluate(dialog => {
      const box = dialog.getBoundingClientRect();
      const scrolls = Array.from(dialog.querySelectorAll('*')).filter(node => {
        const style = getComputedStyle(node);
        return /auto|scroll/u.test(style.overflowY) && node.scrollHeight > node.clientHeight;
      });
      return { left: box.left, right: box.right, top: box.top, bottom: box.bottom, width: innerWidth, height: innerHeight, scrolls: scrolls.length };
    });
  }
}
