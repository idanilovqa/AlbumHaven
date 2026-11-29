import { BasePage } from './basePage.js';

export class LibrarySettings extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.selectors = {
      importRatingsButton: '[data-import-album-ratings="1"]',
      importResult: '[data-album-rating-import-result="1"]',
      saveButton: '[data-save-library-settings="1"]',
    };
    this.integrationsTab = page.locator('[data-utility-tab="integrations"]');
    this.libraryIntegration = page.locator('[data-utility-integration-key="library"]');
    this.albumRatingsHeading = page.getByRole('heading', { name: 'Album ratings', exact: true });
    this.importRatingsButton = page.locator(this.selectors.importRatingsButton);
    this.importResult = page.locator(this.selectors.importResult);
    this.dataCorrectionsSection = page.getByRole('region', { name: 'Library data corrections', exact: true });
    this.dataCorrectionsMode = (label) => this.dataCorrectionsSection.getByRole('radio', { name: label, exact: true });
    this.saveButton = page.locator(this.selectors.saveButton);
    this.dataCorrectionsSelectors = {
      section: '[aria-labelledby="library-data-corrections-heading"]',
      heading: '#library-data-corrections-heading',
      description: 'p',
      radios: 'input[type="radio"]',
      ruleDetail: '.utility-rule-detail',
      modeInput: (value) => `input[name="library-metadata-corrections"][value="${value}"]`,
    };
  }
}
