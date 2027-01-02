function getPersistedCueSegmentRef(track) {
  const path = String(track?.path || '');
  // A player saved before CUE identities were kept still names its CUE track by a `cue:` path.
  return String(track?.cueSegmentRef || track?.cue_segment_ref || (path.startsWith('cue:') ? path : ''));
}

// The one shape of a saved track: the current one, each queued one, and each read back.
function buildPersistedPlayerTrack(track) {
  const cueSegmentRef = getPersistedCueSegmentRef(track);
  return {
    src: String(track.src || ''),
    path: String(track.path || ''),
    ...(cueSegmentRef ? { cueSegmentRef } : {}),
    title: String(track.title || ''),
    artist: String(track.artist || ''),
    ...(track.albumArtist ? { albumArtist: String(track.albumArtist) } : {}),
    album: String(track.album || ''),
    ...(track.year ? { year: String(track.year) } : {}),
    coverRef: String(track.coverRef || ''),
    ...(Number(track.durationSeconds) > 0
      ? { durationSeconds: Number(track.durationSeconds) }
      : {}),
    // The playlist or Album Top it is played from (saved-lists.js).
    ...(track.savedList?.ref ? { savedList: { mode: String(track.savedList.mode), ref: String(track.savedList.ref) } } : {}),
  };
}

function buildPersistedPlaybackQueue(currentTrackPath) {
  const queue = state.player.playbackQueue;
  if (!queue || !Array.isArray(queue.tracks) || !queue.tracks.length) return null;
  const normalizedCurrentTrackPath = String(currentTrackPath || '');
  const queueTracks = queue.tracks
    .filter((track) => track?.src && track?.path)
    .map(buildPersistedPlayerTrack);
  if (!queueTracks.length) return null;
  const currentIndex = queueTracks.findIndex((track) => String(track.path || '') === normalizedCurrentTrackPath);
  if (currentIndex < 0) return null;
  return {
    tracks: queueTracks,
    currentIndex,
    ...(queue.albumRef ? { albumRef: String(queue.albumRef) } : {}),
    ...(queue.albumSnapshot && typeof queue.albumSnapshot === 'object' && !Array.isArray(queue.albumSnapshot)
      ? { albumSnapshot: queue.albumSnapshot }
      : {}),
  };
}

function buildPersistedPlayerState(options = {}) {
  const playback = options.playbackSnapshot || getPlayerPlaybackSnapshot();
  const current = state.player.current;
  const src = String(playback.src || current?.src || '');
  if (!current || !src) return null;
  const shouldPreservePlayingState = Boolean(options.preservePlayingState);
  const hasPlayingStateOverride = typeof options.wasPlaying === 'boolean';
  const paused = hasPlayingStateOverride
    ? Boolean(!options.wasPlaying || playback.ended)
    : (shouldPreservePlayingState
      ? Boolean(!state.player.lastKnownWasPlaying || playback.ended)
      : Boolean(playback.paused || playback.ended));
  const savedLoopStart = Number(state.player.loopStart);
  const savedLoopEnd = Number(state.player.loopEnd);
  const loopStart = Number.isFinite(savedLoopStart) ? Math.max(0, savedLoopStart) : 0;
  const loopEnd = Number.isFinite(savedLoopEnd) ? Math.max(loopStart, savedLoopEnd) : loopStart;
  const playbackDuration = Number(playback.duration);
  const currentDuration = Number(current.durationSeconds);
  const durationSeconds = playbackDuration > 0
    ? playbackDuration
    : (currentDuration > 0 ? currentDuration : 0);
  return {
    track: buildPersistedPlayerTrack({ ...current, src, durationSeconds }),
    playbackQueue: buildPersistedPlaybackQueue(current.path),
    currentTime: Math.max(0, Math.round((Number(playback.currentTime) || 0) * 100) / 100),
    paused,
    loop: {
      active: false,
      start: loopStart,
      end: loopEnd,
    },
  };
}

function restorePersistedPlaybackQueue(parsedState, currentTrackPath) {
  const tracks = Array.isArray(parsedState?.playbackQueue?.tracks)
    ? parsedState.playbackQueue.tracks
      .filter((track) => track?.src && track?.path)
      .map((track) => ({
        ...buildPersistedPlayerTrack(track),
        ...(track.trackId ? { trackId: String(track.trackId) } : {}),
        ...(track.fileFormat ? { fileFormat: String(track.fileFormat) } : {}),
      }))
    : [];
  if (!tracks.length) return false;
  const normalizedCurrentTrackPath = String(currentTrackPath || '');
  const currentIndex = tracks.findIndex((track) => String(track.path || '') === normalizedCurrentTrackPath);
  if (currentIndex < 0) return false;
  state.player.playbackQueue = {
    tracks,
    currentIndex,
    ...(parsedState.playbackQueue.albumRef
      ? { albumRef: String(parsedState.playbackQueue.albumRef) }
      : {}),
    ...(parsedState.playbackQueue.albumSnapshot
      && typeof parsedState.playbackQueue.albumSnapshot === 'object'
      && !Array.isArray(parsedState.playbackQueue.albumSnapshot)
      ? { albumSnapshot: parsedState.playbackQueue.albumSnapshot }
      : {}),
  };
  return true;
}

function restoredPlaybackQueueHasValidAlbumSnapshot(currentTrackPath) {
  const queue = state.player.playbackQueue;
  const targetPath = String(currentTrackPath || '');
  const albumSnapshot = queue?.albumSnapshot;
  if (!queue || !targetPath || !albumSnapshot || typeof albumSnapshot !== 'object') return false;

  const queueAlbumRef = String(queue.albumRef || '').trim();
  const snapshotRequestKey = typeof getAlbumRequestKey === 'function'
    ? String(getAlbumRequestKey(albumSnapshot) || '').trim()
    : '';
  const snapshotLegacyIdentity = typeof getAlbumIdentity === 'function'
    ? String(getAlbumIdentity(albumSnapshot) || '').trim()
    : '';
  if (
    !queueAlbumRef
    || (queueAlbumRef !== snapshotRequestKey && queueAlbumRef !== snapshotLegacyIdentity)
  ) return false;

  const queueHasTrack = Array.isArray(queue.tracks)
    && queue.tracks.some((track) => String(track?.path || '') === targetPath);
  const snapshotTrackPaths = new Set([
    ...(Array.isArray(albumSnapshot.tracks)
      ? albumSnapshot.tracks.map((track) => String(track?.path || ''))
      : []),
    ...(Array.isArray(albumSnapshot.track_paths)
      ? albumSnapshot.track_paths.map((path) => String(path || ''))
      : []),
  ].filter(Boolean));
  if (!queueHasTrack || !snapshotTrackPaths.has(targetPath)) return false;
  if (snapshotRequestKey) queue.albumRef = snapshotRequestKey;
  return true;
}

function attachAlbumSnapshotToRestoredPlaybackQueue(album, currentTrack) {
  const queue = state.player.playbackQueue;
  const currentTrackPath = String(currentTrack?.path || '');
  const albumRef = typeof getAlbumRequestKey === 'function'
    ? String(getAlbumRequestKey(album) || '').trim()
    : (typeof getAlbumIdentity === 'function'
      ? String(getAlbumIdentity(album) || '').trim()
      : '');
  const albumTracks = Array.isArray(album?.tracks) ? album.tracks : [];
  const albumTrackPaths = new Set(albumTracks.map((track) => String(track?.path || '')).filter(Boolean));
  const albumHasCurrentTrack = albumTrackPaths.has(currentTrackPath);
  const queueHasCurrentTrack = Array.isArray(queue?.tracks)
    && queue.tracks.some((track) => String(track?.path || '') === currentTrackPath);
  if (!queue || !albumRef || !albumHasCurrentTrack || !queueHasCurrentTrack) return false;

  queue.albumRef = albumRef;
  queue.albumSnapshot = album;
  const albumArtist = String(album.album_artist || album.artist || '').trim();
  if (albumArtist) {
    currentTrack.albumArtist = String(currentTrack.albumArtist || albumArtist);
    queue.tracks = queue.tracks.map((track) => ({
      ...track,
      ...(albumTrackPaths.has(String(track?.path || ''))
        ? { albumArtist: String(track?.albumArtist || albumArtist) }
        : {}),
    }));
  }
  return true;
}

let playerUnloadWasPlaying = null;
let playerUnloadStatePersisted = false;
let playerUnloadPlaybackSnapshot = null;

// What this tab played when its page left, for that tab's next page alone: the saved state above is every
// tab's, and a tab resumes only what that same tab was playing.
const PLAYER_TAB_STATE_STORAGE_KEY = 'albumhaven.playerTabState.v1';

function takeTabPlayerState() {
  if (typeof getSessionStorageItem !== 'function') return null;
  const raw = getSessionStorageItem(PLAYER_TAB_STATE_STORAGE_KEY);
  if (typeof removeSessionStorageItem === 'function') removeSessionStorageItem(PLAYER_TAB_STATE_STORAGE_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch (_error) {
    return null;
  }
}

function resetPlayerUnloadPersistence() {
  // Back from the page cache this page goes on itself.
  if (typeof removeSessionStorageItem === 'function') removeSessionStorageItem(PLAYER_TAB_STATE_STORAGE_KEY);
  const playbackSnapshot = playerUnloadPlaybackSnapshot;
  playerUnloadWasPlaying = null;
  playerUnloadStatePersisted = false;
  playerUnloadPlaybackSnapshot = null;
  return playbackSnapshot;
}

// The signed-in account the saved player belongs to; '' where the page names none.
function pagePlaybackAccount() {
  return typeof pageAccountKey === 'function' ? pageAccountKey() : '';
}

function persistPlayerState(force = false, options = {}) {
  if (playerUnloadStatePersisted && !options.allowAfterUnload) return;
  let snapshot = '';
  try {
    const payload = buildPersistedPlayerState(options);
    if (!payload) {
      if (force) removeLocalStorageItem(PLAYER_STATE_STORAGE_KEY);
      state.player.lastPersistedSnapshot = '';
      return;
    }
    // The device keeps resume tokens, never paths (player-saved-tokens.js); until the current song's
    // token arrives the last saved player stays.
    const record = typeof playerStateForDevice === 'function' ? playerStateForDevice(payload) : payload;
    if (!record) return;
    const account = pagePlaybackAccount();
    snapshot = JSON.stringify(account ? { ...record, account } : record);
    if (!force && snapshot === state.player.lastPersistedSnapshot) return;
    setLocalStorageItem(PLAYER_STATE_STORAGE_KEY, snapshot);
    if (options.allowAfterUnload && typeof setSessionStorageItem === 'function') {
      setSessionStorageItem(PLAYER_TAB_STATE_STORAGE_KEY, snapshot);
    }
    state.player.lastPersistedSnapshot = snapshot;
  } catch (_error) {
    // Ignore storage errors so playback never breaks.
  }
}

function persistPlayerStateForUnload(reason) {
  if (reason !== 'pagehide' || playerUnloadStatePersisted) return false;
  playerUnloadStatePersisted = true;
  const playbackSnapshot = playerUnloadPlaybackSnapshot = getPlayerPlaybackSnapshot();
  if (playerUnloadWasPlaying === null) {
    playerUnloadWasPlaying = Boolean(state.player.lastKnownWasPlaying);
  }
  // A playing page releases by its final beacon alone, which a release could overtake; one that is not
  // playing releases now, as no lease frees it. The next page of this tab knows the claim either way.
  if (typeof keepPlaybackClaimForThisTab === 'function') keepPlaybackClaimForThisTab();
  flushListenSessionOnUnload(reason, playbackSnapshot);
  persistPlayerState(true, {
    preservePlayingState: true,
    wasPlaying: playerUnloadWasPlaying,
    playbackSnapshot,
    allowAfterUnload: true,
  });
  return true;
}

function restorePlayerState() {
  if (typeof window !== 'undefined' && window.AlbumHavenCapabilities
    && !window.AlbumHavenCapabilities.allows('library.media.read')) return;
  if (state.player.restoredFromStorage) return;
  state.player.restoredFromStorage = true;
  const tabState = takeTabPlayerState();
  const resumesThisTab = Boolean(tabState)
    && typeof canThisTabResumePlayback === 'function' && canThisTabResumePlayback();
  let parsed = resumesThisTab ? tabState : null;
  if (!parsed) {
    const raw = getLocalStorageItem(PLAYER_STATE_STORAGE_KEY);
    if (!raw) return;
    try {
      parsed = JSON.parse(raw);
    } catch (_error) {
      return;
    }
  }
  // Another account's player, or one saved before players named their account, is never shown.
  if ((parsed?.account || '') !== pagePlaybackAccount()) {
    if (!resumesThisTab) removeLocalStorageItem(PLAYER_STATE_STORAGE_KEY);
    return;
  }
  if (typeof playerStateFromDevice !== 'function') {
    restoreSavedPlayer(parsed, resumesThisTab, null);
    return;
  }
  // Registered before the paths are asked for: a playing tab goes on at the page's pageshow, which
  // may come before the server answers.
  const pageShown = typeof window !== 'undefined' && typeof window.addEventListener === 'function'
    ? new Promise(resolve => window.addEventListener('pageshow', resolve, { once: true }))
    : null;
  const restoreFromDevice = () => playerStateFromDevice(parsed).then((inMemory) => {
    // A record that names paths, another key's tokens, or a song no longer in the library.
    if (!inMemory) {
      removeLocalStorageItem(PLAYER_STATE_STORAGE_KEY);
      return;
    }
    // A song chosen meanwhile wins over the saved one.
    if (state.player.current) return;
    restoreSavedPlayer(inMemory, resumesThisTab, pageShown);
  }, () => {
    // No answer: the saved player comes back once the server does.
    if (typeof onServerReachableAgain !== 'function') return;
    const stop = onServerReachableAgain(() => {
      stop();
      void restoreFromDevice();
    });
  });
  void restoreFromDevice();
}

// [pageShown] resolves at the page's pageshow when the player was restored after it was registered.
function restoreSavedPlayer(parsed, resumesThisTab, pageShown) {
  const track = parsed?.track;
  if (!track || !track.src) return;
  const cueSegmentRef = getPersistedCueSegmentRef(track);
  if (cueSegmentRef) track.cueSegmentRef = cueSegmentRef;
  const selectionToken = typeof playerTrackSelectionToken === 'number' ? playerTrackSelectionToken : null;
  // Only this tab's own playing goes on by itself: anything else opens paused and claims nothing.
  const savedPaused = !resumesThisTab || (typeof parsed.paused === 'boolean'
    ? parsed.paused
    : !Boolean(parsed.wasPlaying));
  const ownershipResult = !savedPaused
    && (typeof canRestoreActivePlayback !== 'function' || canRestoreActivePlayback(parsed));
  const restore = async () => {
    // A reloaded document re-attaches to the queue its engine kept playing, as Android's does.
    const adopted = typeof adoptEnginePlayback === 'function' ? adoptEnginePlayback(parsed) : null;
    if (adopted && await adopted) return;
    let canResumePlayback = false;
    state.player.playbackQueue = null;
    const restoredQueue = restorePersistedPlaybackQueue(parsed, track.path);
    const restoredQueueHasAlbumSnapshot = restoredQueue
      && restoredPlaybackQueueHasValidAlbumSnapshot(track.path);
    if (restoredQueue
      && !restoredQueueHasAlbumSnapshot
      && typeof resolveAlbumForPlayerTrack === 'function') {
      const album = resolveAlbumForPlayerTrack(track);
      if (album) attachAlbumSnapshotToRestoredPlaybackQueue(album, track);
    } else if (!restoredQueue
      && typeof resolveAlbumForPlayerTrack === 'function'
      && typeof setAlbumPlaybackQueue === 'function') {
      const album = resolveAlbumForPlayerTrack(track);
      if (album) setAlbumPlaybackQueue(album, track.path);
    }

    const savedLoop = parsed.loop && typeof parsed.loop === 'object' ? parsed.loop : {};
    const trackDuration = Number(track.durationSeconds);
    const duration = Number.isFinite(trackDuration) ? Math.max(0, trackDuration) : 0;
    const maximumStart = duration > 0 ? Math.max(0, duration - 0.1) : Number.POSITIVE_INFINITY;
    const savedLoopStart = Number(savedLoop.start);
    const savedLoopEnd = Number(savedLoop.end);
    const loopStart = Math.min(
      maximumStart,
      Number.isFinite(savedLoopStart) ? Math.max(0, savedLoopStart) : 0,
    );
    const requestedLoopEnd = Math.max(
      loopStart + 0.1,
      Number.isFinite(savedLoopEnd) ? savedLoopEnd : 0.1,
    );
    const loopEnd = duration > 0 ? Math.min(duration, requestedLoopEnd) : requestedLoopEnd;
    const restoredLoopEnd = Math.max(loopStart, loopEnd);
    const restoredLoopActive = false;

    const savedTime = Math.max(0, Number(parsed.currentTime) || 0);
    const boundedTime = duration > 0
      ? Math.min(savedTime, Math.max(0, duration - 0.05))
      : savedTime;
    let autoplayCompletionHandled = false;
    const completeRestoredAutoplay = () => {
      if (!canResumePlayback || autoplayCompletionHandled) return;
      autoplayCompletionHandled = true;
      if (typeof beginStreamingPlayerListenSession === 'function') {
        beginStreamingPlayerListenSession(track, boundedTime);
      }
      updatePlayerUi();
      persistPlayerState(true);
    };
    const selectionChanged = () => Boolean((selectionToken !== null && selectionToken !== playerTrackSelectionToken)
      || (state.player.current && state.player.current.path !== track.path));
    const startWithOwnership = (allowed) => {
      if (selectionChanged()) return null;
      if (typeof cueTrackNeedsPlaybackRef === 'function' && cueTrackNeedsPlaybackRef(track)) {
        return attachCuePlaybackRef(track).then(() => (selectionChanged() ? null : startRestoredStream(allowed)));
      }
      return startRestoredStream(allowed);
    };
    state.player.restoredPlace = { path: track.path, seconds: boundedTime };
    const startRestoredStream = (allowed) => {
      canResumePlayback = Boolean(allowed)
        && (typeof isActivePlaybackOwner !== 'function' || isActivePlaybackOwner());
      return Promise.resolve(startStreamingTrack(track, {
      startSeconds: boundedTime,
      autoplay: canResumePlayback,
      restartReason: 'restored after a page load',
      ...(canResumePlayback ? {
        allowSuspendedAutoplayFallback: true,
        onAutoplayStarted: completeRestoredAutoplay,
      } : {}),
      })).then((opened) => {
        if (opened && state.player.restoredPlace?.path === track.path) state.player.restoredPlace = null;
        return opened;
      });
    };
    if (typeof restTrackWaveform === 'function') restTrackWaveform(track.path);
    const startRestoredRole = () => ownershipResult && typeof ownershipResult.then === 'function'
      ? ownershipResult.then(startWithOwnership) : startWithOwnership(ownershipResult);
    const restoredRolePromise = !savedPaused && pageShown
      ? pageShown.then(startRestoredRole)
      : !savedPaused
      && typeof window !== 'undefined'
      && typeof window.addEventListener === 'function'
      ? new Promise((resolve, reject) => {
        window.addEventListener('pageshow', () => {
          Promise.resolve().then(startRestoredRole).then(resolve, reject);
        }, { once: true });
      })
      : startRestoredRole();
    setCurrentPlayerTrack(track, { persist: false });
    state.player.loopStart = loopStart;
    state.player.loopEnd = restoredLoopEnd;
    state.player.loopActive = restoredLoopActive;
    updatePlayerUi();
    const restoredRole = await restoredRolePromise;
    if (!restoredRole) return;
    if (savedPaused) updatePlayerUi();
    if (typeof handleStreamingPlaybackWaveformReady === 'function') {
      try {
        const waveformReady = handleStreamingPlaybackWaveformReady({
          generation: Number(restoredRole.generation) || 0,
          currentPath: String(track.path || ''),
          continuityPath: '',
        });
        if (waveformReady && typeof waveformReady.catch === 'function') {
          void waveformReady.catch((error) => {
            console.warn('[AlbumHaven][Waveform] Restored-track peak load failed.', error);
          });
        }
      } catch (error) {
        console.warn('[AlbumHaven][Waveform] Restored-track peak load failed.', error);
      }
    }
    if (!autoplayCompletionHandled) persistPlayerState(true);
  };

  void restore().catch((error) => {
    state.player.lastRestoreError = {
      name: error?.name || 'Error',
      message: error?.message || String(error),
    };
    console.error('[AlbumHaven][Player] State restore failed.', error);
  });
}
