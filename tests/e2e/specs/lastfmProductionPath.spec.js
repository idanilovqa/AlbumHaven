import { expect, test } from '../support/baseFixtures.js';
import { observeLastfmJourneyRequests } from '../actions/trackModalActions.js';
import { describeContinuedListen } from '../helpers/continuedListenEvidence.js';
import {
  disconnectLastfmAfterTest,
  LASTFM_CONSECUTIVE_PLAYBACK_TRACKS,
  LASTFM_PLAYBACK_TARGET,
  LASTFM_SCROBBLE_TRACK,
  readLastfmProviderRequests,
} from '../helpers/index.js';

const CASE_ID = 'FTC-PLAYBACK-LASTFM-013';
const LASTFM_USER = 'fixture_listener';
const LASTFM_PASSWORD = 'fixture-password';
const SCROBBLE_TRACK = LASTFM_SCROBBLE_TRACK.title;
// A 32 s track completes after its scrobble, beyond the default 30 s journey wait.
const SCROBBLE_JOURNEY_TIMEOUT_MS = 60000;
// The loop source and three 32 s tracks play back to back, so the last track starts after 60 s.
const CONSECUTIVE_JOURNEY_TIMEOUT_MS = 180000;
const FORBIDDEN_HISTORY_VALUES = [
  LASTFM_USER,
  LASTFM_PASSWORD,
  'album-haven-e2e-api-key',
  'album-haven-e2e-api-secret',
  'album-haven-e2e-session-key',
  'api_sig',
  '<lfm',
];

test(`${CASE_ID} production UI connects and scrobbles through the signed Last.fm provider path`, { tag: '@area:playback' }, async ({
  galleryActions,
  navigationPanelActions,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityIntegrationsActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}, testInfo) => {
  let initialHistoryCount = 0;
  let failedConnectionHistoryId = '';
  await stepLogger.step('Open the real Utilities integration view backed by isolated Postgres', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    initialHistoryCount = (await utilityLogHistoryActions.readSummary()).itemCount;
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
  });

  await stepLogger.step('Reject invalid Last.fm credentials through the production authentication route', async () => {
    const rejected = await utilityIntegrationsActions.submitRejectedLastfmConnection({
      username: LASTFM_USER,
      password: 'not-the-fixture-password',
    });
    expect(rejected.error).toContain('Invalid username or password');
  });

  await stepLogger.step('Persist the credential-safe connection failure in authorized Log History', async () => {
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.waitForItemCount(initialHistoryCount + 1);
    failedConnectionHistoryId = await utilityLogHistoryActions.selectEntryByAction(
      'Last.fm connection failed',
    );
    expect(failedConnectionHistoryId).not.toBe('');
    const historyText = await utilityLogHistoryActions.readVisibleHistoryText();
    expect(historyText).toContain('Last.fm connection failed');
    expect(historyText).toContain('Last.fm');
    expect(historyText).toContain('Invalid username or password.');
    expect(historyText).not.toContain('This browser');
    for (const forbiddenValue of FORBIDDEN_HISTORY_VALUES) {
      expect(historyText).not.toContain(forbiddenValue);
    }
    const stored = await utilityLogHistoryActions.readPersistedEntry(failedConnectionHistoryId);
    expect(stored.snapshot).toBeTruthy();
    expect(stored.entry).toMatchObject({
      id: failedConnectionHistoryId,
      action: 'Last.fm connection failed',
      level: 'warning',
    });
  });

  await stepLogger.step('Reload, reopen authorized history, and export the retained entry', async () => {
    await utilityLogHistoryActions.reloadBrowserPage();
    await galleryActions.waitForGalleryReady();
    const retainedBeforeReopen = await utilityLogHistoryActions.readPersistedEntry(
      failedConnectionHistoryId,
    );
    expect(retainedBeforeReopen.snapshot).toBeTruthy();
    expect(retainedBeforeReopen.entry).toMatchObject({
      id: failedConnectionHistoryId,
      action: 'Last.fm connection failed',
      level: 'warning',
    });

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.waitForItemCount(initialHistoryCount + 1);
    await utilityLogHistoryActions.selectEntryByAction('Last.fm connection failed');
    expect(await utilityLogHistoryActions.readVisibleHistoryText()).toContain('Last.fm connection failed');

    const exported = await utilityLogHistoryActions.exportLogs();
    expect(exported.suggestedFilename).toMatch(/^album-haven-logs-.+\.json$/);
    expect(exported.document.snapshot).toBeTruthy();
    expect(exported.document.count).toBe(1);
    expect(exported.document.items).toEqual([retainedBeforeReopen.entry]);
    expect(exported.document.items).toEqual(expect.arrayContaining([
      expect.objectContaining({
        id: failedConnectionHistoryId,
        action: 'Last.fm connection failed',
        level: 'warning',
      }),
    ]));
    for (const forbiddenValue of FORBIDDEN_HISTORY_VALUES) {
      expect(exported.text).not.toContain(forbiddenValue);
    }

    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
  });

  await stepLogger.step('Connect the fixture account through the production UI and verify visible status', async () => {
    await utilityIntegrationsActions.connectLastfm({
      username: LASTFM_USER,
      password: LASTFM_PASSWORD,
    });
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: 0,
      pending: 0,
      lastfmTotal: 12000,
    });
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Reload the production app and verify the connected account persisted in Postgres', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await utilityIntegrationsActions.waitForConnectedAs(LASTFM_USER);
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: 0,
      pending: 0,
      lastfmTotal: 12000,
    });
    await settingsModalAppBarActions.closeSettings();
  });

  let playbackJourney;
  await stepLogger.step('Play a fixture track longer than 30 s until the production player scrobbles and persists completion', async () => {
    await navigationPanelActions.selectSidebarArtistByName(LASTFM_PLAYBACK_TARGET.artist);
    await navigationPanelActions.waitForSidebarSelection(LASTFM_PLAYBACK_TARGET.artist);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      LASTFM_PLAYBACK_TARGET.artist,
      LASTFM_PLAYBACK_TARGET.album,
    );
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(
      LASTFM_PLAYBACK_TARGET.artist,
      LASTFM_PLAYBACK_TARGET.album,
    );
    const summary = await trackModalActions.waitForInteractiveSummary();
    expect(summary.title).toContain(LASTFM_PLAYBACK_TARGET.artist);
    expect(summary.title).toContain(LASTFM_PLAYBACK_TARGET.album);
    expect(summary.title).toContain(String(LASTFM_PLAYBACK_TARGET.year));
    expect(await trackModalActions.readTrackAt(LASTFM_SCROBBLE_TRACK.index)).toMatchObject({
      title: SCROBBLE_TRACK,
    });
    const playbackMark = await playbackEvidence.playbackMark();
    const playbackEvidencePromise = playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: (await trackModalActions.readTrackAt(LASTFM_SCROBBLE_TRACK.index)).path,
    });
    playbackJourney = await trackModalActions.playTrackAtAndWaitForLastfmJourney(LASTFM_SCROBBLE_TRACK.index, {
      title: SCROBBLE_TRACK,
      timeout: SCROBBLE_JOURNEY_TIMEOUT_MS,
    });
    const evidence = await playbackEvidencePromise;
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    // Measured scrobbles return the scoped ledger row, not the legacy provider envelope.
    expect(playbackJourney.scrobble.entry).toMatchObject({
      measurement_version: 'rendered-pcm-v1',
      scrobble_submission_state: 'accepted',
      scrobbled: true,
      finalized: false,
    });
    expect(playbackJourney.completion.entry.id).toBe(playbackJourney.scrobble.entry.id);
    expect(playbackJourney.completion.entry.finalized).toBe(true);
    expect(playbackJourney.completion.entry.scrobbled).toBe(true);
  });

  await stepLogger.step('Read the persisted scrobble count through the same production integration UI', async () => {
    await trackModalActions.close();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: 1,
      pending: 0,
      lastfmTotal: 12001,
    });
  });

  await stepLogger.step('Verify the loopback provider received valid signed production requests', async () => {
    const requests = await readLastfmProviderRequests(testInfo);
    const authenticationRequests = requests.filter((request) => request.method === 'auth.getMobileSession');
    const nowPlayingRequests = requests.filter((request) => (
      request.method === 'track.updateNowPlaying' && request.track === SCROBBLE_TRACK
    ));
    const scrobbleRequests = requests.filter((request) => (
      request.method === 'track.scrobble' && request.track === SCROBBLE_TRACK
    ));
    expect(authenticationRequests).toHaveLength(2);
    expect(authenticationRequests.every((request) => request.signature_valid && request.api_key_valid)).toBe(true);
    expect(nowPlayingRequests).toHaveLength(1);
    expect(nowPlayingRequests[0]).toMatchObject({
      signature_valid: true,
      api_key_valid: true,
      session_key_valid: true,
      track: SCROBBLE_TRACK,
    });
    expect(scrobbleRequests).toHaveLength(1);
    expect(scrobbleRequests[0]).toMatchObject({
      signature_valid: true,
      api_key_valid: true,
      session_key_valid: true,
      track: SCROBBLE_TRACK,
      chosen_by_user: '1',
    });
    expect(Number(scrobbleRequests[0].timestamp)).toBeGreaterThan(0);
    expect(Number(scrobbleRequests[0].duration)).toBeGreaterThan(30);
    expect(playbackJourney.track.title).toBe(SCROBBLE_TRACK);
  });
});

test('FTC-PLAYBACK-LASTFM-016 consecutive tracks over 30 s each scrobble exactly once in order and a shorter one never does', { tag: '@area:playback' }, async ({
  page,
  galleryActions,
  navigationPanelActions,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityIntegrationsActions,
  utilityTabBarActions,
}, testInfo) => {
  try {
    // The 14 s loop source leads three 32 s tracks; Last.fm never scrobbles a track of 30 s or less.
    const playedTitles = [LASTFM_PLAYBACK_TARGET.track, ...LASTFM_CONSECUTIVE_PLAYBACK_TRACKS];
    let providerRequestBaseline = 0;
    let statisticsBaseline;
    let summaryBaseline;

    await stepLogger.step('Ensure the isolated Postgres app is connected to the loopback Last.fm provider', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('integrations');
      await utilityIntegrationsActions.waitForReady();
      await utilityIntegrationsActions.ensureLastfmConnected({
        username: LASTFM_USER,
        password: LASTFM_PASSWORD,
      });
      statisticsBaseline = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
      summaryBaseline = await utilityIntegrationsActions.readLastfmSummary();
      await settingsModalAppBarActions.closeSettings();
      providerRequestBaseline = (await readLastfmProviderRequests(testInfo)).length;
    });

    let journeys;
    await stepLogger.step('Play the short loop source and three following longer tracks through the production queue', async () => {
      await navigationPanelActions.selectSidebarArtistByName(LASTFM_PLAYBACK_TARGET.artist);
      await navigationPanelActions.waitForSidebarSelection(LASTFM_PLAYBACK_TARGET.artist);
      await galleryActions.waitForAlbumVisibleUnderHeading(
        LASTFM_PLAYBACK_TARGET.artist,
        LASTFM_PLAYBACK_TARGET.album,
      );
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(
        LASTFM_PLAYBACK_TARGET.artist,
        LASTFM_PLAYBACK_TARGET.album,
      );
      await trackModalActions.waitForInteractiveSummary();
      const tracks = await Promise.all(playedTitles.map(
        (_title, offset) => trackModalActions.readTrackAt(offset),
      ));
      const playbackMark = await playbackEvidence.playbackMark();
      const evidencePromises = tracks.map((track) => playbackEvidence.waitForTrackPlaybackEvidence({
        after: playbackMark,
        path: track.path,
      }, { timeout: CONSECUTIVE_JOURNEY_TIMEOUT_MS }));
      journeys = await trackModalActions.playTrackAtAndWaitForConsecutiveLastfmJourneys(
        0,
        playedTitles,
        { scrobbleTitles: LASTFM_CONSECUTIVE_PLAYBACK_TRACKS, timeout: CONSECUTIVE_JOURNEY_TIMEOUT_MS },
      );
      const evidence = await Promise.all(evidencePromises);
      expect(evidence.map((entry) => entry.path)).toEqual(tracks.map((track) => track.path));
      expect(evidence.every((entry) => entry.nonZeroSamples > 0)).toBe(true);
      expect(evidence.every((entry) => entry.renderedFrameDelta > 0)).toBe(true);
      expect(journeys.scrobbles.map((event) => event.request.title)).toEqual(
        LASTFM_CONSECUTIVE_PLAYBACK_TRACKS,
      );
      expect(journeys.completions.map((event) => event.request.title)).toEqual(playedTitles);
      expect(journeys.completions).toHaveLength(playedTitles.length);
      const [shortCompletion, ...longCompletions] = journeys.completions;
      expect(Number(shortCompletion.request.duration_seconds)).toBeLessThanOrEqual(30);
      expect(shortCompletion.response.entry).toMatchObject({
        finalized: true,
        scrobble_eligible: false,
        scrobbled: false,
      });
      expect(longCompletions.every((event) => (
        Number(event.request.duration_seconds) > 30
        && event.response.entry?.scrobble_eligible === true
        && event.response.entry?.scrobbled === true
      ))).toBe(true);
      const scrobbleStartedAt = journeys.scrobbles.map(
        (event) => String(event.request.started_at || '').trim(),
      );
      const completionStartedAt = journeys.completions.map(
        (event) => String(event.request.started_at || '').trim(),
      );
      expect(completionStartedAt.every((startedAt) => startedAt.length > 0)).toBe(true);
      expect(new Set(completionStartedAt).size).toBe(playedTitles.length);
      expect(completionStartedAt.slice(1)).toEqual(scrobbleStartedAt);
    });

    await stepLogger.step('Count the longer tracks as full plays and scrobbles, the short one as a partial play', async () => {
      // The tracks played from Album Details, which covers the app bar until it is closed.
      await trackModalActions.close();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('integrations');
      await utilityIntegrationsActions.waitForReady();
      // A track of 30 s or less is only ever a partial play, as Last.fm never counts it.
      await utilityIntegrationsActions.expectPlaybackStatistics({
        fullPlays: statisticsBaseline.full_plays + LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length,
        partialPlays: statisticsBaseline.partial_plays + playedTitles.length - LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length,
        totalListeningSeconds: statisticsBaseline.total_listening_seconds + journeys.completions.reduce(
          (total, event) => total + Number(event.response.entry.measured_listened_seconds),
          0,
        ),
      });
      await utilityIntegrationsActions.waitForLastfmSummary({
        scrobbled: summaryBaseline.scrobbled + LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length,
        pending: summaryBaseline.pending,
        lastfmTotal: summaryBaseline.lastfmTotal + LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length,
      });
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('Verify the provider recorded one signed scrobble for each longer track in exact order', async () => {
      const requests = (await readLastfmProviderRequests(testInfo)).slice(providerRequestBaseline);
      const scrobbles = requests.filter((request) => request.method === 'track.scrobble');
      expect(scrobbles.map((request) => request.track)).toEqual(
        LASTFM_CONSECUTIVE_PLAYBACK_TRACKS,
      );
      expect(scrobbles).toHaveLength(LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length);
      expect(scrobbles.every((request) => (
        request.signature_valid
        && request.api_key_valid
        && request.session_key_valid
        && request.chosen_by_user === '1'
        && Number(request.timestamp) > 0
        && Number(request.duration) > 30
      ))).toBe(true);
      expect(new Set(scrobbles.map((request) => request.timestamp)).size).toBe(
        LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length,
      );
    });
  } finally {
    // The worker-account reset puts the Last.fm rows and the listens back only once the app has disconnected.
    // When this fails the reset refuses and says so, and the case's own failure stays the one reported.
    await disconnectLastfmAfterTest(page).catch((error) => console.error(`[lastfm-teardown] ${error.message}`));
  }
});

test('FTC-PLAYBACK-LASTFM-017 pending scrobbles report failure in Logs and submit after recovery', { tag: '@area:playback' }, async ({
  galleryActions,
  lastfmProviderFixture,
  navigationPanelActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityIntegrationsActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}, testInfo) => {
  let baseline;
  let failureHistoryId = '';

  await stepLogger.step('Connect the fixture account and read the scoped Last.fm summary', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await utilityIntegrationsActions.ensureLastfmConnected({
      username: LASTFM_USER,
      password: LASTFM_PASSWORD,
    });
    baseline = await utilityIntegrationsActions.readLastfmSummary();
    expect(baseline.pending).toBe(0);
    expect(baseline.lastfmTotal).toBe(12000);
    expect(baseline.submitEnabled).toBe(false);
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Create one pending scrobble through real playback while the provider is retryable', async () => {
    await lastfmProviderFixture.setScrobbleMode('retryable-error');
    await navigationPanelActions.selectSidebarArtistByName(LASTFM_PLAYBACK_TARGET.artist);
    await navigationPanelActions.waitForSidebarSelection(LASTFM_PLAYBACK_TARGET.artist);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      LASTFM_PLAYBACK_TARGET.artist,
      LASTFM_PLAYBACK_TARGET.album,
    );
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(
      LASTFM_PLAYBACK_TARGET.artist,
      LASTFM_PLAYBACK_TARGET.album,
    );
    await trackModalActions.waitForInteractiveSummary();
    const pendingJourney = await trackModalActions.playTrackAtAndWaitForPendingLastfmJourney(LASTFM_SCROBBLE_TRACK.index, {
      title: SCROBBLE_TRACK,
      timeout: SCROBBLE_JOURNEY_TIMEOUT_MS,
    });
    expect(pendingJourney.scrobble.scrobbled).toBe(false);
    expect(pendingJourney.scrobble.entry.scrobble_retryable).toBe(true);
    await trackModalActions.close();

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: baseline.scrobbled,
      pending: 1,
      lastfmTotal: 12000,
    });
    expect((await utilityIntegrationsActions.readLastfmSummary()).submitEnabled).toBe(true);
  });

  await stepLogger.step('Fail manual submission with a bottom-right error and persist the safe failure in Logs', async () => {
    // Submit only queues the background run; its failure reaches the page through the progress poll.
    const failed = await utilityIntegrationsActions.submitPendingScrobbles();
    expect(failed.response.status()).toBe(200);
    expect(failed.payload).toMatchObject({
      ok: true,
      pending_before: 1,
      attempted: 0,
      pending_after: 1,
      pending: 1,
      queued: 1,
      scrobbled: baseline.scrobbled,
      submission: { state: 'queued', error: '' },
    });
    expect(failed.payload).not.toHaveProperty('lastfm_total');
    await utilityIntegrationsActions.waitForSubmitError(
      'Some pending scrobbles could not be submitted to Last.fm.',
    );
    expect(await utilityIntegrationsActions.readSubmitAlertPlacement()).toEqual({
      rightHalf: true,
      bottomHalf: true,
    });

    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    failureHistoryId = await utilityLogHistoryActions.selectEntryByAction(
      'Last.fm pending scrobble submission failed',
    );
    const historyText = await utilityLogHistoryActions.readVisibleHistoryText();
    expect(historyText).toContain('Some pending scrobbles could not be submitted to Last.fm.');
    for (const forbiddenValue of FORBIDDEN_HISTORY_VALUES) {
      expect(historyText).not.toContain(forbiddenValue);
    }
    const persisted = await utilityLogHistoryActions.readPersistedEntry(failureHistoryId);
    expect(persisted.snapshot).toBeTruthy();
    expect(persisted.entry).toMatchObject({
      id: failureHistoryId,
      action: 'Last.fm pending scrobble submission failed',
      level: 'error',
      attempted: 1,
      succeeded: 0,
      failed: 1,
      pending_before: 1,
      pending_after: 1,
    });
    const persistedText = JSON.stringify(persisted.entry);
    const persistedTextLower = persistedText.toLowerCase();
    for (const forbiddenValue of [
      ...FORBIDDEN_HISTORY_VALUES,
      'session_key',
      'api_signature',
      'provider_body',
      'response_body',
      'canonical_match',
      'source_payload',
      'private_path',
      SCROBBLE_TRACK,
      LASTFM_PLAYBACK_TARGET.artist,
      LASTFM_PLAYBACK_TARGET.album,
    ]) {
      expect(persistedText).not.toContain(forbiddenValue);
    }
    for (const forbiddenField of [
      'username', 'password', 'credential', 'api_sig', 'signature', 'session_key',
      'xml', 'provider_body', 'response_body', 'path', 'track_ref', 'artist',
      'album', 'title', 'canonical_match', 'source_payload',
    ]) {
      expect(persistedTextLower).not.toContain(`"${forbiddenField}"`);
    }
  });

  await stepLogger.step('Submit immediately after provider recovery and refresh every summary count', async () => {
    await lastfmProviderFixture.setScrobbleMode('accept');
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    const submitted = await utilityIntegrationsActions.submitPendingScrobbles();
    expect(submitted.response.ok()).toBe(true);
    expect(submitted.payload).toMatchObject({
      ok: true,
      pending_before: 1,
      pending: 1,
      queued: 1,
      scrobbled: baseline.scrobbled,
      submission: { state: 'queued', error: '' },
    });
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: baseline.scrobbled + 1,
      pending: 0,
      lastfmTotal: 12001,
    });
    expect((await utilityIntegrationsActions.readLastfmSummary()).submitEnabled).toBe(false);
  });

  await stepLogger.step('Verify every manual attempt stayed on the signed loopback provider path', async () => {
    const scrobbles = (await readLastfmProviderRequests(testInfo)).filter(
      (request) => request.method === 'track.scrobble' && request.track === SCROBBLE_TRACK,
    );
    const modes = scrobbles.map((request) => request.fixture_scrobble_mode);
    expect(modes.length).toBeGreaterThanOrEqual(3);
    expect(modes.length).toBeLessThanOrEqual(4);
    expect(modes.at(-1)).toBe('accept');
    const retryableAttempts = modes.slice(0, -1);
    expect(retryableAttempts.length).toBeGreaterThanOrEqual(2);
    expect(retryableAttempts.length).toBeLessThanOrEqual(3);
    expect(retryableAttempts.every((mode) => mode === 'retryable-error')).toBe(true);
    expect(modes.filter((mode) => mode === 'accept')).toHaveLength(1);
    expect(scrobbles.every((request) => (
      request.signature_valid
      && request.api_key_valid
      && request.session_key_valid
    ))).toBe(true);
  });
});

// A listen paused with the network gone is kept on the device; a reload with the network still gone
// does not lose it, and once the network is back it is stored and scrobbled exactly once with the
// time it started, and Settings shows it in Scrobbled and the plays together.
test('FTC-PLAYBACK-LASTFM-018 a listen paused and reloaded offline is saved and scrobbled once with its start time when the network returns, and the plays and listening time refresh with Scrobbled', { tag: '@area:playback' }, async ({
  page,
  galleryActions,
  globalPlayerActions,
  navigationPanelActions,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityIntegrationsActions,
  utilityTabBarActions,
}, testInfo) => {
  test.setTimeout(4 * 60 * 1000);
  const player = globalPlayerActions.globalPlayer;
  const { fullPlays, lastfmScrobbled, partialPlays, scrobbling } = utilityIntegrationsActions.utilityIntegrationsTab;
  const shownCount = async (locator) => Number(String(await locator.textContent() || '').replace(/^\D+/u, ''));
  const providerScrobbles = async (baseline) => (await readLastfmProviderRequests(testInfo)).slice(baseline)
    .filter((request) => request.method === 'track.scrobble');
  const openIntegrations = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
  };
  // The kept listen, counted once: one full play, one scrobble, and its heard seconds.
  const expectCountedOnce = async () => {
    const statistics = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
    const listened = statistics.total_listening_seconds - statisticsBaseline.total_listening_seconds;
    expect(listened).toBeGreaterThanOrEqual(16);
    expect(listened).toBeLessThanOrEqual(32);
    await utilityIntegrationsActions.expectPlaybackStatistics({
      fullPlays: statisticsBaseline.full_plays + 1,
      partialPlays: statisticsBaseline.partial_plays,
      totalListeningSeconds: statistics.total_listening_seconds,
    });
    await utilityIntegrationsActions.waitForLastfmSummary({
      scrobbled: summaryBaseline.scrobbled + 1,
      pending: summaryBaseline.pending,
      lastfmTotal: summaryBaseline.lastfmTotal + 1,
    });
  };
  let providerRequestBaseline = 0;
  let statisticsBaseline;
  let summaryBaseline;
  let startedNoEarlierThan = 0;
  let startedNoLaterThan = 0;

  try {
    await stepLogger.step('Connect the fixture account and read Scrobbled, the plays and the provider before', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await openIntegrations();
      await utilityIntegrationsActions.ensureLastfmConnected({ username: LASTFM_USER, password: LASTFM_PASSWORD });
      statisticsBaseline = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
      summaryBaseline = await utilityIntegrationsActions.readLastfmSummary();
      await settingsModalAppBarActions.closeSettings();
      providerRequestBaseline = (await readLastfmProviderRequests(testInfo)).length;
    });

    await stepLogger.step('Play the 32 s track, then lose the network before it reaches the scrobble point', async () => {
      await navigationPanelActions.selectSidebarArtistByName(LASTFM_PLAYBACK_TARGET.artist);
      await navigationPanelActions.waitForSidebarSelection(LASTFM_PLAYBACK_TARGET.artist);
      await galleryActions.waitForAlbumVisibleUnderHeading(LASTFM_PLAYBACK_TARGET.artist, LASTFM_PLAYBACK_TARGET.album);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(LASTFM_PLAYBACK_TARGET.artist, LASTFM_PLAYBACK_TARGET.album);
      await trackModalActions.waitForInteractiveSummary();
      const track = await trackModalActions.readTrackAt(LASTFM_SCROBBLE_TRACK.index);
      const mark = await playbackEvidence.playbackMark();
      startedNoEarlierThan = Math.floor(Date.now() / 1000);
      await trackModalActions.playTrackByTitle(SCROBBLE_TRACK);
      await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path }, { timeout: 30_000 });
      startedNoLaterThan = Math.ceil(Date.now() / 1000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
      await page.context().setOffline(true);
      expect(await globalPlayerActions.readDisplayedCurrentTimeSeconds(), 'offline before half the track').toBeLessThan(16);
    });

    await stepLogger.step('Offline: the song plays past half its length, Pause shows Play, and no alert appears', async () => {
      await expect.poll(() => globalPlayerActions.readDisplayedCurrentTimeSeconds(), { timeout: 30_000 })
        .toBeGreaterThanOrEqual(20);
      await globalPlayerActions.pauseOfflineAndWaitForUnsentListenCheckpoint();
      await expect(player.listenHistoryAlert).toHaveCount(0);
    });

    await stepLogger.step('Reload with the network still gone: the page cannot load, and nothing reaches the provider', async () => {
      await expect(page.reload()).rejects.toThrow(/ERR_INTERNET_DISCONNECTED/u);
      expect(await providerScrobbles(providerRequestBaseline)).toHaveLength(0);
    });

    await stepLogger.step('Network back: the kept listen shows in Scrobbled, Full plays and Total listening time in one view', async () => {
      await page.context().setOffline(false);
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await openIntegrations();
      // The open page follows a listen saved after it by itself, the Last.fm total included; the click refreshes nothing.
      await expect.poll(async () => {
        await scrobbling.click();
        return [await shownCount(lastfmScrobbled), await shownCount(fullPlays), await shownCount(partialPlays)];
      }, { timeout: 30_000 }).toEqual([
        summaryBaseline.scrobbled + 1,
        statisticsBaseline.full_plays + 1,
        statisticsBaseline.partial_plays,
      ]);
      await expectCountedOnce();
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('The provider got exactly one signed scrobble with the time the listen started, and a later reload adds none', async () => {
      const [scrobble, ...others] = await providerScrobbles(providerRequestBaseline);
      expect(others).toHaveLength(0);
      expect(scrobble).toMatchObject({
        track: SCROBBLE_TRACK, signature_valid: true, api_key_valid: true, session_key_valid: true,
      });
      expect(Number(scrobble.timestamp)).toBeGreaterThanOrEqual(startedNoEarlierThan);
      expect(Number(scrobble.timestamp)).toBeLessThanOrEqual(startedNoLaterThan);
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await openIntegrations();
      // A replay would follow the page's first account read at once; give it time to show if it came.
      await page.waitForTimeout(5000);
      await expectCountedOnce();
      expect(await providerScrobbles(providerRequestBaseline)).toHaveLength(1);
      await settingsModalAppBarActions.closeSettings();
    });
  } finally {
    await page.context().setOffline(false);
  }
});

// The owner heard half of a song, reloaded the page and heard the rest: the plays and Last.fm counted two
// listens. A reload hands the listen over, so the song heard in two parts is one listen, in the plays and on
// Last.fm, scrobbled once with the time it started (owner decision 2026-12-11).
test('FTC-PLAYBACK-LASTFM-019 a song heard partly, reloaded and heard to its end is one listen in the plays and one scrobble with its start time', { tag: '@area:playback' }, async ({
  page,
  galleryActions,
  globalPlayerActions,
  navigationPanelActions,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityIntegrationsActions,
  utilityTabBarActions,
}, testInfo) => {
  test.setTimeout(4 * 60 * 1000);
  // The album's last song, so nothing plays after it.
  const SONG = {
    index: LASTFM_SCROBBLE_TRACK.index + LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.length - 1,
    title: LASTFM_CONSECUTIVE_PLAYBACK_TRACKS.at(-1),
  };
  const { fullPlays, lastfmScrobbled, partialPlays, scrobbling } = utilityIntegrationsActions.utilityIntegrationsTab;
  const shownCount = async (locator) => Number(String(await locator.textContent() || '').replace(/^\D+/u, ''));
  const providerScrobbles = async (baseline) => (await readLastfmProviderRequests(testInfo)).slice(baseline)
    .filter((request) => request.method === 'track.scrobble');
  const openIntegrations = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
  };
  const journey = observeLastfmJourneyRequests(page);
  let providerRequestBaseline = 0;
  let statisticsBaseline;
  let summaryBaseline;
  let songPath = '';
  let reloadedAt = 0;
  let startedNoEarlierThan = 0;
  let startedNoLaterThan = 0;

  try {
    await stepLogger.step('Connect the fixture account and read Scrobbled, the plays and the provider before', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await openIntegrations();
      await utilityIntegrationsActions.ensureLastfmConnected({ username: LASTFM_USER, password: LASTFM_PASSWORD });
      statisticsBaseline = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
      summaryBaseline = await utilityIntegrationsActions.readLastfmSummary();
      await settingsModalAppBarActions.closeSettings();
      providerRequestBaseline = (await readLastfmProviderRequests(testInfo)).length;
    });

    await stepLogger.step('Play the 32 s song past 10 s but short of its half, then reload the page', async () => {
      await navigationPanelActions.selectSidebarArtistByName(LASTFM_PLAYBACK_TARGET.artist);
      await navigationPanelActions.waitForSidebarSelection(LASTFM_PLAYBACK_TARGET.artist);
      await galleryActions.waitForAlbumVisibleUnderHeading(LASTFM_PLAYBACK_TARGET.artist, LASTFM_PLAYBACK_TARGET.album);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(LASTFM_PLAYBACK_TARGET.artist, LASTFM_PLAYBACK_TARGET.album);
      await trackModalActions.waitForInteractiveSummary();
      const track = await trackModalActions.readTrackAt(SONG.index);
      expect(track.title).toBe(SONG.title);
      songPath = track.path;
      const mark = await playbackEvidence.playbackMark();
      startedNoEarlierThan = Math.floor(Date.now() / 1000);
      await trackModalActions.playTrackByTitle(SONG.title);
      await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: songPath }, { timeout: 30_000 });
      startedNoLaterThan = Math.ceil(Date.now() / 1000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 12 });
      reloadedAt = await globalPlayerActions.readDisplayedCurrentTimeSeconds();
      expect(reloadedAt, 'reloaded before half the song').toBeLessThan(16);
      expect(journey.scrobbles, 'the first part alone never reaches the scrobble point').toHaveLength(0);
      await globalPlayerActions.reloadAndWaitForRestoredTrack({ path: songPath, trackTitle: SONG.title });
      expect(await globalPlayerActions.readDisplayedCurrentTimeSeconds(), 'the reload continues the song, not from its start')
        .toBeGreaterThanOrEqual(reloadedAt - 1);
    });

    await stepLogger.step('The reloaded page plays the song to its end: one scrobble and one completion, both of the one listen', async () => {
      await expect.poll(() => journey.completions.filter((event) => event.response?.entry?.finished_fully).length,
        { timeout: 60_000 }).toBe(1);
      await journey.waitForStableExactJourneys({ scrobbleTitles: [SONG.title], completionTitles: [SONG.title] });
      const [scrobble] = journey.scrobbles;
      const [completion] = journey.completions;
      expect(scrobble.status).toBe(200);
      expect(completion.status).toBe(200);
      expect(scrobble.request.continues?.session_id, 'the reloaded page continues the listen it took over').toBeTruthy();
      expect(scrobble.request.continues.session_id).not.toBe(scrobble.request.session_id);
      expect(completion.request.continues).toEqual(scrobble.request.continues);
      expect(scrobble.response.entry).toMatchObject({ scrobbled: true, scrobble_submission_state: 'accepted' });
      expect(completion.response.entry.id, 'one listen in the history').toBe(scrobble.response.entry.id);
      expect(completion.response.entry).toMatchObject({ finalized: true, finished_fully: true, scrobble_eligible: true });
      expect(completion.response.entry.measured_listened_seconds, 'both parts of the song').toBeGreaterThanOrEqual(26);
    });

    await stepLogger.step('Settings shows one more full play, no partial play and one more scrobble', async () => {
      await openIntegrations();
      await expect.poll(async () => {
        await scrobbling.click();
        return [await shownCount(lastfmScrobbled), await shownCount(fullPlays), await shownCount(partialPlays)];
      }, { timeout: 30_000 }).toEqual([
        summaryBaseline.scrobbled + 1,
        statisticsBaseline.full_plays + 1,
        statisticsBaseline.partial_plays,
      ]);
      const statistics = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
      const listened = statistics.total_listening_seconds - statisticsBaseline.total_listening_seconds;
      // Diagnostics only: each part's segments and the stored listens, for an out-of-range total.
      const listenEvidence = `Listened ${listened} s. ${describeContinuedListen({ journey, statistics, statisticsBaseline })}`;
      expect(listened, listenEvidence).toBeGreaterThanOrEqual(26);
      expect(listened, listenEvidence).toBeLessThanOrEqual(34);
      await utilityIntegrationsActions.expectPlaybackStatistics({
        fullPlays: statisticsBaseline.full_plays + 1,
        partialPlays: statisticsBaseline.partial_plays,
        totalListeningSeconds: statistics.total_listening_seconds,
      });
      await utilityIntegrationsActions.waitForLastfmSummary({
        scrobbled: summaryBaseline.scrobbled + 1,
        pending: summaryBaseline.pending,
        lastfmTotal: summaryBaseline.lastfmTotal + 1,
      });
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('The provider got exactly one signed scrobble, with the time the song started before the reload', async () => {
      const [submitted, ...others] = await providerScrobbles(providerRequestBaseline);
      expect(others).toHaveLength(0);
      expect(submitted).toMatchObject({
        track: SONG.title, signature_valid: true, api_key_valid: true, session_key_valid: true,
      });
      expect(Number(submitted.timestamp)).toBeGreaterThanOrEqual(startedNoEarlierThan);
      expect(Number(submitted.timestamp)).toBeLessThanOrEqual(startedNoLaterThan);
    });
  } finally {
    await journey.stop();
    // The worker-account reset puts the Last.fm rows back only once the app has disconnected. When this
    // fails the reset refuses and says so, and the case's own failure stays the one reported.
    await disconnectLastfmAfterTest(page).catch((error) => console.error(`[lastfm-teardown] ${error.message}`));
  }
});
