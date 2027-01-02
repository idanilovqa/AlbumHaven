export class LibrarySettingsActions {
  constructor(librarySettings) {
    this.librarySettings = librarySettings;
  }

  async open() {
    await this.librarySettings.integrationsTab.click();
    await this.librarySettings.waitForVisible(this.librarySettings.libraryIntegration, { timeout: 60000 });
    await this.librarySettings.libraryIntegration.click();
    await this.librarySettings.waitForVisible(this.librarySettings.dataCorrectionsSection, { timeout: 60000 });
  }

  /** What the Library Data Corrections section shows, in page order. */
  async readDataCorrections() {
    const selectors = this.librarySettings.dataCorrectionsSelectors;
    // parity-check: allow-read-only-measurement-evaluate -- read the section's text, options and order without changing it
    return this.librarySettings.page.evaluate((selectors) => {
      const section = document.querySelector(selectors.section);
      return {
        heading: document.querySelector(selectors.heading)?.textContent.trim() || '',
        description: section?.querySelector(selectors.description)?.textContent.trim() || '',
        options: Array.from(section?.querySelectorAll(selectors.radios) || []).map((input) => ({
          label: input.closest('label')?.textContent.trim() || '',
          checked: input.checked,
          disabled: input.disabled,
        })),
        // The headings of the sections below it, in page order: none when the section is missing.
        sectionsBelow: (() => {
          const sections = Array.from(document.querySelectorAll(selectors.sections));
          const own = sections.indexOf(section);
          return own < 0 ? null : sections.slice(own + 1).map((below) => (
            document.getElementById(below.getAttribute('aria-labelledby') || '')?.textContent.trim() || ''));
        })(),
      };
    }, { heading: selectors.heading, section: selectors.section, description: selectors.description, radios: selectors.radios, sections: selectors.sections });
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
      return button instanceof HTMLButtonElement && !button.disabled && button.textContent.trim() === 'Save';
    }, { timeout: 60000 }, this.librarySettings.selectors.saveButton);
  }
}
