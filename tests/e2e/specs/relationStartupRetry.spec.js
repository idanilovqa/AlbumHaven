import { expect, test } from '../support/baseFixtures.js';
import { AppBarActions, NavigationPanelActions } from '../actions/index.js';
import { AppBar, NavigationPanel } from '../poms/index.js';
import { removeRelationIndex } from '../helpers/postgresProjectionFixture.js';
import { temporarilyRevokeRuntimeInsertPrivileges } from '../helpers/postgresPrivilegeHelpers.js';
import { expectTimingBudget, performanceTimingBudget } from '../helpers/timingBudget.js';

// FTC-RELATIONS-RETRY-001 (U6.3a, owner 2026-12-04): a scan never rebuilds the artist relations inline. With the
// relation index missing and start-up readiness failed, the status button's scan hands them to the start-up
// owner's retry and finishes; the retry's wait shows in /status and in the status indicator while the failure
// stays shown; its attempt then fills the artist tree and the gallery of the open page without a reload, and a
// search meanwhile keeps its budget. The case owns its database, so the removed index stays with it.
const FIXTURE_ARTIST = 'E2E Rarity Artist';
const FIXTURE_ALBUM = 'Two Track Rarity Fixture';
const ROOT_GALLERY_URL = '/?surface=albums';
const RETRY_PHASE = 'Retrying artist relations in 10 s (attempt 1 of 5)';
// The notice names start-up readiness's own failure: its write to the relation index was refused.
const RETRY_NOTICE = /^Library relationships could not be prepared \(.*permission denied.*\); retrying in 10 s \(attempt 1 of 5\)\.$/su;
// Start-up readiness waits 5 s before its relation work, then fails at once on the revoked write.
const STARTUP_FAILURE_BOUND_MS = 60_000;
// The retry waits 10 s, then rebuilds the functional library's relations in well under 10 s on a hosted runner.
const RETRY_FILL_BOUND_MS = 60_000;
const SEARCH_BUDGET = performanceTimingBudget('search-browse.searchBrowseReadyMs');

test('FTC-RELATIONS-RETRY-001 a scan hands missing relations to the start-up retry, which fills the open page live', { tag: '@area:gallery-search' }, async ({
  freshBrowserSession,
  managedAppLifecycle,
  page,
  stepLogger,
}, testInfo) => {
  test.setTimeout(240_000);
  const writeRefusal = await temporarilyRevokeRuntimeInsertPrivileges(['library.local_relation_projection_entries']);
  let session = null;
  let appBarActions = null;
  let navigationPanelActions = null;
  try {
    await stepLogger.step('Start with no relation index while start-up readiness cannot write one', async () => {
      await removeRelationIndex();
      await page.goto('about:blank');
      await managedAppLifecycle.restart();
      session = await freshBrowserSession.create();
      appBarActions = new AppBarActions(new AppBar(session.page, testInfo));
      navigationPanelActions = new NavigationPanelActions(new NavigationPanel(session.page, testInfo));
      await session.galleryActions.goto(ROOT_GALLERY_URL);
      await expect.poll(
        async () => (await session.galleryActions.readRelationProjectionReadiness()).rebuildReason,
        { timeout: STARTUP_FAILURE_BOUND_MS },
      ).toBe('startup_rebuild_failed');
      expect(await navigationPanelActions.readSidebarArtistNames(), 'No relations: the artist tree is empty.').toEqual([]);
    });
  } finally {
    await writeRefusal.restore();
  }

  await stepLogger.step('The status button scan finishes and hands the relations to the start-up retry', async () => {
    await appBarActions.triggerIncrementalScan();
    await expect.poll(async () => {
      const status = await session.galleryActions.galleryPage.readStatusPayload();
      return [status.scan_in_progress, status.relation_projection?.scan_handed_to];
    }, { timeout: 60_000 }).toEqual([false, 'startup_retry']);
  });

  await stepLogger.step('The retry wait shows in /status and in the status indicator; the failure stays shown', async () => {
    const status = await session.galleryActions.galleryPage.readStatusPayload();
    expect({
      inProgress: status.relations_in_progress,
      phase: status.relations_phase,
      source: status.relations_source,
      reason: status.relation_projection?.rebuild_reason,
    }).toEqual({ inProgress: true, phase: RETRY_PHASE, source: 'setup', reason: 'startup_rebuild_retrying' });
    expect(String(status.last_error || '')).toMatch(RETRY_NOTICE);
    await expect.poll(async () => String(await appBarActions.readStatusTitle() || ''), { timeout: 10_000 })
      .toContain(RETRY_PHASE);
  });

  await stepLogger.step('A search while the retry waits keeps its budget', async () => {
    let submittedAt = 0;
    await session.searchToolbarActions.search(FIXTURE_ALBUM, {
      submitWithEnter: true,
      recordSubmissionBoundary() { submittedAt = performance.now(); },
    });
    await session.searchToolbarActions.waitForQuery(FIXTURE_ALBUM);
    expectTimingBudget(expect, performance.now() - submittedAt, SEARCH_BUDGET, 'Search during the relation retry');
    await session.galleryActions.waitForAlbumVisible(FIXTURE_ALBUM);
    await session.searchToolbarActions.clearSearchWithEnter();
  });

  await stepLogger.step('The retry fills the artist tree and the gallery of the open page without a reload', async () => {
    const navigations = [];
    session.page.on('framenavigated', (frame) => { if (frame === session.page.mainFrame()) navigations.push(frame.url()); });
    await expect.poll(async () => navigationPanelActions.readSidebarArtistNames(), { timeout: RETRY_FILL_BOUND_MS })
      .toContain(FIXTURE_ARTIST);
    await session.galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FIXTURE_ALBUM);
    expect(navigations, 'The page filled in place, without a reload.').toEqual([]);
    const status = await session.galleryActions.galleryPage.readStatusPayload();
    expect({
      ready: status.relation_projection?.ready,
      startupRebuilt: status.relation_projection?.startup_rebuilt,
      scanHandedTo: status.relation_projection?.scan_handed_to,
      inProgress: status.relations_in_progress,
      error: status.last_error || '',
    }).toEqual({ ready: true, startupRebuilt: true, scanHandedTo: 'startup_retry', inProgress: false, error: '' });
  });
});
