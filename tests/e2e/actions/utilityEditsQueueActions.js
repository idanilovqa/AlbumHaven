import { expect } from '@playwright/test';

// Settings → Edits Queue (MusicBrainz Delivery 2): the Data Correction kinds and their tables.
export class UtilityEditsQueueActions {
  constructor(utilityEditsQueueTab) {
    this.utilityEditsQueueTab = utilityEditsQueueTab;
  }

  async waitForKind(kind, options = {}) {
    await this.utilityEditsQueueTab.kindGroup(kind).waitFor({ state: 'visible', timeout: options.timeout || 60000 });
  }

  // Waits until a kind's first page of changes is visible.
  async openKindFirstPage(kind, options = {}) {
    await this.utilityEditsQueueTab.kindRows(kind).first().waitFor({ state: 'visible', timeout: options.timeout || 60000 });
  }

  // The queue is usable: its kinds are listed and the given kind shows its first change, filled in.
  async waitForUsable(kind, options = {}) {
    await expect(this.utilityEditsQueueTab.kindRows(kind).first()).toContainText('→', { timeout: options.timeout || 60000 });
  }

  // Every open kind lists its rows filled in (artist, album, field and change), none still loading, and only the
  // rows near the screen are mounted however many are listed.
  async expectOpenKindsFilledIn({ maxMounted }) {
    const { openKindGroups, selectors } = this.utilityEditsQueueTab;
    // parity-check: allow-read-only-measurement-evaluate -- read each open kind's mounted rows and their cells
    const kinds = await openKindGroups.evaluateAll((groups, { row, filledCells }) => groups.map((group) => {
      const rows = [...group.querySelectorAll(row)];
      return {
        kind: group.getAttribute('data-edits-queue-kind-group'),
        loading: /Loading…/.test(group.textContent),
        mounted: rows.length,
        empty: rows.filter((item) => !filledCells.every((cell) => item.querySelector(cell)?.textContent.trim())).length,
      };
    }), selectors);
    expect(kinds.length, 'the open kinds').toBeGreaterThan(0);
    for (const { kind, loading, mounted, empty } of kinds) {
      expect({ kind, loading, empty }, `${kind} rows are filled in`).toEqual({ kind, loading: false, empty: 0 });
      expect(mounted, `${kind} mounts its first rows`).toBeGreaterThan(0);
    }
    const total = kinds.reduce((sum, { mounted }) => sum + mounted, 0);
    expect(total, 'only the rows near the screen are mounted').toBeLessThanOrEqual(maxMounted);
    return { kinds: kinds.length, mounted: total };
  }

  // The text of each listed row of a kind, once its first row is filled in.
  async readKindRows(kind, options = {}) {
    await this.waitForUsable(kind, options);
    // Each row's visible text, whitespace collapsed.
    return (await this.utilityEditsQueueTab.kindRows(kind).allInnerTexts()).map((text) => text.replace(/\s+/g, ' ').trim());
  }

  async openSection(name) {
    await this.utilityEditsQueueTab.section(name).click();
    await expect(this.utilityEditsQueueTab.section(name)).toHaveAttribute('aria-selected', 'true');
  }

  // An Edit Tags save the server never took: its own kind lists its change approved, with no decision of its own,
  // and Write to files is usable and counts it. Returns the kind's rows' text.
  async expectUnsavedSaveListed({ artist, album, field, to, timeout = 30000 }) {
    const tab = this.utilityEditsQueueTab;
    await expect(tab.kindGroup('unsaved_edit')).toContainText('Edit Tags: not saved yet', { timeout });
    const rows = tab.kindRows('unsaved_edit');
    await expect(rows.first()).toBeVisible({ timeout });
    const texts = await rows.allTextContents();
    for (const text of texts) {
      for (const part of [artist, album, field, '→', to]) expect(text, 'each row names its album, field and new value').toContain(part);
    }
    await expect(tab.kindRowActions('unsaved_edit'), 'no Approve or Undo of its own').toHaveCount(0);
    await expect(tab.writeButton).toBeEnabled();
    await expect(tab.writeButton).toHaveText(/^Write to files \(\d+\)$/);
    return texts;
  }

  async writeToFiles() {
    await this.utilityEditsQueueTab.writeButton.click();
  }

  async expectNoUnsavedSaves(options = {}) {
    await expect(this.utilityEditsQueueTab.kindGroup('unsaved_edit')).toHaveCount(0, { timeout: options.timeout || 30000 });
  }

  // The MusicBrainz Look Up tab shows its list or its empty state, never the "unavailable" alert.
  async openLookUpTab() {
    const { body } = this.utilityEditsQueueTab;
    const tab = (name) => this.utilityEditsQueueTab.tab(name);
    await tab('MusicBrainz Look Up').click();
    await expect(tab('MusicBrainz Look Up')).toHaveAttribute('aria-selected', 'true');
    await expect(body).not.toContainText('Loading the Edits Queue', { timeout: 60000 });
    await expect(body.getByRole('alert')).toHaveCount(0);
    await expect(body).not.toContainText('Edits Queue unavailable');
  }

  // Whether this app can run a look up (enrichment on), as the server answers the tab's own read.
  async lookUpsRun() {
    const response = await this.utilityEditsQueueTab.page.request.get('/api/musicbrainz/lookups', { headers: { Accept: 'application/json' } });
    expect(response.ok()).toBe(true);
    return (await response.json()).queue_available;
  }

  async expectNoLookUpsWaiting() {
    await this.openLookUpTab();
    await expect(this.utilityEditsQueueTab.body).toContainText(await this.lookUpsRun()
      ? 'No MusicBrainz look ups are waiting.' : 'MusicBrainz look ups are not running, so none can be queued.');
    await expect(this.utilityEditsQueueTab.lookups).toHaveCount(0);
  }

  async expectLookUpWaiting(albumTitle) {
    await this.openLookUpTab();
    const { body, lookups } = this.utilityEditsQueueTab;
    await expect(body).toContainText(await this.lookUpsRun()
      ? 'Queued look ups start together an hour after the oldest was added.'
      : 'MusicBrainz look ups are not running, so none can be queued.');
    await expect(lookups).toHaveCount(1);
    await expect(lookups.first()).toBeVisible();
    await expect(lookups.first()).toContainText(albumTitle);
    await expect(lookups.first()).toContainText(/Release .* — queued /);
    await expect(this.utilityEditsQueueTab.removeLookUpButton(albumTitle)).toBeEnabled();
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
    const { controls, rows, scrollArea, player, selectors } = this.utilityEditsQueueTab;
    const { max } = await this.readScroll();
    expect(max, 'the Edits Queue list is long enough to scroll').toBeGreaterThan(0);
    expect(await this.wheelToEnd(1)).toBeGreaterThan(0);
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
    await expect(rows.last()).toBeInViewport();
    // While pinned the controls still answer: Flat, then Grouped again.
    for (const name of ['Flat', 'Grouped']) {
      await this.utilityEditsQueueTab.viewButton(name).click();
      await expect(this.utilityEditsQueueTab.viewButton(name)).toHaveAttribute('aria-pressed', 'true');
      await expect(controls).toBeInViewport();
    }
    await this.wheelToEnd(1);
    await assertPinned();
  }

  // The user's place holds: scrolled into the first kind, the row at the top of the list stays exactly where it
  // is while that kind's next page arrives and mounts; and a kind further down, closed and opened again, moves
  // neither its own heading nor the rows above it.
  async expectPlaceKeptWhileLoadingAndExpanding(kind = 'case') {
    const { page, kindGroups } = this.utilityEditsQueueTab;
    await this.utilityEditsQueueTab.viewButton('Grouped').click();
    await this.wheelToEnd(-1);
    // Scroll until the kind's last mounted row comes on screen: its next page is read and mounted.
    const nextPage = page.waitForResponse((response) => new URL(response.url()).pathname
      === `/api/musicbrainz/corrections/edits/${kind}` && new URL(response.url()).searchParams.has('after'), { timeout: 30000 });
    await this.wheelUntilOnScreen(this.utilityEditsQueueTab.kindRows(kind).last());
    const anchor = await this.readAnchor();
    // Every frame until the page has arrived and settled, the anchor row's top is read.
    const whileLoading = this.sampleRowTops(anchor.id, 4000);
    await nextPage;
    const loadingTops = await whileLoading;
    expect(loadingTops.filter((top) => top === null), 'the row stays mounted while the page arrives').toEqual([]);
    expect(Math.max(...loadingTops.map((top) => Math.abs(top - anchor.top))), 'loading a page never moves the row').toBeLessThanOrEqual(1);
    // The kind after it: its heading brought on screen, then closed and opened again by a click.
    // parity-check: allow-read-only-measurement-evaluate -- the kinds in their order
    const names = await kindGroups.evaluateAll((groups) => groups.map((group) => group.getAttribute('data-edits-queue-kind-group')));
    const below = names[names.indexOf(kind) + 1];
    expect(below, 'a kind below the row').toBeTruthy();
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
