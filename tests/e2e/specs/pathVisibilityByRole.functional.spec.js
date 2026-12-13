import { expect, test } from '../support/baseFixtures.js';
import {
  enrollListenerMember,
  installPathVisibilityFixture,
  openLooseTracks,
  playLooseTrack,
  readDuplicateFolders,
  readLooseTrackPath,
  startTrack,
  uninstallPathVisibilityFixture,
} from '../actions/pathVisibilityActions.js';
import { LOOSE_INTERVIEW_SECTION } from '../helpers/pathVisibilityFixture.js';
import { summarizePathExposures } from '../helpers/pathExposureEvidence.js';

// Owner items PF-DETAIL-PATHS and COL-07 (approved 2026-11-29): the owner reads every library path, each
// folder of a Problematic Files entry on its own indented line under one Path:/Paths: label; a member reads no
// path anywhere, receives none, and still plays music. The member signs in through the login page in its own
// browser (`freshBrowserSession`); the owner is the suite's signed-in page.
test.use({ authenticateFreshBrowserSession: false, viewport: { width: 1440, height: 960 } });

let fixture;

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  fixture = await installPathVisibilityFixture({ managedAppLifecycle, galleryActions, appBarActions });
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  try {
    await uninstallPathVisibilityFixture(fixture, { managedAppLifecycle, galleryActions, appBarActions });
  } finally {
    fixture = null;
  }
});

test('FTC-PATH-VIS-001 the owner sees library paths as one indented Paths list in Problematic Files and in Loose Tracks and Album Details', { tag: '@area:problematic-files' }, async ({
  artistPageSettingsActions, galleryActions, settingsModalAppBarActions, stepLogger, trackModalActions,
  utilityProblematicFilesActions, utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  await stepLogger.step('Problematic Files names both folders of the soundtrack entry under one Paths label', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search('Various Artists');
    await utilityProblematicFilesActions.waitForSearchResults('Various Artists');
    await utilityProblematicFilesActions.selectAlbumByTitle('The Prince Of Egypt');
    const { rendered, payload } = await utilityProblematicFilesActions.readSelectedDetailFolders();
    expect(payload.hasAlbumFolders, 'the owner receives the folders').toBe(true);
    expect(Object.keys(rendered), 'one Paths row').toEqual(['album']);
    expect(rendered.album.label).toBe('Paths:');
    expect([...rendered.album.folders].sort(), 'each folder once, in full').toEqual([...fixture.soundtrackFolders].sort());
    expect(rendered.album.valuesIndented, 'each folder sits indented under the label').toBe(true);
    expect(rendered.album.onOwnLines, 'each folder on its own line').toBe(true);
    await settingsModalAppBarActions.closeSettings();
  });
  await stepLogger.step('Loose Tracks shows the File path column with the loose track\'s library path', async () => {
    await openLooseTracks(artistPageSettingsActions, fixture.looseTitle);
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumPathColumnHeaders.first()).toBeVisible();
    expect(await readLooseTrackPath(artistPageSettingsActions, fixture.looseTitle))
      .toEqual({ text: fixture.looseDisplayPath, title: fixture.looseDisplayPath });
    await artistPageSettingsActions.closeNonAlbumTracks();
  });
  await stepLogger.step('Album Details names each duplicate copy\'s folder on its Files tab and folder button', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: fixture.year });
    await trackModalActions.waitForLoadedSummary();
    await expect(trackModalActions.trackModal.duplicateSourceTabs).toHaveCount(2);
    await expect(trackModalActions.trackModal.duplicateFolderButtons).toHaveCount(2);
    const folders = await readDuplicateFolders(trackModalActions);
    expect(folders.tabLabels).toEqual(['Files 1', 'Files 2']);
    expect([...folders.tabTitles].sort()).toEqual([...fixture.duplicateFolders].sort());
    expect([...folders.folderButtonTitles].sort()).toEqual([...fixture.duplicateFolders].sort());
    await trackModalActions.close();
  });
});

test('FTC-PATH-VIS-002 a Listener reads and receives no library path on Loose Tracks or Album Details or Settings and still plays music', { tag: '@area:problematic-files' }, async ({
  page, baseURL, freshBrowserSession, stepLogger, testArtifacts,
}) => {
  test.setTimeout(300000);
  let member;
  let albumTrackTitles;
  await stepLogger.step('The owner adds a Listener who signs in through the login page', async () => {
    member = await enrollListenerMember(page, freshBrowserSession, { origin: new URL(baseURL).origin, fixture });
    await member.galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await member.galleryActions.waitForGalleryReady();
    await member.pathExposurePage.startDomRecording(member.markers);
  });
  await stepLogger.step('Loose Tracks lists the loose track without a File path column and plays it', async () => {
    const { artistPageSettings } = member.artistPageSettingsActions;
    await openLooseTracks(member.artistPageSettingsActions, fixture.looseTitle);
    await expect(artistPageSettings.nonAlbumSectionByTitle(LOOSE_INTERVIEW_SECTION)).toHaveCount(1);
    await expect(artistPageSettings.nonAlbumPathColumnHeaders).toHaveCount(0);
    await expect(artistPageSettings.nonAlbumPathCells).toHaveCount(0);
    const { mark, track } = await startTrack(member, () => playLooseTrack(member.artistPageSettingsActions, fixture.looseTitle));
    const evidence = await member.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
    expect(evidence.nonZeroSamples, `${track.title} produced audio`).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta, `${track.title} rendered audio frames`).toBeGreaterThan(0);
    await member.globalPlayerActions.pauseIfPlaying();
    await member.artistPageSettingsActions.closeNonAlbumTracks();
  });
  await stepLogger.step('Album Details shows the album without duplicate folders or Files tabs and plays it', async () => {
    const { trackModal } = member.trackModalActions;
    await member.galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: fixture.year });
    await member.trackModalActions.waitForLoadedSummary();
    await expect(trackModal.trackRows).toHaveCount(4);
    albumTrackTitles = await member.trackModalActions.readTrackTitles();
    await expect(trackModal.duplicateSourceTabs).toHaveCount(0);
    await expect(trackModal.duplicateFolderButtons).toHaveCount(0);
    await expect(trackModal.folderButton).toBeHidden();
    const { mark, track } = await startTrack(member, () => member.trackModalActions.playTrackAt(0));
    const evidence = await member.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
    expect(evidence.nonZeroSamples, `${track.title} produced audio`).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta, `${track.title} rendered audio frames`).toBeGreaterThan(0);
    await member.globalPlayerActions.pauseIfPlaying();
    await member.trackModalActions.close();
  });
  await stepLogger.step('Settings offers no Problematic Files', async () => {
    await member.settingsModalAppBarActions.openSettings();
    await expect(member.utilityTabBarActions.utilityTabBar.tabByKey('appearance')).toBeVisible();
    await expect(member.utilityTabBarActions.utilityTabBar.tabByKey('problematic-files')).toBeHidden();
    await member.settingsModalAppBarActions.closeSettings();
  });
  await stepLogger.step('No path was readable on the page or in anything the page received', async () => {
    const shown = await member.pathExposurePage.finishDomRecording();
    member.playbackEvidence.stop();
    const received = await member.exposure.stop();
    const inventory = summarizePathExposures(received);
    testArtifacts.queueJsonAttachment('listener-path-exposure.json', { shown, inventory, received });
    // The tracklist reaches a member in the page's own bootstrap or in /album-details; either way it was scanned.
    for (const title of albumTrackTitles) {
      expect(member.exposure.carrying(title), `Album Details track "${title}" was received and scanned`).not.toEqual([]);
    }
    expect(received.filter((entry) => entry.readError), 'every text response was read').toEqual([]);
    expect(shown, 'no path text or tooltip').toEqual([]);
    expect(inventory, 'no path in any response body or WebSocket frame').toEqual([]);
  });
});
