const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Undo from Log History of an Edits Queue write, on the real Log History console, the shared Button, StatusBadge and
// OnPageAlert, and the shared dialog (partials/app-form-modal.html, showAppFormDialog) with their own stylesheets.
// Undo is hollow and small: the height of the Undone badge it becomes. Fictional sample entries only.
const root = path.join(__dirname, '../..');
const runtime = file => path.join(root, 'music_app/static/js/runtime', file);
const dialogMarkup = fs.readFileSync(path.join(root, 'music_app/templates/partials/app-form-modal.html'), 'utf8')
  .replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const tagWrite = { id: 'e41', action: 'MusicBrainz tags written', source: 'musicbrainz', artist: 'Fixture Band',
  album: 'Harbor Lights', undo_ref: 'tags:41', timestamp: '2026-12-21T10:21:00Z' };
const reason = 'Another file is already named 01 - Glass Stairwell.flac, so nothing was moved back.';
const questions = [{ label: '01 - Lantern Song.flac',
  message: "01 - Lantern Song.flac: Title was changed to 'Lantern Song (Live)' after this. Put back 'Lantern Sng'?" }];

const wholeWrite = { id: 'e50', action: 'MusicBrainz changes written', source: 'musicbrainz', undo_ref: 'run:77',
  message: '345 changes written to 40 albums and 12 loose tracks.', timestamp: '2026-12-21T10:22:00Z' };

async function mountEntry(page, { shown = tagWrite, assess, undo = { status: 200, body: { undone: true } } }) {
  await page.setContent(`<!doctype html><html><body><section class="utility-detail" id="detail"></section>${dialogMarkup}</body></html>`);
  for (const file of ['runtime/non-album-and-player.css', 'button-component.css', 'runtime/alert-components.css', 'dialog-component.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.evaluate(({ entry, assess, undo }) => {
    window.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
    window.formatLogHistoryTimestamp = value => String(value || '');
    window.state = { utility: { activeTab: 'log-history', logHistory: [], allowedActions: { 'library.logs.read': true } } };
    window.getUtilityModalElements = () => ({ overlay: { hidden: false }, detail: document.getElementById('detail') });
    window.showToast = () => {};
    window.queueRefreshes = 0;
    window.refreshEditsQueueAfterChange = () => { window.queueRefreshes += 1; };
    window.undoPosts = [];
    const reply = ({ status, body }) => Promise.resolve({ ok: status < 400, status, json: async () => body });
    window.fetch = (url, options = {}) => {
      if (url.startsWith('/utilities/log-history')) {
        return reply({ status: 200, body: { ok: true, items: [entry], snapshot: 's', revision: '1', allowed_actions: { 'library.logs.read': true } } });
      }
      if (options.method === 'POST') { window.undoPosts.push(JSON.parse(options.body)); return reply(undo); }
      return reply(undo.body.state === 'undoing' && window.undoPosts.length ? undo : assess);
    };
  }, { entry: shown, assess, undo });
  for (const file of ['alert-components.js', 'browser-dialog-helpers.js', 'utility-log-history-query.js', 'utility-log-history-ui.js']) {
    await page.addScriptTag({ path: runtime(file) });
  }
  await page.evaluate(async (id) => {
    window.renderUtilityLogHistory = () => {
      document.getElementById('detail').innerHTML = buildUtilityLogHistoryConsole(getUtilityLogHistoryController().getState());
    };
    document.addEventListener('click', event => {
      const action = event.target.closest('#detail [data-log-history-action]')?.getAttribute('data-log-history-action');
      if (action === 'undo-write') handleUtilityLogHistoryAction(action);
    });
    await selectUtilityLogHistoryEvent(id);
  }, shown.id);
}

// Evidence only: each state of a whole write's entry, in Solid Black.
const { applyFixtureAppearance } = require('./appearanceFixture.js');
async function picture(page, name) {
  const folder = path.join(root, 'test-results/playwright-artifacts/pictures');
  fs.mkdirSync(folder, { recursive: true });
  await applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
  await page.addStyleTag({ content: 'body { margin: 0; padding: 16px; background: var(--panel, #000); color: var(--text, #fff); font-family: "Segoe UI", sans-serif; }' });
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/utilities.css') });
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/button-component.css') });
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(folder, `write-run-${name}-${page.viewportSize().width}.png`) });
}

const box = locator => locator.evaluate(node => {
  const rect = node.getBoundingClientRect();
  return { left: rect.left, right: rect.right, height: Math.round(rect.height), width: window.innerWidth,
    background: getComputedStyle(node).backgroundColor };
});

for (const client of [{ name: 'desktop', viewport: { width: 1280, height: 860 } }, { name: '390 px', viewport: { width: 390, height: 844 } }]) {
  test.describe(`Log History Undo on ${client.name}`, () => {
    test.use({ viewport: client.viewport });

    test('a write is undone from its entry: hollow small Undo, then Undone at the same height', async ({ page }) => {
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await mountEntry(page, { assess: { status: 200, body: { state: 'ready', questions: [] } } });
      const undo = page.getByRole('button', { name: 'Undo this write', exact: true });
      await expect(undo).toBeVisible();
      await expect(undo).toHaveText('Undo');
      await expect(undo).toBeEnabled();
      await expect(undo).toHaveClass(/\bui-button--quiet\b/);
      const shown = await box(undo);
      expect(shown.height, 'the small size, as the Undone badge').toBe(26);
      expect(shown.background, 'hollow, like Cancel').toBe('rgba(0, 0, 0, 0)');
      const middle = locator => locator.evaluate(node => { const { top, height, width } = node.getBoundingClientRect(); return { at: top + height / 2, width }; });
      const [button, icon] = [await middle(undo), await middle(undo.locator('svg.ui-button__icon'))];
      expect(icon.width).toBe(16);
      expect(Math.abs(icon.at - button.at), 'its pictogram sits in the middle').toBeLessThanOrEqual(0.75);
      expect(shown.left).toBeGreaterThanOrEqual(0);
      expect(shown.right).toBeLessThanOrEqual(shown.width);

      await undo.click();
      const badge = page.locator('#detail .ui-status-badge', { hasText: 'Undone' });
      await expect(badge).toBeVisible();
      expect((await box(badge)).height).toBe(shown.height);
      await expect(page.getByRole('button', { name: 'Undo this write' })).toHaveCount(0);
      await expect(page.locator('#app-form-modal')).toBeHidden();
      expect(await page.evaluate(() => window.undoPosts)).toEqual([{ undo_ref: 'tags:41' }]);
      expect(await page.evaluate(() => window.queueRefreshes)).toBe(1);
      expect(errors).toEqual([]);
    });

    test('a whole write counts what it puts back in its Undo, and says at the end what stayed', async ({ page }) => {
      const note = "340 changes put back. The Edits Queue lists them under the state Undone, where Redo brings them back."
        + " Not put back: Harbor Lights, 01 - Lantern Song.flac: the title was changed to 'Lantern Song (Live)' afterwards.";
      const waits = 'Writing to files is turned off on this server. The Undo goes on by itself once it is on again.';
      await mountEntry(page, { shown: wholeWrite, assess: { status: 200, body: { state: 'ready', questions: [] } },
        undo: { status: 200, body: { state: 'undoing', done: 120, total: 345 } } });
      await page.getByRole('button', { name: 'Undo this write', exact: true }).waitFor();
      await picture(page, 'ready');
      await page.getByRole('button', { name: 'Undo this write', exact: true }).click();
      await expect(page.getByRole('button', { name: 'Undoing… 120 of 345', exact: true })).toBeDisabled();
      await picture(page, 'going');
      await mountEntry(page, { shown: wholeWrite, assess: { status: 200, body: { state: 'ready', questions: [] } },
        undo: { status: 200, body: { state: 'undoing', done: 120, total: 345, waits } } });
      const undo = page.getByRole('button', { name: 'Undo this write', exact: true });
      const height = (await box(undo)).height;
      await undo.click();
      const going = page.getByRole('button', { name: 'Undoing… 120 of 345', exact: true });
      await expect(going).toBeDisabled();
      const shown = await box(going);
      expect(shown.height, 'one line, as before').toBe(height);
      const look = await going.evaluate(node => { const style = getComputedStyle(node);
        return { opacity: style.opacity, fills: style.backgroundSize }; });
      expect(look.opacity, 'it works, so it does not look switched off').toBe('1');
      expect(look.fills, '120 of 345').toBe('34.8% 2px, 34.8% 100%');
      expect(shown.right).toBeLessThanOrEqual(shown.width);
      const waiting = await box(page.locator('#detail .on-page-alert', { hasText: waits }));
      expect(waiting.right, 'why it stands still, inside the page').toBeLessThanOrEqual(waiting.width);
      await expect(page.locator('#app-form-modal')).toBeHidden();
      expect(await page.evaluate(() => window.undoPosts)).toEqual([{ undo_ref: 'run:77' }]);
      await picture(page, 'waits');

      await mountEntry(page, { shown: wholeWrite, assess: { status: 200, body: { state: 'undone', note } } });
      await expect(page.locator('#detail .ui-status-badge', { hasText: 'Undone' })).toBeVisible();
      const told = page.locator('#detail .on-page-alert', { hasText: '340 changes put back.' });
      await expect(told).toContainText('01 - Lantern Song.flac');
      expect((await box(told)).right).toBeLessThanOrEqual(shown.width);

      // Activity from elsewhere: its alert keeps the same gap to the log under it as to the alert over it.
      await page.evaluate(() => getUtilityLogHistoryController().markStale('2'));
      const news = page.locator('#detail .on-page-alert', { hasText: 'New activity is available.' });
      await expect(news).toBeVisible();
      const edges = locator => locator.evaluate(node => { const { top, bottom } = node.getBoundingClientRect(); return { top, bottom }; });
      const [first, second, log] = [await edges(told), await edges(news), await edges(page.locator('#detail .console-log'))];
      expect(second.top - first.bottom).toBe(12);
      expect(log.top - second.bottom).toBe(12);
      const lines = await page.locator('#detail .console-log__lines').evaluate(node => [node.scrollWidth, node.clientWidth]);
      expect(lines[0], 'a long line wraps inside its box').toBeLessThanOrEqual(lines[1]);

      await mountEntry(page, { shown: wholeWrite, assess: { status: 200, body: { state: 'undone', note } } });
      await expect(told).toContainText('01 - Lantern Song.flac');
      await picture(page, 'undone');
    });

    test('changed since: the question lists the change, its buttons are small, and Undo goes ahead on its answer', async ({ page }) => {
      await mountEntry(page, { assess: { status: 200, body: { state: 'ready', questions, token: 'a'.repeat(64) } } });
      await page.getByRole('button', { name: 'Undo this write', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Put back these tags?' });
      await expect(dialog).toBeVisible();
      await expect(dialog).toContainText("Title was changed to 'Lantern Song (Live)' after this. Put back 'Lantern Sng'?");
      const cancel = dialog.getByRole('button', { name: 'Cancel', exact: true });
      const confirm = dialog.getByRole('button', { name: 'Undo', exact: true });
      for (const button of [cancel, confirm]) {
        const shown = await box(button);
        expect(shown.height, 'the small size, as the Undone badge').toBe(26);
        expect(shown.right).toBeLessThanOrEqual(shown.width);
      }
      await expect(confirm).toHaveClass(/\bui-button--primary\b/);
      await expect(cancel).toHaveClass(/\bui-button--quiet\b/);

      await cancel.click();
      await expect(dialog).toBeHidden();
      expect(await page.evaluate(() => window.undoPosts)).toEqual([]);
      await expect(page.getByRole('button', { name: 'Undo this write', exact: true })).toBeEnabled();

      await page.getByRole('button', { name: 'Undo this write', exact: true }).click();
      await page.getByRole('dialog', { name: 'Put back these tags?' }).getByRole('button', { name: 'Undo', exact: true }).click();
      await expect(page.locator('#detail .ui-status-badge', { hasText: 'Undone' })).toBeVisible();
      expect(await page.evaluate(() => window.undoPosts)).toEqual([{ undo_ref: 'tags:41', confirm: 'a'.repeat(64) }]);
      // The next dialog is medium again.
      expect(await page.locator('#app-form-submit').getAttribute('class')).toMatch(/\bui-button--medium\b/);
    });

    test('refused: Undo is disabled with the exact reason beside it, within the screen', async ({ page }) => {
      await mountEntry(page, { assess: { status: 200, body: { state: 'refused', reason } } });
      const undo = page.getByRole('button', { name: 'Undo this write', exact: true });
      await expect(undo).toBeDisabled();
      const alert = page.locator('#detail .on-page-alert', { hasText: reason });
      await expect(alert).toBeVisible();
      const shown = await box(alert);
      expect(shown.left).toBeGreaterThanOrEqual(0);
      expect(shown.right).toBeLessThanOrEqual(shown.width);
      await undo.click({ force: true });
      expect(await page.evaluate(() => window.undoPosts)).toEqual([]);
    });

    test('refused at the click: the reason replaces the enabled Undo', async ({ page }) => {
      await mountEntry(page, { assess: { status: 200, body: { state: 'ready', questions: [] } },
        undo: { status: 409, body: { detail: reason } } });
      await page.getByRole('button', { name: 'Undo this write', exact: true }).click();
      await expect(page.locator('#detail .on-page-alert', { hasText: reason })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Undo this write', exact: true })).toBeDisabled();
      expect(await page.evaluate(() => window.queueRefreshes)).toBe(0);
    });

    test('already undone shows Undone; an account that may not read it sees no Undo', async ({ page }) => {
      await mountEntry(page, { assess: { status: 200, body: { state: 'undone' } } });
      await expect(page.locator('#detail .ui-status-badge', { hasText: 'Undone' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Undo this write' })).toHaveCount(0);

      await mountEntry(page, { assess: { status: 403, body: { detail: 'Forbidden' } } });
      await expect(page.getByRole('heading', { name: 'MusicBrainz tags written' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Undo this write' })).toHaveCount(0);
      await expect(page.locator('#detail .ui-status-badge')).toHaveCount(0);
    });
  });
}
