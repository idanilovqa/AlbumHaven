import path from 'node:path';

import { expect } from '@playwright/test';

import { SettingsIntegrations } from '../poms/settingsIntegrations.js';

const CATEGORIES = Object.freeze({
  'Main Library': 'main_library_roots',
  Hoard: 'hoarding_library_roots',
  'New Arrivals': 'new_arrivals_roots',
});

const POLICIES = Object.freeze({
  'Library destination': { title: 'Main Library', key: 'preferred_main_write_root' },
  'Move to Hoard': { title: 'Hoard', key: 'move_new_arrivals_to' },
});

// Library roots and the move policy are configured the way a person does it: Settings ›
// Integrations › Library, the folder picker, the move switches, and Save.
export class LibraryRootsActions {
  constructor(page, {
    appBarActions, galleryActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions,
  }) {
    this.page = page;
    this.galleryActions = galleryActions;
    this.settings = new SettingsIntegrations(page);
    this.appBarActions = appBarActions;
    this.settingsModalAppBarActions = settingsModalAppBarActions;
    this.utilityTabBarActions = utilityTabBarActions;
    this.utilityIntegrationsActions = utilityIntegrationsActions;
  }

  async open() {
    await this.settingsModalAppBarActions.openSettings();
    await this.utilityTabBarActions.openTab('integrations');
    await this.utilityIntegrationsActions.waitForReady();
    await this.settings.navigation('Library').click();
    await expect(this.settings.save).toBeEnabled();
  }

  readSettings() { return this.settings.readSettings(); }

  readPickerBase() { return this.settings.readPickerBase('New Arrivals'); }

  /** Put `folder` (a child of the picker base) in a new or the blank row of `title`. */
  async chooseRoot(title, folder) {
    const values = await this.settings.rootValues(title);
    if (values.some((value) => value.trim())) await this.settings.add(title);
    await this.settings.chooseLast(title, folder);
    return this.settings.roots(title).last().inputValue();
  }

  /** Type `value` into a new or the blank row of `title`, as a person pasting a path would. */
  async typeRoot(title, value) {
    const values = await this.settings.rootValues(title);
    if (values.some((existing) => existing.trim())) await this.settings.add(title);
    await this.settings.roots(title).last().fill(value);
  }

  async chooseMoveDestination(label, rootPath) {
    const { title } = POLICIES[label];
    await this.settings.enableMovePolicy(label);
    if ((await this.settings.rootValues(title)).filter((value) => value.trim()).length > 1) {
      await this.settings.choosePolicy(label, rootPath);
    }
  }

  /** Save the draft and wait for the indexing it starts to finish. */
  async saveAndIndex() {
    const result = await this.settings.saveResult();
    expect(result.status).toBe(200);
    await this.appBarActions.waitForIncrementalScanComplete({ timeout: 180000 });
    return result;
  }

  /** Add the three owned move roots, point both move destinations at them, and save. */
  async saveMoveRoots(roots) {
    const arrivalsPath = await this.chooseRoot('New Arrivals', path.basename(roots.arrivals));
    const hoardPath = await this.chooseRoot('Hoard', path.basename(roots.hoard));
    const mainPath = await this.chooseRoot('Main Library', path.basename(roots.main));
    await this.chooseMoveDestination('Move to Hoard', hoardPath);
    await this.chooseMoveDestination('Library destination', mainPath);
    await this.saveAndIndex();
    return { arrivalsPath, hoardPath, mainPath };
  }

  saveResult() { return this.settings.saveResult(); }

  get error() { return this.settings.error; }

  get watcherWarning() { return this.settings.watcherWarning; }

  /** Remove the row holding `rootPath` from `title`. */
  async removeRoot(title, rootPath) {
    const values = await this.settings.rootValues(title);
    const index = values.indexOf(rootPath);
    expect(index).toBeGreaterThanOrEqual(0);
    await this.settings.section(title)
      .getByRole('button', { name: new RegExp(`^Remove ${title} path `, 'u') })
      .nth(index)
      .click();
    await expect.poll(() => this.settings.rootValues(title)).not.toContain(rootPath);
  }

  /** The Move items the album's context menu offers, in order, then close the menu. */
  async readMoveItems(albumName) {
    const { albumCard } = this.galleryActions.galleryPage;
    await this.galleryActions.openAlbumContextMenu(albumName);
    const labels = (await albumCard.contextMoveItems.allTextContents()).map((label) => label.trim());
    await this.galleryActions.dismissAlbumContextMenu();
    return labels;
  }

  /**
   * Choose a Move item from the album's context menu and answer the browser confirmation.
   * Returns the confirmation text, the posted body, and the move response.
   */
  async moveFromContextMenu(albumName, label, { accept = true } = {}) {
    const { albumCard } = this.galleryActions.galleryPage;
    await this.galleryActions.openAlbumContextMenu(albumName);
    const dialogPromise = this.page.waitForEvent('dialog');
    const responsePromise = accept
      ? this.page.waitForResponse((response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/move-album', { timeout: 120000 })
      : null;
    await albumCard.contextMenuItem(label).click();
    const dialog = await dialogPromise;
    const confirmation = { type: dialog.type(), message: dialog.message() };
    if (accept) await dialog.accept(); else await dialog.dismiss();
    if (!responsePromise) return { confirmation };
    const response = await responsePromise;
    return {
      confirmation,
      requestBody: response.request().postDataJSON(),
      status: response.status(),
      payload: await response.json(),
    };
  }

  /** Put the roots and move policy back exactly as `before` had them. */
  async restore(before) {
    await this.open();
    for (const [label, { title, key }] of Object.entries(POLICIES)) {
      const category = CATEGORIES[title];
      const original = before[category].find((root) => root.id === before.move_policy[key]);
      if (original && (await this.settings.rootValues(title)).filter((value) => value.trim()).length > 1) {
        await this.settings.choosePolicy(label, original.path);
      }
      await this.settings.setMovePolicyEnabled(label, Boolean(original));
    }
    for (const [title, category] of Object.entries(CATEGORIES)) {
      const keep = new Set(before[category].map((root) => root.path));
      for (const value of await this.settings.rootValues(title)) {
        if (value.trim() && !keep.has(value)) await this.removeRoot(title, value);
      }
      if (!before[category].length) {
        await expect(this.settings.roots(title)).toHaveCount(1);
        await expect(this.settings.roots(title).first()).toHaveValue('');
      }
    }
    const result = await this.settings.saveResult();
    expect(result.status).toBe(200);
    expect(await this.readSettings()).toEqual(before);
    await this.appBarActions.waitForIncrementalScanComplete({ timeout: 180000 });
  }
}
