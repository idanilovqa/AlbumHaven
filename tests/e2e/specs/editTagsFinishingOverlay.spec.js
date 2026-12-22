import { expect, test } from '../support/baseFixtures.js';
import {
  readGeneratedMp3AlbumTags,
  temporarilyMakeGeneratedMp3Unavailable,
} from '../helpers/physicalTagHelpers.js';
import { holdStructuralSavePersistence } from '../helpers/structuralSavePollWindowHelpers.js';
import { getProductionViewObserver } from '../helpers/productionViewObserver.js';
import { GalleryActions } from '../actions/galleryActions.js';
import { GalleryPage } from '../poms/galleryPage.js';
import { GalleryStructureFrames } from '../poms/galleryStructureFrames.js';
import { expectShownWithinBudgetAndKept } from '../helpers/editTagsFrameExpectations.js';

// Owner (2026-11-23): once a save's files are written and verified, it has succeeded. While the library
// catches up ("finishing"), a reload or another tab still shows the new values until the library holds them;
// only a failed file write puts the old values back.
const FIXTURE_ARTIST = 'E2E Rarity Artist';
const FINISHING_ALBUM = 'Queued Album Rename Fixture';
const FINISHING_RENAMED_ALBUM = 'Finishing Album Rename Fixture';
const FINISHING_YEAR = '2026';
const FINISHING_TRACK_COUNT = 18;
const FAILED_ALBUM = 'Two Track Rarity Fixture';
const FAILED_TRACK_FILENAME = '01 - Apply Rarity Here.mp3';
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(FIXTURE_ARTIST)}`;
const PENDING_TAG_EDITS_KEY = 'albumHaven.pendingTagEdits';
// The inventory lock a scan's or startup build's publication holds while it writes: held passively, so the
// save waits its ceiling and answers "finishing" (no request is intercepted).
const HOLD_INVENTORY_PUBLICATION = "SELECT pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));";
// The save's lock-wait ceiling (EDIT_SAVE_LOCK_WAIT_SECONDS) plus the response.
const FINISHING_ANSWER_TIMEOUT_MS = 90000;
const albumDetailsTitle = (albumName, year = FINISHING_YEAR) => `${FIXTURE_ARTIST} • ${albumName} • ${year}`;

// A second tab of the same browser (same storage): its own production-view observer, so the canonical
// assertions can read what its gallery holds.
async function openTabOfTheSameBrowser(page, testInfo) {
  const tab = await page.context().newPage();
  const observer = getProductionViewObserver(tab);
  await observer.initialize();
  return {
    page: tab,
    galleryActions: new GalleryActions(new GalleryPage(tab, testInfo)),
    async close() {
      try { await observer.dispose(); } finally { await tab.close(); }
    },
  };
}

// From the release until a tab's gallery holds the library's result, its old-name card count is sampled every
// 50 ms through the gallery's own reads; it must never come back.
function sampleOldNameCards(actions) {
  const state = { done: false, samples: 0, mostShown: 0 };
  const sampling = (async () => {
    while (!state.done) {
      const shown = await actions.readAlbumIdentityCardCount({ artist: FIXTURE_ARTIST, album: FINISHING_ALBUM, year: FINISHING_YEAR });
      state.samples += 1;
      state.mostShown = Math.max(state.mostShown, shown);
      await new Promise((resolve) => { setTimeout(resolve, 50); });
    }
  })();
  return {
    async stop() {
      state.done = true;
      await sampling;
      return { samples: state.samples, mostShown: state.mostShown };
    },
  };
}

async function pendingTagEditIds(page) {
  // parity-check: allow-read-only-measurement-evaluate -- read the kept pending edits' ids from storage
  return page.evaluate((key) => {
    try { return (JSON.parse(window.localStorage.getItem(key) || '[]') || []).map((entry) => entry.id); } catch { return []; }
  }, PENDING_TAG_EDITS_KEY);
}

test('FTC-TAGS-043 a save that finishes while a scan holds the library shows its new album name immediately, still shows it after a reload, in a second tab and in Album Details, and keeps it once the library holds it', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}, testInfo) => {
  let gate = null;
  let secondTab = null;
  try {
    await stepLogger.step('Rename the album while a publication holds the library; the new name shows at once', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      // The owner's scenario: the album is on screen when a scan takes the library, then the save is made.
      gate = await holdStructuralSavePersistence({ lockSql: HOLD_INVENTORY_PUBLICATION });
      await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FINISHING_ALBUM, year: FINISHING_YEAR });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: FINISHING_TRACK_COUNT });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(FINISHING_RENAMED_ALBUM);
      // Owner (2026-11-23): the new name shows at the Save, on the saving page, before the server answers.
      // Owner (2026-11-29): "immediately" is proven per frame, so an old name shown for one frame is caught.
      const frames = new GalleryStructureFrames(page);
      const answerLoads = galleryActions.trackViewLoadsAfterResponse((response) => (
        response.request().method() === 'POST' && new URL(response.url()).pathname === '/utilities/edit-tags'));
      await frames.start();
      const accepted = await tagEditorActions.applyAndReturnFinishingEdit({
        timeout: FINISHING_ANSWER_TIMEOUT_MS,
        // While the save is held no server response names the album yet, so this proves what is on screen:
        // Album Details' title, then (Album Details closed, as it covers the gallery) the exact card,
        // unobscured under its heading.
        onBeforeResponse: async () => {
          await trackModalActions.waitForTitle(albumDetailsTitle(FINISHING_RENAMED_ALBUM));
          // Read while Album Details is still open: closing it is not part of what it showed.
          const { details } = await frames.read();
          expectShownWithinBudgetAndKept(details, ({ title }) => title.includes(FINISHING_RENAMED_ALBUM)
            && !title.includes(FINISHING_ALBUM), "Album Details' new album name");
          await trackModalActions.close();
          await galleryActions.waitForAlbumCardShownUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM, { year: FINISHING_YEAR });
          await galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
          const { frames: seen } = await frames.read();
          const cardNames = frame => frame.sections.flatMap(({ blocks }) => blocks.flatMap(({ albums }) => albums.map(([name]) => name)));
          expectShownWithinBudgetAndKept(seen, frame => cardNames(frame).includes(FINISHING_RENAMED_ALBUM)
            && !cardNames(frame).includes(FINISHING_ALBUM), 'The renamed card');
        },
      });
      await frames.stop();
      expect(accepted.payload.save_task_status).toBe('finishing');
      const physicalTags = await readGeneratedMp3AlbumTags({ artist: FIXTURE_ARTIST, album: FINISHING_ALBUM });
      expect(physicalTags).toHaveLength(FINISHING_TRACK_COUNT);
      for (const track of physicalTags) expect(track.albumValues).toEqual([FINISHING_RENAMED_ALBUM]);
      // Answered: the server names the album only once the library holds it (proven after release), so the applied page shows the card.
      await expect.poll(() => pendingTagEditIds(page), { timeout: 30000 }).toHaveLength(1);
      try {
        await galleryActions.waitForTrackedViewLoadsApplied(answerLoads);
      } finally {
        answerLoads.stop();
      }
      await galleryActions.waitForAlbumCardShownUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM, { year: FINISHING_YEAR });
      await galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
    });

    await stepLogger.step('A reload shows the new album name on the card and in Album Details', async () => {
      // 6.5 (11-24): laying the finishing save over the reloaded view once overflowed the stack; the gallery
      // never loaded.
      const pageErrors = [];
      const collect = (text) => { if (/Maximum call stack/u.test(text)) pageErrors.push(text); };
      const onPageError = (error) => collect(String(error?.stack || error?.message || error));
      const onConsole = (message) => { if (message.type() === 'error') collect(message.text()); };
      page.on('pageerror', onPageError);
      page.on('console', onConsole);
      try {
        await page.reload({ waitUntil: 'domcontentloaded' });
        await galleryActions.waitForGalleryReady();
        // The same artist page, at the position the reload opened it: laying the save moved nothing.
        expect(new URL(page.url()).searchParams.get('artist')).toBe(FIXTURE_ARTIST);
        expect((await galleryActions.readGalleryScrollState()).scrollTop).toBe(0);
        // What is on screen: the saved identity's card, exact title, unobscured under its heading.
        await galleryActions.waitForAlbumCardShownUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM, { year: FINISHING_YEAR });
        await galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
      } finally {
        page.off('pageerror', onPageError);
        page.off('console', onConsole);
      }
      expect(pageErrors).toEqual([]);
      // Album Details shows the new name too (the save is still held: what is on screen).
      await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FINISHING_RENAMED_ALBUM, year: FINISHING_YEAR });
      const summary = await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.waitForTitle(albumDetailsTitle(FINISHING_RENAMED_ALBUM));
      expect(summary.trackRows).toBe(FINISHING_TRACK_COUNT);
      await trackModalActions.close();
    });

    await stepLogger.step('A second tab of the same browser shows the new album name too', async () => {
      secondTab = await openTabOfTheSameBrowser(page, testInfo);
      await secondTab.galleryActions.goto(ARTIST_VIEW_URL);
      await secondTab.galleryActions.waitForGalleryReady();
      expect(new URL(secondTab.page.url()).searchParams.get('artist')).toBe(FIXTURE_ARTIST);
      await secondTab.galleryActions.waitForAlbumCardShownUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM, { year: FINISHING_YEAR });
      await secondTab.galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
    });

    await stepLogger.step('Once the publication ends, every surface shows the name the library holds, never the old one', async () => {
      // 6.5 (11-24): from the release until the library's own result names the album, the old name never
      // comes back, in either tab.
      const reloadedTabSampling = sampleOldNameCards(galleryActions);
      const secondTabSampling = sampleOldNameCards(secondTab.galleryActions);
      // Owner (2026-12-17): when the save settles, each tab updates its gallery in place. The scroll surface
      // stays on screen at the same position, every frame from the release until the settle's refresh
      // has been applied (FTC-TAGS-043 once lost it behind the library loader).
      const surfaces = [
        { name: 'reloaded tab', actions: galleryActions, frames: await galleryActions.galleryPage.startScrollSurfaceFrames() },
        { name: 'second tab', actions: secondTab.galleryActions, frames: await secondTab.galleryActions.galleryPage.startScrollSurfaceFrames() },
      ];
      const settleLoads = surfaces.map(({ actions }) => actions.trackViewLoadsAfterResponse(() => true));
      await gate.release();
      // The reloaded tab, then the second tab: the server's full view names the renamed album.
      await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM);
      await galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
      const reloadedTab = await reloadedTabSampling.stop();
      await secondTab.galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM);
      await secondTab.galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
      const otherTab = await secondTabSampling.stop();
      for (const sampled of [reloadedTab, otherTab]) {
        expect(sampled.samples).toBeGreaterThan(0);
        expect(sampled.mostShown).toBe(0);
      }
      // The library holds the save: the kept edit is dropped, so Album Details reads the library's own values.
      await expect.poll(() => pendingTagEditIds(page), { timeout: 120000 }).toEqual([]);
      // The settle's refresh starts in the same task that drops the edit; wait until each tab has applied it.
      try {
        for (const [index, { actions }] of surfaces.entries()) await actions.waitForTrackedViewLoadsApplied(settleLoads[index]);
      } finally {
        for (const loads of settleLoads) loads.stop();
      }
      for (const { name, actions, frames } of surfaces) {
        const seen = await frames.stop();
        expect(seen.length, `${name}: the scroll surface was sampled`).toBeGreaterThan(0);
        expect(seen, `${name}: the scroll surface stayed on screen at the same position`).toEqual([{ ...seen[0], shown: true }]);
        await actions.waitForAlbumCardShownUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM, { year: FINISHING_YEAR });
      }
      await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FINISHING_RENAMED_ALBUM, year: FINISHING_YEAR });
      const summary = await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.waitForTitle(albumDetailsTitle(FINISHING_RENAMED_ALBUM));
      expect(summary.trackRows).toBe(FINISHING_TRACK_COUNT);
      await trackModalActions.close();
    });

    await stepLogger.step('A reload shows the album once, as the library holds it', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FINISHING_RENAMED_ALBUM);
      await galleryActions.waitForAlbumHidden(FINISHING_ALBUM);
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST, album: FINISHING_RENAMED_ALBUM, year: FINISHING_YEAR,
      })).toBe(1);
    });
  } finally {
    await secondTab?.close();
    await gate?.dispose();
  }
});

test('FTC-TAGS-044 a save whose file write fails shows the old values again, keeps no pending edit, and a reload shows the old values', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  await stepLogger.step('Open the two-track album in the tag editor', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FAILED_ALBUM, year: FINISHING_YEAR });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTrackByFilename(FAILED_TRACK_FILENAME);
    await tagEditorActions.setAlbumName('Never Written Album');
  });

  await stepLogger.step('The file write fails: the old values return and nothing is kept for later', async () => {
    const unavailableTrack = temporarilyMakeGeneratedMp3Unavailable({
      artist: FIXTURE_ARTIST, album: FAILED_ALBUM, filename: FAILED_TRACK_FILENAME,
    });
    try {
      const failure = await tagEditorActions.applyAndWaitForFailure({ expectedErrorPattern: /^Save failed: Read-only files$/u });
      expect(failure.status).toBe(500);
    } finally {
      unavailableTrack.restore();
    }
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FAILED_ALBUM);
    await galleryActions.waitForAlbumHidden('Never Written Album');
    expect(await pendingTagEditIds(page)).toEqual([]);
  });

  await stepLogger.step('A reload shows the old values', async () => {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FAILED_ALBUM);
    await galleryActions.waitForAlbumHidden('Never Written Album');
  });
});
