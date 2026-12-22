const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// The open Playback statistics kept their old numbers after a song ended, until the page was opened again. The
// page's own Settings, listen write and numbers run here; the server is a stand-in that counts what it stored.
test('the song just played is counted on the open Playback statistics', async ({ page }) => {
  let stored = 0;
  const statistics = () => ({ full_plays: 86 + stored, partial_plays: 80, total_listening_seconds: 26460 + 240 * stored });
  const errors = await mountPageRuntime(page, ({ path }) => {
    if (path === '/playback/session/complete') { stored += 1; return { ok: true }; }
    if (path === '/utilities/integrations') {
      return { ok: true, integrations: [{ key: 'lastfm', title: 'Last.FM', connected: false, api_configured: true,
        username: 'listener', user_timezone: 'UTC', playback_statistics: statistics() }] };
    }
    if (path === '/utilities/integrations/lastfm/scrobbles') {
      return { ok: true, scrobbled: 0, pending: 0, can_submit: false, playback_statistics: statistics() };
    }
    return null;
  });
  await page.evaluate(() => {
    state.utility.activeTab = 'integrations';
    openUtilityModal();
  });
  await page.clock.runFor(100); // Settings asks for its section after its first painted frame.
  await page.locator('[data-utility-integration-key="lastfm"]').click();
  const number = (label) => page.locator('.settings-playback-statistics dl > div').filter({ hasText: label }).locator('dd');
  await expect(number('Full plays')).toHaveText('86');
  await expect(number('Total listening time')).toHaveText('7 hours 21 minutes');

  // The song ends: the player saves the listen, and the page's short wait for more of them runs out.
  await page.evaluate(() => postPlaybackSession('/playback/session/complete', {
    client_session_id: 'listen-1', title: 'Song', artist: 'Artist', duration_seconds: 240, finished_fully: true }));
  await page.clock.runFor(1000);

  await expect(number('Full plays')).toHaveText('87');
  await expect(number('Total listening time')).toHaveText('7 hours 25 minutes');
  await expect(number('Partial plays')).toHaveText('80');
  await expect(number('Full plays')).toBeVisible();
  expect(errors).toEqual([]);
});
