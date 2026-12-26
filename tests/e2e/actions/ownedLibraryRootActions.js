import path from 'node:path';
import { expect } from '../helpers/clockExpect.js';

import { removeOwnedRoot } from '../helpers/librarySourceAlbums.js';

const SECTIONS = {
  hoard: { section: 'Hoard', sibling: 'Hoard additional', key: 'hoarding_library_roots' },
  new_arrivals: { section: 'New Arrivals', sibling: 'Incoming additional', key: 'new_arrivals_roots' },
};

// Adds test-owned folders as Hoard / New Arrivals roots through Settings › Integrations ›
// Library (the folder picker and Save), and puts the library settings back afterwards.
export class OwnedLibraryRootActions {
  constructor({ settings, appBarActions, galleryActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions }) {
    Object.assign(this, { settings, appBarActions, galleryActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions });
    this.before = null;
    this.ownedRoots = [];
    this.categories = [];
  }

  async openLibrarySettings() {
    await this.settingsModalAppBarActions.openSettings();
    await this.utilityTabBarActions.openTab('integrations');
    await this.utilityIntegrationsActions.waitForReady();
    await this.settings.navigation('Library').click();
    await expect(this.settings.save).toBeEnabled();
  }

  // `roots` is [{ category, folder, write(ownedRoot) }]: each folder is written next to the
  // picker's fixture folders, then chosen as a root of its category.
  async addRoots(roots) {
    await this.galleryActions.goto();
    await this.galleryActions.waitForGalleryReady();
    await this.openLibrarySettings();
    this.before = await this.settings.readSettings();
    for (const { category, folder, write } of roots) {
      const { section, sibling, key } = SECTIONS[category];
      this.categories.push(category);
      if (this.before[key].length) await this.settings.add(section);
      await this.settings.chooseLast(section, sibling);
      const ownedRoot = path.join(path.dirname(await this.settings.roots(section).last().inputValue()), folder);
      this.ownedRoots.push(ownedRoot);
      await write(ownedRoot);
      await this.settings.chooseLast(section, folder);
    }
    expect((await this.settings.saveResult()).status).toBe(200);
    await this.appBarActions.waitForIncrementalScanComplete();
    await this.settingsModalAppBarActions.closeSettings();
  }

  async restore() {
    try {
      if (!this.before) return;
      await this.galleryActions.goto();
      await this.openLibrarySettings();
      for (const category of new Set(this.categories)) {
        const { section, key } = SECTIONS[category];
        const retained = Math.max(1, this.before[key].length);
        while (await this.settings.roots(section).count() > retained) await this.settings.removeLast(section);
        if (!this.before[key].length) await this.settings.removeLast(section);
      }
      expect((await this.settings.saveResult()).status).toBe(200);
      expect(await this.settings.readSettings()).toEqual(this.before);
      await this.appBarActions.waitForIncrementalScanComplete();
    } finally {
      for (const ownedRoot of this.ownedRoots) removeOwnedRoot(ownedRoot);
    }
  }
}
