import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import {
  createAlbumSourceOwnershipFixture, removeAlbumSourceOwnershipFixture,
  stageOwnedLegacyCoverContamination, stageOwnedLegacyInFolderCover, stageOwnedAutomaticInFolderCover,
  readOwnedLegacyCoverState,
} from '../helpers/albumSourceOwnershipFixture.js';
import { setCoverLookupProviderLatency, setOwnedLegacyCoverRepairProvider } from '../helpers/coverLookupProviderHelpers.js';
import { isSourceTotalsUrl } from '../helpers/productionViewObserver.js';
import { coverPathForReference, coverReferenceForPath } from '../helpers/coverReferences.js';
import { withTrackPaths } from '../helpers/trackReferences.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';
import { rescanForNextCase, restartForNextCase } from '../helpers/libraryForNextCase.js';

let ownedFixture;
let coverPassScope = null;

async function expectCompleteSourceTracks(payload, fixture, trackModalActions, tagEditorActions = null) {
  // Pages name tracks by reference; each is compared as the fixture file it names.
  const album = await withTrackPaths(payload);
  const sources = ['Real Album', 'Complete copy'].map(folder =>
    [1, 2].flatMap(disc => [1, 2].map(number => path.join(fixture.owner, folder, `CD${disc}`, `${number}.mp3`))),
  );
  const expectedPaths = sources.flat();
  expect(album.tracks).toHaveLength(4);
  const selectedPaths = album.tracks.map(track => track.path);
  expect(sources.some(source => source.every(expected => selectedPaths.includes(expected)))).toBe(true);
  for (const excluded of fixture.excludedPaths) expect(album.tracks.map(track => track.path)).not.toContain(excluded);
  expect(album.duplicate_sources).toHaveLength(2);
  expect(new Set(album.duplicate_sources.map(source => source.folder_path))).toEqual(
    new Set(['Real Album', 'Complete copy'].map(folder => path.join(fixture.owner, folder))),
  );
  const duplicatePaths = [];
  for (const source of album.duplicate_sources) {
    expect(source.tracks).toHaveLength(4);
    const paths = source.tracks.map(track => track.path);
    expect(sources.some(expected => expected.every(trackPath => paths.includes(trackPath)))).toBe(true);
    for (const excluded of fixture.excludedPaths) expect(paths).not.toContain(excluded);
    duplicatePaths.push(...paths);
  }
  expect(new Set(duplicatePaths)).toEqual(new Set(expectedPaths));
  await expect(trackModalActions.trackModal.duplicateSourceTabs).toHaveCount(2);
  // Owner (2026-12-07): Album Details opens on the copy of the card it was opened from, the copy holding its tracks.
  const initialIndex = album.duplicate_sources.findIndex(source => (
    source.tracks.some(track => selectedPaths.includes(track.path))
  ));
  expect(initialIndex).toBeGreaterThanOrEqual(0);
  await expect(trackModalActions.trackModal.duplicateSourceTabs.nth(initialIndex)).toHaveClass(/\bis-active\b/u);
  await expect(trackModalActions.trackModal.duplicateSourceTabs.nth(1 - initialIndex)).not.toHaveClass(/\bis-active\b/u);
  await trackModalActions.waitForLoadedSummary();
  await expect(trackModalActions.trackModal.trackRows).toHaveCount(4);
  const openedPaths = (await withTrackPaths(await Promise.all([0, 1, 2, 3].map(row => trackModalActions.readTrackAt(row)))))
    .map(track => track.path);
  expect(new Set(openedPaths)).toEqual(new Set(selectedPaths));
  const displayedPaths = [];
  const tagEditorSources = [];
  for (let index = 0; index < 2; index += 1) {
    await trackModalActions.trackModal.duplicateSourceTabs.nth(index).click();
    await expect(trackModalActions.trackModal.duplicateSourceTabs.nth(index)).toHaveClass(/\bis-active\b/u);
    await trackModalActions.waitForLoadedSummary();
    await expect(trackModalActions.trackModal.trackRows).toHaveCount(4);
    const tracks = await withTrackPaths(await Promise.all([0, 1, 2, 3].map(row => trackModalActions.readTrackAt(row))));
    const paths = tracks.map(track => track.path);
    const expectedSource = sources.find(source => source.every(expected => paths.includes(expected)));
    expect(expectedSource).toBeTruthy();
    const sourceRoot = path.dirname(path.dirname(expectedSource[0]));
    for (const excluded of fixture.excludedPaths) expect(paths).not.toContain(excluded);
    displayedPaths.push(...paths);
    if (tagEditorActions) {
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 4 });
      const editorPaths = await withTrackPaths(await tagEditorActions.readTrackPaths());
      const summary = await tagEditorActions.readSummary();
      const { album: albumTag } = await tagEditorActions.readEditableValues(['album']);
      const folderPath = String(await tagEditorActions.tagEditor.folderPath.textContent() || '').trim();
      expect(new Set(editorPaths)).toEqual(new Set(paths));
      expect(summary.trackFilenames.sort()).toEqual(editorPaths.map(value => path.basename(value)).sort());
      const resolvedFolderPath = path.resolve(folderPath);
      const resolvedSourceRoot = path.resolve(sourceRoot);
      expect(
        resolvedFolderPath === resolvedSourceRoot
        || resolvedFolderPath.startsWith(`${resolvedSourceRoot}${path.sep}`),
      ).toBe(true);
      tagEditorSources.push({ albumTag, paths: editorPaths, sourceRoot });
      await tagEditorActions.close();
    }
  }
  expect(new Set(displayedPaths)).toEqual(new Set(expectedPaths));
  if (tagEditorActions) {
    expect(new Set(tagEditorSources.flatMap(source => source.paths))).toEqual(new Set(expectedPaths));
    expect(new Set(tagEditorSources.map(source => source.sourceRoot))).toEqual(
      new Set(['Real Album', 'Complete copy'].map(folder => path.join(fixture.owner, folder))),
    );
    expect(new Set(tagEditorSources.map(source => source.albumTag))).toEqual(new Set(['Real Album', 'REAL ÄLBUM']));
  }
  await trackModalActions.trackModal.duplicateSourceTabs.nth(initialIndex).click();
  await expect(trackModalActions.trackModal.duplicateSourceTabs.nth(initialIndex)).toHaveClass(/\bis-active\b/u);
  await trackModalActions.waitForLoadedSummary();
}
test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    ownedFixture = await createAlbumSourceOwnershipFixture(`E2E Album Source Ownership ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  // Each rescan's cover lookup searches only this case's own albums.
  coverPassScope = await rememberRecentCoverMissesExcept({ trackPathPrefixes: [ownedFixture.owner] });
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await coverPassScope.expectOnlyOwnedAlbumsSearched();
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  const scope = coverPassScope;
  coverPassScope = null;
  try {
    // What the case's own rescans searched.
    if (scope) await scope.expectOnlyOwnedAlbumsSearched();
  } finally {
    await managedAppLifecycle.stop();
    try {
      if (ownedFixture) await removeAlbumSourceOwnershipFixture(ownedFixture);
    } finally {
      ownedFixture = null;
      await restartForNextCase(managedAppLifecycle);
    }
    try {
      await rescanForNextCase({ galleryActions, appBarActions });
      if (scope) await scope.expectOnlyOwnedAlbumsSearched();
    } finally {
      if (scope) await scope.restore();
    }
  }
});

test('FTC-COVERS-025 a persisted inherited cover from a rejected mixed folder is repaired by a production rescan', { tag: '@area:cover-providers' }, async ({
  managedAppLifecycle, galleryActions, trackModalActions, coverLookupActions,
  appBarActions, page, stepLogger,
}) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  const target = { artist: fixture.artist, album: fixture.album, year: fixture.year };
  let inherited;
  await stepLogger.step('Stage uniquely owned legacy cover metadata before application startup', async () => {
    await managedAppLifecycle.stop();
    try {
      inherited = await stageOwnedLegacyCoverContamination(fixture);
      expect(inherited.origin).toBe('user');
      expect(inherited.provenance).toBeNull();
      expect(inherited.coverPath).toBe(inherited.wrongCoverPath);
      expect(inherited.repairPrevious).toBeNull();
    } finally {
      await managedAppLifecycle.restart();
    }
  });
  await stepLogger.step('Repair the inherited selection through the normal full scan control', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  });
  await stepLogger.step('Keep mixed-folder artwork off the unrelated loose release', async () => {
    await galleryActions.scrollToAlbumUnderHeading(fixture.artist, 'Unrelated Album');
    await expect(galleryActions.albumCoverByName('Unrelated Album')).toHaveCount(0);
    await expect(galleryActions.albumArtboxByName('Unrelated Album'))
      .toHaveAttribute('data-album-artbox-state', 'empty');
  });
  const inspectRepair = async () => {
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target);
    await trackModalActions.waitForLoadedSummary();
    await expectCompleteSourceTracks(opened.album, fixture, trackModalActions);
    expect(opened.album.cover_selection_origin).toBe('automatic');
    expect(opened.album.local_cover_width).toBe(1600);
    expect(opened.album.local_cover_height).toBe(1600);
    expect(await coverPathForReference(opened.album.cover_ref)).not.toBe(inherited.wrongCoverPath);
    const visibleCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'repaired physical album artwork',
      { expectedCoverPath: await coverPathForReference(opened.album.cover_ref) },
    );
    expect(visibleCover.coverPath).toBe(await coverPathForReference(opened.album.cover_ref));
    const persisted = await readOwnedLegacyCoverState(fixture);
    expect(persisted.coverPath).toBe(await coverPathForReference(opened.album.cover_ref));
    expect(persisted.origin).toBe('automatic');
    expect(persisted.repairPrevious).toEqual({
      cover_path: inherited.wrongCoverPath,
      cover_selection_origin: 'user',
      cover_revision: inherited.wrongRevision,
    });
    await trackModalActions.close();
  };
  await stepLogger.step('Display eligible album artwork and retain the persisted repair audit', inspectRepair);
  await stepLogger.step('Retain the repaired artwork after browser reload', async () => {
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await inspectRepair();
  });
});

test('FTC-ALBUM-DETAILS-023 mixed and orphan copies stay outside album details while CD siblings and complete album sources survive reload and rescan', { tag: '@area:album-details' }, async ({
  galleryActions, trackModalActions, tagEditorActions, navigationPanelActions, artistPageSettingsActions,
  utilityTabBarActions, utilityProblematicFilesActions, settingsModalAppBarActions, page, appBarActions, stepLogger,
}) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  const target = { artist: fixture.artist, album: fixture.album, year: fixture.year };
  const inspectAlbum = async ({ verifyTagEditor = false } = {}) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    const { album } = await withTrackPaths(await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target));
    const tracks = album.tracks || [];
    expect(tracks).toHaveLength(4);
    expect(new Set(tracks.map(track => track.disc_number))).toEqual(new Set([1, 2]));
    for (const excluded of fixture.excludedPaths) expect(tracks.map(track => track.path)).not.toContain(excluded);
    expect(album.local_cover_width).toBe(1600);
    expect(album.local_cover_height).toBe(1600);
    expect(await coverPathForReference(album.cover_ref)).not.toContain('Random songs');
    await trackModalActions.waitForLoadedSummary();
    await expectCompleteSourceTracks(album, fixture, trackModalActions, verifyTagEditor ? tagEditorActions : null);
    await trackModalActions.close();
    return album;
  };
  await stepLogger.step('Route Edit Tags to each active complete physical source', async () => {
    await inspectAlbum({ verifyTagEditor: true });
  });
  await stepLogger.step('Keep the complete tagged Deluxe edition separate from the original sources', async () => {
    const deluxe = await withTrackPaths(await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({ ...target, year: '2027' }));
    expect(deluxe.album.edition).toBe('Deluxe');
    expect(deluxe.album.tracks).toHaveLength(4);
    expect(new Set(deluxe.album.tracks.map(track => track.disc_number))).toEqual(new Set([1, 2]));
    for (const track of deluxe.album.tracks) expect(track.path).toMatch(/[\\/]Deluxe[\\/]CD[12][\\/]/u);
    await trackModalActions.waitForLoadedSummary();
    await expect(trackModalActions.trackModal.trackRows).toHaveCount(4);
    await trackModalActions.close();
  });
  await stepLogger.step('Keep rejected files accessible in Loose Tracks', async () => {
    await navigationPanelActions.selectSidebarArtistByName(fixture.artist);
    await navigationPanelActions.waitForSidebarSelection(fixture.artist);
    await artistPageSettingsActions.openNonAlbumTracks(2);
    await artistPageSettingsActions.expectNonAlbumTrackPaths(fixture.excludedPaths.filter(value => value.endsWith('copied-song.mp3')));
    await artistPageSettingsActions.closeNonAlbumTracks();
    await galleryActions.waitForAlbumVisibleUnderHeading(fixture.artist, 'Unrelated Album');
  });
  await stepLogger.step('Retain the orphan duplicates as repairable Problematic Files', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(fixture.artist);
    await utilityProblematicFilesActions.waitForSearchResults(fixture.artist);
    await utilityProblematicFilesActions.selectAlbumByTitle(fixture.album);
    const rows = await withTrackPaths(await utilityProblematicFilesActions.readDetectedTrackRows());
    for (const excluded of fixture.excludedPaths.filter(value => value.endsWith('copied-song.mp3'))) {
      const row = rows.find(value => value.path === excluded);
      expect(row, `missing duplicate problem for ${excluded}`).toBeTruthy();
      expect(row.reasons.some(reason => /duplicate/iu.test(reason))).toBe(true);
    }
  });
  await stepLogger.step('Preserve membership after browser reload', async () => { await page.reload(); await inspectAlbum(); });
  await stepLogger.step('Reconstruct the same membership after a full physical rescan', async () => {
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await inspectAlbum();
  });
});

test('SMALL-SOUNDTRACK-GUEST a guest copy stays off the gallery and beside its soundtrack source in Problematic Files', { tag: '@area:album-details' }, async ({
  galleryActions, utilityTabBarActions, utilityProblematicFilesActions,
  searchToolbarActions, settingsModalAppBarActions, stepLogger,
}) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  await stepLogger.step('Keep the complete soundtrack and hide the guest copy album', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search('The Prince Of Egypt', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('The Prince Of Egypt');
    await expect.poll(() => galleryActions.readAlbumIdentityCardCount({
      artist: 'Various Artists', album: 'The Prince Of Egypt', year: '2026',
    })).toBe(1);
    await expect.poll(() => galleryActions.readAlbumIdentityCardCount({
      artist: 'Ofra Haza & Eden Riegel', album: 'The Prince Of Égypt', year: '2025',
    })).toBe(0);
  });
  await stepLogger.step('Show the guest file as a duplicate beside the soundtrack source', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search('Various Artists');
    await utilityProblematicFilesActions.waitForSearchResults('Various Artists');
    const summary = await utilityProblematicFilesActions.selectAlbumByTitle('The Prince Of Egypt');
    expect(summary.artist).toBe('Various Artists');
    expect(summary.problemReasons).toContain('Duplicate files');
    // Rows name their files by reference; each is compared as the fixture file it names.
    const rows = await withTrackPaths(await utilityProblematicFilesActions.readDetectedTrackRows());
    const stray = rows.find(row => row.path === fixture.soundtrackStrayPath);
    expect(stray, 'missing guest duplicate beside soundtrack source').toBeTruthy();
    expect(stray.reasons.some(reason => /duplicate/iu.test(reason))).toBe(true);
  });
  // Owner (2026-11-25, round 12): one Paths row names every folder of the entry and its duplicates once,
  // each folder on its own line indented under the label.
  const ownedFolder = name => path.join(fixture.owner, name);
  await stepLogger.step('Name every folder once under one Paths label, indented', async () => {
    const { rendered, payload } = await utilityProblematicFilesActions.readSelectedDetailFolders();
    expect(payload.hasAlbumFolders, 'the owner receives the folders').toBe(true);
    expect(payload.hasDuplicateFolders, 'no separate duplicate list').toBe(false);
    expect(Object.keys(rendered), 'one Paths row').toEqual(['album']);
    const folders = rendered.album.folders;
    expect(rendered.album.label).toBe(folders.length === 1 ? 'Path:' : 'Paths:');
    expect(new Set(folders).size, 'each folder appears once').toBe(folders.length);
    expect(folders).toEqual(expect.arrayContaining([ownedFolder('Soundtrack'), ownedFolder('Soundtrack stray')]));
    expect(rendered.album.valuesIndented, 'each folder sits indented under the label').toBe(true);
  });
  await stepLogger.step('Show no duplicate line for an entry without a duplicate problem', async () => {
    await utilityProblematicFilesActions.search(fixture.artist);
    await utilityProblematicFilesActions.waitForSearchResults(fixture.artist);
    const items = await utilityProblematicFilesActions.readVisibleListItems();
    let checked = 0;
    for (let index = 0; index < items.length; index += 1) {
      await utilityProblematicFilesActions.selectListItemByIndex(index);
      const summary = await utilityProblematicFilesActions.readSelectedDetailSummary();
      if (summary.problemReasons.some(reason => /duplicate/iu.test(reason))) continue;
      const { rendered, payload } = await utilityProblematicFilesActions.readSelectedDetailFolders();
      expect(payload.hasDuplicateFolders, `${summary.title} carries no duplicate folders`).toBe(false);
      expect(Object.keys(rendered), `${summary.title} shows one Paths row`).toEqual(['album']);
      expect(rendered.album.folders.length, `${summary.title} names its folder`).toBeGreaterThan(0);
      checked += 1;
    }
    expect(checked, 'the fixture lists an entry without a duplicate problem').toBeGreaterThan(0);
  });
});

test('FTC-COVERS-029 duplicate physical sources keep Cover Lookup and saved cover inside the selected release folder', { tag: '@area:cover-providers' }, async ({
  galleryActions, trackModalActions, coverLookupActions, stepLogger,
}) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  const target = { artist: fixture.artist, album: fixture.album, year: fixture.year };
  let selectedRoot;
  let siblingRoot;
  let siblingCoverBytes;

  await stepLogger.step('Open one complete physical source and identify its duplicate sibling', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    const { album } = await withTrackPaths(await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target));
    await trackModalActions.waitForLoadedSummary();
    const selectedRoots = new Set(album.tracks.map(track => path.dirname(path.dirname(track.path))));
    expect(selectedRoots.size).toBe(1);
    selectedRoot = [...selectedRoots][0];
    const duplicateRoots = album.duplicate_sources.map(source => source.folder_path);
    expect(new Set(duplicateRoots)).toEqual(new Set([
      path.join(fixture.owner, 'Real Album'),
      path.join(fixture.owner, 'Complete copy'),
    ]));
    siblingRoot = duplicateRoots.find(root => root !== selectedRoot);
    expect(siblingRoot).toBeTruthy();
    siblingCoverBytes = await fs.readFile(path.join(siblingRoot, 'cover.png'));
  });

  await stepLogger.step('Show local candidates only from the selected release folder', async () => {
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const cards = coverLookupActions.coverLookup.localCoverCards;
    await expect(cards).toHaveCount(2);
    const candidatePaths = await Promise.all(
      [...Array(await cards.count()).keys()].map(async index => {
        const candidateReference = String(
          await cards.nth(index).getAttribute('data-select-local-cover') || '',
        ).trim();
        expect(candidateReference).not.toBe('');
        // Cards name images by opaque reference; the isolated E2E database maps each to its file.
        return coverPathForReference(candidateReference);
      }),
    );
    expect(new Set(candidatePaths)).toEqual(new Set([
      path.join(selectedRoot, 'cover.png'),
      path.join(selectedRoot, 'manual-choice.png'),
    ]));
    for (const candidatePath of candidatePaths) {
      const relative = path.relative(selectedRoot, candidatePath);
      expect(relative).not.toBe('');
      expect(relative).not.toBe('..');
      expect(relative.startsWith(`..${path.sep}`)).toBe(false);
      expect(path.isAbsolute(relative)).toBe(false);
      expect(path.relative(siblingRoot, candidatePath).startsWith('..')).toBe(true);
    }
  });

  await stepLogger.step('Save only to the selected release and leave the sibling source untouched', async () => {
    const saved = await coverLookupActions.selectLocalCoverByNameAndSave('manual-choice.png');
    expect(saved.candidate.sourcePath).toBe(path.join(selectedRoot, 'manual-choice.png'));
    // Owner 2026-12-06: the chosen file itself is the cover; nothing is copied to cover.jpg.
    expect(saved.selectedCoverPath).toBe(path.join(selectedRoot, 'manual-choice.png'));
    expect(await coverPathForReference(saved.updatedAlbum.cover_ref)).toBe(saved.selectedCoverPath);
    expect(await fs.readFile(path.join(siblingRoot, 'cover.png'))).toEqual(siblingCoverBytes);
    const siblingCanonicalExists = await fs.stat(path.join(siblingRoot, 'cover.jpg'))
      .then(() => true, error => {
        if (error?.code === 'ENOENT') return false;
        throw error;
      });
    expect(siblingCanonicalExists).toBe(false);
  });
});

test('FTC-COVERS-043 differently tagged CD siblings expose only their own local cover', { tag: '@area:cover-providers' }, async ({
  galleryActions, trackModalActions, coverLookupActions, stepLogger,
}) => {
  const fixture = ownedFixture;

  await stepLogger.step('Open the first separately tagged album inside the CD-named collection', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    const { album } = await withTrackPaths(await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
      artist: fixture.artist,
      album: 'Wallet Album One',
      year: '2026',
    }));
    expect(album.tracks).toHaveLength(1);
    expect(album.tracks[0].path).toBe(path.join(fixture.owner, 'Wallet Box', 'CD01', '01.mp3'));
    await trackModalActions.waitForLoadedSummary();
  });

  await stepLogger.step('Render only the selected album cover and exclude its CD sibling', async () => {
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const cards = coverLookupActions.coverLookup.localCoverCards;
    await expect(cards).toHaveCount(1);
    await expect(cards.first()).toHaveAttribute('data-select-local-cover', await coverReferenceForPath(fixture.walletOneCover));
  });
});

test('FTC-COVERS-026 an explicit adequate local cover remains user-owned and makes no automatic provider queries after reload and rescan', { tag: '@area:cover-providers' }, async ({
  galleryActions, trackModalActions, coverLookupActions, page, appBarActions, stepLogger, thirdPartyRequestEvidence,
}) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  const target = { artist: fixture.artist, album: fixture.album, year: fixture.year };
  let saved;
  let displayedBaseline;
  await stepLogger.step('Select generated high resolution artwork through the real gallery Save flow', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity(target);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    saved = await coverLookupActions.selectLocalCoverByNameAndSave('manual-choice.png');
    expect(saved.updatedAlbum.cover_selection_origin).toBe('user');
    await trackModalActions.close();
    await page.reload();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target);
    expect(opened.album.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(saved.selectedCoverPath);
    expect(opened.album.cover_revision).toBe(saved.updatedAlbum.cover_revision);
    displayedBaseline = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'settled explicit selection before rescan',
      { expectedCoverPath: await coverPathForReference(opened.album.cover_ref), expectedCoverRevision: opened.album.cover_revision },
    );
    const fullSize = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: await coverPathForReference(opened.album.cover_ref), coverRevision: opened.album.cover_revision,
      label: 'explicit selection source before rescan',
    });
    expect(fullSize.sha256).toBe(saved.candidateFullSize.sha256);
    expect((await readOwnedLegacyCoverState(fixture)).provenance).toBe('explicit');
    await trackModalActions.close();
  });
  await stepLogger.step('Skip provider work and preserve the saved bytes through two rescans and reload', async () => {
    for (let pass = 0; pass < 2; pass += 1) {
      await coverLookupActions.resetProviderFixtureEvidence();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await page.reload();
      await galleryActions.waitForGalleryReady();
      const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target);
      expect(opened.album.cover_selection_origin).toBe('user');
      expect(await coverPathForReference(opened.album.cover_ref)).toBe(saved.selectedCoverPath);
      expect(opened.album.cover_revision).toBe(saved.updatedAlbum.cover_revision);
      const image = await coverLookupActions.readDisplayedImageEvidence(trackModalActions.trackModal.detailedCoverImage,
        'explicit selection after physical rescan', { expectedCoverPath: await coverPathForReference(opened.album.cover_ref), expectedCoverRevision: opened.album.cover_revision });
      expect(image.sha256).toBe(displayedBaseline.sha256);
      const fullSize = await coverLookupActions.readFullSizeCoverEvidence({
        coverPath: await coverPathForReference(opened.album.cover_ref), coverRevision: opened.album.cover_revision,
        label: 'explicit selection source after rescan',
      });
      expect(fullSize.sha256).toBe(saved.candidateFullSize.sha256);
      expect((await readOwnedLegacyCoverState(fixture)).provenance).toBe('explicit');
      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      const selectedReleaseQueries = new Set([
        `${fixture.artist} ${fixture.album}`,
        `${fixture.artist} ${fixture.album} ${fixture.year}`,
      ]);
      expect(
        (evidence.apple_search_terms || [])
          .map(term => String(term))
          .filter(term => selectedReleaseQueries.has(term)),
      ).toEqual([]);
      await trackModalActions.waitForCoverLookupImprovementIndicator(false);
      await trackModalActions.close();
    }
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-027 poor automatic in-folder cover upgrades to different adequate artwork on automatic search', { tag: '@area:cover-providers' }, async ({
  managedAppLifecycle, galleryActions, trackModalActions, coverLookupActions,
  appBarActions, page, stepLogger, thirdPartyRequestEvidence,
}, testInfo) => {
  test.setTimeout(240000);
  const fixture = ownedFixture;
  const target = { artist: fixture.artist, album: fixture.album, year: fixture.year };
  let inherited;
  let baselineImage;
  await stepLogger.step('Stage automatic ownership of correctly located undersized artwork while the application is stopped', async () => {
    await managedAppLifecycle.stop();
    try {
      inherited = await stageOwnedAutomaticInFolderCover(fixture);
      expect(inherited.origin).toBe('automatic');
      expect(inherited.provenance).toBeNull();
    } finally {
      await managedAppLifecycle.restart();
    }
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target);
    expect(opened.album.local_cover_width).toBe(640);
    expect(opened.album.local_cover_height).toBe(640);
    baselineImage = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'undersized automatic artwork',
      { expectedCoverPath: inherited.coverPath, expectedCoverRevision: inherited.wrongRevision },
    );
    await trackModalActions.close();
  });
  try {
    await stepLogger.step('Search through the normal scan control using adequate different artwork from the owned provider fixture', async () => {
      await setOwnedLegacyCoverRepairProvider(testInfo, target);
      await coverLookupActions.resetProviderFixtureEvidence();
      await appBarActions.triggerIncrementalScanAndWait();
      await coverLookupActions.waitForAutomaticProviderSearch(target);
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });
    const inspectReplacement = async () => {
      const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(target);
      expect(opened.album.cover_selection_origin).toBe('automatic');
      expect(opened.album.cover_revision).not.toBe(inherited.wrongRevision);
      expect(opened.album.local_cover_width).toBeGreaterThanOrEqual(2000);
      expect(opened.album.local_cover_height).toBeGreaterThanOrEqual(2000);
      const image = await coverLookupActions.readDisplayedImageEvidence(
        trackModalActions.trackModal.detailedCoverImage, 'automatic adequate legacy replacement',
        { expectedCoverPath: await coverPathForReference(opened.album.cover_ref), expectedCoverRevision: opened.album.cover_revision },
      );
      expect(image.sha256).not.toBe(baselineImage.sha256);
      const persisted = await readOwnedLegacyCoverState(fixture);
      expect(persisted.origin).toBe('automatic');
      expect(persisted.coverPath).toBe(await coverPathForReference(opened.album.cover_ref));
      await trackModalActions.waitForCoverLookupImprovementIndicator(false);
      await trackModalActions.close();
    };
    await stepLogger.step('Display and persist the replacement instead of leaving a suggestion', inspectReplacement);
    await stepLogger.step('Preserve the replacement after browser reload', async () => {
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await inspectReplacement();
    });
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  } finally {
    await coverLookupActions.setProviderFixtureMode('normal');
  }
});

test('FTC-COVERS-076 automatic covers of two albums show on their open artist page, which reads those covers and not its view again', { tag: '@area:cover-providers' }, async ({
  galleryActions, coverLookupActions, appBarActions, freshBrowserSession, page, stepLogger, thirdPartyRequestEvidence,
}, testInfo) => {
  test.setTimeout(240000);
  const { artist } = ownedFixture;
  const albums = ['Wallet Album One', 'Wallet Album Two'];
  const shownCovers = () => Promise.all(albums.map(async album => (
    (await galleryActions.waitForAlbumCoverReadyUnderHeading(artist, album)).productionSrc
  )));
  const viewReads = [];
  const coverReads = [];
  const navigations = [];
  // Every read that can bring a cover, in order: a failure below then names the one the page chose instead.
  const reads = [];
  const readsSeen = (expected) => `${expected} Reads seen: ${reads.join(', ') || 'none'}.`;
  // An album of the same artist renamed in another browser while the search runs.
  const renamed = 'Unrelated Album Renamed Elsewhere';
  const other = await freshBrowserSession.create();
  let renameShownAt = 0;
  let lastBusyStatusAt = 0;
  // The page's last status check: only a cover search was running.
  let onlySearching = false;
  let before;
  await stepLogger.step('Open the artist whose two albums have small covers', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
    before = await shownCovers();
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (['/view-data', '/album-covers', '/album-details'].includes(url.pathname)) {
        reads.push(`${new Date().toISOString().slice(11, 23)} ${url.pathname}`);
      }
      if (url.pathname === '/view-data' && !isSourceTotalsUrl(request.url())) viewReads.push(Date.now());
      if (url.pathname === '/album-covers') coverReads.push(url.searchParams.get('ids').split(','));
    });
    page.on('response', async (response) => {
      if (new URL(response.url()).pathname !== '/status' || !response.ok()) return;
      const answeredAt = Date.now();
      const status = await response.json().catch(() => ({}));
      onlySearching = Boolean(status.covers_in_progress && !status.scan_in_progress);
      if (status.covers_in_progress) lastBusyStatusAt = Math.max(lastBusyStatusAt, answeredAt);
    });
    page.on('framenavigated', (frame) => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
  });
  await stepLogger.step('Another browser has the new name of a third album ready to save', async () => {
    await other.galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await other.galleryActions.waitForGalleryReady();
    await other.galleryActions.selectAlbumDetailsByIdentity({ artist, album: 'Unrelated Album', year: '2026' });
    await other.trackModalActions.waitForInteractiveSummary();
    await other.trackModalActions.openTagEditor();
    await other.tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await other.tagEditorActions.selectAllTracks();
    await other.tagEditorActions.setAlbumName(renamed);
  });
  try {
    await stepLogger.step('Find better covers for both through the normal scan control while the page stays open', async () => {
      await setOwnedLegacyCoverRepairProvider(testInfo, { artist, albums });
      // The page's status checks see the search running, as they do in a library of real size.
      await setCoverLookupProviderLatency(testInfo, 3);
      await coverLookupActions.resetProviderFixtureEvidence();
      // The scan indicator spins until the covers are searched too, so only the scan itself is waited for. The search
      // then goes on through this case's other albums, one request every 1.5 seconds: far longer than one save takes.
      await appBarActions.triggerIncrementalScanAndWaitForBusy();
      await appBarActions.waitForIncrementalScanComplete();
      await expect.poll(() => onlySearching, {
        timeout: 15000, intervals: [100], message: 'The page sees the cover search running after the scan.',
      }).toBe(true);
      const [saved] = await Promise.all([
        other.tagEditorActions.applyAndWaitForSavedFiles(),
        expect(galleryActions.galleryPage.albumCard.cardByAlbumName(renamed), 'The rename made elsewhere shows.')
          .toHaveCount(1, { timeout: 30000 }).then(() => { renameShownAt = Date.now(); }),
      ]);
      expect(saved.save_task_status).toBe('completed');
      await expect.poll(() => lastBusyStatusAt, {
        timeout: 10000, message: 'The cover search still ran when the rename made elsewhere showed.',
      }).toBeGreaterThan(renameShownAt);
      for (const album of albums) await coverLookupActions.waitForAutomaticProviderSearch({ album });
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });
    await stepLogger.step('Both new covers show without a reload, read by one request that names the two albums', async () => {
      await expect.poll(async () => {
        const shown = await shownCovers();
        return shown.map((source, index) => source !== before[index]);
      }, { timeout: 30000, message: 'Expected both open cards to show their new cover' }).toEqual([true, true]);
      expect(navigations).toEqual([]);
      // A view read repeated meanwhile for the rename can bring both covers before the search ends. The page asks for
      // the named covers once its own status check sees that end, which can be after this case's check saw it.
      await expect(async () => {
        expect(coverReads, readsSeen('One read of both covers.')).toHaveLength(1);
      }).toPass({ timeout: 30000 });
      expect(new Set(coverReads[0]).size).toBe(2);
      // Two more status checks: a view load that had to wait would start with one of them.
      for (let checks = 0; checks < 2; checks += 1) {
        await page.waitForResponse(response => new URL(response.url()).pathname === '/status' && response.ok(), { timeout: 30000 });
      }
      expect(viewReads.filter(readAt => readAt > lastBusyStatusAt), readsSeen('No view load after the cover search ended.')).toEqual([]);
      expect(coverReads).toHaveLength(1);
    });
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  } finally {
    await setCoverLookupProviderLatency(testInfo, 0);
    await coverLookupActions.setProviderFixtureMode('normal');
  }
});
