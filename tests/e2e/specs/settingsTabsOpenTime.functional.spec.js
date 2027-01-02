import { expect, test } from '../support/baseFixtures.js';

// Owner (2026-12-05): "all settings tab seem to be loading longer than they should". Each Settings tab shows
// its content without a noticeable wait: the first open reads only its own data, once; opening it again reads
// nothing; and each open is ready within the approved Utilities readiness ceiling (500 ms target + 200 ms
// grace), measured in the page from the click to the tab's ready content.
const READY_CEILING_MS = 700;
const TAB_DATA = {
  rules: [/^\/utilities\/rules$/],
  loops: [/^\/utilities\/loops$/],
  'log-history': [/^\/utilities\/log-history\?/],
  integrations: [/^\/utilities\/integrations$/],
  appearance: [],
  'problematic-files': [],
};

test('FTC-SETTINGS-TABS-001 every Settings tab opens at once and reads only its own data, once', { tag: ['@area:settings', '@runner-exclusive'] }, async ({
  galleryActions,
  page,
  settingsModalAppBarActions,
  utilityProblematicFilesActions,
  utilityRulesActions,
  utilityLoopsActions,
  utilityLogHistoryActions,
  utilityIntegrationsActions,
  utilityAppearanceActions,
  utilityTabBarActions,
  stepLogger,
}) => {
  const ready = {
    'problematic-files': (o) => utilityProblematicFilesActions.waitForReady(o),
    rules: (o) => utilityRulesActions.waitForReady(o),
    loops: (o) => utilityLoopsActions.waitForReady(o),
    'log-history': (o) => utilityLogHistoryActions.waitForReady(o),
    integrations: (o) => utilityIntegrationsActions.waitForReady(o),
    appearance: (o) => utilityAppearanceActions.waitForReady(o),
  };
  let requests = null;
  const served = [];
  page.on('request', (request) => {
    if (requests && request.resourceType() === 'fetch') requests.push(new URL(request.url()).pathname + new URL(request.url()).search);
  });
  page.on('requestfinished', (request) => {
    const { requestStart, responseStart, responseEnd } = request.timing();
    const url = new URL(request.url());
    if (request.resourceType() === 'fetch') served.push(`${url.pathname} server ${Math.round(responseStart - requestStart)} ms, total ${Math.round(responseEnd)} ms`);
  });
  await stepLogger.step('Open Settings from the gallery', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityProblematicFilesActions.waitForReady({ timeout: 30_000 });
  });
  const timings = {};
  for (const pass of ['first', 'again']) {
    for (const tab of Object.keys(TAB_DATA)) {
      await stepLogger.step(`${pass === 'first' ? 'Open' : 'Reopen'} ${tab}`, async () => {
        requests = [];
        served.length = 0;
        const clickTiming = await utilityTabBarActions.clickTabTimed(tab);
        await ready[tab]({ timeout: 30_000 });
        const elapsedMs = await clickTiming.elapsedMs();
        expect(elapsedMs, `${pass} ${tab} records its click on the page clock`).not.toBeNull();
        const readyMs = Math.round(elapsedMs);
        const ownReads = requests.filter((url) => TAB_DATA[tab].some((pattern) => pattern.test(url)));
        requests = null;
        timings[`${pass} ${tab}`] = readyMs;
        // Log History opened again shows what it has at once and reads its list anew: an entry recorded meanwhile is in it.
        const expectedReads = pass === 'first' ? TAB_DATA[tab].length : Number(tab === 'log-history');
        expect(ownReads, `${pass} ${tab} reads its own data ${expectedReads ? 'once' : 'not again'}`).toHaveLength(expectedReads);
        expect(readyMs, `${pass} ${tab} is ready within ${READY_CEILING_MS} ms; requests: ${served.splice(0).join('; ')}`)
          .toBeLessThanOrEqual(READY_CEILING_MS);
      });
    }
  }
  await test.info().attach('settings-tab-ready-ms', { body: JSON.stringify(timings), contentType: 'application/json' });
  console.log(`SETTINGS_TAB_READY_MS ${JSON.stringify(timings)}`);
});
