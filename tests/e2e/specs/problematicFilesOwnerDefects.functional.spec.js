import { expect, test } from '../support/baseFixtures.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { framesWhere, recordProblematicRequests, startProblematicFrameRecorder } from '../helpers/problematicFrameRecorder.js';
import { evaluateTimingBudget, expectTimingBudgetOutcome, performanceTimingBudget } from '../helpers/index.js';
import { MobileSettingsFeedbackPage } from '../poms/mobileSettingsFeedbackPage.js';
import { withTrackPaths } from '../helpers/trackReferences.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// Owner-raised Problematic Files defects (owner-approved E2E plan, 2026-11-29: S5, S-PF-2, S-PF-3, P4-P8).
const OWNED_DIRECTORY = 'problematic-files-owner-defects';
const PROBLEMATIC_PATHS = Object.freeze({
  summaryPathname: '/utilities/problematic-files',
  detailPathname: '/utilities/problematic-files/detail',
});
const OPEN_BUDGET = Object.freeze(performanceTimingBudget('problematic-files-focused.readyMs'));
const SELECT_PROMPT = 'Select an entry from the list to see the details.';
const MIXED_REASON = 'Mixed album metadata in one folder';
const TOOLTIP_SUFFIX = '. Open this track in Problematic Files';
const slashPath = (value) => String(value || '').replace(/\\/g, '/');
const normalizedPath = (value) => slashPath(value).toLocaleLowerCase();

test('FTC-UTIL-PROBLEMS-017 a fixed album leaves a filtered list that stays filtered and unselected and in place', { tag: ['@area:problematic-files', '@area:tag-edit'] }, async ({
  context,
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(480000);
  const ARTIST = 'PF New Problems Artist';
  const ALBUMS = Array.from({ length: 12 }, (_, index) => `Zebra Year Fix ${String(index + 1).padStart(2, '0')}`);
  const TARGET = ALBUMS[10];
  const FILTER = 'Missing year';
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('The watcher indexes twelve one-track albums without a year tag', async () => {
      // The server listing is read with this page's session, so the page opens the app first.
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      fixture = await createWatchedAlbumFixture({
        artist: ARTIST, album: ALBUMS[0], year: '', trackTitles: ['Year Fix Track 01'],
        ownedDirectoryName: OWNED_DIRECTORY, context, managedAppLifecycle,
      });
      for (const [index, album] of ALBUMS.slice(1).entries()) {
        await fixture.createSiblingAlbum({ album, year: '', trackTitles: [`Year Fix Track ${String(index + 2).padStart(2, '0')}`] });
      }
      await utilityProblematicFilesActions.waitForServerListing('Zebra Year Fix', (items) => (
        ALBUMS.every((album) => items.some((item) => item.name === album && (item.problem_reasons || []).includes(FILTER)))
      ));
    });

    let filteredBefore = [];
    let mutationTarget;
    // The continuity observers start in the first of these two steps and end in the second.
    try {
      await stepLogger.step('Filter Missing year, scroll to an album low in the list and select it', async () => {
        await page.setViewportSize({ width: 1280, height: 720 });
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('problematic-files');
        await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
        await utilityProblematicFilesActions.applySingleProblemFilter(FILTER);
        filteredBefore = await utilityProblematicFilesActions.readCompleteListItems({ timeout: 120000 });
        expect(filteredBefore.filter((item) => ALBUMS.includes(item.title)).map((item) => item.title)).toEqual(ALBUMS);
        await utilityProblematicFilesActions.selectAlbumByTitle(TARGET);
        mutationTarget = await utilityProblematicFilesActions.prepareSelectedMutationContinuity();
        expect(mutationTarget.scrollTop, 'the target sits below the first screen').toBeGreaterThan(0);
      });

      await stepLogger.step('Give it a year in Edit Tags: it leaves at once, the filter stays and nothing else is selected', async () => {
        const filteredKeys = new Set(filteredBefore.map((item) => item.key));
        const frames = await startProblematicFrameRecorder(utilityProblematicFilesActions.utilityProblematicFilesTab);
        await utilityProblematicFilesActions.openTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
        await tagEditorActions.setYear(2001);
        const accepted = await tagEditorActions.applyAndReturnAcceptedEdit();
        await accepted.waitForCompletion({ timeout: 90000 });
        const afterRemoval = await utilityProblematicFilesActions.waitForMutationRemovalWithoutSelection(mutationTarget);
        const recorded = await frames.finish();
        expect(afterRemoval).toEqual({ activeCount: 0, detailText: SELECT_PROMPT });
        expect(await utilityProblematicFilesActions.readSelectedProblemFilters()).toEqual([FILTER]);
        expect(await utilityProblematicFilesActions.readFilterButtonLabel()).toBe('Filters (1)');
        // Every frame: the filter applied and only rows the filtered list held, never the unfiltered list.
        expect(framesWhere(recorded, (frame) => frame.filters.join() !== FILTER), 'the filter stays applied').toEqual([]);
        expect(framesWhere(recorded, (frame) => frame.keys.some((key) => !filteredKeys.has(key))),
          'never a row from outside the filter').toEqual([]);
        expect(framesWhere(recorded, (frame) => frame.activeKey && frame.activeKey !== mutationTarget.removedKey),
          'nothing else is selected').toEqual([]);
        const removedAt = recorded.findIndex((frame) => frame.keys.length > 0 && !frame.keys.includes(mutationTarget.removedKey));
        expect(removedAt).toBeGreaterThanOrEqual(0);
        const settled = recorded.at(-1).keys.join('\n');
        expect(framesWhere(recorded.slice(removedAt), (frame) => frame.keys.join('\n') !== settled),
          'the rows left never change once the album has gone').toEqual([]);
        const remaining = await utilityProblematicFilesActions.readCompleteListItems({ timeout: 120000 });
        expect(remaining.map((item) => item.key)).toEqual(
          filteredBefore.map((item) => item.key).filter((key) => key !== mutationTarget.removedKey),
        );
      });
    } finally {
      await utilityProblematicFilesActions.stopMutationContinuityObservation();
    }
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-UTIL-PROBLEMS-018 a mixed folder lists both albums in one table with its own tracks first and a two-CD folder is not mixed', { tag: '@area:problematic-files' }, async ({
  context,
  managedAppLifecycle,
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(360000);
  const FIRST = 'PF Mixed First';
  const SECOND = 'PF Mixed Second';
  const TWO_DISC = 'PF Two Disc Set';
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('The watcher indexes one folder holding two whole albums and one two-CD folder', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      fixture = await createWatchedAlbumFixture({
        artist: 'PF Mixed Folder Artist', album: FIRST, albumFolderName: 'PF Mixed Folder', year: 2010,
        trackTitles: ['Mixed First One', 'Mixed First Two', 'Mixed Second One', 'Mixed Second Two'],
        trackAlbums: [FIRST, FIRST, SECOND, SECOND], trackNumbers: [1, 2, 1, 2],
        ownedDirectoryName: OWNED_DIRECTORY, context, managedAppLifecycle,
      });
      await fixture.createSiblingAlbum({
        album: TWO_DISC, year: 2010,
        trackTitles: ['Disc One First', 'Disc One Second', 'Disc Two First', 'Disc Two Second'],
        trackAlbums: [`${TWO_DISC} (Disc 1)`, `${TWO_DISC} (Disc 1)`, `${TWO_DISC} (Disc 2)`, `${TWO_DISC} (Disc 2)`],
        trackNumbers: [1, 2, 1, 2],
      });
      await utilityProblematicFilesActions.waitForServerListing('PF Mixed', (items) => (
        [FIRST, SECOND].every((album) => items.some((item) => item.name === album
          && (item.problem_reasons || []).includes(MIXED_REASON)))
      ));
      await utilityProblematicFilesActions.waitForServerListing(TWO_DISC, (items) => items.length >= 1);
    });

    await stepLogger.step('The mixed entry shows both albums in one table, its own tracks first, with their values', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.search(FIRST);
      await utilityProblematicFilesActions.waitForSearchResults(FIRST);
      const detail = await utilityProblematicFilesActions.selectAlbumByTitle(FIRST);
      expect(detail.problemReasons).toContain(MIXED_REASON);
      const table = await utilityProblematicFilesActions.readDetectedTrackTable();
      expect(table.tableCount, 'one table for the whole folder').toBe(1);
      expect(table.headers).toEqual(['Track / file', 'Problems', 'Current Value -> Suggested Value']);
      const own = fixture.tracks.slice(0, 2).map((track) => normalizedPath(track.path));
      const other = fixture.tracks.slice(2).map((track) => normalizedPath(track.path));
      // Rows name their files by reference; each is compared as the fixture file it names.
      expect((await withTrackPaths(table.rows.map((row) => row.path))).map(normalizedPath)).toEqual([...own, ...other]);
      expect(table.rows.map((row) => Boolean(row.neighborAlbumKey))).toEqual([false, false, true, true]);
      expect(table.rows.map((row) => row.label)).toEqual(
        ['01. Mixed First One', '02. Mixed First Two', '01. Mixed Second One', '02. Mixed Second Two'],
      );
      for (const [index, row] of table.rows.entries()) {
        expect(row.reasons, `row ${index + 1} names the mixed folder`).toContain(MIXED_REASON);
        expect(row.values, `row ${index + 1} shows its own album tag`).toContain(index < 2 ? FIRST : SECOND);
      }
    });

    await stepLogger.step('A two-CD folder whose album tags differ only by disc is not a mixed folder', async () => {
      await utilityProblematicFilesActions.search(TWO_DISC);
      await utilityProblematicFilesActions.waitForSearchResults(TWO_DISC);
      const rows = await utilityProblematicFilesActions.readCompleteListItems();
      expect(rows.length).toBeGreaterThanOrEqual(1);
      for (const row of rows) {
        const detail = await utilityProblematicFilesActions.selectListItemByKey(row.key);
        const summary = await utilityProblematicFilesActions.readSelectedDetailSummary();
        expect(summary.problemReasons, `${detail.title} is not mixed`).not.toContain(MIXED_REASON);
        const table = await utilityProblematicFilesActions.readDetectedTrackTable();
        expect(table.rows.filter((row) => row.reasons.includes(MIXED_REASON))).toEqual([]);
      }
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-UTIL-PROBLEMS-019 a File rating mismatch entry lists every track with its file rating against the app rating', { tag: '@area:problematic-files' }, async ({
  context,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(360000);
  const ARTIST = 'PF Rating Mismatch Artist';
  const ALBUM = 'PF Rating Mismatch Album';
  const APP_RATING = 3;
  const FILE_RATING = 8;
  // The gallery opened afresh, so an album the watcher has just indexed is on it.
  const readAppRating = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    return (await galleryActions.readAlbumRatingSurface(ARTIST, ALBUM)).filledStarCount;
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('The watcher imports the files\' album rating, then a tagger rewrites it', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      // The first scan imports the files' rating as the app rating; the app keeps it when the tags change.
      fixture = await createWatchedAlbumFixture({
        artist: ARTIST, album: ALBUM, year: 2010, albumRating: APP_RATING,
        trackTitles: ['Rating First', 'Rating Second', 'Rating Third'],
        ownedDirectoryName: OWNED_DIRECTORY, context, managedAppLifecycle,
      });
      await expect.poll(readAppRating, { timeout: 120000, intervals: [2000, 5000] }).toBe(APP_RATING);
      await fixture.retagAlbumRating(FILE_RATING);
      await utilityProblematicFilesActions.waitForServerListing(ALBUM, (items) => items.some((item) => (
        item.name === ALBUM && (item.problem_reasons || []).includes('File rating mismatch'))));
    });

    await stepLogger.step('The gallery keeps the app rating', async () => {
      expect(await readAppRating()).toBe(APP_RATING);
    });

    await stepLogger.step('Problematic Files names each track and its differing file rating', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.applySingleProblemFilter('File rating mismatch');
      const detail = await utilityProblematicFilesActions.selectAlbumByTitle(ALBUM);
      expect(detail.artist).toBe(ARTIST);
      expect(detail.problemReasons).toContain('File rating mismatch');
      const table = await utilityProblematicFilesActions.readDetectedTrackTable();
      expect(table.headers).toEqual(['Track / file', 'Problems', 'Current Value -> Suggested Value']);
      expect(table.rows).toHaveLength(await utilityProblematicFilesActions.readDetailTrackCount());
      expect((await withTrackPaths(table.rows.map((row) => row.path))).map(normalizedPath).sort())
        .toEqual(fixture.tracks.map((track) => normalizedPath(track.path)).sort());
      for (const row of table.rows) {
        expect(row.reasons, row.label).toContain('File rating mismatch');
        expect(row.values, `${row.label} shows its file rating`).toContain(`Rating: ${FILE_RATING}`);
        expect(row.label).toMatch(/^\d{2}\. \S/u);
      }
      expect(FILE_RATING).not.toBe(APP_RATING);
      await utilityProblematicFilesActions.clearProblemFilter('File rating mismatch');
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-UTIL-PROBLEMS-020 a track problem icon names its problem on hover and opens that exact entry from Album Details and Loose Tracks', { tag: ['@area:problematic-files', '@runner-exclusive'] }, async ({
  artistPageSettingsActions,
  context,
  galleryActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420000);
  const ALBUM_ARTIST = 'Neal Morse';
  const ALBUM = 'Neal Morse Plays Pink Floyd';
  const TRACK = 'Comfortably Numb';
  const UNTAGGED = 'Untagged Stray';
  const ARTIST_ONLY = 'Artist Only Stray';
  const LOOSE_ARTIST = 'PF Loose Artist';
  let fixture;
  let originalFailure;
  const timings = [];
  try {
    let trackPath = '';
    let tooltip = '';
    await stepLogger.step('Hovering the track "!" in Album Details names its problem without asking Problematic Files', async () => {
      // The supported 720px desktop height, where the late problem track sits below the detail's first screen.
      await page.setViewportSize({ width: 1280, height: 720 });
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      // Problematic Files has loaded once, as it has whenever its icon is used after Settings opened.
      await settingsModalAppBarActions.openSettings();
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await settingsModalAppBarActions.closeSettings();
      await searchToolbarActions.search(ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(ALBUM);
      await galleryActions.waitForAlbumVisibleUnderHeading(ALBUM_ARTIST, ALBUM);
      await galleryActions.clickAlbumDetailsByAlbumName(ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      trackPath = await trackModalActions.readTrackPathByTitle(TRACK);
      const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
      tooltip = await trackModalActions.readProblemLinkTooltip(TRACK);
      const { summary, detail } = requests.stop();
      expect([...summary, ...detail].map(String), 'hovering asks nothing').toEqual([]);
      expect(tooltip.endsWith(TOOLTIP_SUFFIX), tooltip).toBe(true);
    });

    await stepLogger.step('Clicking it opens that exact entry and track within budget, and the tooltip named its problems', async () => {
      const startedAt = performance.now();
      await trackModalActions.openProblematicFilesForTrack(TRACK);
      await utilityProblematicFilesActions.waitForSelectedDetailSelection({ expectedTitle: ALBUM });
      await utilityProblematicFilesActions.waitForProblematicTrackInDetailViewport(trackPath);
      timings.push(['Album Details track icon open', evaluateTimingBudget(performance.now() - startedAt, OPEN_BUDGET)]);
      expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).title).toBe(ALBUM);
      const row = (await utilityProblematicFilesActions.readDetectedTrackTable()).rows
        .find((candidate) => candidate.path === trackPath);
      expect(row, 'the exact track row is listed').toBeTruthy();
      expect(tooltip).toBe(`${row.reasons.join(', ')}${TOOLTIP_SUFFIX}`);
      await settingsModalAppBarActions.closeSettings();
    });

    let untaggedFolder = '';
    let artistOnlyFolder = '';
    // Each loose track's own problems (its Problematic Files row) and its folder entry's listed problems.
    const looseRowReasons = new Map();
    const looseEntryReasons = new Map();
    const looseEntryKeys = new Map();
    await stepLogger.step('The watcher indexes a file without artist or album tags and one with an artist only', async () => {
      fixture = await createWatchedAlbumFixture({
        artist: '', trackArtist: '', albumArtist: '', album: '', albumFolderName: 'PF Loose Untagged', year: '',
        trackTitles: [UNTAGGED], ownedDirectoryName: OWNED_DIRECTORY, context, managedAppLifecycle,
      });
      untaggedFolder = fixture.albumDirectory;
      artistOnlyFolder = (await fixture.createSiblingAlbum({
        album: '', folderName: 'PF Loose Artist Only', year: '', trackTitles: [ARTIST_ONLY],
        trackArtist: LOOSE_ARTIST, albumArtist: '',
      })).albumDirectory;
      // The folder entries' problems as the list names them (the detail shows some with their values).
      for (const title of [UNTAGGED, ARTIST_ONLY]) {
        const [entry] = await utilityProblematicFilesActions.waitForServerListing(title, (items) => items.length === 1);
        looseEntryReasons.set(title, entry.problem_reasons);
      }
    });

    await stepLogger.step('Problematic Files shows each folder as a Loose Tracks card with its folder and artist', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      for (const [title, folder, subtitleTail, reason] of [
        [UNTAGGED, untaggedFolder, '', 'Missing artist and album'],
        [ARTIST_ONLY, artistOnlyFolder, ` · ${LOOSE_ARTIST}`, 'Missing album'],
      ]) {
        await utilityProblematicFilesActions.search(title);
        await utilityProblematicFilesActions.waitForSearchResults(title);
        const [card] = await utilityProblematicFilesActions.readVisibleListItems();
        expect(card.title, 'a loose card, never an Unknown Album').toBe('Loose Tracks');
        expect(normalizedPath(card.meta), 'the card names its folder').toBe(normalizedPath(`${folder}${subtitleTail}`));
        // Owner (2026-12-11): the folder keeps its capitals, as the mixed-case "PF Loose ..." folder is written.
        expect(slashPath(card.meta), 'the card names its folder in its own letter case')
          .toBe(slashPath(`${folder}${subtitleTail}`));
        await utilityProblematicFilesActions.selectListItemByKey(card.key);
        looseEntryKeys.set(title, card.key);
        const [row] = (await utilityProblematicFilesActions.readDetectedTrackTable()).rows;
        expect(row.label).toBe(`01. ${title}`);
        expect(row.reasons).toContain(reason);
        looseRowReasons.set(title, row.reasons);
      }
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('Loose Tracks shows the "!" with its reason and opens that exact Problematic Files entry', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks({ timeout: 60000 });
      const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
      // As in Album Details, the tooltip names that track's own problems, the ones its row lists.
      // Owner (2026-12-01, "Own + shared folder"): the track's own problems plus its folder's shared ones, never
      // another track's. Each of these folders holds one file, so that is every problem its entry lists.
      for (const title of [UNTAGGED, ARTIST_ONLY]) {
        const tooltip = await artistPageSettingsActions.readLooseTrackProblemTooltip(title);
        expect(tooltip.endsWith(TOOLTIP_SUFFIX), tooltip).toBe(true);
        const named = tooltip.slice(0, -TOOLTIP_SUFFIX.length).split(', ');
        expect(named, `${title} names its own problems`).toEqual(expect.arrayContaining(looseRowReasons.get(title)));
        expect([...named].sort(), `${title} names its own and its folder's problems`)
          .toEqual([...looseEntryReasons.get(title)].sort());
      }
      const { summary, detail } = requests.stop();
      expect([...summary, ...detail].map(String), 'hovering asks nothing').toEqual([]);
      await artistPageSettingsActions.openLooseTrackInProblematicFiles(UNTAGGED);
      const untaggedPath = fixture.tracks[0].path;
      // Both folders are "Loose Tracks" entries and the previous step left the other one selected: wait for this
      // entry by its key, not by the title they share.
      await utilityProblematicFilesActions.waitForSelectedDetailSelection({
        expectedKey: looseEntryKeys.get(UNTAGGED), expectedTitle: 'Loose Tracks' });
      const active = await utilityProblematicFilesActions.readActiveListItem();
      expect(normalizedPath(active.meta)).toBe(normalizedPath(untaggedFolder));
      const rows = (await utilityProblematicFilesActions.readDetectedTrackTable()).rows;
      expect((await withTrackPaths(rows.map((row) => row.path))).map(normalizedPath)).toContain(normalizedPath(untaggedPath));
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
  for (const [label, outcome] of timings) expectTimingBudgetOutcome(expect, outcome, label);
});

test('FTC-UTIL-PROBLEMS-021 a search shows why each entry matched and the detail controls match Album Details', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420000);
  const ART = 'art';
  const TRACK_WORD = 'Comfortably';
  const TRACK_ALBUM = 'Neal Morse Plays Pink Floyd';
  const ENCODING_ALBUM = 'Encoding And Missing Metadata';
  // The functional-core fixture's repaired track: its artist and title tags are mojibake of these.
  const REPAIRED_ARTIST = 'Track Artist Signal';
  const REPAIRED_TITLE = 'Broken Encoding Signal';
  let albumDetailsEditTags;
  await stepLogger.step('Read the Album Details Edit Tags button', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(TRACK_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(TRACK_ALBUM);
    await galleryActions.waitForAlbumVisibleUnderHeading('Neal Morse', TRACK_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(TRACK_ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    albumDetailsEditTags = await trackModalActions.readEditTagsButtonPresentation();
    await trackModalActions.close();
  });

  await stepLogger.step('"art" narrows the list, nothing is selected, and every entry shows "art" where it can be seen', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    const unfilteredCount = await utilityProblematicFilesActions.readVisibleResultCount();
    const openBefore = await utilityProblematicFilesActions.readActiveListItem();
    await utilityProblematicFilesActions.search(ART);
    await utilityProblematicFilesActions.waitForSearchResults(ART);
    const results = await utilityProblematicFilesActions.readCompleteListItems({ timeout: 120000 });
    expect(results.length).toBeGreaterThan(0);
    expect(results.length).toBeLessThan(unfilteredCount);
    // BUGFIX-12: the open entry stays open when the search lists it; otherwise nothing is selected in its place.
    const stillListed = results.some((row) => row.key === openBefore.key);
    expect({
      active: await utilityProblematicFilesActions.utilityProblematicFilesTab.activeListItem.count(),
      detail: stillListed
        ? (await utilityProblematicFilesActions.readSelectedDetailSummary()).title
        : await utilityProblematicFilesActions.readDetailEmptyText(),
    }).toEqual({ active: stillListed ? 1 : 0, detail: stillListed ? openBefore.title : SELECT_PROMPT });
    const unexplained = [];
    for (const row of results) {
      if (`${row.title} ${row.meta}`.toLocaleLowerCase().includes(ART)) continue;
      await utilityProblematicFilesActions.selectListItemByKey(row.key);
      const marks = await utilityProblematicFilesActions.readDetailSearchMarks();
      const table = await utilityProblematicFilesActions.readDetectedTrackTable();
      const shown = marks.some((mark) => mark.text.toLocaleLowerCase() === ART)
        || table.rows.some((tableRow) => tableRow.values.toLocaleLowerCase().includes(ART));
      if (!shown) unexplained.push(`${row.title} / ${row.meta}`);
    }
    expect(unexplained, 'every match is visible on its row or in its tracks').toEqual([]);
    await utilityProblematicFilesActions.clearSearch();
  });

  await stepLogger.step('A track title match is highlighted in its track cell only', async () => {
    await utilityProblematicFilesActions.search(TRACK_WORD);
    await utilityProblematicFilesActions.waitForSearchResults(TRACK_WORD);
    await utilityProblematicFilesActions.selectAlbumByTitle(TRACK_ALBUM);
    const marks = await utilityProblematicFilesActions.readDetailSearchMarks();
    expect(marks.length).toBeGreaterThan(0);
    expect(marks.map((mark) => mark.text)).toEqual(marks.map(() => TRACK_WORD));
    expect(marks.filter((mark) => !mark.inTrackLabel), 'only track cells are highlighted').toEqual([]);
  });

  await stepLogger.step('Problematic Files Edit Tags looks exactly like the Album Details one', async () => {
    expect(await utilityProblematicFilesActions.readEditTagsButtonPresentation()).toEqual(albumDetailsEditTags);
    await utilityProblematicFilesActions.clearSearch();
  });

  await stepLogger.step('The tag display toggle reads "Displaying: ..." and both states look alike', async () => {
    await utilityProblematicFilesActions.search(ENCODING_ALBUM);
    await utilityProblematicFilesActions.waitForSearchResults(ENCODING_ALBUM);
    await utilityProblematicFilesActions.selectAlbumByTitle(ENCODING_ALBUM);
    // Owner (2026-12-01, "Switch all, keep arrow"): original mode shows each repaired value as the file holds it;
    // converted mode shows "original → converted".
    const readShownTags = async () => (await utilityProblematicFilesActions.readDetectedTrackTable()).rows
      .map((row) => `${row.label} ${row.values}`);
    const readHeader = async () => {
      const { title, artist } = await utilityProblematicFilesActions.readSelectedDetailSummary();
      return { title, artist };
    };
    const convertedTags = await readShownTags();
    const convertedHeader = await readHeader();
    const repairedRow = convertedTags.find((row) => row.includes(`→ ${REPAIRED_ARTIST}`));
    expect(repairedRow, 'the repaired track row shows its artist as original → converted').toBeTruthy();
    expect(repairedRow).toContain(`→ ${REPAIRED_TITLE}`);
    const fileArtist = repairedRow.match(new RegExp(`Artist: (.+?) → ${REPAIRED_ARTIST}`, 'u'))[1];
    const fileTitle = repairedRow.match(new RegExp(`Title: (.+?) → ${REPAIRED_TITLE}`, 'u'))[1];
    expect([fileArtist, fileTitle]).not.toContain(REPAIRED_ARTIST);
    const first = await utilityProblematicFilesActions.readTagDisplayToggle();
    expect(first.text).toBe('Displaying: converted tags');
    const original = await utilityProblematicFilesActions.toggleTagDisplay();
    expect(original.text).toBe('Displaying: original tags');
    const originalTags = await readShownTags();
    const originalRow = originalTags[convertedTags.indexOf(repairedRow)];
    expect(originalRow, 'original mode shows the file artist and title').toContain(`Artist: ${fileArtist}`);
    expect(originalRow).toContain(`Title: ${fileTitle}`);
    expect(originalRow, 'original mode shows no converted value').not.toMatch(
      new RegExp(`→|${REPAIRED_ARTIST}|${REPAIRED_TITLE}`, 'u'));
    expect(originalTags.filter((row) => row !== originalRow), 'only repaired values switch')
      .toEqual(convertedTags.filter((row) => row !== repairedRow));
    // This album's repairs are its tracks'; its header name and artist read the same in both modes.
    expect(await readHeader()).toEqual(convertedHeader);
    const back = await utilityProblematicFilesActions.toggleTagDisplay();
    expect(back.text).toBe('Displaying: converted tags');
    expect(await readShownTags()).toEqual(convertedTags);
    expect(await readHeader()).toEqual(convertedHeader);
    for (const state of [original, back]) {
      expect({ color: state.color, opacity: state.opacity, cursor: state.cursor, disabled: state.disabled })
        .toEqual({ color: first.color, opacity: first.opacity, cursor: first.cursor, disabled: false });
    }
    expect(Math.abs(first.height - await utilityProblematicFilesActions.readFirstAlbumProblemLabelHeight()),
      'the toggle is as tall as the problem labels').toBeLessThanOrEqual(1);
    await settingsModalAppBarActions.closeSettings();
  });
});

test.describe('phone Problematic Files', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-UTIL-PROBLEMS-022 the phone Problematic Files list scrolls by touch past its first screen', { tag: '@area:problematic-files' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const phone = new MobileSettingsFeedbackPage(page);
    await stepLogger.step('Open Problematic Files on a phone', async () => {
      await galleryActions.goto('/');
      await phone.openSettings();
      await phone.selectUtility('problematic-files');
      await expect(phone.problemCards.first()).toBeVisible();
    });
    await stepLogger.step('A finger swipe moves the list to cards the first screen did not show', async () => {
      const firstScreen = await phone.readOnScreenProblemCardKeys();
      const { seen, edgeCard } = await phone.scrollProblemCards('down', 'touch');
      const reached = [...seen].filter((key) => !firstScreen.includes(key));
      expect(reached.length, 'cards below the first screen are reached').toBeGreaterThan(firstScreen.length);
      expect(firstScreen).not.toContain(await edgeCard.getAttribute('data-problematic-album-key'));
    });
  });
});
