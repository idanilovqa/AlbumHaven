import { BasePage } from './basePage.js';

export class LibrarySettings extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.selectors = {
      saveButton: '#utility-modal-footer [data-save-library-settings="1"]',
    };
    this.integrationsTab = page.locator('[data-utility-tab="integrations"]');
    this.libraryIntegration = page.locator('[data-utility-integration-key="library"]');
    this.dataCorrectionsSection = page.getByRole('region', { name: 'Library data corrections', exact: true });
    this.dataCorrectionsMode = (label) => this.dataCorrectionsSection.getByRole('radio', { name: label, exact: true });
    this.saveButton = page.locator(this.selectors.saveButton);
    this.dataCorrectionsSelectors = {
      section: '[aria-labelledby="library-data-corrections-heading"]',
      heading: '#library-data-corrections-heading',
      description: 'p',
      radios: 'input[type="radio"]',
      ruleDetail: '.utility-rule-detail',
      sections: '.utility-rule-detail > .library-settings-section',
      modeInput: (value) => `input[name="library-metadata-corrections"][value="${value}"]`,
    };
  }
}
