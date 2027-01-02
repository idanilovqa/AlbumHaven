import { expect } from '../helpers/clockExpect.js';

export class UtilityLogHistoryActions {
  constructor(utilityLogHistoryTab) {
    this.utilityLogHistoryTab = utilityLogHistoryTab;
  }

  async waitForReady(options = {}) {
    await expect(this.utilityLogHistoryTab.console).toBeVisible({ timeout: options.timeout || 60000 });
    // Refresh is only on list views (a single entry never changes), so readiness is the console's own busy state.
    await expect(this.utilityLogHistoryTab.consoleDetail).toHaveAttribute('aria-busy', 'false', { timeout: options.timeout || 60000 });
  }

  async readSummary() {
    const detailTitle = this.utilityLogHistoryTab.detailTitle;
    const emptyState = this.utilityLogHistoryTab.emptySnapshot;
    return {
      itemCount: await this.utilityLogHistoryTab.listItems.count(),
      detailTitle: await detailTitle.count() ? String(await detailTitle.textContent() || '').trim() : '',
      fileCount: await this.utilityLogHistoryTab.detailFiles.count(),
      emptyState: await emptyState.count() ? String(await emptyState.textContent() || '').trim() : '',
    };
  }

  async waitForItemCount(count, options = {}) {
    await this.utilityLogHistoryTab.waitForPageCondition((expected) => (
      document.querySelectorAll(expected.listItemSelector).length === expected.count
    ), {
      timeout: options.timeout || 10000,
    }, {
      count: Number(count),
      listItemSelector: this.utilityLogHistoryTab.listItemSelector,
    });
  }

  async selectEntryByAction(action, options = {}) {
    const entry = this.utilityLogHistoryTab.listItems.filter({
      has: this.utilityLogHistoryTab.page.getByText(String(action), { exact: true }),
    }).first();
    await this.utilityLogHistoryTab.waitForVisible(entry, {
      timeout: options.timeout || 10000,
    });
    await entry.click();
    await this.utilityLogHistoryTab.waitForPageCondition((expected) => (
      String(document.querySelector(expected.activeItemSelector)?.textContent || '')
        .includes(expected.action)
    ), {
      timeout: options.timeout || 10000,
    }, {
      action: String(action),
      activeItemSelector: this.utilityLogHistoryTab.activeItemSelector,
    });
    return String(
      await this.utilityLogHistoryTab.activeListItem.getAttribute('data-utility-log-history-id')
      || '',
    );
  }

  // Undo of the selected entry's write, as a person presses it: Undo, then Undone in its place.
  async undoSelectedWrite({ timeout = 60000 } = {}) {
    const tab = this.utilityLogHistoryTab;
    await expect(tab.undoWriteButton).toBeEnabled({ timeout });
    await tab.undoWriteButton.click();
    await expect(tab.undoneBadge).toBeVisible({ timeout });
    await expect(tab.undoWriteButton).toHaveCount(0);
  }

  // The selected entry's write cannot be undone: Undo is off and the reason stands beside it.
  async expectUndoRefused(reason, { timeout = 60000 } = {}) {
    const tab = this.utilityLogHistoryTab;
    await expect(tab.undoRefusal).toHaveText(reason, { timeout });
    await expect(tab.undoWriteButton).toBeDisabled();
    await expect(tab.undoneBadge).toHaveCount(0);
  }

  // Two status reads, so the first one's news is on the page by the second.
  async expectNoNewActivityNotice() {
    for (let reads = 0; reads < 2; reads += 1) {
      await this.utilityLogHistoryTab.page.waitForResponse((response) => (
        new URL(response.url()).pathname === '/status' && response.ok()), { timeout: 60000 });
    }
    await expect(this.utilityLogHistoryTab.newActivityNotice).toHaveCount(0);
  }

  async readSelectedEntryId() {
    return String(
      await this.utilityLogHistoryTab.activeListItem.getAttribute('data-utility-log-history-id')
      || '',
    );
  }

  async readVisibleHistoryText() {
    return String(await this.utilityLogHistoryTab.visibleHistorySurfaces.allTextContents() || '')
      .trim();
  }

  // The page keeps its snapshot until Refresh; when it says new activity arrived, press Refresh as a person
  // would, then read what it shows.
  async readHistoryTextTakingNewActivity() {
    if (await this.utilityLogHistoryTab.newActivityNotice.isVisible()) {
      await this.utilityLogHistoryTab.refresh.click();
      await this.waitForReady();
    }
    return this.readVisibleHistoryText();
  }

  async readPersistedEntry(entryId) {
    return this.utilityLogHistoryTab.readPersistedEntry(String(entryId));
  }

  // The listed entries top to bottom, each with its stored action and timestamp.
  async readListedEntries() {
    const entries = [];
    const count = await this.utilityLogHistoryTab.listItems.count();
    for (let index = 0; index < count; index += 1) {
      const id = String(await this.utilityLogHistoryTab.listItems.nth(index).getAttribute('data-utility-log-history-id') || '');
      const { entry } = await this.readPersistedEntry(id);
      entries.push({ id, action: String(entry?.action || ''), timestamp: String(entry?.timestamp || '') });
    }
    return entries;
  }

  async reloadBrowserPage() {
    await this.utilityLogHistoryTab.page.reload({ waitUntil: 'domcontentloaded' });
  }

  async selectPeriodDay(date) {
    const history = this.utilityLogHistoryTab;
    const [targetYear, targetMonth] = date.split('-').map(Number);
    const choose = async (field, input) => {
      const [year, month] = (await input.inputValue()).split('-').map(Number);
      const monthDelta = (targetYear - year) * 12 + targetMonth - month;
      await history.periodDateButton(field).click();
      const calendar = history.periodCalendar(field);
      await expect(calendar).toBeVisible();
      const direction = monthDelta < 0 ? 'Previous month' : 'Next month';
      for (let index = 0; index < Math.abs(monthDelta); index += 1) {
        await calendar.getByRole('button', { name: direction, exact: true }).click();
      }
      await history.periodCalendarDay(field, date).click();
      await expect(calendar).toBeHidden();
      await expect(input).toHaveValue(date);
    };
    // Move the unconstrained endpoint first so every day remains selectable.
    if (date < await history.periodFrom.inputValue()) {
      await choose('from', history.periodFrom);
      await choose('to', history.periodTo);
    } else {
      await choose('to', history.periodTo);
      await choose('from', history.periodFrom);
    }
  }

  async selectCurrentExportDate(field) {
    const history = this.utilityLogHistoryTab;
    const calendar = history.exportCalendar(field);
    await history.exportCurrentDay(field).click();
    await expect(calendar).toBeHidden();
    const input = field === 'from' ? history.exportFrom : history.exportTo;
    await expect(input).toHaveValue(/^\d{4}-\d{2}-\d{2}$/u);
  }

  async exportLogs(options = {}) {
    await this.utilityLogHistoryTab.waitForVisible(this.utilityLogHistoryTab.exportButton, {
      timeout: options.timeout || 10000,
    });
    const downloadPromise = this.utilityLogHistoryTab.page.waitForEvent('download', {
      timeout: options.timeout || 10000,
    });
    await this.utilityLogHistoryTab.exportButton.click();
    const download = await downloadPromise;
    const stream = await download.createReadStream();
    if (!stream) throw new Error('Export Logs produced no readable download stream.');
    const chunks = [];
    for await (const chunk of stream) chunks.push(Buffer.from(chunk));
    const text = Buffer.concat(chunks).toString('utf8');
    return {
      suggestedFilename: download.suggestedFilename(),
      text,
      document: JSON.parse(text),
    };
  }
}
