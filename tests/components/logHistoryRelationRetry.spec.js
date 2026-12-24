const { test, expect, json } = require('./sdk');
const fixture = require('./sdk/fixtures/Button/relation-retry.json');

// Owner decision (c), approved 11-28 without a mockup: a failing background relation catch-up's Log History entry
// carries the owner's Retry, built from the shared button component with no page-local styles.
const LOG_HISTORY = ['js/runtime/utility-log-history-ui.js', 'js/runtime/bootstrap-event-handlers.js'];

test('the owner retries a failing relation catch-up from its Log History entry', async ({ mount }) => {
  let answer;
  const { page, backend } = await mount('Button', {
    fixture: 'Button/relation-retry', modules: LOG_HISTORY,
    backend: (b) => { answer = b.post('/library/relations/retry').hold(); },
  });

  const retry = page.getByRole('button', { name: 'Retry the relation catch-up', exact: true });
  await expect(retry).toBeVisible();
  await expect(retry).toHaveText('Retry');
  await expect(retry).toHaveClass(/\bui-button\b/);
  await expect(retry).toBeEnabled();

  await retry.click();
  await expect(retry).toBeDisabled();
  await answer.arrived();
  expect(await backend.calls('POST')).toMatchObject([{ path: '/library/relations/retry', headers: { accept: 'application/json' } }]);

  await answer.resolve(json({ ok: true, started: true }));
  await expect(retry).toBeEnabled();
  expect(await backend.calls('POST')).toHaveLength(1);
});

test('without the relation retry capability the entry shows no Retry', async ({ mount }) => {
  const [history] = fixture.responses;
  const { page } = await mount('Button', {
    fixture: 'Button/relation-retry', modules: LOG_HISTORY,
    backend: b => b.get(history.path).json({ ...history.body, allowed_actions: { 'library.logs.read': true } }),
  });

  await expect(page.getByRole('heading', { name: 'Relation catch-up failed' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry the relation catch-up' })).toHaveCount(0);
});
