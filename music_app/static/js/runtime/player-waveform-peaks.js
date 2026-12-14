const PLAYER_WAVEFORM_PEAK_COUNT = 280;
const PLAYER_WAVEFORM_DETAIL_PEAK_COUNT = 720;
const PLAYER_WAVEFORM_BUSY_RETRY_DELAYS_MS = Object.freeze([50, 100, 200, 400, 800]);
// A busy answer means the server is building other waveforms first, so peaks keep asking at
// this pace: the player's for as long as their playback generation lasts, a saved loop's for as
// long as a caller still shows that loop.
const PLAYER_WAVEFORM_BUSY_RETRY_MAX_DELAY_MS = 2000;
const playerWaveformPeakCache = new Map();
// Pending peak requests: whether each is for the playing song, and how to stop it.
const playerWaveformPeakRequests = new WeakMap();
const savedLoopWaveformPeakCache = new Map();
let playerWaveformPeakGeneration = null;
let playerWaveformPeakController = null;
let playerWaveformPeakCurrentIdentity = null;
let playerWaveformForegroundSuspensionDepth = 0;
// The waveform request of the song Play was pressed on, until the playing generation takes it.
let playerWaveformStartRequest = null;
// The track the page opened with, until another song sounds. Like a playing song's, its
// waveform is never low priority; its one request outlives its stream opening,
// failing or starting to play.
let playerWaveformRestingTrack = null;

// Which player asks, so a press stops only this player's previous build. Kept for the page's life:
// a claim that changes the tab's identity later does not change whose builds these are.
let playerWaveformClientId = '';
function getPlayerWaveformClientId() {
  if (!playerWaveformClientId && typeof getPlaybackOwnershipTabId === 'function') {
    playerWaveformClientId = String(getPlaybackOwnershipTabId() || '');
  }
  return playerWaveformClientId;
}

// The generation of the engine that plays: in the Android app the browser engine's never moves.
function playerWaveformGeneration() {
  const playback = typeof getPlayerPlaybackSnapshot === 'function' ? getPlayerPlaybackSnapshot() : null;
  return Number(playback?.generation ?? state.player?.streaming?.generation) || 0;
}

function trimWaveformPeakCache() {
  while (playerWaveformPeakCache.size > 2) {
    const evicted = [...playerWaveformPeakCache.keys()]
      .find((identity) => identity !== playerWaveformPeakCurrentIdentity);
    if (!evicted) return;
    playerWaveformPeakCache.delete(evicted);
  }
}

function cancelWaveformPeakLoads(generation) {
  if (playerWaveformPeakGeneration !== generation) return;
  playerWaveformPeakController?.abort();
  playerWaveformPeakController = new AbortController();
  const prefix = `${generation}\u0000`;
  for (const identity of playerWaveformPeakCache.keys()) {
    if (identity.startsWith(prefix)) playerWaveformPeakCache.delete(identity);
  }
  if (playerWaveformPeakCurrentIdentity?.startsWith(prefix)) {
    playerWaveformPeakCurrentIdentity = null;
  }
}

function validateWaveformPeakPayload(payload, sampleCount) {
  if (!payload || payload.sampleCount !== sampleCount
      || !Array.isArray(payload.left) || !Array.isArray(payload.right)
      || payload.left.length !== sampleCount || payload.right.length !== sampleCount) {
    return null;
  }
  const validPeak = (value) => Number.isFinite(value) && value >= 0 && value <= 1;
  if (!payload.left.every(validPeak) || !payload.right.every(validPeak)) return null;
  return { sampleCount, left: [...payload.left], right: [...payload.right] };
}

function suspendPlayerWaveformPeakLoadsForForegroundView() {
  playerWaveformForegroundSuspensionDepth += 1;
  const generation = playerWaveformGeneration();
  if (String(state.player?.current?.path || '')) {
    cancelWaveformPeakLoads(generation);
    stopRestingTrackWaveformRequest();
  }
  return { generation };
}

async function resumePlayerWaveformPeakLoadsAfterForegroundView(suspension) {
  if (!suspension || playerWaveformForegroundSuspensionDepth < 1) return null;
  playerWaveformForegroundSuspensionDepth -= 1;
  if (playerWaveformForegroundSuspensionDepth > 0) return null;
  // A stream that opened during the view load found loading suspended, so whichever track the
  // player shows by now is asked for.
  return loadPlayingWaveformPeaks(state.player?.current?.path);
}

function retainSavedLoopWaveformPeaks(loopIds) {
  const retained = new Set(loopIds.map(String));
  for (const [identity, entry] of savedLoopWaveformPeakCache) {
    if (retained.has(identity)) continue;
    savedLoopWaveformPeakCache.delete(identity);
    entry.controller.abort();
  }
}

function getCachedSavedLoopWaveformPeaks(loopId) {
  return savedLoopWaveformPeakCache.get(String(loopId || '').trim())?.peaks || null;
}

async function loadSavedLoopWaveformPeaks(loopId, isWanted = null) {
  const identity = String(loopId || '').trim();
  if (!identity || identity.length > 256) return null;
  if (savedLoopWaveformPeakCache.has(identity)) {
    const cached = savedLoopWaveformPeakCache.get(identity);
    if (isWanted && !cached.peaks) cached.waiters.push(isWanted);
    return cached.promise;
  }

  const controller = new AbortController();
  const entry = { controller, promise: null, peaks: null, waiters: isWanted ? [isWanted] : [] };
  entry.promise = (async () => {
    let retained = false;
    try {
      const query = new URLSearchParams({
        loop_id: identity,
        bins: String(PLAYER_WAVEFORM_PEAK_COUNT),
      });
      for (let attempt = 0; ; attempt += 1) {
        const response = await fetch(`/playback/waveform?${query}`, {
          signal: controller.signal,
        });
        if (response.status === 429
            && (attempt < PLAYER_WAVEFORM_BUSY_RETRY_DELAYS_MS.length
              || entry.waiters.some((wanted) => wanted()))) {
          await new Promise((resolve) => {
            setTimeout(resolve, PLAYER_WAVEFORM_BUSY_RETRY_DELAYS_MS[attempt]
              ?? PLAYER_WAVEFORM_BUSY_RETRY_MAX_DELAY_MS);
          });
          if (controller.signal.aborted) return null;
          continue;
        }
        if (!response.ok) return null;
        const peaks = validateWaveformPeakPayload(
          await response.json(),
          PLAYER_WAVEFORM_PEAK_COUNT,
        );
        retained = Boolean(peaks);
        entry.peaks = peaks;
        return peaks;
      }
    } catch (_error) {
      return null;
    } finally {
      if (!retained && savedLoopWaveformPeakCache.get(identity) === entry) {
        savedLoopWaveformPeakCache.delete(identity);
      }
    }
  })();
  savedLoopWaveformPeakCache.set(identity, entry);
  return entry.promise;
}

// A building waveform streams as NDJSON: partial peaks, then the complete ones. A cached
// or finished one answers as plain JSON.
async function readWaveformPeakResponse(response, sampleCount, onPartial) {
  if (!String(response.headers?.get?.('content-type') || '').includes('ndjson')) {
    return { peaks: validateWaveformPeakPayload(await response.json(), sampleCount) };
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = '';
  for (;;) {
    const { value, done } = await reader.read();
    buffered += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffered.split('\n');
    buffered = lines.pop();
    for (const line of lines) {
      if (!line.trim()) continue;
      const payload = JSON.parse(line);
      if (payload.error) return { busy: true };
      const peaks = validateWaveformPeakPayload(payload, sampleCount);
      if (!peaks || payload.complete) return { peaks };
      onPartial?.(peaks);
    }
    if (done) return { broken: true };
  }
}

// Draws the playing song's waveform as far as it is built, never over a finished one.
function showPartialWaveformPeaks(path, generation, peaks) {
  const shown = state.player.waveform.compactPeaks;
  if (String(state.player.current?.path || '') !== path
      || playerWaveformGeneration() !== generation
      || (shown?.path === path && !shown.partial)) return;
  state.player.waveform.compactPeaks = { path, generation, data: peaks, partial: true };
  if (typeof updateWaveformAppearance === 'function') {
    void Promise.resolve(updateWaveformAppearance()).catch(() => {});
  }
}

// What the server gave the player's song at [rawPath], when the player holds it.
function knownPlayerTrackField(rawPath, field) {
  const tracks = [state.player.selectedTrack, state.player.current, ...(state.player.playbackQueue?.tracks || [])];
  return String(tracks.find(track => track?.[field] && String(track.path || '') === rawPath)?.[field] || '');
}

// Asks for one waveform, retrying while the server is busy building others first. A CUE track's
// `cue:` path names no file: its playback reference names the segment whose waveform it shows.
async function fetchWaveformPeaks(rawPath, sampleCount, { current, signal, onPartial, stillWanted }) {
  const playbackRef = knownPlayerTrackField(rawPath, 'playbackRef');
  const trackId = playbackRef ? '' : knownPlayerTrackField(rawPath, 'trackId');
  const query = new URLSearchParams({
    ...(playbackRef ? { playbackRef } : trackId ? { track: trackId } : { path: rawPath }),
    bins: String(sampleCount),
  });
  if (current) {
    query.set('priority', 'current');
    query.set('progressive', '1');
    const clientId = getPlayerWaveformClientId();
    if (clientId) query.set('client_id', clientId);
  }
  for (let attempt = 0; ; attempt += 1) {
    const response = await fetch(`/playback/waveform?${query}`, { signal });
    // 503 is a server that is not ready yet, so it is asked again as a busy one is.
    const outcome = response.status === 429 || response.status === 503
      ? { busy: true }
      : response.ok
        ? await readWaveformPeakResponse(response, sampleCount, onPartial).catch((error) => {
          if (error?.name === 'TypeError') return { broken: true };
          throw error;
        })
        : null;
    // A build cut off mid-answer is asked again a few times, so a file that cannot be decoded
    // stops being asked for.
    if (outcome?.busy || (outcome?.broken && attempt < PLAYER_WAVEFORM_BUSY_RETRY_DELAYS_MS.length)) {
      await new Promise((resolve) => {
        setTimeout(resolve, PLAYER_WAVEFORM_BUSY_RETRY_DELAYS_MS[attempt]
          ?? PLAYER_WAVEFORM_BUSY_RETRY_MAX_DELAY_MS);
      });
      if (signal.aborted || !stillWanted()) return null;
      continue;
    }
    return outcome?.peaks || null;
  }
}

// The page opened with this track in the player.
function restTrackWaveform(path) {
  stopRestingTrackWaveformRequest();
  playerWaveformRestingTrack = { path: String(path || ''), controller: null, promise: null, waitingFor: null };
}

function stopRestingTrackWaveformRequest() {
  const resting = playerWaveformRestingTrack;
  if (!resting) return;
  resting.controller?.abort();
  resting.controller = null;
  resting.promise = null;
}

function endTrackWaveformRest() {
  stopRestingTrackWaveformRequest();
  playerWaveformRestingTrack = null;
}

// Until the pressed song sounds, the resting track's waveform is the old one the player keeps,
// but it never slows the pressed song's: that builds alone, and the resting one
// loads again once it is built or the switch ends without it.
function endTrackWaveformRestOnSound(path) {
  if (playerWaveformRestingTrack && playerWaveformRestingTrack.path !== String(path || '')) endTrackWaveformRest();
}

function resumeRestingTrackWaveform() {
  const resting = playerWaveformRestingTrack;
  if (!resting?.waitingFor) return;
  resting.waitingFor = null;
  if (String(state.player.current?.path || '') === resting.path) void loadPlayingWaveformPeaks(resting.path);
}

function loadRestingTrackWaveform(resting) {
  if (resting.promise || resting.waitingFor || playerWaveformForegroundSuspensionDepth > 0) return resting.promise;
  const controller = new AbortController();
  resting.controller = controller;
  resting.promise = fetchWaveformPeaks(resting.path, PLAYER_WAVEFORM_DETAIL_PEAK_COUNT, {
    current: true,
    signal: controller.signal,
    onPartial: (partial) => showPartialWaveformPeaks(resting.path, playerWaveformGeneration(), partial),
    stillWanted: () => playerWaveformRestingTrack === resting,
  }).catch(() => null).then((peaks) => {
    if (resting.controller !== controller) return null;
    if (!peaks) resting.promise = null;
    return peaks;
  });
  return resting.promise;
}

// Play was pressed: the restored track's build stops so the pressed song's builds alone, but that
// is asked for only when the playing generation takes this request over, once the server has
// answered the song's open. Built from the press, it held the server's CPU while the song started.
function startSelectedTrackWaveformPeaks(path) {
  const rawPath = String(path || '');
  if (playerWaveformStartRequest?.path === rawPath) return;
  playerWaveformStartRequest?.controller.abort();
  playerWaveformStartRequest = null;
  const shown = state.player.waveform.compactPeaks;
  if (!rawPath || playerWaveformForegroundSuspensionDepth > 0
      || (shown?.path === rawPath && shown.data && !shown.partial)) return;
  const resting = playerWaveformRestingTrack;
  if (resting?.path === rawPath) {
    resting.waitingFor = null;
    void loadRestingTrackWaveform(resting);
    return;
  }
  stopRestingTrackWaveformRequest();
  const controller = new AbortController();
  let open = null;
  const promise = new Promise((resolve) => { open = resolve; })
    .then(() => (controller.signal.aborted ? null : fetchWaveformPeaks(rawPath, PLAYER_WAVEFORM_DETAIL_PEAK_COUNT, {
      current: true,
      signal: controller.signal,
      onPartial: (partial) => showPartialWaveformPeaks(rawPath, playerWaveformGeneration(), partial),
      stillWanted: () => true,
    })))
    .catch(() => null);
  playerWaveformStartRequest = { path: rawPath, controller, promise, open };
  if (!resting) return;
  resting.waitingFor = promise;
  void promise.then((peaks) => {
    if (peaks && resting.waitingFor === promise) resumeRestingTrackWaveform();
  });
}

// The playing song's peaks are asked for with `current`, so the server builds them first at
// playback priority; any other load is a prefetch that yields to it.
async function loadWaveformPeaks(
  path,
  sampleCount = PLAYER_WAVEFORM_PEAK_COUNT,
  generation = 0,
  { current = false } = {},
) {
  const rawPath = String(path || '');
  if (!rawPath || ![PLAYER_WAVEFORM_PEAK_COUNT, PLAYER_WAVEFORM_DETAIL_PEAK_COUNT].includes(sampleCount)) return null;
  if (playerWaveformForegroundSuspensionDepth > 0) return null;
  if (playerWaveformPeakGeneration !== generation) {
    playerWaveformPeakController?.abort();
    playerWaveformPeakController = new AbortController();
    playerWaveformPeakGeneration = generation;
    playerWaveformPeakCurrentIdentity = null;
  } else if (!playerWaveformPeakController) {
    playerWaveformPeakController = new AbortController();
  }
  const identity = `${generation}\u0000${sampleCount}\u0000${rawPath}`;
  if (playerWaveformPeakCache.has(identity)) {
    const cached = playerWaveformPeakCache.get(identity);
    const pending = playerWaveformPeakRequests.get(cached);
    playerWaveformPeakCache.delete(identity);
    if (!current || !pending || pending.current) {
      playerWaveformPeakCache.set(identity, cached);
      return cached;
    }
    // This song is playing now: stop its prefetch and ask again at the playing song's priority.
    pending.controller.abort();
  }
  const started = current && sampleCount === PLAYER_WAVEFORM_DETAIL_PEAK_COUNT
      && playerWaveformStartRequest?.path === rawPath
    ? playerWaveformStartRequest
    : null;
  if (started) {
    playerWaveformStartRequest = null;
    started.open();
  }
  const generationSignal = playerWaveformPeakController.signal;
  const controller = started?.controller || new AbortController();
  const abortWithGeneration = () => controller.abort();
  generationSignal.addEventListener('abort', abortWithGeneration, { once: true });
  const stillWanted = () => playerWaveformGeneration() === generation;
  let request;
  request = (async () => {
    let retained = false;
    try {
      const peaks = started
        ? await started.promise
        : await fetchWaveformPeaks(rawPath, sampleCount, {
          current,
          signal: controller.signal,
          onPartial: current
            ? (partial) => showPartialWaveformPeaks(rawPath, generation, partial)
            : null,
          stillWanted,
        });
      if (controller.signal.aborted || !stillWanted() || !peaks) return null;
      retained = true;
      return peaks;
    } catch (_error) {
      return null;
    } finally {
      generationSignal.removeEventListener('abort', abortWithGeneration);
      playerWaveformPeakRequests.delete(request);
      if (!retained && playerWaveformPeakCache.get(identity) === request) {
        playerWaveformPeakCache.delete(identity);
      }
    }
  })();
  playerWaveformPeakRequests.set(request, { current, controller });
  playerWaveformPeakCache.set(identity, request);
  trimWaveformPeakCache();
  return request;
}

// Starting a song asks for its waveform with the stream: the server answers a cached one at
// once and otherwise builds it while playback starts, drawing it as it builds. A resting track
// shares its one request instead, whichever generation asks.
async function loadPlayingWaveformPeaks(path, generation = playerWaveformGeneration()) {
  const rawPath = String(path || '');
  if (!rawPath) {
    endTrackWaveformRest();
    return null;
  }
  const resting = playerWaveformRestingTrack?.path === rawPath ? playerWaveformRestingTrack : null;
  // With another song current, the resting one's answer could not be shown; it only takes a slot.
  if (!resting && String(state.player.current?.path || '') === rawPath) stopRestingTrackWaveformRequest();
  const shown = state.player.waveform.compactPeaks;
  // A seek or replay of the same song keeps its finished peaks.
  const peaks = shown?.path === rawPath && shown.data && !shown.partial
    ? shown.data
    : resting
      ? await loadRestingTrackWaveform(resting)
      : await loadWaveformPeaks(rawPath, PLAYER_WAVEFORM_DETAIL_PEAK_COUNT, generation, {
        current: true,
      });
  if (!peaks || String(state.player.current?.path || '') !== rawPath) return null;
  // A resting track's peaks belong to the track, not to the stream that was opening meanwhile.
  if (resting) generation = playerWaveformGeneration();
  else if (playerWaveformGeneration() !== generation) return null;
  const active = state.player.waveform.compactPeaks;
  if (active?.path === rawPath && active.generation === generation && active.data === peaks) return peaks;
  playerWaveformPeakCurrentIdentity = `${generation}\u0000${PLAYER_WAVEFORM_DETAIL_PEAK_COUNT}\u0000${rawPath}`;
  trimWaveformPeakCache();
  state.player.waveform.compactPeaks = { path: rawPath, generation, data: peaks };
  try {
    await updateWaveformAppearance();
  } catch (_error) {
    // Waveform rendering remains optional and must never interrupt playback.
  }
  return peaks;
}

async function promoteWaveformPeaks(completedPath, currentPath, generation) {
  const completedIdentity = `${generation}\u0000${PLAYER_WAVEFORM_DETAIL_PEAK_COUNT}\u0000${String(completedPath || '')}`;
  const currentIdentity = `${generation}\u0000${PLAYER_WAVEFORM_DETAIL_PEAK_COUNT}\u0000${String(currentPath || '')}`;
  if (playerWaveformGeneration() === generation) {
    // The promoted song plays now, so a prefetch still building for it is upgraded.
    await loadWaveformPeaks(currentPath, PLAYER_WAVEFORM_DETAIL_PEAK_COUNT, generation, {
      current: true,
    });
  }
  const cached = playerWaveformPeakCache.get(currentIdentity);
  const peaks = cached ? await cached : null;
  if (completedIdentity !== currentIdentity) {
    playerWaveformPeakCache.delete(completedIdentity);
  }
  if (!peaks || playerWaveformPeakCache.get(currentIdentity) !== cached) return null;
  playerWaveformPeakCache.delete(currentIdentity);
  playerWaveformPeakCache.set(currentIdentity, cached);
  playerWaveformPeakCurrentIdentity = currentIdentity;
  trimWaveformPeakCache();
  state.player.waveform.compactPeaks = {
    path: String(currentPath || ''),
    generation,
    data: peaks,
  };
  return peaks;
}
