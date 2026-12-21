import { expect, test } from '../support/baseFixtures.js';
import { AppBarActions, ArtistFamilyActions, NavigationPanelActions } from '../actions/index.js';
import { AppBar, ArtistFamily, NavigationPanel } from '../poms/index.js';
import { removeRelationIndex } from '../helpers/postgresProjectionFixture.js';
import { temporarilyRevokeRuntimeInsertPrivileges } from '../helpers/postgresPrivilegeHelpers.js';
import { expectTimingBudget, performanceTimingBudget } from '../helpers/timingBudget.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// FTC-RELATIONS-RETRY-001 (U6.3a, owner 2026-12-04): a scan never rebuilds the artist relations inline. With the
// relation index missing and start-up readiness failed, the status button's scan hands them to the start-up
// owner's retry and finishes; the retry's wait shows in /status and in the status indicator while the failure
// stays shown; its attempt then fills the open artist page's family and gallery without a reload, and a search
// meanwhile keeps its budget. The case owns its database, so the removed index stays with it.
// The artist tree, and an artist's family from shared album credits, show with or without relations. Only the
// relation index adds the shared owner "Control Signal Lead / Control Signal Partner" to Control Signal Lead's
// family (diagnostic runs 47695589556 and 47698548996; FTC-ARTIST-FAMILY-015 expects it with relations).
const CONTROL_LEAD = 'Control Signal Lead';
const CONTROL_PARTNER = 'Control Signal Partner';
const CONTROL_OWNER = 'Control Signal Lead / Control Signal Partner';
const CONTROL_LEAD_SOLO = 'Control Lead Solo';
const CONTROL_PARTNER_SOLO = 'Control Partner Solo';
const SEARCH_ALBUM = 'Two Track Rarity Fixture';
const ROOT_GALLERY_URL = '/?surface=albums';
const RETRY_PHASE = 'Retrying artist relations in 10 s (attempt 1 of 5)';
// The notice names start-up readiness's own failure: its write to the relation index was refused.
const RETRY_NOTICE = /^Library relationships could not be prepared \(.*permission denied.*\); retrying in 10 s \(attempt 1 of 5\)\.$/su;
// Start-up readiness waits 5 s before its relation work, then fails at once on the refused write.
const STARTUP_FAILURE_BOUND_MS = 60_000;
// The retry waits 10 s, then rebuilds the functional library's relations in well under 10 s on a hosted runner.
const RETRY_FILL_BOUND_MS = 60_000;
const SEARCH_BUDGET = performanceTimingBudget('search-browse.searchBrowseReadyMs');

test('FTC-RELATIONS-RETRY-001 a scan hands missing relations to the start-up retry, which fills the open page live', { tag: ['@area:gallery-search', '@runner-exclusive'] }, async ({
  freshBrowserSession,
  managedAppLifecycle,
  page,
  stepLogger,
}, testInfo) => {
  test.setTimeout(240_000);
  const writeRefusal = await temporarilyRevokeRuntimeInsertPrivileges(['library.local_relation_projection_entries']);
  let session = null;
  let appBarActions = null;
  let artistFamilyActions = null;
  try {
    await stepLogger.step('Start with no relation index while start-up readiness cannot write one', async () => {
      await removeRelationIndex();
      await page.goto('about:blank');
      await managedAppLifecycle.restart();
      session = await freshBrowserSession.create();
      appBarActions = new AppBarActions(new AppBar(session.page, testInfo));
      artistFamilyActions = new ArtistFamilyActions(new ArtistFamily(session.page, testInfo));
      await session.galleryActions.goto(ROOT_GALLERY_URL);
      await expect.poll(
        async () => (await session.galleryActions.readRelationProjectionReadiness()).rebuildReason,
        { timeout: STARTUP_FAILURE_BOUND_MS },
      ).toBe('startup_rebuild_failed');
    });
  } finally {
    await writeRefusal.restore();
  }

  await stepLogger.step('Without relations the shared owner is missing from the open artist family', async () => {
    const navigationPanelActions = new NavigationPanelActions(new NavigationPanel(session.page, testInfo));
    await navigationPanelActions.selectSidebarArtistByName(CONTROL_LEAD);
    await navigationPanelActions.waitForSidebarSelection(CONTROL_LEAD);
    await session.galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_LEAD, CONTROL_LEAD_SOLO);
    await artistFamilyActions.waitForViewReady(CONTROL_LEAD);
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(CONTROL_LEAD);
    expect([...await artistFamilyActions.readChipTexts()].sort(), 'No relations: no shared owner in the family.')
      .toEqual([CONTROL_LEAD, CONTROL_PARTNER].sort());
  });

  await stepLogger.step('The status button scan hands the relations to the start-up retry', async () => {
    await appBarActions.triggerIncrementalScan();
    await expect.poll(
      async () => (await session.galleryActions.galleryPage.readStatusPayload()).relation_projection?.scan_handed_to,
      { timeout: 60_000 },
    ).toBe('startup_retry');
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

  await stepLogger.step('A search in another tab while the retry waits keeps its budget', async () => {
    const searchTab = await freshBrowserSession.create({ tabOf: session });
    await searchTab.galleryActions.goto(ROOT_GALLERY_URL);
    expect((await searchTab.galleryActions.galleryPage.readStatusPayload()).relations_in_progress,
      'The search runs while the retry waits.').toBe(true);
    let submittedAt = 0;
    await searchTab.searchToolbarActions.search(SEARCH_ALBUM, {
      submitWithEnter: true,
      recordSubmissionBoundary() { submittedAt = performance.now(); },
    });
    await searchTab.searchToolbarActions.waitForQuery(SEARCH_ALBUM);
    expectTimingBudget(expect, performance.now() - submittedAt, SEARCH_BUDGET, 'Search during the relation retry');
    await searchTab.galleryActions.waitForAlbumVisible(SEARCH_ALBUM);
    await searchTab.page.close();
  });

  await stepLogger.step('The retry fills the open artist page\'s family and gallery without a reload', async () => {
    const navigations = [];
    session.page.on('framenavigated', (frame) => { if (frame === session.page.mainFrame()) navigations.push(frame.url()); });
    await expect.poll(async () => (await artistFamilyActions.readPanelState()).chipTexts, { timeout: RETRY_FILL_BOUND_MS })
      .toContain(CONTROL_OWNER);
    await artistFamilyActions.waitForViewReady(CONTROL_LEAD);
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(CONTROL_LEAD);
    expect([...await artistFamilyActions.readChipTexts()].sort()).toEqual([CONTROL_LEAD, CONTROL_PARTNER, CONTROL_OWNER].sort());
    await session.galleryActions.scrollToAlbumUnderHeading(CONTROL_PARTNER, CONTROL_PARTNER_SOLO);
    await session.galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_PARTNER, CONTROL_PARTNER_SOLO);
    expect(navigations, 'The page filled in place, without a reload.').toEqual([]);
    // The scan finishes once the relations are published; its hand-off stays the only one.
    await expect.poll(async () => {
      const status = await session.galleryActions.galleryPage.readStatusPayload();
      return {
        ready: status.relation_projection?.ready,
        startupRebuilt: status.relation_projection?.startup_rebuilt,
        scanHandedTo: status.relation_projection?.scan_handed_to,
        scanInProgress: status.scan_in_progress,
        inProgress: status.relations_in_progress,
        error: status.last_error || '',
      };
    }, { timeout: RETRY_FILL_BOUND_MS }).toEqual({
      ready: true, startupRebuilt: true, scanHandedTo: 'startup_retry', scanInProgress: false, inProgress: false, error: '',
    });
  });
});
