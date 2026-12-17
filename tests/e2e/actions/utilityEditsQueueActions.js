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
    await this.utilityEditsQueueTab.kindGroup(kind).locator('[data-edits-queue-row]').first()
      .waitFor({ state: 'visible', timeout: options.timeout || 60000 });
  }

  // The queue is usable: its kinds are listed and the given kind shows its first change, filled in.
  async waitForUsable(kind, options = {}) {
    await expect(this.utilityEditsQueueTab.kindGroup(kind).locator('[data-edits-queue-row]').first())
      .toContainText('→', { timeout: options.timeout || 60000 });
  }

  // Every open kind lists its rows filled in (artist, album, field and change), none still loading, and only the
  // rows near the screen are mounted however many are listed.
  async expectOpenKindsFilledIn({ maxMounted }) {
    const kinds = await this.utilityEditsQueueTab.page.evaluate(() => (
      [...document.querySelectorAll('[data-edits-queue-kind-group][open]')].map((group) => {
        const rows = [...group.querySelectorAll('[data-edits-queue-row]')];
        const cell = (row, column) => row.querySelector(`[data-cdt-column="${column}"]`)?.textContent.trim() || '';
        return {
          kind: group.getAttribute('data-edits-queue-kind-group'),
          loading: /Loading…/.test(group.textContent),
          mounted: rows.length,
          empty: rows.filter((row) => !['artist', 'album', 'field', 'change'].every((column) => cell(row, column))).length,
        };
      })));
    expect(kinds.length, 'the open kinds').toBeGreaterThan(0);
    for (const { kind, loading, mounted, empty } of kinds) {
      expect({ kind, loading, empty }, `${kind} rows are filled in`).toEqual({ kind, loading: false, empty: 0 });
      expect(mounted, `${kind} mounts its first rows`).toBeGreaterThan(0);
    }
    const total = kinds.reduce((sum, { mounted }) => sum + mounted, 0);
    expect(total, 'only the rows near the screen are mounted').toBeLessThanOrEqual(maxMounted);
    return { kinds: kinds.length, mounted: total };
  }

  // The MusicBrainz Look Up tab shows its list or its empty state, never the "unavailable" alert.
  async openLookUpTab() {
    const { tab, body } = this.utilityEditsQueueTab;
    await tab('MusicBrainz Look Up').click();
    await expect(tab('MusicBrainz Look Up')).toHaveAttribute('aria-selected', 'true');
    await expect(body).not.toContainText('Loading the Edits Queue', { timeout: 60000 });
    await expect(body.locator('.on-page-alert, [role="alert"]')).toHaveCount(0);
    await expect(body).not.toContainText('Edits Queue unavailable');
  }

  // Whether this app can run a look up (enrichment on): the tab's first line says which.
  async lookUpsRun() {
    return this.utilityEditsQueueTab.page.evaluate(async () => (
      (await (await fetch('/api/musicbrainz/lookups', { headers: { Accept: 'application/json' } })).json()).queue_available));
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
    await expect(body.getByRole('button', { name: `Remove ${albumTitle} from the queue` })).toBeEnabled();
  }

  // The controls line (Grouped/Flat, selection, bulk actions, Write) stays at the top of the scroll area while a
  // long list scrolls under it: flush with the area's top, usable, and no row hidden beneath it.
  async expectControlsPinnedWhileScrolling() {
    const { controls, rows } = this.utilityEditsQueueTab;
    const scrollArea = async () => controls.evaluate((node) => {
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        if (/(auto|scroll)/.test(getComputedStyle(parent).overflowY) && parent.scrollHeight > parent.clientHeight) {
          parent.setAttribute('data-e2e-edits-queue-scroll', '');
          return true;
        }
      }
      return false;
    });
    expect(await scrollArea(), 'the Edits Queue list is long enough to scroll').toBe(true);
    const area = controls.page().locator('[data-e2e-edits-queue-scroll]');
    const scrolled = await area.evaluate((node) => { node.scrollTop = node.scrollHeight; return node.scrollTop; });
    expect(scrolled).toBeGreaterThan(0);
    const assertPinned = async () => {
      const [bar, box] = await Promise.all([controls.boundingBox(), area.boundingBox()]);
      expect(Math.abs(bar.y - box.y), 'the controls sit at the top of the scroll area').toBeLessThanOrEqual(1);
      const covered = await controls.evaluate((bar) => {
        const bottom = bar.getBoundingClientRect().bottom;
        const row = [...document.querySelectorAll('[data-edits-queue-row]')]
          .find((candidate) => candidate.getBoundingClientRect().bottom > bottom + 4);
        const rect = row.getBoundingClientRect();
        const probe = document.elementFromPoint(rect.left + 8, Math.max(rect.top, bottom) + 2);
        return { underBar: Boolean(probe?.closest('.edits-queue-controls')), inRow: Boolean(probe && row.contains(probe)) };
      });
      expect(covered, 'the first row below the controls is not under them').toEqual({ underBar: false, inRow: true });
      // Nor do they sit on the player bar.
      const player = await controls.page().locator('.global-player').boundingBox();
      if (player) expect(bar.y + bar.height, 'the controls end above the player bar').toBeLessThanOrEqual(player.y);
    };
    await assertPinned();
    await expect(rows.last()).toBeInViewport();
    // While pinned the controls still answer: Flat, then Grouped again.
    for (const name of ['Flat', 'Grouped']) {
      await this.utilityEditsQueueTab.viewButton(name).click();
      await expect(this.utilityEditsQueueTab.viewButton(name)).toHaveAttribute('aria-pressed', 'true');
      await expect(controls).toBeInViewport();
    }
    await area.evaluate((node) => { node.scrollTop = node.scrollHeight; });
    await assertPinned();
  }
  // The user's place holds: scrolled into the first kind, the row at the top of the list stays exactly where it
  // is while that kind's next page arrives and mounts, and while a kind below it is closed and opened again.
  async expectPlaceKeptWhileLoadingAndExpanding(kind = 'case') {
    const { page, controls } = this.utilityEditsQueueTab;
    const area = page.locator('[data-e2e-edits-queue-scroll]');
    await expect(area, 'the scroll area found by the pinned-controls step').toHaveCount(1);
    await this.utilityEditsQueueTab.viewButton('Grouped').click();
    await area.evaluate((node) => { node.scrollTop = 0; });
    // Scroll until the kind's last mounted row comes on screen: its next page is read and mounted.
    const nextPage = page.waitForResponse((response) => new URL(response.url()).pathname
      === `/api/musicbrainz/corrections/edits/${kind}` && new URL(response.url()).searchParams.has('after'), { timeout: 30000 });
    await area.evaluate((node, name) => {
      const rows = node.querySelectorAll(`[data-edits-queue-kind-group="${name}"] [data-edits-queue-row]`);
      node.scrollTop += rows[rows.length - 1].getBoundingClientRect().bottom - node.getBoundingClientRect().bottom + 8;
    }, kind);
    const anchorOf = () => controls.evaluate((bar) => {
      const below = bar.getBoundingClientRect().bottom + 4;
      const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().top >= below);
      return { id: row.getAttribute('data-edits-queue-row'), top: row.getBoundingClientRect().top };
    });
    const anchor = await anchorOf();
    // Every frame until the page has arrived and settled, the anchor row's top is read.
    const watch = (ms) => page.evaluate(({ id, ms: duration }) => new Promise((resolve) => {
      const tops = [];
      const startedAt = performance.now();
      const sample = () => {
        const row = document.querySelector(`[data-edits-queue-row="${CSS.escape(id)}"]`);
        tops.push(row ? row.getBoundingClientRect().top : null);
        if (performance.now() - startedAt < duration) requestAnimationFrame(sample);
        else resolve(tops);
      };
      requestAnimationFrame(sample);
    }), { id: anchor.id, ms });
    const whileLoading = watch(4000);
    await nextPage;
    const loadingTops = await whileLoading;
    expect(loadingTops.filter((top) => top === null), 'the row stays mounted while the page arrives').toEqual([]);
    expect(Math.max(...loadingTops.map((top) => Math.abs(top - anchor.top))), 'loading a page never moves the row').toBeLessThanOrEqual(1);
    // A kind below the row, closed and opened again, moves nothing above it.
    const below = await page.evaluate((top) => [...document.querySelectorAll('[data-edits-queue-kind-group]')]
      .map((group) => group.getAttribute('data-edits-queue-kind-group'))
      .find((name) => document.querySelector(`[data-edits-queue-kind-group="${name}"] > summary`).getBoundingClientRect().top > top), anchor.top);
    expect(below, 'a kind below the row').toBeTruthy();
    const summary = page.locator(`[data-edits-queue-kind-group="${below}"] > summary`);
    for (const step of ['close', 'open']) {
      const expanding = watch(1500);
      await summary.evaluate((node) => node.click());
      const tops = await expanding;
      expect(Math.max(...tops.map((top) => Math.abs(top - anchor.top))), `${step} a kind below never moves the row`).toBeLessThanOrEqual(1);
    }
    expect((await anchorOf()).id, 'the same row is still first on screen').toBe(anchor.id);
    return { anchor: anchor.id, frames: loadingTops.length, kindBelow: below };
  }
}
