export class LibrarySettingsActions {
  constructor(librarySettings) {
    this.librarySettings = librarySettings;
  }

  async open() {
    await this.librarySettings.integrationsTab.click();
    await this.librarySettings.waitForVisible(this.librarySettings.libraryIntegration, { timeout: 60000 });
    await this.librarySettings.libraryIntegration.click();
    await this.librarySettings.waitForVisible(this.librarySettings.albumRatingsHeading, { timeout: 60000 });
    await this.librarySettings.waitForVisible(this.librarySettings.importRatingsButton, { timeout: 60000 });
  }

  /** What the Library Data Corrections section shows, in page order. */
  async readDataCorrections() {
    const selectors = this.librarySettings.dataCorrectionsSelectors;
    // parity-check: allow-read-only-measurement-evaluate -- read the section's text, options and order without changing it
    return this.librarySettings.page.evaluate((selectors) => {
      const section = document.querySelector(selectors.section);
      const order = (text) => document.querySelector(selectors.ruleDetail)?.textContent.indexOf(text) ?? -1;
      return {
        heading: document.querySelector(selectors.heading)?.textContent.trim() || '',
        description: section?.querySelector(selectors.description)?.textContent.trim() || '',
        options: Array.from(section?.querySelectorAll(selectors.radios) || []).map((input) => ({
          label: input.closest('label')?.textContent.trim() || '',
          checked: input.checked,
          disabled: input.disabled,
        })),
        aboveAlbumRatings: order('Library data corrections') >= 0 && order('Library data corrections') < order('Album ratings'),
      };
    }, { heading: selectors.heading, section: selectors.section, description: selectors.description, radios: selectors.radios, ruleDetail: selectors.ruleDetail });
  }

  async chooseDataCorrectionsMode(label) {
    const radio = this.librarySettings.dataCorrectionsMode(label);
    await radio.check();
    await this.librarySettings.waitForPageCondition((selector) => (
      document.querySelector(selector)?.checked === true
    ), { timeout: 10000 }, this.librarySettings.dataCorrectionsSelectors.modeInput(label === 'Write in tags' ? 'write_tags' : 'display_only'));
  }

  async save() {
    await this.librarySettings.saveButton.click();
    await this.librarySettings.waitForPageCondition((selector) => {
      const button = document.querySelector(selector);
      return button instanceof HTMLButtonElement && !button.disabled && button.textContent.trim() === 'Save library settings';
    }, { timeout: 60000 }, this.librarySettings.selectors.saveButton);
  }

  async importRatings(previousResult = '') {
    await this.librarySettings.importRatingsButton.click();
    await this.librarySettings.waitForPageCondition((args) => {
      const result = document.querySelector(args.resultSelector);
      const button = document.querySelector(args.buttonSelector);
      const resultText = String(result?.textContent || '').replace(/\s+/gu, ' ').trim();
      return resultText.length > 0
        && resultText !== args.previousResult
        && button instanceof HTMLButtonElement
        && !button.disabled;
    }, { timeout: 60000 }, {
      resultSelector: this.librarySettings.selectors.importResult,
      buttonSelector: this.librarySettings.selectors.importRatingsButton,
      previousResult,
    });
    return this.readImportResult();
  }

  async readImportResult() {
    const text = String(await this.librarySettings.importResult.textContent() || '')
      .replace(/\s+/gu, ' ')
      .trim();
    const match = /^Created: (\d+) · Authority skipped: (\d+) · Failed: (\d+)$/u.exec(text);
    if (!match) throw new Error(`Unexpected album-rating import result: ${text}`);
    return {
      created: Number(match[1]),
      authoritySkipped: Number(match[2]),
      failed: Number(match[3]),
      text,
    };
  }
}
