import { expect, test } from '../support/baseFixtures.js';
import { AppBarActions, ArtistFamilyActions, NavigationPanelActions } from '../actions/index.js';
import { AppBar, ArtistFamily, NavigationPanel } from '../poms/index.js';
import { removeRelationIndex } from '../helpers/postgresProjectionFixture.js';
import { temporarilyRevokeRuntimeInsertPrivileges } from '../helpers/postgresPrivilegeHelpers.js';
import { expectTimingBudget, performanceTimingBudget } from '../helpers/timingBudget.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';

const DIAG_ARTISTS = ['Control Signal Lead', 'Control Signal Partner', 'Control Signal Lead / Control Signal Partner', 'Signal  Family Lead', 'Signal Family Relative', 'Compilation Signal Lead', 'Neal Morse', 'Transatlantic', 'The Neal Morse Band', 'Sia', 'Soundtrack Signal Guest'];
const DIAG_RECORDS = [];
async function recordSignals(page, label) {
  const summary = {};
  const root = await (await authenticatedPageGet(page, '/view-data?surface=albums&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals')).json();
  summary.root = { artists: (root.artists_sidebar || []).map((a) => [a.artist || a.artist_display, a.count]), families: root.sidebar_families || root.artist_families || null, keys: Object.keys(root).filter((k) => /famil|alias|relat/i.test(k)) };
  for (const artist of DIAG_ARTISTS) {
    const url = `/view-data?surface=albums&artist=${encodeURIComponent(artist)}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;
    const view = await (await authenticatedPageGet(page, url)).json();
    summary[artist] = {
      chips: (view.artist_family_filters || []).map((f) => [f.display_name, f.variation_names]),
      related: view.related_artists, relatedFilter: view.related_filter_artists,
      familyGroups: (view.family_artist_groups || []).map((g) => [g.artist, (g.albums || []).length]),
      primaryGroups: (view.primary_artist_groups || []).map((g) => [g.artist, (g.albums || []).length]),
      selected: view.selected_artist,
    };
  }
  DIAG_RECORDS.push(`RELRETRY-DIAG ${label} ${JSON.stringify(summary)}`);
  console.log(DIAG_RECORDS.at(-1));
}


// FTC-RELATIONS-RETRY-001 (U6.3a, owner 2026-12-04): a scan never rebuilds the artist relations inline. With the
// relation index missing and start-up readiness failed, the status button's scan hands them to the start-up
// owner's retry and finishes; the retry's wait shows in /status and in the status indicator while the failure
// stays shown; its attempt then fills the open artist page's family and gallery without a reload, and a search
// meanwhile keeps its budget. The case owns its database, so the removed index stays with it.
// The artist tree lists every album artist from the gallery membership, relations or not; an artist's family
// (its related artists and their albums) exists only with relations.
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

  await stepLogger.step('DIAG before', async () => { await recordSignals(session.page, 'before'); });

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

  await stepLogger.step('DIAG after', async () => {
    await expect.poll(async () => (await session.galleryActions.galleryPage.readStatusPayload()).relation_projection?.ready, { timeout: RETRY_FILL_BOUND_MS }).toBe(true);
    await recordSignals(session.page, 'after');
  });
  // Diagnostic run only: fail on purpose so the records land in error-context.md.
  throw new Error(DIAG_RECORDS.join(String.fromCharCode(10)));
});
