// TEMPORARY forced repro for FTC-PERMISSIONS-007 (removed before the pull request leaves draft).
// The test's /account navigation is held until the signed-in page's own /status poll has been refused
// 401 after the expiry (or 4 s, longer than the 3 s idle poll interval, when nothing on the page polls).
import { signIn } from '../actions/authActions.js';
import { databaseAction, expect, test } from '../support/baseFixtures.js';

async function holdAccountUntilStatusRefused(page) {
  let release;
  const released = new Promise((resolve) => {
    release = resolve;
    setTimeout(() => resolve('no /status poll within 4 s'), 4000);
  });
  const onResponse = (response) => {
    if (new URL(response.url()).pathname === '/status' && response.status() === 401) release('/status refused 401');
  };
  page.on('response', onResponse);
  await page.route('**/account', async (route) => {
    const reason = await released;
    console.log(`[forced-repro] /account released: ${reason}`);
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.continue().catch((error) => console.log(`[forced-repro] continue failed: ${error.message}`));
  });
  return async () => {
    page.off('response', onResponse);
    await page.unrouteAll({ behavior: 'ignoreErrors' });
  };
}

for (let attempt = 1; attempt <= 3; attempt += 1) {
  test(`FTC-PERMISSIONS-007 FORCED gallery left open: the refused poll aborts the navigation (${attempt})`, async ({ page }) => {
    await signIn(page);
    await databaseAction('expire-owner-sessions');
    const cleanup = await holdAccountUntilStatusRefused(page);
    const navigation = await page.goto('/account').then(() => 'loaded', (error) => error.message);
    console.log(`[forced-repro] gallery left open: ${navigation.split('\n')[0]} final=${page.url()}`);
    expect(navigation).toContain('net::ERR_ABORTED');
    await cleanup();
  });

  test(`FTC-PERMISSIONS-007 FORCED gallery left first: the navigation is not aborted (${attempt})`, async ({ page }) => {
    await signIn(page);
    await page.goto('about:blank');
    await databaseAction('expire-owner-sessions');
    const cleanup = await holdAccountUntilStatusRefused(page);
    const html = await page.goto('/account');
    expect(html.status()).toBe(401);
    await expect(page.getByText('Authentication required.')).toBeVisible();
    await cleanup();
  });
}
