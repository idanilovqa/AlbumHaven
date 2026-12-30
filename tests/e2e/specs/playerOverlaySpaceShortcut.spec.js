import { expect, test } from '../support/baseFixtures.js';

const CASE_ID = 'FTC-PLAYER-014';
const PLAYBACK_TARGET = {
  artist: 'Album Haven Last.fm Fixture',
  album: 'Signed Scrobble Journey',
  year: '2026',
};
let playerTitle = '';

function expectedPlayback(paused) {
  return {
    title: playerTitle,
    playbackControl: paused ? 'Play' : 'Pause',
    paused,
  };
}

test(`${CASE_ID} Space controls background playback across Album Details, notifications, and Settings`, { tag: '@area:playback' }, async ({
  coverLookupActions,
  galleryActions,
  globalPlayerActions,
  appBarActions,
  playbackEvidence,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
}) => {
  let playbackPath = '';
  await stepLogger.step('Start generated-media playback with Album Details left open', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PLAYBACK_TARGET)).toEqual(PLAYBACK_TARGET);
    const albumDetailsStack = await trackModalActions.trackModal
      .readStackingCheckpoint(appBarActions.appBar);
    expect(albumDetailsStack).toMatchObject({ appBarCoveredByAlbumDetails: true });
    expect(albumDetailsStack.modalZIndex).toBeGreaterThan(albumDetailsStack.appBarZIndex);
    const playbackMark = await playbackEvidence.playbackMark();
    const track = await trackModalActions.playTrackAt(0);
    playbackPath = track.path;
    expect(track.title).not.toBe('');
    playerTitle = `${PLAYBACK_TARGET.artist} - ${track.title} /`;
    await globalPlayerActions.waitForCurrentTrack({
      path: track.path,
      trackTitle: track.title,
      visibleTitle: playerTitle,
    });
    await globalPlayerActions.expectVisiblePlayer();
    await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 0 });
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: playbackPath,
    });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
  });

  // Real PCM evidence, so Space cannot pass on a label-only state change.
  async function expectSpaceResumes(pressSpace) {
    const playbackMark = await playbackEvidence.playbackMark();
    await pressSpace({ afterSpace: () => globalPlayerActions.waitForPlaybackState({ paused: false }) });
    await globalPlayerActions.expectSettledPlaybackSummary(expectedPlayback(false));
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: playbackPath,
    });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
  }

  async function expectSpacePauses(pressSpace) {
    await pressSpace({ afterSpace: () => globalPlayerActions.waitForPlaybackState({ paused: true }) });
    await globalPlayerActions.expectSettledPlaybackSummary(expectedPlayback(true));
  }

  await stepLogger.step('Let full cover occlude the player while Space on its Close pauses and resumes', async () => {
    await trackModalActions.openCoverLightbox();
    await trackModalActions.expectFullCoverAbovePlayer();
    await expectSpacePauses(options => trackModalActions.pressSpaceOnFocusedLightboxClose(options));
    await expectSpaceResumes(options => trackModalActions.pressSpaceOnFocusedLightboxClose(options));
    await trackModalActions.closeCoverLightbox();
  });

  await stepLogger.step('Keep the player foregrounded and resume with Space on the Album Details Close', async () => {
    await globalPlayerActions.expectForegroundPlayerAndToggle('albumDetails', { paused: true });
    await globalPlayerActions.expectSettledPlaybackSummary(expectedPlayback(true));
    await expectSpaceResumes(options => trackModalActions.pressSpaceOnFocusedCloseControl(options));
    await trackModalActions.close();
  });

  await stepLogger.step('Pause and resume with Space on the Notifications opener, which stays closed', async () => {
    await expectSpacePauses(options => coverLookupActions.pressSpaceOnFocusedDrawerOpener(options));
    await expectSpaceResumes(options => coverLookupActions.pressSpaceOnFocusedDrawerOpener(options));
  });

  await stepLogger.step('Keep the player foregrounded and resume with Space on the Notifications Close', async () => {
    await coverLookupActions.openDrawer();
    await globalPlayerActions.expectForegroundPlayerAndToggle('notifications', { paused: true });
    await globalPlayerActions.expectSettledPlaybackSummary(expectedPlayback(true));
    await expectSpaceResumes(options => coverLookupActions.pressSpaceOnFocusedDrawerClose(options));
    await coverLookupActions.closeDrawer();
  });

  await stepLogger.step('Pause and resume with Space on the Settings opener, whose menu stays closed', async () => {
    await expectSpacePauses(options => settingsModalAppBarActions.pressSpaceOnFocusedSettingsOpener(options));
    await expectSpaceResumes(options => settingsModalAppBarActions.pressSpaceOnFocusedSettingsOpener(options));
  });

  await stepLogger.step('Keep the player foregrounded and resume with Space on the Settings Close', async () => {
    await settingsModalAppBarActions.openSettings();
    await globalPlayerActions.expectForegroundPlayerAndToggle('settings', { paused: true });
    await globalPlayerActions.expectSettledPlaybackSummary(expectedPlayback(true));
    await expectSpaceResumes(options => settingsModalAppBarActions.pressSpaceOnFocusedSettingsClose(options));
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Preserve literal Space in editable search text', async () => {
    const playbackMark = await playbackEvidence.playbackMark();
    expect(await globalPlayerActions.readCurrentPlaybackSummary()).toEqual(expectedPlayback(false));
    await searchToolbarActions.enterLiteralSpace();
    expect(await globalPlayerActions.readCurrentPlaybackSummary()).toEqual(expectedPlayback(false));
    await searchToolbarActions.clearSearch();
    expect(await globalPlayerActions.readCurrentPlaybackSummary()).toEqual(expectedPlayback(false));
    expect((await playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: playbackPath,
    })).nonZeroSamples).toBeGreaterThan(0);
  });
});
