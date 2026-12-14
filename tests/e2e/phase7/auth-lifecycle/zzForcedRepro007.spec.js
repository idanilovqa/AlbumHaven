// TEMPORARY forced repro for FTC-PERMISSIONS-007 (removed before the pull request merges).
// No interception: after the expiry the test waits for the page's own next /status request to leave, then
// starts the test's /account navigation, so the poll's 401 (and its location.assign('/login')) lands while
// that navigation is pending. With nothing polling, it waits 4 s (longer than the 3 s idle poll interval).
import { signIn } from '../actions/authActions.js';
import { databaseAction, expect, test } from '../support/baseFixtures.js';

async function navigateToAccountAsThePollLeaves(page) {
  const poll = await page.waitForRequest((request) => new URL(request.url()).pathname === '/status', { timeout: 4000 })
    .then(() => true, () => false);
  let status = null;
  let error = '';
  try {
    status = (await page.goto('/account'))?.status() ?? 'null response';
  } catch (caught) {
    error = String(caught.message).split('\n')[0];
  }
  await page.waitForLoadState('load').catch(() => {});
  const outcome = { poll, status, error, finalPath: new URL(page.url()).pathname };
  console.log(`[forced-repro] ${JSON.stringify(outcome)}`);
  return outcome;
}

for (let attempt = 1; attempt <= 3; attempt += 1) {
  test(`FTC-PERMISSIONS-007 FORCED gallery left open: the refused poll breaks the navigation (${attempt})`, async ({ page }) => {
    await signIn(page);
    await databaseAction('expire-owner-sessions');
    const outcome = await navigateToAccountAsThePollLeaves(page);
    expect(outcome.poll).toBe(true);
    expect(outcome.status === 401 && !outcome.error && outcome.finalPath === '/account').toBe(false);
  });

  test(`FTC-PERMISSIONS-007 FORCED gallery left first: the navigation returns the 401 page (${attempt})`, async ({ page }) => {
    await signIn(page);
    await page.goto('about:blank');
    await databaseAction('expire-owner-sessions');
    const outcome = await navigateToAccountAsThePollLeaves(page);
    expect(outcome).toEqual({ poll: false, status: 401, error: '', finalPath: '/account' });
    await expect(page.getByText('Authentication required.')).toBeVisible();
  });
}
