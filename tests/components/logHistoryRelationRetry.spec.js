const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner decision (c), approved 11-28 without a mockup: a failing background relation catch-up's Log History entry
// carries the owner's Retry, built from the shared button component with no page-local styles.
const root = path.join(__dirname, '../..');
const runtime = file => path.join(root, 'music_app/static/js/runtime', file);
const failingEntry = {
  id: 'catch-up', action: 'Relation catch-up failed', event_type: 'relation_catch_up', retryable: true,
  level: 'error', source: 'relations', error: 'RuntimeError: database unavailable', timestamp: '2026-11-28T10:00:00+00:00',
};

async function mountLogHistoryEntry(page, { allowed }) {
  // Component-only inputs: the entry, the actor's grant and the retry endpoint's answer.
  await page.setContent('<!doctype html><html><body><section class="utility-detail" id="detail"></section></body></html>');
  for (const file of ['button-component.css', 'runtime/alert-components.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.evaluate(({ allowed }) => {
    window.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
    window.formatLogHistoryTimestamp = value => String(value || '');
    window.state = { utility: { activeTab: 'log-history', allowedActions: { 'library.logs.read': true, 'library.relations.retry': allowed } } };
    window.retryPosts = [];
    window.releaseRetry = null;
    window.fetch = (url, options) => {
      window.retryPosts.push({ url, method: options?.method });
      return new Promise(resolve => {
        window.releaseRetry = () => resolve({ ok: true, json: async () => ({ ok: true, started: true }) });
      });
    };
  }, { allowed });
  for (const file of ['alert-components.js', 'utility-log-history-query.js', 'utility-log-history-ui.js']) {
    await page.addScriptTag({ path: runtime(file) });
  }
  await page.evaluate((entry) => {
    window.renderUtilityLogHistory = () => {
      document.getElementById('detail').innerHTML = buildUtilityLogHistoryConsole({
        items: [entry], selectedEventId: entry.id, loading: false,
      });
    };
    document.addEventListener('click', event => {
      const action = event.target.closest('[data-log-history-action]')?.getAttribute('data-log-history-action');
      if (action === 'retry-relation-catch-up') handleUtilityLogHistoryAction(action);
    });
    window.renderUtilityLogHistory();
  }, failingEntry);
}

test('the owner retries a failing relation catch-up from its Log History entry', async ({ page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await mountLogHistoryEntry(page, { allowed: true });

  const retry = page.getByRole('button', { name: 'Retry the relation catch-up', exact: true });
  await expect(retry).toBeVisible();
  await expect(retry).toHaveText('Retry');
  await expect(retry).toHaveClass(/\bui-button\b/);
  await expect(retry).toBeEnabled();

  await retry.click();
  await expect(page.getByRole('button', { name: 'Retry the relation catch-up', exact: true })).toBeDisabled();
  expect(await page.evaluate(() => window.retryPosts)).toEqual([{ url: '/library/relations/retry', method: 'POST' }]);

  await page.evaluate(() => window.releaseRetry());
  await expect(page.getByRole('button', { name: 'Retry the relation catch-up', exact: true })).toBeEnabled();
  expect(errors).toEqual([]);
});

test('without the relation retry capability the entry shows no Retry', async ({ page }) => {
  await mountLogHistoryEntry(page, { allowed: false });

  await expect(page.getByRole('heading', { name: 'Relation catch-up failed' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry the relation catch-up' })).toHaveCount(0);
});
