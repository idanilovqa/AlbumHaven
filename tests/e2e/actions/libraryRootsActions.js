import { expect } from '../helpers/clockExpect.js';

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
    appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions,
  }) {
    this.page = page;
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

  /** Save the draft and wait for the indexing it starts to finish. */
  async saveAndIndex(options = {}) {
    const result = await this.settings.saveResult();
    expect(result.status).toBe(200);
    await this.appBarActions.waitForIncrementalScanComplete({ timeout: options.timeout || 180000 });
    return result;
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
