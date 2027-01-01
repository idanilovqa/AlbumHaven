import { expect, test } from '../support/baseFixtures.js';
import {
  expectPostgresBrowse,
  expectStartupProjectionRebuilt,
} from '../helpers/artistAliasParityHelpers.js';
import { withTrackPaths } from '../helpers/trackReferences.js';

const COMPILATION_LEAD = 'Compilation Signal Lead';
const COMPILATION_GUEST = 'Compilation Signal Guest';
const COMPILATION_OWNER = 'Compilation Signal Lead / Compilation Signal Guest';
const COMPILATION_LEAD_SOLO = 'Compilation Lead Solo';
const COMPILATION_GUEST_SOLO = 'Compilation Guest Solo';
const CONTROL_LEAD = 'Control Signal Lead';
const CONTROL_PARTNER = 'Control Signal Partner';
const CONTROL_OWNER = 'Control Signal Lead / Control Signal Partner';
const CONTROL_LEAD_SOLO = 'Control Lead Solo';
const CONTROL_PARTNER_SOLO = 'Control Partner Solo';
const CONTROL_SHARED_ALBUM = 'Non-Compilation Cross-Credits';
const SOUNDTRACK_LEAD = 'Sia';
const SOUNDTRACK_GUEST = 'Soundtrack Signal Guest';
const SOUNDTRACK_OWNER = 'Sia / Soundtrack Signal Guest';
const SOUNDTRACK_LEAD_SOLO = 'Sia Soundtrack Solo';

test('FTC-TAGS-027 opens an indexed two-disc album with both discs loaded and no folder action', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
}) => {
  await stepLogger.step('Open the indexed two-disc release in Edit Tags', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(CONTROL_SHARED_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(CONTROL_SHARED_ALBUM);
    await galleryActions.waitForAlbumVisible(CONTROL_SHARED_ALBUM);
    await galleryActions.openAlbumTagEditorFromContextMenu(CONTROL_SHARED_ALBUM);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
  });

  await stepLogger.step('Resolve the album root and retain files from both discs', async () => {
    // Every file of both discs is already in the editor, so the folder action stays hidden (INT-011).
    await tagEditorActions.expectFolderFullyLoaded();
    // Rows name their files by reference; each is compared as the fixture file it names.
    const references = await tagEditorActions.readTrackPaths();
    const paths = await withTrackPaths(references);
    expect(paths.some((path) => /[\\/]Disc 1[\\/]/u.test(path))).toBe(true);
    const secondDiscIndex = paths.findIndex((path) => /[\\/]Disc 2[\\/]/u.test(path));
    expect(secondDiscIndex).toBeGreaterThanOrEqual(0);
    // REC-005 (owner, 11-08): each row prints the disc number from its tags. This fixture tags both disc folders
    // as disc 1, so the Disc 2 file is proven by its own row, and every row reads "CD 1".
    const secondDiscRow = tagEditorActions.tagEditor.trackListRowByPath(references[secondDiscIndex]);
    await secondDiscRow.scrollIntoViewIfNeeded();
    await expect(secondDiscRow).toBeVisible();
    await expect(tagEditorActions.tagEditor.trackFolderLabel(secondDiscRow)).toHaveText('CD 1');
    const labels = await tagEditorActions.tagEditor.trackListFolderLabels.allTextContents();
    expect(labels).toHaveLength(paths.length);
    expect([...new Set(labels.map((label) => label.trim()))]).toEqual(['CD 1']);
  });
});

test('FTC-TAGS-028 adds the missing sibling disc without losing selection or unsaved edits', { tag: '@area:tag-edit' }, async ({
  galleryActions, searchToolbarActions, stepLogger, tagEditorActions,
}) => {
  const tagEditor = tagEditorActions.tagEditor;
  const mainAlbum = 'Folder Expansion Main Album';
  const firstMainFile = '01 - Main 01.mp3';
  const firstFestivalFile = '01 - Festival 01.mp3';
  const unsavedTitle = 'Pending main-disc title';
  try {
    await stepLogger.step('Open the separately indexed 14-track main disc and edit one title', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(mainAlbum, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(mainAlbum);
      await galleryActions.waitForAlbumVisible(mainAlbum);
      await galleryActions.openAlbumTagEditorFromContextMenu(mainAlbum);
      await tagEditorActions.waitForOpen({ expectedTrackCount: 14 });
      await tagEditorActions.selectTrackByFilename(firstMainFile);
      await tagEditorActions.setTrackName(unsavedTitle);
      await tagEditorActions.expectSelectedTrackFilenames([firstMainFile]);
    });
    await stepLogger.step('Expand to 28 visible rows while preserving selection, pending title and disc order', async () => {
      await tagEditorActions.loadAllFilesFromFolder({ expectedTrackCount: 28 });
      await expect(tagEditor.subtitle).toContainText('28 files in editor - 1 selected');
      await tagEditorActions.expectSelectedTrackFilenames([firstMainFile]);
      await expect(tagEditor.trackNameInput).toHaveValue(unsavedTitle);
      await expect(tagEditor.albumNameInput).toHaveValue(mainAlbum);
      await expect(tagEditor.discNumberInput).toHaveValue('1');
      // Rows name their files by reference; each is compared as the fixture file it names.
      const paths = await withTrackPaths(await tagEditorActions.readTrackPaths());
      expect(paths.map((path) => path.split(/[\\/]/u).slice(-2).join('/'))).toEqual([
        ...Array.from({ length: 14 }, (_, index) => {
          const number = String(index + 1).padStart(2, '0');
          return `CD 1 - Main/${number} - Main ${number}.mp3`;
        }),
        ...Array.from({ length: 14 }, (_, index) => {
          const number = String(index + 1).padStart(2, '0');
          return `CD 2 - Festival/${number} - Festival ${number}.mp3`;
        }),
      ]);
      await tagEditorActions.selectTrackByFilename(firstFestivalFile);
      await expect(tagEditor.albumNameInput).toHaveValue('Folder Expansion Festival Album');
      await expect(tagEditor.albumArtistInput).toHaveValue('Various Artists');
      await expect(tagEditor.trackNameInput).toHaveValue('Festival 01');
      await expect(tagEditor.discNumberInput).toHaveValue('2');
      await expect(tagEditor.trackNumberInput).toHaveValue('1');
      await tagEditorActions.selectTrackByFilename(firstMainFile);
      await expect(tagEditor.trackNameInput).toHaveValue(unsavedTitle);
    });
    await stepLogger.step('Cancel and reopen the original 14-track album with unchanged saved tags', async () => {
      await tagEditorActions.close();
      await galleryActions.openAlbumTagEditorFromContextMenu(mainAlbum);
      await tagEditorActions.waitForOpen({ expectedTrackCount: 14 });
      await tagEditorActions.selectTrackByFilename(firstMainFile);
      await expect(tagEditor.trackNameInput).toHaveValue('Main 01');
      await expect(tagEditor.albumNameInput).toHaveValue(mainAlbum);
    });
  } finally {
    await tagEditorActions.closeIfOpen();
  }
});

test('FTC-ALBUM-DETAILS-021 and FTC-ARTIST-FAMILY-019 and FTC-NON-ALBUM-015 preserve featured credits and exclude guest and Interview albums from family galleries', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions, artistPageSettingsActions, galleryActions, navigationPanelActions, page,
  searchToolbarActions, stepLogger, tagEditorActions, trackModalActions,
}) => {
  const filenames = ['01 - Track 1.mp3', '02 - Track 2.mp3', '03 - Track 3.mp3', '04 - Track 4.mp3'];
  const editedArtists = [CONTROL_OWNER, `${CONTROL_LEAD}, ${CONTROL_PARTNER}`, 'Independent Credit Voice', `${CONTROL_LEAD} feat. 25 / 17`];
  const expectedSecondaryArtists = [`feat. ${CONTROL_PARTNER}`, editedArtists[1], editedArtists[2], 'feat. 25/17'];
  let originalCredits = [];
  let saveMayHaveStarted = false;
  let exceptionSaveMayHaveStarted = false;
  const interviewTitles = Array.from({ length: 18 }, (_, index) => `${CONTROL_LEAD_SOLO} Track ${index + 1}`);
  const ownedAlbum = { artist: CONTROL_LEAD, album: CONTROL_LEAD_SOLO, year: '2026', searchToolbarActions, trackModalActions };
  const partnerScope = { primaryArtist: CONTROL_LEAD, memberArtist: CONTROL_PARTNER,
    ownedAlbum: CONTROL_PARTNER_SOLO, excludedAlbum: CONTROL_LEAD_SOLO, galleryActions, navigationPanelActions };
  try {
    await stepLogger.step('Edit four owned generated credits through the shared tag editor', async () => {
      await galleryActions.openSearchedAlbumDetails(ownedAlbum);
      originalCredits = await trackModalActions.readTrackCredits(4);
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
      for (let index = 0; index < filenames.length; index += 1) {
        await tagEditorActions.selectTrackByFilename(filenames[index]);
        await tagEditorActions.setArtist(editedArtists[index]);
      }
      saveMayHaveStarted = true;
      await tagEditorActions.applyAndWaitForSavedFiles();
      await searchToolbarActions.waitForQuery(CONTROL_LEAD_SOLO);
    });
    await stepLogger.step('Reload and retain raw credits while distinguishing guests, comma names, and another primary artist', async () => {
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.waitForQuery(CONTROL_LEAD_SOLO);
      await galleryActions.selectAlbumDetailsByIdentity({ artist: CONTROL_LEAD, album: CONTROL_LEAD_SOLO, year: '2026' });
      await trackModalActions.waitForInteractiveSummary();
      expect(await trackModalActions.readTrackCredits(4)).toEqual(originalCredits.map((credit, index) => ({
        ...credit, rawArtist: editedArtists[index],
        secondaryArtist: expectedSecondaryArtists[index],
      })));
      await trackModalActions.close();
    });
    await stepLogger.step('Keep guest-only foreign albums out of the partner family while preserving genuine owned and shared releases', async () => {
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('');
      await artistFamilyActions.selectMemberAndVerifyAlbumScope(partnerScope);
      await artistFamilyActions.selectOnlyChipByName(CONTROL_OWNER);
      await galleryActions.scrollToAlbumUnderHeading(CONTROL_OWNER, CONTROL_SHARED_ALBUM);
      await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_OWNER, CONTROL_SHARED_ALBUM);
      await searchToolbarActions.search(CONTROL_PARTNER, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(CONTROL_PARTNER);
      await artistFamilyActions.selectMemberAndVerifyAlbumScope({ ...partnerScope, query: CONTROL_PARTNER });
    });
    await stepLogger.step('Prove the owned album contributes to a genuine related-artist family before marking it Interview', async () => {
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('');
      await navigationPanelActions.selectSidebarArtistByName(CONTROL_PARTNER);
      await navigationPanelActions.waitForSidebarSelection(CONTROL_PARTNER);
      await searchToolbarActions.waitForQuery('');
      await artistFamilyActions.waitForViewReady(CONTROL_PARTNER);
      await artistFamilyActions.selectOnlyChipByName(CONTROL_LEAD);
      await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_LEAD, CONTROL_LEAD_SOLO);
      await galleryActions.openSearchedAlbumDetails(ownedAlbum);
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
      await tagEditorActions.selectAllTracks();
      // Owner rule (2026-11-29): an exception and a non-empty Album tag never coexist. Marking every track
      // Interview asks first and clears their Album tags, so the album itself leaves the library's albums.
      await tagEditorActions.setException('Interview', { albumRule: 'confirm' });
      exceptionSaveMayHaveStarted = true;
      await tagEditorActions.applyAndWaitForSavedFiles();
      await trackModalActions.closeIfOpen();
    });
    await stepLogger.step('Exclude the album made Interview tracks from the nonempty root gallery', async () => {
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('');
      await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
      await galleryActions.waitForGalleryReady();
      await galleryActions.scrollToAlbumUnderHeading(CONTROL_PARTNER, CONTROL_PARTNER_SOLO);
      await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_PARTNER, CONTROL_PARTNER_SOLO);
      await galleryActions.expectAlbumAbsentFromSettledGallery({
        artist: CONTROL_LEAD, album: CONTROL_LEAD_SOLO, query: '',
      });
    });
    await stepLogger.step('Exclude the album made Interview tracks from the settled family across reload and retained artist search', async () => {
      await artistFamilyActions.expectInterviewAlbumExcludedFromFamily({
        primaryArtist: CONTROL_PARTNER, excludedArtist: CONTROL_LEAD, excludedAlbum: CONTROL_LEAD_SOLO,
        controls: [[CONTROL_PARTNER, CONTROL_PARTNER_SOLO], [CONTROL_PARTNER, CONTROL_SHARED_ALBUM]],
        galleryActions, navigationPanelActions, searchToolbarActions,
      });
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await artistFamilyActions.expectInterviewAlbumExcludedFromFamily({
        primaryArtist: CONTROL_PARTNER, excludedArtist: CONTROL_LEAD, excludedAlbum: CONTROL_LEAD_SOLO,
        controls: [[CONTROL_PARTNER, CONTROL_PARTNER_SOLO], [CONTROL_PARTNER, CONTROL_SHARED_ALBUM]],
        galleryActions, navigationPanelActions, searchToolbarActions,
      });
      await searchToolbarActions.search(CONTROL_LEAD, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(CONTROL_LEAD);
      await artistFamilyActions.expectInterviewAlbumExcludedFromFamily({
        primaryArtist: CONTROL_PARTNER, excludedArtist: CONTROL_LEAD, excludedAlbum: CONTROL_LEAD_SOLO,
        controls: [[CONTROL_PARTNER, CONTROL_SHARED_ALBUM]], query: CONTROL_LEAD,
        galleryActions, navigationPanelActions, searchToolbarActions,
      });
    });
    await stepLogger.step('Retain all eighteen Interview tracks in Loose Tracks and restore their Album through the editor', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(CONTROL_LEAD)}`);
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.waitForSidebarSelection(CONTROL_LEAD);
      await artistPageSettingsActions.openNonAlbumTracks(18);
      await artistPageSettingsActions.expectNonAlbumSectionAndTitles('Interviews', interviewTitles);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
      await tagEditorActions.selectAllTracks();
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Interview');
      await tagEditorActions.expectAlbumName('');
      // Setting the Album back makes them the album's again and removes the Interview exception (owner rule).
      await tagEditorActions.setAlbumName(CONTROL_LEAD_SOLO, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles();
      exceptionSaveMayHaveStarted = false;
    });
  } finally {
    if (exceptionSaveMayHaveStarted) {
      await stepLogger.step('Restore any committed Interview exceptions before restoring the owned credits', async () => {
        await galleryActions.openOwnedAlbumOrLooseTracksInTagEditor({
          ...ownedAlbum, artistPageSettingsActions, tagEditorActions, expectedTrackCount: 18,
        });
        await tagEditorActions.selectAllTracks();
        if ((await tagEditorActions.readSummary()).exceptionType === 'Interview') {
          await tagEditorActions.setAlbumName(CONTROL_LEAD_SOLO, { exceptionRule: 'confirm' });
          await tagEditorActions.applyAndWaitForSavedFiles();
        } else {
          await tagEditorActions.close();
        }
        exceptionSaveMayHaveStarted = false;
      });
    }
    if (saveMayHaveStarted) {
      await stepLogger.step('Restore and verify all four owned Artist values through the UI', async () => {
        await galleryActions.openSearchedAlbumDetails(ownedAlbum);
        await trackModalActions.openTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
        for (let index = 0; index < filenames.length; index += 1) {
          await tagEditorActions.selectTrackByFilename(filenames[index]);
          await tagEditorActions.setArtist(originalCredits[index].rawArtist);
        }
        await tagEditorActions.applyAndWaitForSavedFiles();
        await searchToolbarActions.waitForQuery(CONTROL_LEAD_SOLO);
        await page.reload();
        await galleryActions.waitForGalleryReady();
        await searchToolbarActions.waitForQuery(CONTROL_LEAD_SOLO);
        await galleryActions.selectAlbumDetailsByIdentity({ artist: CONTROL_LEAD, album: CONTROL_LEAD_SOLO, year: '2026' });
        await trackModalActions.waitForInteractiveSummary();
        expect(await trackModalActions.readTrackCredits(4)).toEqual(originalCredits);
        await trackModalActions.close();
        await searchToolbarActions.clearSearch({ submitWithEnter: true });
        await searchToolbarActions.waitForQuery('');
        await navigationPanelActions.selectSidebarArtistByName(CONTROL_PARTNER);
        await navigationPanelActions.waitForSidebarSelection(CONTROL_PARTNER);
        await searchToolbarActions.waitForQuery('');
        await artistFamilyActions.waitForViewReady(CONTROL_PARTNER);
        await artistFamilyActions.selectOnlyChipByName(CONTROL_LEAD);
        await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_LEAD, CONTROL_LEAD_SOLO);
      });
    }
  }
});

test('FTC-ARTIST-FAMILY-015 excludes compilation track credits from family relations while keeping ordinary shared releases related', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  startupRelationProjectionReadiness,
  stepLogger,
}) => {
  await stepLogger.step('Open the production app after startup builds the Postgres relation projection', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    expectStartupProjectionRebuilt(expect, startupRelationProjectionReadiness);
    await expectPostgresBrowse(expect, galleryActions);
    expect(await navigationPanelActions.readSidebarArtistNameCount(COMPILATION_LEAD)).toBe(1);
    expect(await navigationPanelActions.readSidebarArtistNameCount(COMPILATION_GUEST)).toBe(1);
    expect(await navigationPanelActions.readSidebarArtistNameCount(CONTROL_LEAD)).toBe(1);
    expect(await navigationPanelActions.readSidebarArtistNameCount(CONTROL_PARTNER)).toBe(1);
    expect(await navigationPanelActions.readSidebarArtistNameCount(SOUNDTRACK_LEAD)).toBe(1);
    expect(await navigationPanelActions.readSidebarArtistNameCount(SOUNDTRACK_GUEST)).toBe(1);
  });

  await stepLogger.step('Select one compilation member without inheriting the other member as family', async () => {
    await navigationPanelActions.selectSidebarArtistByName(COMPILATION_LEAD);
    await navigationPanelActions.waitForSidebarSelection(COMPILATION_LEAD);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      COMPILATION_LEAD,
      COMPILATION_LEAD_SOLO,
    );
    const familyPanel = await artistFamilyActions.readPanelState();
    expect(familyPanel.chipTexts).not.toContain(COMPILATION_GUEST);
    expect(familyPanel.chipTexts).not.toContain(COMPILATION_OWNER);
    const artistHeadings = await galleryActions.readArtistHeadings();
    expect(artistHeadings).not.toContain(COMPILATION_GUEST);
    expect(artistHeadings).not.toContain(COMPILATION_OWNER);
  });

  await stepLogger.step('Open the second compilation member through the normal sidebar', async () => {
    await navigationPanelActions.selectSidebarArtistByName(COMPILATION_GUEST);
    await navigationPanelActions.waitForSidebarSelection(COMPILATION_GUEST);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      COMPILATION_GUEST,
      COMPILATION_GUEST_SOLO,
    );
    const familyPanel = await artistFamilyActions.readPanelState();
    expect(familyPanel.chipTexts).not.toContain(COMPILATION_LEAD);
    expect(familyPanel.chipTexts).not.toContain(COMPILATION_OWNER);
    const artistHeadings = await galleryActions.readArtistHeadings();
    expect(artistHeadings).not.toContain(COMPILATION_LEAD);
    expect(artistHeadings).not.toContain(COMPILATION_OWNER);
  });

  await stepLogger.step('Keep the artist linked by hand and their shared release in Artist Family', async () => {
    await navigationPanelActions.selectSidebarArtistByName(CONTROL_LEAD);
    await navigationPanelActions.waitForSidebarSelection(CONTROL_LEAD);
    await artistFamilyActions.waitForViewReady(CONTROL_LEAD);
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(CONTROL_LEAD);
    const familyChips = await artistFamilyActions.readChipTexts();
    expect([...familyChips].sort()).toEqual(
      [CONTROL_LEAD, CONTROL_PARTNER, CONTROL_OWNER].sort(),
    );
    await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_LEAD, CONTROL_LEAD_SOLO);
    await galleryActions.scrollToAlbumUnderHeading(
      CONTROL_PARTNER,
      CONTROL_PARTNER_SOLO,
    );
    await galleryActions.waitForAlbumVisibleUnderHeading(
      CONTROL_PARTNER,
      CONTROL_PARTNER_SOLO,
    );
    expect(await galleryActions.readArtistHeadings()).toEqual(
      expect.arrayContaining([CONTROL_LEAD, CONTROL_PARTNER]),
    );
    await expectPostgresBrowse(expect, galleryActions);
  });

  await stepLogger.step('Exclude Soundtracks and OST folder evidence', async () => {
    await navigationPanelActions.selectSidebarArtistByName(SOUNDTRACK_LEAD);
    await navigationPanelActions.waitForSidebarSelection(SOUNDTRACK_LEAD);
    await galleryActions.waitForAlbumVisibleUnderHeading(SOUNDTRACK_LEAD, SOUNDTRACK_LEAD_SOLO);
    const familyPanel = await artistFamilyActions.readPanelState();
    expect(familyPanel.chipTexts).not.toContain(SOUNDTRACK_GUEST);
    expect(familyPanel.chipTexts).not.toContain(SOUNDTRACK_OWNER);
  });

  await stepLogger.step('Require every emitted family pill to resolve a contributing album', async () => {
    await navigationPanelActions.selectSidebarArtistByName(CONTROL_LEAD);
    await navigationPanelActions.waitForSidebarSelection(CONTROL_LEAD);
    await artistFamilyActions.waitForViewReady(CONTROL_LEAD);
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(CONTROL_LEAD);
    expect([...(await artistFamilyActions.readChipTexts())].sort()).toEqual(
      [CONTROL_LEAD, CONTROL_PARTNER, CONTROL_OWNER].sort(),
    );
    for (const [familyArtist, expectedAlbum] of [
      [CONTROL_LEAD, CONTROL_LEAD_SOLO],
      [CONTROL_PARTNER, CONTROL_PARTNER_SOLO],
      [CONTROL_OWNER, CONTROL_SHARED_ALBUM],
    ]) {
      await artistFamilyActions.selectOnlyChipByName(familyArtist);
      await galleryActions.scrollToAlbumUnderHeading(familyArtist, expectedAlbum);
      await galleryActions.waitForAlbumVisibleUnderHeading(familyArtist, expectedAlbum);
      const visibleAlbums = await galleryActions.readAlbumNamesByHeading(familyArtist);
      expect(visibleAlbums.length, `${familyArtist} must own an album in the selected family payload`).toBeGreaterThan(0);
    }
  });

  await stepLogger.step('Keep an album-title search visible under its selected featured performer', async () => {
    await searchToolbarActions.search('Tribute To Harley-Davidson', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Tribute To Harley-Davidson');
    await navigationPanelActions.selectSidebarArtistByName('U.D.O.');
    await navigationPanelActions.waitForSidebarSelection('U.D.O.');
    await galleryActions.waitForAlbumVisibleUnderHeading('U.D.O.', 'Tribute To Harley-Davidson');

    const subsectionTitle = await galleryActions.readAlbumSubsectionTitle(
      'U.D.O.',
      'Tribute To Harley-Davidson',
    );
    expect(subsectionTitle).toBe('Featured On');
    expect(await galleryActions.readAlbumNamesByHeading('U.D.O.')).toEqual(['Tribute To Harley-Davidson']);
  });
});

test('FTC-ARTIST-FAMILY-016 reuses complete virtualized family data for no-query member navigation', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  stepLogger,
}) => {
  let initialHeadings = [];

  await stepLogger.step('Open the complete unfiltered ordinary family with viewport virtualization', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName('The Flower Kings');
    await navigationPanelActions.waitForSidebarSelection('The Flower Kings');
    await artistFamilyActions.waitForViewReady('The Flower Kings');
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive('The Flower Kings');
    initialHeadings = await galleryActions.readArtistHeadings();
    expect(initialHeadings[0]).toBe('The Flower Kings');
  });

  await stepLogger.step('Promote another family member locally without a loading transition', async () => {
    const transition = await navigationPanelActions
      .selectMountedFamilyArtistAndObserveTransition('Agents Of Mercy');

    expect(transition.viewDataRequests).toEqual([]);
    expect(transition.loadingScreenActivated).toBe(false);
    expect(transition.loaderSpinnerActivated).toBe(false);
    expect(transition.galleryChildrenReplaced).toBe(false);
    expect(transition.galleryCleared).toBe(false);
    expect(transition.galleryReplaced).toBe(false);
    expect(transition.pendingSelectedArtistReconcile).toBe(false);
    expect(transition.pendingViewTransition).toBe(false);
    expect(transition.activeViewRequestUrl).toBe('');
    expect(transition.query).toBe('');
    expect(transition.locationHasQuery).toBe(false);
    expect(transition.locationArtist).toBe('Agents Of Mercy');
    expect(transition.selectedArtist).toBe('Agents Of Mercy');
    expect(transition.primaryGroupNames).toEqual(['Agents Of Mercy']);
    expect([...transition.familyGroupNames].sort()).toEqual(
      ['The Flower Kings', 'Roine Stolt'].sort(),
    );
    expect(transition.visibleGroupNames[0]).toBe('Agents Of Mercy');
    expect(transition.visibleGroupNames).not.toEqual(initialHeadings);
  });

  await stepLogger.step('Keep the rearranged primary and virtualized family albums reachable', async () => {
    await navigationPanelActions.waitForSidebarSelection('Agents Of Mercy');
    await artistFamilyActions.waitForPrimaryChipActive('Agents Of Mercy');
    await galleryActions.waitForAlbumVisibleUnderHeading(
      'Agents Of Mercy',
      'Functional Fixture Album 329',
    );
    await galleryActions.scrollToAlbumUnderHeading(
      'The Flower Kings',
      'Functional Fixture Album 325',
    );
    await galleryActions.waitForAlbumVisibleUnderHeading(
      'The Flower Kings',
      'Functional Fixture Album 325',
    );
    await galleryActions.scrollToAlbumUnderHeading(
      'Roine Stolt',
      'Functional Fixture Album 338',
    );
    await galleryActions.waitForAlbumVisibleUnderHeading(
      'Roine Stolt',
      'Functional Fixture Album 338',
    );
  });
  await stepLogger.step('Fetch authoritative membership when a mounted member lacks shared albums', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(CONTROL_LEAD);
    await navigationPanelActions.waitForSidebarSelection(CONTROL_LEAD);
    await artistFamilyActions.waitForViewReady(CONTROL_LEAD);
    await artistFamilyActions.expand();
    const transition = await navigationPanelActions
      .selectMountedFamilyArtistAndObserveTransition(CONTROL_PARTNER);
    expect(transition.viewDataRequests).toHaveLength(1);
    expect(new URL(transition.viewDataRequests[0]).searchParams.get('artist')).toBe(CONTROL_PARTNER);
    expect(transition.selectedArtist).toBe(CONTROL_PARTNER);
    expect(transition.primaryGroupNames).toEqual([CONTROL_PARTNER]);
    for (const album of ['Mulan', CONTROL_SHARED_ALBUM]) {
      await galleryActions.scrollToAlbumUnderHeading(CONTROL_PARTNER, album);
      await galleryActions.waitForAlbumVisibleUnderHeading(CONTROL_PARTNER, album);
    }
  });
});
