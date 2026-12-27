import { expect, test } from '../support/baseFixtures.js';
import {
  evaluateTimingBudget, expectTimingBudget, expectTimingBudgetOutcome, formatTimingBudgetOutcome, performanceTimingBudget,
} from '../helpers/index.js';
import { rewindGalleryProjectionToAnOlderDatabase } from '../helpers/postgresProjectionFixture.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';
import { restartForNextCase } from '../helpers/libraryForNextCase.js';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// FTC-GALLERY-RESTORE-001 (owner, 2026-12-04: "I want the gallery to be updated on the fly on UI, even with restore
// case"). A database restored under the running app leaves the gallery older than everything the change log holds.
// With no save or scan after it, the status poll notices, the app catches the gallery up in the background (one
// album per batch at the test pacing) and the open gallery shows the restored-away album without a reload, while
// the status reports the progress. Searches and album opens keep their budgets meanwhile. The case owns its
// isolated database and restarts the app for the paced catch-up, then restarts it as configured.
const FIXTURE_ARTIST = 'E2E Rarity Artist';
const FIXTURE_ALBUM = 'Two Track Rarity Fixture';
const FIXTURE_YEAR = '2026';
const ROOT_GALLERY_URL = '/?surface=albums';
// The status poll schedules the check at most every 10 s; the catch-up then publishes an album every 100 ms.
const CATCH_UP_BOUND_MS = 120_000;
const SEARCH_BUDGET = performanceTimingBudget('search-browse.searchBrowseReadyMs');
const ALBUM_OPEN_BUDGET = performanceTimingBudget('selected-artist.albumDetailsOpenMs');
// Diagnostic (2026-12-11): an over-target open stalled the page 182 ms right after a catch-up status advanced the
// inventory revision. Every open is profiled at a coarse 1 ms sampling interval; an open over its target attaches
// the profile and its heaviest functions, so the next one names the work.
const PROFILE_SAMPLING_INTERVAL_US = 1000;

function heaviestFunctions(profile, count = 12) {
  const nodes = new Map(profile.nodes.map((node) => [node.id, node.callFrame]));
  const selfMs = new Map();
  profile.samples.forEach((id, index) => {
    const frame = nodes.get(id);
    if (frame.functionName === '(idle)') return;
    const key = `${frame.functionName || '(anonymous)'} ${frame.url.split('/').pop()}:${frame.lineNumber + 1}`;
    selfMs.set(key, (selfMs.get(key) || 0) + (profile.timeDeltas[index + 1] ?? 0) / 1000);
  });
  return [...selfMs].sort((left, right) => right[1] - left[1]).slice(0, count)
    .map(([name, ms]) => `${ms.toFixed(1).padStart(7)} ms  ${name}`).join('\n');
}

test('FTC-GALLERY-RESTORE-001 a database restored under the running app catches the open gallery up live, with progress', { tag: ['@area:gallery-search', '@runner-exclusive'] }, async ({
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const progress = [];
  const unreadStatuses = [];
  const reloads = [];

  try {
    await stepLogger.step('Run the app with the catch-up paced so its progress can be watched', async () => {
      await managedAppLifecycle.restartWithObservableGalleryCatchUp();
      page.on('response', (response) => {
        if (new URL(response.url()).pathname !== '/status') return;
        // A status answer cut off by navigation has no body; it is kept and named if no progress is ever seen.
        response.json().then((status) => {
          if (status.relations_source === 'gallery' && status.relations_in_progress) {
            progress.push([Number(status.relations_processed), Number(status.relations_total)]);
          }
        }, (error) => unreadStatuses.push(String(error)));
      });
    });

    await stepLogger.step('Restore an older database: its gallery predates the album', async () => {
      // The restart's own start-up preparation republishes any scope behind the current generation from a
      // snapshot; a restore under the running app comes after it, so the rewind waits for it to finish.
      await galleryActions.goto(ROOT_GALLERY_URL);
      await galleryActions.waitForStatusResult((status) => {
        if (status?.startup_warmup_complete !== true) {
          throw new Error('the restarted app never finished its start-up preparation');
        }
        return true;
      }, { timeout: CATCH_UP_BOUND_MS });
      await rewindGalleryProjectionToAnOlderDatabase(FIXTURE_ALBUM);
      await galleryActions.goto(ROOT_GALLERY_URL);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
      }), 'the restored gallery still showed the album').toBe(0);
      // A reload requests the document again; the search's own history entries (pushState) request none.
      page.on('request', (request) => {
        if (request.resourceType() === 'document' && request.frame() === page.mainFrame()) reloads.push(request.url());
      });
    });

    await stepLogger.step('While the gallery catches up, a search and an album open keep their budgets', async () => {
      try {
        await expect.poll(() => progress.length, {
          timeout: CATCH_UP_BOUND_MS, message: 'the status never reported the gallery catch-up',
        }).toBeGreaterThan(0);
      } catch (error) {
        error.message += `\nUnread status answers: ${unreadStatuses.join('; ') || 'none'}`;
        throw error;
      }
      let submittedAt = 0;
      await searchToolbarActions.search(FIXTURE_ARTIST, {
        submitWithEnter: true,
        recordSubmissionBoundary() { submittedAt = performance.now(); },
      });
      await searchToolbarActions.waitForQuery(FIXTURE_ARTIST);
      expectTimingBudget(expect, performance.now() - submittedAt, SEARCH_BUDGET, 'Search during the gallery catch-up');

      const profiler = await page.context().newCDPSession(page);
      await profiler.send('Profiler.enable');
      await profiler.send('Profiler.setSamplingInterval', { interval: PROFILE_SAMPLING_INTERVAL_US });
      await profiler.send('Profiler.start');
      const openStartedAt = performance.now();
      await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR });
      await trackModalActions.waitForInteractiveSummary();
      const openOutcome = evaluateTimingBudget(performance.now() - openStartedAt, ALBUM_OPEN_BUDGET);
      const { profile } = await profiler.send('Profiler.stop');
      await profiler.detach();
      const openLabel = 'Album open during the gallery catch-up';
      console.log(formatTimingBudgetOutcome(openLabel, openOutcome));
      if (!openOutcome.targetMet) {
        const heaviest = heaviestFunctions(profile);
        console.log(`Heaviest functions during the open (self time):\n${heaviest}`);
        await test.info().attach('album-open.cpuprofile', { body: JSON.stringify(profile), contentType: 'application/json' });
        await test.info().attach('album-open-heaviest-functions.txt', { body: heaviest, contentType: 'text/plain' });
      }
      expectTimingBudgetOutcome(expect, openOutcome, openLabel);
      await trackModalActions.close();
      // An emptied field commits on Enter (or leaving it); filling it alone keeps the search.
      await searchToolbarActions.clearSearchWithEnter({ timeout: 60_000 });
    });

    await stepLogger.step('The album returns to the open gallery without a reload, and the progress reached its end', async () => {
      await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FIXTURE_ALBUM, { timeout: CATCH_UP_BOUND_MS });
      expect(reloads, 'the page reloaded to show the caught-up gallery').toEqual([]);
      expect(progress.some(([done, total]) => total > 1 && done < total),
        `the status showed no progress part way: ${JSON.stringify(progress)}`).toBe(true);
      await expect.poll(async () => (await page.request.get('/status').then((response) => response.json()))
        .relations_source, { timeout: CATCH_UP_BOUND_MS, message: 'the catch-up never finished' }).not.toBe('gallery');
    });
  } finally {
    await restartForNextCase(managedAppLifecycle);
  }
});
