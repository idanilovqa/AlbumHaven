import { BasePage } from './basePage.js';

export class UtilitySearchSection extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.searchInput = page.locator('#utility-problematic-search');
    this.problemFilterButton = page.locator('#utility-problem-filter-button');
    this.problemFilterMenu = page.locator('#utility-problem-filter-menu');
    this.problemFilterOptions = page.locator(this.problemFilterOptionSelector);
    this.problemFilterMenuOptions = this.problemFilterMenu.locator(this.problemFilterOptionSelector);
    this.selectedProblemFilterOptions = page.locator(`${this.problemFilterOptionSelector}[aria-selected="true"]`);
    this.problemFilterIcon = this.problemFilterButton.locator('svg');
    this.problemFilterControl = this.problemFilterButton.locator(
      'xpath=ancestor::*[contains(concat(" ", normalize-space(@class), " "), " search-field-control ")][1]',
    );
    this.problemFilterChips = page.locator('#utility-problem-filter-chips');
    this.problemFilterChipButtons = page.locator('#utility-problem-filter-chips [data-remove-problem-filter]');
  }

  get problemFilterOptionSelector() {
    return '[data-problem-filter-value]';
  }

  readProblemFilterMenuValues() {
    // parity-check: allow-read-only-measurement-evaluate -- read the open filter menu's option values in order
    return this.problemFilterMenuOptions.evaluateAll((options) => (
      options.map((option) => String(option.getAttribute('data-problem-filter-value') || ''))
    ));
  }

  filterOptionByValue(problemType) {
    return this.page.locator(`[data-problem-filter-value="${problemType}"]`).first();
  }

  selectedFilterOptionByValue(problemType) {
    return this.page.locator(this.selectedFilterOptionSelector(problemType)).first();
  }

  selectedFilterOptionSelector(problemType) {
    return `[data-problem-filter-value="${problemType}"][aria-selected="true"]`;
  }
}
