import { BasePage } from './basePage.js';
import { UtilityMainBody } from './utilityMainBody.js';
import { UtilitySidebarSection } from './utilitySidebarSection.js';

function toXPathStringLiteral(value) {
  const text = String(value || '');
  if (!text.includes("'")) return `'${text}'`;
  if (!text.includes('"')) return `"${text}"`;
  return `concat(${text.split("'").map((part) => `'${part}'`).join(", \"'\", ")})`;
}

export class UtilityRulesTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.sidebar = new UtilitySidebarSection(page, testInfo);
    this.mainBody = new UtilityMainBody(page, testInfo);
    this.listItems = page.locator(this.listItemSelector);
    this.activeListItem = page.locator('[data-utility-rule-key].is-active');
    this.ruleDetail = page.locator('#utility-problematic-detail .utility-rule-detail');
    this.ruleTitle = page.locator('#utility-problematic-detail .utility-rule-title').first();
    this.ruleDescription = page.locator('#utility-problematic-detail .utility-rule-description').first();
    this.problemExclusionsRule = this.listItems.filter({ hasText: 'Problem exclusions' }).first();
    this.albumExclusionsTable = this.ruleDetail.getByRole('table', { name: 'Album exclusions', exact: true });
    this.fileExclusionsTable = this.ruleDetail.getByRole('table', { name: 'File exclusions', exact: true });
    this.exclusionRows = this.ruleDetail.locator(this.keyedTableRowSelector);
    this.versionExceptionsTable = this.ruleDetail.getByRole('table', { name: 'Version exceptions', exact: true });
    this.revertButtons = page.getByRole('button', { name: 'Revert rule', exact: true });
    // Deadlock part 3 (owner, 11-24): changes the library could not apply, and rules whose target is gone.
    this.notAppliedAlerts = this.ruleDetail.locator('[data-on-page-alert="error"]');
    this.targetGoneAlerts = this.ruleDetail.locator('[data-small-alert="warning"]');
    this.revertConfirmation = page.getByRole('dialog', { name: 'Revert rule?', exact: true });
    this.revertYes = this.revertConfirmation.getByRole('button', { name: 'Yes', exact: true });
    this.revertNo = this.revertConfirmation.getByRole('button', { name: 'No', exact: true });
  }

  versionExceptionRow(album) {
    return this.versionExceptionsTable.locator('[role="row"]').filter({ hasText: album });
  }

  versionExceptionAlbumTitle(row) {
    return row.locator('.utility-rule-album-title');
  }

  notAppliedAlertTitle(index) {
    return this.notAppliedAlerts.nth(index).locator('.on-page-alert__title');
  }

  notAppliedAlertMessage(index) {
    return this.notAppliedAlerts.nth(index).locator('.on-page-alert__message');
  }

  get listItemSelector() {
    return '[data-utility-rule-key]';
  }

  get columnHeaderSelector() {
    return '[role="columnheader"]';
  }

  get keyedTableRowSelector() {
    return '[role="row"][data-cdt-row-key]';
  }

  // The same rows as exclusionRows, for code that reads the page itself.
  get exclusionRowsSelector() {
    return `#utility-problematic-detail .utility-rule-detail ${this.keyedTableRowSelector}`;
  }

  get reasonColumnSelector() {
    return '[data-cdt-column="reason"]';
  }

  get targetColumnSelector() {
    return '[data-cdt-column="target"]';
  }

  get actionColumnSelector() {
    return '[data-cdt-action]';
  }

  get allDescendantsSelector() {
    return '*';
  }

  exclusionRowContaining(text) {
    return this.exclusionRows.filter({ hasText: String(text || '').trim() }).first();
  }

  exclusionReason(row) {
    return row.locator(this.reasonColumnSelector);
  }

  exclusionRowByKey(rowKey) {
    const keyLiteral = toXPathStringLiteral(rowKey);
    return this.ruleDetail.locator(
      `xpath=.//*[@role="row" and @data-cdt-row-key=${keyLiteral}]`,
    ).first();
  }

  pendingExclusionRowContaining(text) {
    return this.exclusionRowContaining(text).and(this.page.locator('[aria-busy="true"]'));
  }

  revertButtonForRow(row) {
    return row.getByRole('button', { name: 'Revert rule', exact: true });
  }

  exclusionCell(row, column) {
    return row.locator(`[role="cell"][data-cdt-column="${column}"]`);
  }


  firstKeyedRow(table) {
    return table.locator(this.keyedTableRowSelector).first();
  }

  keyedRows(table) {
    return table.locator(this.keyedTableRowSelector);
  }
}
