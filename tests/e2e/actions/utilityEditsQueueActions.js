import { expect } from '../helpers/clockExpect.js';
import { waitForState } from '../helpers/clockScope.js';

// Settings → Edits Queue (MusicBrainz Delivery 2): the Data Correction kinds and their tables.
export class UtilityEditsQueueActions {
  constructor(utilityEditsQueueTab) {
    this.utilityEditsQueueTab = utilityEditsQueueTab;
  }

  async waitForKind(kind, options = {}) {
    await waitForState(this.utilityEditsQueueTab.kindGroup(kind), { timeout: options.timeout || 60000 });
  }

  // After the page loads at the queue: its start cover is gone and the kind shows its first change, filled in.
  async openKindFirstPage(kind, options = {}) {
    await expect(this.utilityEditsQueueTab.startupCover).toBeHidden({ timeout: options.timeout || 60000 });
    await this.waitForUsable(kind, options);
  }

  // The queue is usable: its kinds are listed and the given kind shows its first change, filled in; ``shows`` is its
  // text where it has no old and new value.
  async waitForUsable(kind, options = {}) {
    await expect(this.utilityEditsQueueTab.kindRows(kind).first()).toContainText(options.shows || '→', { timeout: options.timeout || 60000 });
  }

  // The queue's first change is on screen, filled in, whichever kind comes first.
  async waitForFirstChanges(options = {}) {
    await expect(this.utilityEditsQueueTab.rows.first()).toContainText('→', { timeout: options.timeout || 60000 });
  }

  // Every open kind lists its rows filled in (artist, album, field and change), and only the rows near the screen are
  // mounted however many are listed. The kinds on screen are filled in at once; those below it, which the page reads
  // one after another once the queue is open, within `belowScreenMs`.
  async expectOpenKindsFilledIn({ maxMounted, belowScreenMs = 10000 }) {
    const stillLoading = async ({ onScreen }) => (await this.readOpenKinds())
      .filter((kind) => kind.loading && (kind.onScreen || !onScreen)).map(({ kind }) => kind);
    expect(await stillLoading({ onScreen: true }), 'no kind on screen is still loading').toEqual([]);
    await expect.poll(() => stillLoading({ onScreen: false }),
      { message: 'the kinds below the screen fill in by themselves', timeout: belowScreenMs }).toEqual([]);
    const kinds = await this.readOpenKinds();
    expect(kinds.length, 'the open kinds').toBeGreaterThan(0);
    for (const { kind, loading, mounted, empty } of kinds) {
      expect({ kind, loading, empty }, `${kind} rows are filled in`).toEqual({ kind, loading: false, empty: 0 });
      expect(mounted, `${kind} mounts its first rows`).toBeGreaterThan(0);
    }
    const total = kinds.reduce((sum, { mounted }) => sum + mounted, 0);
    expect(total, 'only the rows near the screen are mounted').toBeLessThanOrEqual(maxMounted);
    return { kinds: kinds.length, mounted: total };
  }

  // Each open kind: whether it is still loading, whether a part of it is on screen, and its mounted rows.
  async readOpenKinds() {
    const { openKindGroups, selectors } = this.utilityEditsQueueTab;
    // parity-check: allow-read-only-measurement-evaluate -- read each open kind's place, mounted rows and their cells
    return openKindGroups.evaluateAll((groups, { row, kindLoading, filledCells }) => groups.map((group) => {
      const rows = [...group.querySelectorAll(row)];
      const { top, bottom } = group.getBoundingClientRect();
      return {
        kind: group.getAttribute('data-edits-queue-kind-group'),
        loading: Boolean(group.querySelector(kindLoading)),
        onScreen: top < window.innerHeight && bottom > 0,
        mounted: rows.length,
        empty: rows.filter((item) => !filledCells.every((cell) => item.querySelector(cell)?.textContent.trim())).length,
      };
    }), selectors);
  }

  // The text of each listed row of a kind, once its first row is filled in.
  async readKindRows(kind, options = {}) {
    await this.waitForUsable(kind, options);
    // Each row's visible text, whitespace collapsed.
    return (await this.utilityEditsQueueTab.kindRows(kind).allInnerTexts()).map((text) => text.replace(/\s+/g, ' ').trim());
  }

  // The one row of `kind` naming `album` shows its own state: an applied change says Applied and offers only Undo;
  // a change waiting for approval offers Approve, not yet pressed, beside Undo.
  async expectRowState(kind, album, state) {
    const tab = this.utilityEditsQueueTab;
    const row = tab.kindRows(kind).filter({ hasText: album });
    await expect(row).toHaveCount(1);
    if (state === 'applied') {
      await expect(tab.rowStateBadge(row), 'applied automatically').toHaveText('Applied');
      await expect(row.getByRole('button'), 'its one decision is Undo').toHaveText(['Undo']);
      return;
    }
    await expect(tab.rowStateBadge(row), 'nothing decided yet').toHaveCount(0);
    await expect(row.getByRole('button'), 'waits for approval').toHaveText(['Approve', 'Undo']);
    await expect(row.getByRole('button', { name: 'Approve' })).toHaveAttribute('aria-pressed', 'false');
  }

  // The one row of `kind` naming `album` whose change holds `value`.
  changeRow(kind, album, value) {
    return this.utilityEditsQueueTab.kindRows(kind).filter({ hasText: album }).filter({ hasText: value });
  }

  // The artist of `album` and of all its songs changing alike is one row, and no row of its own names either alone.
  async expectOneArtistRow(album, { from, to }) {
    const rows = this.utilityEditsQueueTab.rows.filter({ hasText: album }).filter({ hasText: /artist/iu }).filter({ hasText: '→' })
      .filter({ hasText: to });
    await expect(rows).toHaveCount(1);
    for (const part of ['Artist and album artist', from, to]) await expect(rows).toContainText(part);
  }

  async switchView(name) {
    await this.utilityEditsQueueTab.viewButton(name).click();
    await expect(this.utilityEditsQueueTab.viewButton(name)).toHaveAttribute('aria-pressed', 'true');
  }

  // The buttons that tell a state without a badge.
  static STATE_BUTTONS = { Waiting: ['Approve', 'Undo'], Approved: ['Approve', 'Undo'], Written: ['Undo write', 'Undo'] };

  // That row is in the state `label`: Applied and Undone stand beside its buttons, its buttons alone tell the others.
  async expectChangeState(kind, album, value, label, { timeout = 30000 } = {}) {
    const row = this.changeRow(kind, album, value);
    await expect(row).toHaveCount(1, { timeout });
    await this.expectStateOf(row, label);
  }

  async expectStateOf(row, label, options) {
    const badge = this.utilityEditsQueueTab.rowStateBadge(row);
    const buttons = UtilityEditsQueueActions.STATE_BUTTONS[label];
    if (!buttons) {
      await expect(badge).toHaveText(label, options);
      return;
    }
    await expect(row.getByRole('button')).toHaveText(buttons, options);
    await expect(badge).toHaveCount(0);
    if (label !== 'Written') {
      await expect(row.getByRole('button', { name: 'Approve' })).toHaveAttribute('aria-pressed', String(label === 'Approved'));
    }
  }

  // Approve on a waiting row.
  async approveChange(kind, album, value) {
    const row = this.changeRow(kind, album, value);
    await expect(row).toHaveCount(1);
    await row.getByRole('button', { name: 'Approve', exact: true }).click();
  }

  // The album's one track order row: each of `changes` (from, to) is a line of the list it shows at once.
  async openTrackOrder(album, changes) {
    const row = this.changeRow('track_order', album, '');
    await expect(row).toHaveCount(1);
    await expect(this.utilityEditsQueueTab.trackOrderSummary(row)).toHaveCount(0);
    const moves = this.utilityEditsQueueTab.trackOrderMoves(row);
    await expect(moves).toHaveCount(changes.length);
    for (const [index, [from, to]] of changes.entries()) {
      await expect(moves.nth(index)).toContainText(from);
      await expect(moves.nth(index)).toContainText(to);
    }
  }

  async expectApprovalOffered(kind, album) {
    const approve = this.changeRow(kind, album, '').getByRole('button', { name: 'Approve', exact: true });
    await expect(approve).toHaveAttribute('aria-pressed', 'false');
  }

  async expectApproved(kind, album) {
    const row = this.changeRow(kind, album, '');
    await expect(row).toHaveCount(1);
    await expect(row.getByRole('button', { name: 'Approve', exact: true })).toHaveAttribute('aria-pressed', 'true', { timeout: 30000 });
  }

  // Undo on that row: it stays listed, as Undone.
  async undoChange(kind, album, value) {
    const row = this.changeRow(kind, album, value);
    await expect(row).toHaveCount(1);
    await row.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect(this.utilityEditsQueueTab.rowStateBadge(row)).toHaveText('Undone');
  }

  // `button` (Undo write, Undo) on a written row: its files are written back, and the row then shows `label`.
  async undoWrittenChange(kind, album, value, button, label) {
    const row = this.changeRow(kind, album, value);
    await expect(row).toHaveCount(1);
    // "Undo write" also names its state to a screen reader.
    await row.getByRole('button', { name: button === 'Undo' ? /^Undo$/u : new RegExp(`^${button}:`, 'u') }).click();
    await this.expectStateOf(row, label, { timeout: 60000 });
  }

  // Redo on an undone row: its change is applied again, with its Undo.
  async redoChange(kind, album, value) {
    const row = this.changeRow(kind, album, value);
    await expect(row).toHaveCount(1);
    await row.getByRole('button', { name: 'Redo', exact: true }).click();
    await expect(this.utilityEditsQueueTab.rowStateBadge(row)).toHaveText('Applied');
    await expect(row.getByRole('button')).toHaveText(['Undo']);
  }

  // Holds the row with the mouse until it is selected, the first of a selection.
  async holdToSelect(row) {
    const { page } = this.utilityEditsQueueTab;
    const box = await this.utilityEditsQueueTab.rowSelectionCell(row).boundingBox();
    expect(box, 'the held row is on screen').not.toBeNull();
    await page.mouse.move(box.x + 4, box.y + box.height / 2);
    await page.mouse.down();
    try {
      await this.expectSelected(row, true);
    } finally {
      await page.mouse.up();
    }
  }

  // A click on the row, off its text; with Shift it takes everything from the row selected before.
  async clickToSelect(row, options = {}) {
    await this.utilityEditsQueueTab.rowSelectionCell(row).click({ position: { x: 4, y: 8 }, ...options });
  }

  async expectSelected(row, selected) {
    const mark = /album-track-table__row--selected/;
    if (selected) await expect(row).toHaveClass(mark);
    else await expect(row).not.toHaveClass(mark);
  }

  async expectSelectedCount(count) {
    await expect(this.utilityEditsQueueTab.undoSelectionButton).toHaveText(`Undo selected (${count})`);
  }

  // Undo for the selection: its progress shows while the changes not read yet are undone. Returns how many those are.
  async undoSelectionWithProgress({ timeout = 120000 } = {}) {
    const { undoSelectionButton, decidingProgress } = this.utilityEditsQueueTab;
    await undoSelectionButton.click();
    await expect(decidingProgress).toContainText(/\d+ out of \d+/, { timeout: 30000 });
    const [, total] = (await decidingProgress.innerText()).match(/\d+ out of (\d+)/);
    await expect(decidingProgress).toHaveCount(0, { timeout });
    await this.expectLoaded();
    return Number(total);
  }

  // Type a search and press Enter; resolves once the list of what it found is drawn (the list before it cannot be
  // acted on meanwhile).
  async search(text) {
    const tab = this.utilityEditsQueueTab;
    await tab.searchInput.fill(text);
    await tab.searchInput.press('Enter');
    await expect(tab.searchInput).toHaveValue(text);
    await expect(tab.tables).not.toHaveAttribute('inert', '', { timeout: 30000 });
  }

  // Open the filter's menu once it offers its choices: while the changes are still being counted it says so instead.
  async openFilter({ timeout = 120000 } = {}) {
    const tab = this.utilityEditsQueueTab;
    await expect(async () => {
      if (await tab.filterMenu.isVisible()) await tab.filterButton.click();
      await tab.filterButton.click();
      await expect(tab.filterMenu.getByRole('option').first()).toBeVisible({ timeout: 3000 });
    }).toPass({ timeout });
  }

  // Pick (or take away) a choice of the open menu; resolves once the list it leaves is drawn.
  async pickFilter(name) {
    const tab = this.utilityEditsQueueTab;
    await tab.filterOption(name).click();
    await expect(tab.tables).not.toHaveAttribute('inert', '', { timeout: 30000 });
  }

  // A section's header as drawn: its box, its name's box, and the chevron the style sheet draws before the name (its
  // width, how it is turned, and the space between it and the name).
  async readKindHeader(kind) {
    const title = await this.utilityEditsQueueTab.kindTitle(kind).elementHandle();
    // parity-check: allow-read-only-measurement-evaluate -- a drawn mark has no element of its own to measure
    return this.utilityEditsQueueTab.kindSummary(kind).evaluate((summary, name) => {
      const box = (node) => { const { x, y, width, height } = node.getBoundingClientRect(); return { x, y, width, height }; };
      const mark = getComputedStyle(summary, '::before');
      const chevronWidth = Number.parseFloat(mark.width) || 0;
      const start = summary.getBoundingClientRect().left + Number.parseFloat(getComputedStyle(summary).paddingLeft);
      return { header: box(summary), title: box(name),
        chevron: { content: mark.content, width: chevronWidth, turned: mark.transform,
          gap: name.getBoundingClientRect().left - start - chevronWidth } };
    }, title);
  }

  // The number the open menu shows beside a choice.
  async readFilterNumber(name) {
    const shown = (await this.utilityEditsQueueTab.filterNumber(name).innerText()).replace(/\D/gu, '');
    return shown ? Number(shown) : null;
  }

  async closeFilter() {
    await this.utilityEditsQueueTab.page.keyboard.press('Escape');
    await expect(this.utilityEditsQueueTab.filterMenu).toBeHidden();
  }

  // The search box's own clear button: the box is empty and the whole queue is listed again.
  async clearSearch() {
    const tab = this.utilityEditsQueueTab;
    await tab.searchClearButton.click();
    await expect(tab.searchInput).toHaveValue('');
    await expect(tab.tables).not.toHaveAttribute('inert', '', { timeout: 30000 });
  }

  // Every listed row's visible text, whitespace collapsed, whatever its kind.
  async readListedRows() {
    return (await this.utilityEditsQueueTab.rows.allInnerTexts()).map((text) => text.replace(/\s+/g, ' ').trim());
  }

  // A kind's heading line: its name and how many albums and changes it lists.
  async readKindSummary(kind) {
    return (await this.utilityEditsQueueTab.kindSummary(kind).innerText()).replace(/\s+/g, ' ').trim();
  }

  async clearApplied() {
    await expect(this.utilityEditsQueueTab.clearAppliedButton).toBeEnabled();
    await this.utilityEditsQueueTab.clearAppliedButton.click();
  }

  // No kind, or not `kind`, lists a change of `album`.
  async expectNoChangesOf(album, { kind = null, timeout = 30000 } = {}) {
    await this.expectLoaded();
    const tab = this.utilityEditsQueueTab;
    await expect((kind ? tab.kindRows(kind) : tab.rows).filter({ hasText: album })).toHaveCount(0, { timeout });
  }

  // An Edit Tags save the server never took: listed in its field's kind (`kind`) like any applied change, marked as
  // a Manual edit, with Applied and Undo, and Write to files is usable and counts it. Returns its rows' text.
  async expectUnsavedSaveListed({ kind, artist, album, field, to, timeout = 30000 }) {
    const tab = this.utilityEditsQueueTab;
    const rows = tab.manualEditRowsIn(kind);
    await expect(rows.first()).toBeVisible({ timeout });
    await expect(tab.body, 'no section or badge of its own').not.toContainText(/not saved yet/i);
    const texts = await rows.allTextContents();
    for (const text of texts) {
      for (const part of [artist, album, field, '→', to]) expect(text, 'each row names its album, field and new value').toContain(part);
    }
    for (const row of await rows.all()) {
      await expect(tab.rowStateBadge(row), 'applied, like any automatic change').toHaveText('Applied');
      await expect(row.getByRole('button'), 'its one decision is Undo').toHaveText(['Undo']);
    }
    await expect(tab.writeButton).toBeEnabled();
    await expect(tab.writeButton).toHaveText(/^Write to files \(\d+\)$/);
    return texts;
  }

  async writeToFiles() {
    await this.utilityEditsQueueTab.writeButton.click();
  }

  // An album in one file approved from its Split dialog, as the user approves it: its row's Split opens the dialog,
  // which lists the new files; Approve closes it and the row's Split reads pressed. Returns the listed file names.
  async approveSplit(album) {
    const tab = this.utilityEditsQueueTab;
    const row = tab.kindRows('one_file_split').filter({ hasText: album });
    await expect(row).toHaveCount(1, { timeout: 60000 });
    await row.getByRole('button', { name: 'Split' }).click();
    await expect(tab.splitDialog).toBeVisible();
    await expect(tab.splitDialog).toContainText(/Split into \d+ files\?/u);
    const files = (await tab.splitDialogFiles.allInnerTexts()).map((text) => text.trim()).filter((text) => text && text !== 'New file');
    await tab.splitDialog.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(tab.splitDialog).toBeHidden();
    await expect(row.getByRole('button', { name: 'Split' })).toHaveAttribute('aria-pressed', 'true');
    return files;
  }

  // Write to files, until its run ends: the closing toast's text.
  async writeToFilesAndWait({ timeout = 120000 } = {}) {
    const tab = this.utilityEditsQueueTab;
    await expect(tab.writeButton).toBeEnabled();
    await tab.writeButton.click();
    const toast = tab.toasts.filter({ hasText: /^Wrote /u }).last();
    await expect(toast).toBeVisible({ timeout });
    return (await toast.innerText()).trim();
  }

  async expectNoUnsavedSaves(options = {}) {
    await expect(this.utilityEditsQueueTab.manualEditRows).toHaveCount(0, { timeout: options.timeout || 30000 });
  }

  // Notes every "Loading" line Settings shows on the Edits Queue tab, in each frame for a minute at most; the returned
  // function gives those seen so far.
  async watchLoadingLines() {
    const { page, selectors } = this.utilityEditsQueueTab;
    // parity-check: allow-read-only-measurement-evaluate -- read the words on screen frame by frame
    const watch = await page.evaluateHandle((shownTab) => {
      const held = { lines: new Set(), until: performance.now() + 60000 };
      const look = () => {
        const settings = document.querySelector(shownTab);
        (settings?.innerText.match(/^.*Loading.*$/gmu) || []).forEach((line) => held.lines.add(line.trim()));
        if (performance.now() < held.until) requestAnimationFrame(look);
      };
      requestAnimationFrame(look);
      return held;
    }, selectors.shownTab);
    // parity-check: allow-read-only-measurement-evaluate -- give what the reading above noted
    return () => watch.evaluate((held) => [...held.lines]);
  }

  // The page has loaded, with no "unavailable" alert.
  async expectLoaded() {
    const { body, loadingLine } = this.utilityEditsQueueTab;
    await expect(body).toBeVisible({ timeout: 60000 });
    await expect(loadingLine).toHaveCount(0, { timeout: 60000 });
    await expect(body.getByRole('alert')).toHaveCount(0);
    await expect(body).not.toContainText('Edits Queue unavailable');
  }

  // parity-check: allow-read-only-measurement-evaluate -- the scroll area's position
  async readScroll() {
    return this.utilityEditsQueueTab.scrollArea.evaluate((node) => ({
      top: node.scrollTop, max: node.scrollHeight - node.clientHeight }));
  }

  // Scrolls the queue with the mouse wheel, as the user does, until it rests at the top or the bottom.
  async wheelToEnd(direction) {
    const { scrollArea, page } = this.utilityEditsQueueTab;
    await scrollArea.hover();
    for (let turn = 0; turn < 200; turn += 1) {
      const { top, max } = await this.readScroll();
      if (direction > 0 ? top >= max - 1 : top <= 0) return top;
      await page.mouse.wheel(0, direction * Math.max(2000, Math.abs(direction > 0 ? max - top : top)));
      await expect.poll(async () => (await this.readScroll()).top).not.toBe(top);
    }
    throw new Error('The Edits Queue did not finish scrolling.');
  }

  // Scrolls down with the mouse wheel, a screen or more per turn, for `turns` turns or until the list ends. A
  // long queue reads each kind's next page as its end comes near, so its end moves away while it scrolls.
  async wheelDown(turns) {
    const { scrollArea, page } = this.utilityEditsQueueTab;
    await scrollArea.hover();
    for (let turn = 0; turn < turns; turn += 1) {
      const { top, max } = await this.readScroll();
      if (top >= max - 1) break;
      await page.mouse.wheel(0, 2000);
      await expect.poll(async () => (await this.readScroll()).top).not.toBe(top);
    }
    return (await this.readScroll()).top;
  }

  // Scrolls with the mouse wheel until the target sits on screen between the controls and the player bar.
  async wheelUntilOnScreen(target) {
    const { controls, player, page, scrollArea } = this.utilityEditsQueueTab;
    await scrollArea.hover();
    for (let turn = 0; turn < 40; turn += 1) {
      const [box, bar, playerBox] = await Promise.all([target.boundingBox(), controls.boundingBox(), player.boundingBox()]);
      const floor = playerBox ? playerBox.y : page.viewportSize().height;
      const low = bar.y + bar.height + 24;
      if (box && box.y >= low && box.y + box.height <= floor - 24) return;
      const { top } = await this.readScroll();
      await page.mouse.wheel(0, box ? box.y - (low + floor) / 2 : 400);
      await expect.poll(async () => (await this.readScroll()).top).not.toBe(top);
    }
    throw new Error('The target did not come on screen.');
  }

  // The first row fully below the controls, and its top.
  async readAnchor() {
    const { controls, selectors } = this.utilityEditsQueueTab;
    // parity-check: allow-read-only-measurement-evaluate -- the first row below the controls and its top
    return controls.evaluate((bar, { row }) => {
      const below = bar.getBoundingClientRect().bottom + 4;
      const item = [...document.querySelectorAll(row)].find((candidate) => candidate.getBoundingClientRect().top >= below);
      return { id: item.getAttribute('data-edits-queue-row'), top: item.getBoundingClientRect().top };
    }, selectors);
  }

  // Every animation frame for `ms`, the given row's top (null while it is not mounted).
  async sampleRowTops(id, ms) {
    const selector = this.utilityEditsQueueTab.rowSelector(id);
    // parity-check: allow-read-only-measurement-evaluate -- sample one row's top every frame
    return this.utilityEditsQueueTab.page.evaluate(({ rowSelector, duration }) => new Promise((resolve) => {
      const tops = [];
      const startedAt = performance.now();
      const sample = () => {
        const row = document.querySelector(rowSelector);
        tops.push(row ? row.getBoundingClientRect().top : null);
        if (performance.now() - startedAt < duration) requestAnimationFrame(sample);
        else resolve(tops);
      };
      requestAnimationFrame(sample);
    }), { rowSelector: selector, duration: ms });
  }

  // The controls line (Grouped/Flat, selection, bulk actions, Write) stays at the top of the scroll area while a
  // long list scrolls under it: flush with the area's top, usable, and no row hidden beneath it.
  async expectControlsPinnedWhileScrolling() {
    const { controls, scrollArea, player, selectors } = this.utilityEditsQueueTab;
    const { max } = await this.readScroll();
    expect(max, 'the Edits Queue list is long enough to scroll').toBeGreaterThan(0);
    expect(await this.wheelDown(8), 'scrolled well into the list').toBeGreaterThan(4000);
    const assertPinned = async () => {
      const [bar, box] = await Promise.all([controls.boundingBox(), scrollArea.boundingBox()]);
      expect(Math.abs(bar.y - box.y), 'the controls sit at the top of the scroll area').toBeLessThanOrEqual(1);
      // parity-check: allow-read-only-measurement-evaluate -- what is drawn at the first row below the controls
      const covered = await controls.evaluate((node, { row }) => {
        const bottom = node.getBoundingClientRect().bottom;
        const item = [...document.querySelectorAll(row)].find((candidate) => candidate.getBoundingClientRect().bottom > bottom + 4);
        const rect = item.getBoundingClientRect();
        const probe = document.elementFromPoint(rect.left + 8, Math.max(rect.top, bottom) + 2);
        return { underBar: Boolean(probe && node.contains(probe)), inRow: Boolean(probe && item.contains(probe)) };
      }, selectors);
      expect(covered, 'the first row below the controls is not under them').toEqual({ underBar: false, inRow: true });
      // Nor do they sit on the player bar.
      const playerBox = await player.boundingBox();
      if (playerBox) expect(bar.y + bar.height, 'the controls end above the player bar').toBeLessThanOrEqual(playerBox.y);
    };
    await assertPinned();
    // While pinned the controls still answer: Flat, then Grouped again.
    for (const name of ['Flat', 'Grouped']) {
      await this.utilityEditsQueueTab.viewButton(name).click();
      await expect(this.utilityEditsQueueTab.viewButton(name)).toHaveAttribute('aria-pressed', 'true');
      await expect(controls).toBeInViewport();
    }
    const before = (await this.readScroll()).top;
    expect(await this.wheelDown(4), 'scrolled further down').toBeGreaterThan(before);
    await assertPinned();
  }

  // The user's place holds: scrolled into the first kind, the row at the top of the list stays exactly where it
  // is while that kind's next page arrives and mounts; and a kind further down, closed and opened again, moves
  // neither its own heading nor the rows above it.
  async expectPlaceKeptWhileLoadingAndExpanding(kind = 'case') {
    const { page, kindGroups, scrollArea } = this.utilityEditsQueueTab;
    await this.utilityEditsQueueTab.viewButton('Grouped').click();
    await this.wheelToEnd(-1);
    // A long kind reads its next page while its loaded end is still a few screens away, so that end is never
    // reached by scrolling. Scroll into the kind until it asks for its next page; the network is slowed meanwhile,
    // so the page is still on its way when the row at the top is read. Earlier scrolling may have read several of
    // its pages already, so its loaded end can lie any distance down: scroll until it asks, or the list ends.
    const session = await page.context().newCDPSession(page);
    let anchor;
    let loadingTops;
    try {
      await session.send('Network.enable');
      await session.send('Network.emulateNetworkConditions', { offline: false, latency: 2000, downloadThroughput: -1, uploadThroughput: -1 });
      let asked = null;
      const nextPageAsked = page.waitForRequest((request) => new URL(request.url()).pathname
        === `/api/musicbrainz/corrections/edits/${kind}` && new URL(request.url()).searchParams.has('after'), { timeout: 30000 })
        .then((request) => { asked = request; return request; });
      await scrollArea.hover();
      while (!asked) {
        const { top, max } = await this.readScroll();
        if (top >= max - 1) break;
        await page.mouse.wheel(0, 400);
        await expect.poll(async () => (await this.readScroll()).top).not.toBe(top);
      }
      const request = await nextPageAsked;
      let answeredAt = 0;
      const nextPage = request.response().then((response) => { answeredAt = Date.now(); return response; });
      anchor = await this.readAnchor();
      const anchoredAt = Date.now();
      // Every frame until the page has arrived and settled, the anchor row's top is read.
      const whileLoading = this.sampleRowTops(anchor.id, 4000);
      await nextPage;
      expect(answeredAt, 'the page arrives after the row at the top was read').toBeGreaterThan(anchoredAt);
      loadingTops = await whileLoading;
    } finally {
      await session.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
      await session.detach();
    }
    expect(loadingTops.filter((top) => top === null), 'the row stays mounted while the page arrives').toEqual([]);
    expect(Math.max(...loadingTops.map((top) => Math.abs(top - anchor.top))), 'loading a page never moves the row').toBeLessThanOrEqual(1);
    // A kind lower in the list: its heading brought on screen, then closed and opened again by a click. Its heading
    // must be reachable, so the kind just above it is not the long one, whose end keeps moving away as it reads on.
    // parity-check: allow-read-only-measurement-evaluate -- the kinds in their order
    const names = await kindGroups.evaluateAll((groups) => groups.map((group) => group.getAttribute('data-edits-queue-kind-group')));
    const own = names.indexOf(kind);
    expect(own, 'the long kind is listed').toBeGreaterThanOrEqual(0);
    const below = names[own + 2];
    expect(below, `a kind two places below the long one (listed: ${names.join(', ')})`).toBeTruthy();
    const summary = this.utilityEditsQueueTab.kindSummary(below);
    await this.wheelUntilOnScreen(summary);
    const above = await this.readAnchor();
    const headingTop = (await summary.boundingBox()).y;
    for (const step of ['close', 'open']) {
      const expanding = this.sampleRowTops(above.id, 1500);
      await summary.click();
      const tops = await expanding;
      expect(Math.max(...tops.map((top) => Math.abs(top - above.top))), `${step} a kind below never moves the rows above it`).toBeLessThanOrEqual(1);
      expect(Math.abs((await summary.boundingBox()).y - headingTop), `${step} keeps the kind's heading in place`).toBeLessThanOrEqual(1);
    }
    expect((await this.readAnchor()).id, 'the same row is still first on screen').toBe(above.id);
    return { anchor: anchor.id, frames: loadingTops.length, kindBelow: below };
  }
}
