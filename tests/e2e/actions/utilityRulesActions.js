import { waitForState } from '../helpers/clockScope.js';
import { expect } from '../helpers/clockExpect.js';

export class UtilityRulesActions {
  constructor(utilityRulesTab) {
    this.utilityRulesTab = utilityRulesTab;
  }

  async waitForReady(options = {}) {
    await this.utilityRulesTab.waitForPageCondition((selectors) => {
      if (document.getElementById('utility-modal')?.hidden) return false;
      if (typeof state === 'undefined' || state.utility?.activeTab !== 'rules') return false;
      if (state.utility?.rulesLoading) return false;
      const ruleCount = document.querySelectorAll(selectors.listItemSelector).length;
      if (ruleCount === 0) {
        // "Loading rules..." uses the same empty-state markup and paints before the read starts; only a
        // settled read makes an empty list an answer (FTC-UTIL-RULES-002/002P took the loading frame as ready).
        if (!state.utility.rulesLoaded && !state.utility.rulesLoadFailed) return false;
        return Boolean(document.querySelector(selectors.listEmptyStateSelector))
          && Boolean(document.querySelector(selectors.detailEmptyStateSelector));
      }
      const title = (document.querySelector(selectors.ruleTitleSelector)?.textContent || '').trim();
      const description = (document.querySelector(selectors.ruleDescriptionSelector)?.textContent || '').trim();
      return title !== '' && description !== '';
    }, {
      timeout: options.timeout || 60000,
    }, {
      listItemSelector: this.utilityRulesTab.listItemSelector,
      listEmptyStateSelector: this.utilityRulesTab.sidebar.emptyStateSelector,
      detailEmptyStateSelector: this.utilityRulesTab.mainBody.emptyStateSelector,
      ruleTitleSelector: this.utilityRulesTab.mainBody.ruleTitleSelector,
      ruleDescriptionSelector: this.utilityRulesTab.mainBody.ruleDescriptionSelector,
    });
  }

  async expectLayoutVisible() {
    await this.utilityRulesTab.waitForVisible(this.utilityRulesTab.sidebar.search);
    await this.utilityRulesTab.waitForVisible(this.utilityRulesTab.sidebar.list);
    await this.utilityRulesTab.waitForVisible(this.utilityRulesTab.mainBody.detail);
  }

  async readSelectedRuleSummary() {
    return {
      title: String(await this.utilityRulesTab.ruleTitle.textContent() || '').trim(),
      description: String(await this.utilityRulesTab.ruleDescription.textContent() || '').trim(),
    };
  }

  async openProblemExclusions() {
    await this.utilityRulesTab.problemExclusionsRule.click();
    await waitForState(this.utilityRulesTab.ruleTitle.filter({ hasText: 'Problem exclusions' }), { state: 'visible', timeout: 60000 });
  }

  async cancelRevertConfirmation() {
    await expect(this.utilityRulesTab.revertConfirmation).toBeVisible();
    await this.utilityRulesTab.revertNo.click();
    await expect(this.utilityRulesTab.revertConfirmation).toBeHidden();
  }

  async readProblemExclusionTables() {
    const readTable = async (table) => {
      if (!await table.count()) {
        return {
          headers: [],
          rows: [],
          actionTrack: '',
          reasonOrigins: [],
        };
      }
      // parity-check: allow-read-only-measurement-evaluate -- capture semantic table structure and geometry atomically
      return table.evaluate((element, selectors) => {
        return {
          headers: Array.from(element.querySelectorAll(selectors.headers), (node) => String(node.textContent || '').trim()),
          rows: Array.from(element.querySelectorAll(selectors.rows), (row) => String(row.textContent || '').trim()),
          actionTrack: getComputedStyle(element).getPropertyValue('--cdt-action-track').trim(),
          reasonOrigins: Array.from(element.querySelectorAll(selectors.reasons), (node) => (
            Math.round(node.getBoundingClientRect().left * 100) / 100
          )),
        };
      }, {
        headers: this.utilityRulesTab.columnHeaderSelector,
        rows: this.utilityRulesTab.keyedTableRowSelector,
        reasons: this.utilityRulesTab.reasonColumnSelector,
      });
    };
    return {
      album: await readTable(this.utilityRulesTab.albumExclusionsTable),
      file: await readTable(this.utilityRulesTab.fileExclusionsTable),
    };
  }

  // Each not-applied alert as the user reads it: its title and its message.
  async readNotAppliedAlerts() {
    const read = [];
    for (let index = 0; index < await this.utilityRulesTab.notAppliedAlerts.count(); index += 1) {
      read.push({
        title: String(await this.utilityRulesTab.notAppliedAlertTitle(index).textContent() || '').trim(),
        message: String(await this.utilityRulesTab.notAppliedAlertMessage(index).textContent() || '').trim(),
      });
    }
    return read;
  }

  // How a rule's row looks: whether its target and reason are marked inactive, and how its Revert rule button is.
  async readExclusionRowLook(text) {
    const tab = this.utilityRulesTab;
    const row = tab.exclusionRowContaining(text);
    const cellLook = async (column) => {
      const cell = tab.exclusionCell(row, column);
      return {
        ariaDisabled: await cell.getAttribute('aria-disabled'),
        // parity-check: allow-read-only-measurement-evaluate -- the cell's rendered opacity
        opacity: await cell.evaluate((element) => getComputedStyle(element).opacity),
      };
    };
    const button = tab.revertButtonForRow(row);
    return {
      target: await cellLook('target'),
      reason: await cellLook('reason'),
      action: await cellLook('action'),
      revertEnabled: await button.isEnabled(),
      revertAriaDisabled: await button.getAttribute('aria-disabled'),
    };
  }

  async readTargetGoneLines() {
    return (await this.utilityRulesTab.targetGoneAlerts.allTextContents())
      .map((value) => String(value || '').trim())
      .filter(Boolean);
  }

  async readProblemExclusionRows() {
    const readRows = async (table) => (
      (await this.utilityRulesTab.keyedRows(table).allTextContents())
        .map((value) => String(value || '').trim())
        .filter(Boolean)
    );
    return {
      album: await readRows(this.utilityRulesTab.albumExclusionsTable),
      file: await readRows(this.utilityRulesTab.fileExclusionsTable),
    };
  }

  async readProblemExclusionMobileLayout() {
    const readFirstRow = async (table) => {
      const row = this.utilityRulesTab.firstKeyedRow(table);
      // parity-check: allow-read-only-measurement-evaluate -- capture semantic mobile stacking and geometry atomically
      return row.evaluate((element, selectors) => {
        const target = element.querySelector(selectors.target);
        const reason = element.querySelector(selectors.reason);
        const action = element.querySelector(selectors.action);
        const rowBox = element.getBoundingClientRect();
        const targetBox = target?.getBoundingClientRect();
        const reasonBox = reason?.getBoundingClientRect();
        const actionBox = action?.getBoundingClientRect();
        return {
          reasonColumn: reason?.getAttribute('data-cdt-column') || '',
          reasonBelowTarget: Boolean(targetBox && reasonBox && reasonBox.top >= targetBox.bottom - 1),
          revertTopRight: Boolean(actionBox
            && Math.abs(actionBox.top - rowBox.top) <= 12
            && Math.abs(actionBox.right - rowBox.right) <= 12),
          visibleReasonLabelCount: Array.from(element.querySelectorAll(selectors.descendants)).filter((node) => (
            String(node.textContent || '').trim() === 'Reason'
            && getComputedStyle(node).display !== 'none'
            && getComputedStyle(node).visibility !== 'hidden'
          )).length,
        };
      }, {
        target: this.utilityRulesTab.targetColumnSelector,
        reason: this.utilityRulesTab.reasonColumnSelector,
        action: this.utilityRulesTab.actionColumnSelector,
        descendants: this.utilityRulesTab.allDescendantsSelector,
      });
    };
    return {
      album: await readFirstRow(this.utilityRulesTab.albumExclusionsTable),
      file: await readFirstRow(this.utilityRulesTab.fileExclusionsTable),
    };
  }

  async cancelRevertRuleContaining(text, expectedTarget) {
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/rules/problem-ignores/revert') requests.push(request);
    };
    const row = this.utilityRulesTab.exclusionRowContaining(text);
    this.utilityRulesTab.page.on('request', observe);
    try {
      await this.utilityRulesTab.revertButtonForRow(row).click();
      await expect(this.utilityRulesTab.revertConfirmation).toBeVisible();
      await expect(this.utilityRulesTab.revertConfirmation).toContainText(expectedTarget);
      await this.utilityRulesTab.revertNo.click();
      await expect(this.utilityRulesTab.revertConfirmation).toBeHidden();
      await expect(row).toBeVisible();
      expect(requests).toHaveLength(0);
    } finally {
      this.utilityRulesTab.page.off('request', observe);
    }
  }

  async revertRuleContaining(text) {
    const acknowledgement = this.utilityRulesTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/rules/problem-ignores/revert'
    ));
    const matchingRow = this.utilityRulesTab.exclusionRowContaining(text);
    const rowKey = await matchingRow.getAttribute('data-cdt-row-key');
    if (!rowKey) throw new Error('Problem Exclusion row is missing its durable key.');
    const row = this.utilityRulesTab.exclusionRowByKey(rowKey);
    await this.utilityRulesTab.revertButtonForRow(row).click();
    await this.utilityRulesTab.revertYes.click();
    await waitForState(row, { state: 'detached', timeout: 60000 });
    const response = await acknowledgement;
    if (!response.ok()) {
      throw new Error(`Problem Exclusion revert returned HTTP ${response.status()}.`);
    }
  }

  async revertRuleByKey(rowKey) {
    const acknowledgement = this.utilityRulesTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/rules/problem-ignores/revert'
    ));
    const row = this.utilityRulesTab.exclusionRowByKey(rowKey);
    await this.utilityRulesTab.revertButtonForRow(row).click();
    await this.utilityRulesTab.revertYes.click();
    await waitForState(row, { state: 'detached', timeout: 60000 });
    const response = await acknowledgement;
    if (!response.ok()) {
      throw new Error(`Problem Exclusion revert returned HTTP ${response.status()}.`);
    }
  }

  // The page's own note that this row left the rule's tables, taken from before the click that removes it. A
  // refused revert puts the row back about three frames after its answer: a wait that first looks after the click
  // can miss the whole absence and then sees the restored row until it times out (run 51583333124).
  async observeRowRemoval(row, timeoutMs = 60000) {
    // parity-check: allow-read-only-measurement-evaluate -- listens only; changes nothing on the page
    return row.evaluateHandle((element, { rowsSelector, limitMs }) => {
      const key = element.getAttribute('data-cdt-row-key');
      const shown = () => Array.from(document.querySelectorAll(rowsSelector))
        .some((candidate) => candidate.getAttribute('data-cdt-row-key') === key);
      const removed = new Promise((resolve) => {
        let timer = null;
        const observer = new MutationObserver(() => {
          if (shown()) return;
          clearTimeout(timer);
          observer.disconnect();
          resolve(true);
        });
        timer = setTimeout(() => {
          observer.disconnect();
          resolve(false);
        }, limitMs);
        observer.observe(document.body, { childList: true, subtree: true });
      });
      return { removed };
    }, {
      rowsSelector: this.utilityRulesTab.exclusionRowsSelector,
      limitMs: timeoutMs,
    });
  }

  async beginRevertRuleContaining(text) {
    const requestStarted = this.utilityRulesTab.page.waitForRequest((request) => (
      request.method() === 'POST'
      && new URL(request.url()).pathname === '/utilities/rules/problem-ignores/revert'
    ));
    const acknowledgement = this.utilityRulesTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/rules/problem-ignores/revert'
    ));
    let acknowledgementSettled = false;
    acknowledgement.then(
      () => { acknowledgementSettled = true; },
      () => { acknowledgementSettled = true; },
    );
    const matchingRow = this.utilityRulesTab.exclusionRowContaining(text);
    const rowKey = await matchingRow.getAttribute('data-cdt-row-key');
    if (!rowKey) throw new Error('Problem Exclusion row is missing its durable key.');
    const row = this.utilityRulesTab.exclusionRowByKey(rowKey);
    await this.utilityRulesTab.revertButtonForRow(row).click();
    const removal = await this.observeRowRemoval(row);
    await this.utilityRulesTab.revertYes.click();
    // parity-check: allow-read-only-measurement-evaluate -- waits for the removal the page noted; changes nothing
    if (!await removal.evaluate(({ removed }) => removed)) {
      throw new Error(`Problem Exclusion row ${rowKey} was never removed after the revert was confirmed.`);
    }
    await requestStarted;
    return {
      isAcknowledgementSettled: () => acknowledgementSettled,
      waitForAcknowledgement: async () => {
        const response = await acknowledgement;
        if (!response.ok()) {
          throw new Error(`Problem Exclusion revert returned HTTP ${response.status()}.`);
        }
      },
    };
  }

  async waitForExclusionAcknowledged(text) {
    const row = this.utilityRulesTab.exclusionRowContaining(text);
    await waitForState(row, { state: 'visible', timeout: 60000 });
    await waitForState(this.utilityRulesTab.pendingExclusionRowContaining(text), { state: 'hidden', timeout: 60000 });
    await waitForState(this.utilityRulesTab.revertButtonForRow(row), { state: 'visible', timeout: 60000 });
    if (await this.utilityRulesTab.revertButtonForRow(row).isDisabled()) {
      throw new Error('Acknowledged Problem Exclusion row kept Revert rule disabled.');
    }
  }
}
