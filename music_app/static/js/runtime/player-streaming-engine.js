const STREAMING_RUNTIME_ASSET_VERSION = encodeURIComponent(
  String(window.__ALBUM_HAVEN_RUNTIME_ASSET_VERSION__ || ''),
);
const STREAMING_WORKLET_URL = '/static/js/audio-worklets/gapless-playback-processor.js'
  + (STREAMING_RUNTIME_ASSET_VERSION ? `?v=${STREAMING_RUNTIME_ASSET_VERSION}` : '');
const STREAMING_PROCESSOR_NAME = 'album-haven-gapless-playback';
const STREAMING_MAX_CREDIT_SECONDS = 1;
const STREAMING_CREDIT_LOW_WATER_SECONDS = 0.25;
const STREAMING_INITIAL_PLAYBACK_CUSHION_SECONDS = 2;
// A lost socket is replaced at once, then after each of these delays, then every last one, each retry
// first asking over HTTP whether the server is back (streamingServerIsDown), so a server back after an
// outage (a tunnel's minute of 502s) is found within a second (up to 2 s of this wait used to stack
// with the claim's).
const STREAMING_RECONNECT_DELAYS_MS = [500, 1000];
// The server sends a heartbeat this often (`/playback/pcm?heartbeat=`), however long its answers
// take: a socket is judged by what it hears, never by how fast it is answered, because a busy
// server answers slowly, as with the CPU at 100%.
const STREAMING_HEARTBEAT_MS = 250;
// A socket that heard nothing at all for this long died without closing; on a slow mobile network
// one 16 KB frame of audio, and the heartbeats queued behind it, can take a few seconds to arrive.
const STREAMING_SILENT_SOCKET_MS = 5000;
// ...or for this long while a seek past the received audio waits on it: it is found sooner.
const STREAMING_SEEK_ANSWER_MS = 750;
// How often a socket's silence is checked, whether or not audio plays.
const STREAMING_LIVENESS_CHECK_MS = 500;
// A page running more than a heartbeat behind may hold one unread: before a seek's silence counts
// there, the page gets this long to read its socket. A page that keeps up waits for nothing.
const STREAMING_LATE_PAGE_READ_MS = 100;
// A press still silent after this says so in the timing lines, once.
const STREAMING_PRESS_WAIT_REPORT_MS = 15000;
// A reconnect attempt begun on a network that is gone can hang for tens of seconds; it is given up.
// Each attempt given up so allows the next one twice as long, up to 16 s: on a loaded machine a
// connection that is only slow to open must open at last, CPU at 100% included.
const STREAMING_CONNECT_DEADLINE_MS = 4000;
const STREAMING_CONNECT_DEADLINE_DOUBLINGS = 2;
// While a reconnect attempt hangs, the server is asked this often whether it answers again. Once it
// does, the hanging attempt (begun on the network that went) is replaced at once with the short
// deadline: a network that froze and came back gives no other sign (playback resumed 19.6 s after the
// network was back while a 16 s attempt hung). It is
// asked again as soon as an answer settles, at most every 0.4 s, so the first good answer after a
// run of tunnel 530s replaces the attempt within about half a second, so the app notices at once that
// the network is back.
const STREAMING_REACHABILITY_TICK_MS = 400;
// How long one question waits for its answer.
const STREAMING_REACHABILITY_PROBE_MS = 1500;
// Only an attempt hung this long is replaced: through a tunnel, on a loaded machine, a healthy connect
// takes up to about 3 s, and replacing it would start over again and again.
const STREAMING_REACHABILITY_MIN_HANG_MS = 3000;
// The server's own refusals: another socket would be refused too.
const STREAMING_REFUSED_CLOSE_CODES = new Set([4400, 4401, 4403, 4404, 4408, 4409, 4429]);
const STREAMING_SILENCE_ACK_MS = 1000;
// For a browser that does not report its output latency; the context asks for large playback buffers.
const STREAMING_UNKNOWN_OUTPUT_LATENCY_SECONDS = 0.2;
const STREAMING_OUTPUT_DRAIN_MARGIN_MS = 20;
// Play here in another tab of this browser must silence this one even while its main thread is busy
// (never both at once): a Worker hears that tab and holds a port to the audio thread.
// It acts only on a takeover that names this tab's client, which the server gives only to its account.
const STREAMING_SILENCE_RELAY_SOURCE = `let clientId = '';
let port = null;
let channel = null;
onmessage = ({ data }) => {
  clientId = data.clientId;
  if (data.port) port = data.port;
  if (channel) return;
  channel = new BroadcastChannel(data.channel);
  channel.onmessage = (event) => {
    const message = event.data || {};
    if (port && clientId && message.type === 'taken-over' && message.clientId === clientId) port.postMessage('silence');
  };
};`;
const STREAMING_QUEUED_NEXT_PREPARE_SECONDS = 3;
// Compressed audio keeps arriving far faster than it plays, so a replacement's head is one second.
const STREAMING_REPLACEMENT_PREPARE_SECONDS = 1;
const STREAMING_SEEK_PREPARE_SECONDS = 0.25;
const STREAMING_REPLACEMENT_ACTIVE_OUTGOING_CUSHION_SECONDS = 2;
const STREAMING_WAVEFORM_READY_SECONDS = 1;
const STREAMING_RESTORE_AUTOPLAY_SETTLEMENT_MS = 750;
// A kept track only saves a server stream; a slow or stuck browser cache must not hold the start.
const STREAMING_CACHED_TRACK_PRIME_DEADLINE_MS = 500;
const STREAMING_MAX_KNOWN_TRACK_RATES = 512;
const STREAMING_ENCODED_BUFFER_SECONDS = { current: 120, continuity: 30 };
const STREAMING_ENCODED_BUFFER_MIN_BYTES = 1024 * 1024;
const STREAMING_ENCODED_BUFFER_MAX_BYTES = 16 * 1024 * 1024;
const STREAMING_FALLBACK_BYTES_PER_SECOND = 40_000;
const STREAMING_ENCODED_CREDIT_BYTES = 64 * 1024;
// The most encoded bytes one decode call takes. A local seek or a kept track queues the rest of the
// song as one chunk; decoded whole, it held the page for seconds before the playhead could move
// to its new place.
const STREAMING_ENCODED_DECODE_SLICE_BYTES = 16 * 1024;
// Several credits stay in flight, so a start's cushion does not wait one round trip per credit.
const STREAMING_ENCODED_CREDIT_WINDOW_BYTES = 4 * STREAMING_ENCODED_CREDIT_BYTES;
// A start opens at the rate already playing, else the last one this browser played, instead of
// asking first; the server answers a wrong guess with the track's rate and the start runs again at
// it. A browser with neither asks first. The idle graph is built at this rate when nothing is known.
const STREAMING_GUESSED_SAMPLE_RATE = 44_100;
const STREAMING_SAMPLE_RATE_STORAGE_KEY = 'albumhaven.playbackSampleRate.v1';
// The rate each format last played at, so an MP3 after a 48 kHz FLAC guesses its own rate.
const STREAMING_RATE_BY_FORMAT_STORAGE_KEY = 'albumhaven.playbackSampleRateByFormat.v1';
const STREAMING_RATE_FORMAT_LIMIT = 8;
// The bytes of a stream kept for seeks inside it; a longer stream seeks through the server.
const STREAMING_KEPT_INITIAL_BYTES = 256 * 1024;
const STREAMING_KEPT_MAX_BYTES = 64 * 1024 * 1024;
const STREAMING_KEEPALIVE_INTERVAL_MS = 25_000;
// Kept tracks loaded ahead of their open: the next start and the queued next track.
const STREAMING_PRIMED_TRACKS = 3;
const STREAMING_RECENT_STALL_MS = 60_000;
const STREAMING_REQUIRED_HEADROOM = 1.5;
// Owner decision (2026-12-08): every format steps down this ladder when the connection cannot
// carry its step; every step below the original is MP3 at that rate.
const STREAMING_QUALITY_LADDER = ['original', '320', '192', '128'];
const STREAMING_STEP_BITS_PER_SECOND = { 320: 320_000, 192: 192_000, 128: 128_000 };
// A file sent as its own bytes steps down only to a rate clearly below its own (the server holds
// the same margin).
const STREAMING_MP3_STEP_DOWN_MARGIN = 1.1;
// Owner decisions (2026-12-08; WavPack and TTA 2026-12-09): these travel as their own bytes to a client
// that decodes them.
const STREAMING_OWN_AUDIO_CODECS = ['opus', 'vorbis', 'aac', 'wavpack', 'tta'];
// About what FLAC of a file's audio sends when the file travels as neither its own bytes nor FLAC.
const STREAMING_FLAC_OF_AUDIO_BITS_PER_SECOND = 700_000;
const STREAMING_TRANSFER_WINDOW_BYTES = 32 * 1024 * 1024;
const STREAMING_RECENT_TRANSFER_WINDOWS = [
  ['recentTransferBytes', 'recentTransferMs', 4_000],
  ['lastTransferBytes', 'lastTransferMs', 1_000],
];
const STREAMING_OUTPUT_REPORT_INTERVAL_MS = 5000;

function streamingEngineState() {
  return state.player.streaming;
}

function streamingFrames(seconds) {
  return Math.round(seconds * streamingEngineState().sampleRate);
}

// The engine's snapshot, on the page for diagnosis, written at most once per frame. Written on every
// call (each decoded chunk among them), the JSON and the root attribute change held a loaded page for
// seconds: at 4x CPU a press on another song went unanswered for 15 s.
let streamingDiagnosticsFrame = 0;
function publishStreamingDiagnostics() {
  if (typeof document === 'undefined' || streamingDiagnosticsFrame) return;
  if (typeof requestAnimationFrame !== 'function') {
    writeStreamingDiagnostics();
    return;
  }
  streamingDiagnosticsFrame = requestAnimationFrame(() => {
    streamingDiagnosticsFrame = 0;
    writeStreamingDiagnostics();
  });
}

function writeStreamingDiagnostics() {
  document.documentElement?.setAttribute(
    'data-streaming-diagnostics',
    JSON.stringify(getStreamingPlaybackSnapshot()),
  );
}

async function performInterruptedStreamingPlaybackRecovery(expectedContext) {
  const engine = streamingEngineState();
  const context = engine.context;
  const current = engine.roles.current;
  if (!context || !current) return 'inactive';
  if (expectedContext && context !== expectedContext) return 'stale';
  if (engine.snapshot.paused || engine.snapshot.ended) return 'paused';
  if (context.state === 'running') return 'continued';
  if (context.state !== 'suspended' && context.state !== 'interrupted') return 'failed';

  const generation = engine.generation;
  const streamId = current.streamId;
  const startRequestId = engine.startRequestId;
  let resumed = false;
  try {
    resumed = await resumeStreamingPlayback(startRequestId, null, current);
  } catch (_error) {
    resumed = false;
  }
  if (engine.context !== context
      || engine.generation !== generation
      || engine.roles.current?.streamId !== streamId
      || engine.startRequestId !== startRequestId) return 'stale';
  if (resumed && context.state === 'running') {
    publishStreamingDiagnostics();
    return 'resumed';
  }
  if (context.state !== 'suspended' && context.state !== 'interrupted') return 'failed';

  engine.snapshot.paused = true;
  if (engine.mode !== 'error') engine.mode = 'paused';
  engine.node?.port?.postMessage?.({ type: 'pause', generation });
  publishStreamingDiagnostics();
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
  return 'gesture-required';
}

function reconcileInterruptedStreamingPlayback(expectedContext = null) {
  const engine = streamingEngineState();
  if (engine.interruptionRecoveryPromise) return engine.interruptionRecoveryPromise;
  const recovery = performInterruptedStreamingPlaybackRecovery(expectedContext);
  const trackedRecovery = recovery.finally(() => {
    if (engine.interruptionRecoveryPromise === trackedRecovery) {
      engine.interruptionRecoveryPromise = null;
    }
  });
  engine.interruptionRecoveryPromise = trackedRecovery;
  return trackedRecovery;
}

function streamingRoleForId(streamId) {
  const engine = streamingEngineState();
  if (engine.roles.current?.streamId === streamId) return engine.roles.current;
  if (engine.roles.continuity?.streamId === streamId) return engine.roles.continuity;
  // A role seeking inside received bytes reads the server stream it was cut from.
  if (engine.roles.current?.encoded?.wire.streamId === streamId) return engine.roles.current;
  return null;
}

// Makes `continuity` the current stream. A local role (a seek inside received bytes, or a kept
// track) has no server stream to promote: it is promoted here, and a server stream it replaces
// is closed. The server's own current stream stays open when the local role still reads it.
function promoteStreamingContinuityStream(continuity, outgoing, generation) {
  if (!continuity.local) {
    return sendStreamingControl({
      type: 'promote',
      generation,
      streamId: continuity.streamId,
      fromRole: 'continuity',
      toRole: 'current',
    });
  }
  const left = outgoing?.encoded?.wire;
  if (outgoing && !outgoing.cachedTrack && !left?.serverless && left !== continuity.encoded?.wire) {
    sendStreamingControl({
      type: 'close',
      generation: outgoing.generation,
      streamId: left?.streamId ?? outgoing.streamId,
      reason: 'replaced-by-cache',
    });
  }
  queueMicrotask(() => handleStreamingControl({
    type: 'promoted', generation, streamId: continuity.streamId, role: 'current',
  }));
  return true;
}

// Closes the server stream a role reads. A local seek role that is not yet current reads the
// current role's stream, which stays open; it only stops reading it.
function closeStreamingRoleStream(roleState, reason) {
  const wire = roleState.encoded?.wire;
  if (roleState.cachedTrack || wire?.serverless || (roleState.local && roleState.role === 'continuity')) {
    wire?.followers.delete(roleState.encoded);
    return true;
  }
  return sendStreamingControl({
    type: 'close',
    generation: roleState.generation,
    streamId: wire?.streamId ?? roleState.streamId,
    reason,
  });
}

function streamingWireRoleAccepted(roleState, wireRole) {
  return wireRole === roleState?.role
    || (wireRole === 'continuity'
      && roleState?.role === 'current'
      && roleState.acceptsPromotedContinuityWireRole === true);
}

function initialStreamingBackingCapacities() {
  const engine = streamingEngineState();
  return {
    current: streamingFrames(engine.limits.currentSeconds),
    continuity: streamingFrames(engine.limits.continuitySeconds),
  };
}

function ensureStreamingBackingCapacities() {
  const engine = streamingEngineState();
  engine.backingCapacityFrames ??= initialStreamingBackingCapacities();
  return engine.backingCapacityFrames;
}

function streamingRoleCapacityFrames(roleState) {
  const engine = streamingEngineState();
  const role = roleState?.role;
  const logicalCapacityFrames = streamingFrames(engine.limits[`${role}Seconds`]);
  const backingCapacityFrames = Number(roleState?.backingCapacityFrames)
    || Number(ensureStreamingBackingCapacities()[role])
    || logicalCapacityFrames;
  return Math.min(logicalCapacityFrames, backingCapacityFrames);
}

function swapStreamingBackingCapacities(current, continuity) {
  const engine = streamingEngineState();
  const capacities = ensureStreamingBackingCapacities();
  const outgoingCapacityFrames = Number(current?.backingCapacityFrames)
    || capacities.current;
  const incomingCapacityFrames = Number(continuity?.backingCapacityFrames)
    || capacities.continuity;
  engine.backingCapacityFrames = {
    current: incomingCapacityFrames,
    continuity: outgoingCapacityFrames,
  };
  continuity.backingCapacityFrames = incomingCapacityFrames;
}

function refreshStreamingActiveRoles() {
  const engine = streamingEngineState();
  engine.diagnostics.activeRoles = ['current', 'continuity']
    .filter((role) => engine.roles[role] !== null);
}

function createStreamingPcmEvidence(roleState = null) {
  const engine = streamingEngineState();
  return {
    generation: Number(roleState?.generation || engine.generation || 0),
    streamId: Number(roleState?.streamId || 0),
    frames: 0,
    finiteSamples: 0,
    nonZeroSamples: 0,
    peakSample: 0,
    samples: [],
  };
}

function resetStreamingRenderedPcmEvidence(roleState = null, { clearAll = false } = {}) {
  const engine = streamingEngineState();
  engine.renderedPcmEvidenceByStream ??= new Map();
  if (clearAll) engine.renderedPcmEvidenceByStream.clear();
  const evidence = createStreamingPcmEvidence(roleState);
  if (roleState) engine.renderedPcmEvidenceByStream.set(roleState.streamId, evidence);
  if (roleState?.role === 'current') engine.audibleStreamId = roleState.streamId;
  engine.diagnostics.renderedPcmEvidence = evidence;
  return evidence;
}

function recordStreamingRenderedPcmEvidence(roleState, message) {
  if (!Number.isInteger(message.finiteSamples) || message.finiteSamples < 0
      || !Number.isInteger(message.nonZeroSamples) || message.nonZeroSamples < 0
      || !Number.isFinite(message.peakSample) || message.peakSample < 0
      || !Array.isArray(message.samples)) return;
  const engine = streamingEngineState();
  engine.renderedPcmEvidenceByStream ??= new Map();
  let evidence = engine.renderedPcmEvidenceByStream.get(roleState.streamId);
  if (!evidence || evidence.generation !== roleState.generation) {
    evidence = createStreamingPcmEvidence(roleState);
    engine.renderedPcmEvidenceByStream.set(roleState.streamId, evidence);
  }
  evidence.frames += message.frames;
  evidence.finiteSamples += message.finiteSamples;
  evidence.nonZeroSamples += message.nonZeroSamples;
  evidence.peakSample = Math.max(evidence.peakSample, message.peakSample);
  for (const sample of message.samples) {
    if (evidence.samples.length >= 32) break;
    if (Number.isFinite(sample)) evidence.samples.push(sample);
  }
  if (message.audible === true) engine.audibleStreamId = roleState.streamId;
  const resumeSound = engine.resumeSound;
  if (resumeSound && resumeSound.streamId === roleState.streamId && roleState.role === 'current'
      && message.frames > 0 && message.nonZeroSamples > 0) {
    engine.resumeSound = null;
    resumeSound.onFirstSound();
  }
  // The first non-silent frames of the current song rendered after a resume, on the page clock.
  if (engine.diagnostics.resumedAtMs > 0 && !engine.diagnostics.resumeFirstFrameAtMs
      && roleState.role === 'current' && message.frames > 0 && message.nonZeroSamples > 0) {
    engine.diagnostics.resumeFirstFrameAtMs = performance.now();
  }
  if (roleState.streamId === engine.audibleStreamId || message.audible === true) {
    engine.diagnostics.renderedPcmEvidence = evidence;
  }
}

function resetStreamingPcmEvidence(roleState = null, { clearAll = false } = {}) {
  const engine = streamingEngineState();
  engine.pcmEvidenceByStream ??= new Map();
  if (clearAll) engine.pcmEvidenceByStream.clear();
  const evidence = createStreamingPcmEvidence(roleState);
  if (roleState) {
    engine.pcmEvidenceByStream.set(roleState.streamId, evidence);
    while (engine.pcmEvidenceByStream.size > 2) {
      engine.pcmEvidenceByStream.delete(engine.pcmEvidenceByStream.keys().next().value);
    }
  }
  engine.diagnostics.pcmEvidence = evidence;
  resetStreamingRenderedPcmEvidence(roleState, { clearAll });
  return evidence;
}

function recordStreamingPcmEvidence(roleState, frameCount, pcm) {
  const engine = streamingEngineState();
  engine.pcmEvidenceByStream ??= new Map();
  let evidence = engine.pcmEvidenceByStream.get(roleState.streamId);
  if (!evidence || evidence.generation !== roleState.generation) {
    evidence = createStreamingPcmEvidence(roleState);
    engine.pcmEvidenceByStream.set(roleState.streamId, evidence);
  }
  evidence.frames += frameCount;
  for (const sample of pcm) {
    if (!Number.isFinite(sample)) continue;
    evidence.finiteSamples += 1;
    const magnitude = Math.abs(sample);
    if (magnitude > 0) evidence.nonZeroSamples += 1;
    evidence.peakSample = Math.max(evidence.peakSample, magnitude);
    if (evidence.samples.length < 32) evidence.samples.push(sample);
  }
  if (roleState.role === 'current') engine.diagnostics.pcmEvidence = evidence;
}

function promoteStreamingPcmEvidence(roleState) {
  const engine = streamingEngineState();
  const evidence = engine.pcmEvidenceByStream?.get(roleState.streamId)
    || createStreamingPcmEvidence(roleState);
  engine.diagnostics.pcmEvidence = evidence;
  const renderedEvidence = engine.renderedPcmEvidenceByStream?.get(roleState.streamId)
    || createStreamingPcmEvidence(roleState);
  engine.diagnostics.renderedPcmEvidence = renderedEvidence;
  engine.audibleStreamId = roleState.streamId;
}

function cancelStreamingWaveformGeneration(generation) {
  if (typeof cancelWaveformPeakLoads !== 'function') return;
  try {
    cancelWaveformPeakLoads(generation);
  } catch (error) {
    console.warn('[AlbumHaven][Waveform] Optional peak cancellation failed.', error);
  }
}

function streamingRolePlayableFrames(roleState) {
  const provisionalTotalFrames = Number(roleState?.provisionalTotalFrames);
  if (!Number.isInteger(provisionalTotalFrames) || provisionalTotalFrames < 0) return null;
  const timelineStartFrame = Number.isInteger(roleState.timelineStartFrame)
    ? roleState.timelineStartFrame
    : Number(roleState.startFrame) || 0;
  return Math.max(0, provisionalTotalFrames - timelineStartFrame);
}

function streamingAbsoluteTimelineFrame(roleState, relativeFrame) {
  const initialStartFrame = roleState?.role === 'current'
      && !roleState.seekTarget
      && !roleState.continuityOptions
    ? Math.max(0, Number(roleState.startFrame) || 0)
    : 0;
  return initialStartFrame + Math.max(0, Number(relativeFrame) || 0);
}

function maybeNotifyStreamingWaveformReady({ includeCommittedFrames = false } = {}) {
  const engine = streamingEngineState();
  const current = engine.roles.current;
  const continuity = engine.roles.continuity;
  if (!current) return;
  const currentCapacityFrames = streamingRoleCapacityFrames(current);
  const currentPlayableFrames = streamingRolePlayableFrames(current);
  const currentTargetFrames = currentPlayableFrames === null
    ? Math.min(currentCapacityFrames, streamingFrames(STREAMING_WAVEFORM_READY_SECONDS))
    : Math.min(currentCapacityFrames, streamingFrames(STREAMING_WAVEFORM_READY_SECONDS), currentPlayableFrames);
  if (typeof handleStreamingPlaybackWaveformReady !== 'function') return;
  const currentCommittedFrames = engine.diagnostics.bufferedFrames.current
    + (includeCommittedFrames ? engine.diagnostics.inFlightFrames.current : 0);
  const continuityCommittedFrames = engine.diagnostics.bufferedFrames.continuity
    + (includeCommittedFrames ? engine.diagnostics.inFlightFrames.continuity : 0);
  const renderedCurrentFrames = Math.max(
    0,
    (Number(engine.snapshot.renderedFrame) || 0) - (Number(current.renderedFrameBase) || 0),
  );
  const currentReady = currentCommittedFrames + renderedCurrentFrames >= currentTargetFrames;
  const continuityPlayableFrames = streamingRolePlayableFrames(continuity);
  const continuityCapacityFrames = continuity
    ? streamingRoleCapacityFrames(continuity)
    : streamingFrames(1);
  const continuityTargetFrames = continuityPlayableFrames === null
    ? Math.min(streamingFrames(1), continuityCapacityFrames)
    : Math.min(streamingFrames(1), continuityCapacityFrames, continuityPlayableFrames);
  const continuityReady = !continuity
    || continuityCommittedFrames >= continuityTargetFrames;
  if (!currentReady || !continuityReady) return;
  const identity = `${engine.generation}:${current.streamId}:${continuity?.streamId || ''}`;
  if (engine.waveformReadyIdentity === identity) return;
  engine.waveformReadyIdentity = identity;
  try {
    const result = handleStreamingPlaybackWaveformReady({
      generation: engine.generation,
      currentPath: String(current.track?.path || ''),
      continuityPath: String(continuity?.track?.path || ''),
    });
    if (result && typeof result.then === 'function') {
      void result.catch((error) => console.warn('[AlbumHaven][Waveform] Optional peak load failed.', error));
    }
  } catch (error) {
    console.warn('[AlbumHaven][Waveform] Optional peak load failed.', error);
  }
}

function setStreamingError(source, event) {
  const engine = streamingEngineState();
  const detail = event?.error?.message || event?.message || `${source} failed`;
  engine.mode = 'error';
  engine.diagnostics.lastError = { source, message: String(detail) };
}

function failBrowserStreaming(source, event, reason) {
  setStreamingError(source, event);
  const cleanup = beginStreamingCleanup(reason, { preserveError: true });
  void cleanup.catch((error) => console.error('Streaming cleanup failed', error));
}

function refreshPlayerAfterStreamingTransportChange() {
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
}

// Stops the engine after its transport was lost, keeping the error for the player.
async function stopStreamingForLostTransport(message, { socketAlreadyClosed = false } = {}) {
  const engine = streamingEngineState();
  setStreamingError('socket', { message });
  try {
    await beginStreamingCleanup('socket-closed', { preserveError: true, socketAlreadyClosed });
    return null;
  } catch (error) {
    engine.diagnostics.lastCleanupError = {
      name: error?.name || 'Error',
      message: error?.message || String(error),
    };
    return error;
  }
}

// Keeps the place a lost transport stopped at: the next play starts there.
function holdStreamingTransportRecovery(recovery) {
  const engine = streamingEngineState();
  engine.pendingTransportRecovery = recovery;
  Object.assign(engine.snapshot, {
    currentTime: recovery.startSeconds,
    duration: Number(recovery.track?.durationSeconds) || 0,
    paused: true,
    ended: false,
    src: String(recovery.track?.src || ''),
    readyState: 0,
  });
}

async function recoverUnexpectedStreamingSocketClose(socket, event) {
  const engine = streamingEngineState();
  if (engine.socket !== socket) return;
  if (engine.detached) {
    loseStreamingReconnectSocket(event?.code);
    return;
  }
  if (detachStreamingTransport(event?.code)) return;
  if (detachAtStreamingPlace(event?.code)) return;
  // Refused, failed, or past the song's end: playback stops, and the next Play starts again at the
  // place it stopped.
  const current = engine.roles.current;
  const startRequestId = engine.startRequestId;
  const recovery = current ? {
    track: current.track,
    startSeconds: Math.max(0, Number(engine.snapshot.currentTime) || 0),
  } : engine.pendingTransportRecovery;
  const detail = [event?.code, event?.reason]
    .filter((value) => value !== undefined && value !== '')
    .join(' ');
  await stopStreamingForLostTransport(detail || 'Playback socket closed unexpectedly', { socketAlreadyClosed: true });
  if (recovery && engine.startRequestId === startRequestId) {
    holdStreamingTransportRecovery(recovery);
    engine.mode = 'error';
  }
  refreshPlayerAfterStreamingTransportChange();
}

// ---- Network switches (NativePcmEngine.detach / resume) ----
// A lost socket is not the end of playback: the audio already here keeps playing while the next
// socket connects. `engine.detached` holds that state:
// - 'offline': all of the current song is here; the next socket only prepares what follows it.
// - 'splice': the current stream was cut at `spliceFrame`, a frame its received bytes decode
//   whole; a stream of the same track from that frame joins it gaplessly on the next socket.
// - 'reopen': an offline seek past the received audio restarted the track there; its open waits
//   for the next socket.

function streamingTransportState(engine) {
  if (!engine.detached) return 'connected';
  return { offline: 'detached-offline', splice: 'detached-splice', reopen: 'detached-seek' }[engine.detached.kind];
}

// The track frame up to which a role's audio left its decoder.
function streamingDecodedThroughFrame(encoded) {
  const { wire } = encoded;
  return wire.streamStart + wire.initialTotal - encoded.remainingFrames;
}

// Ends a role's audio at track frame `frame`, as the server's end of stream would; decoded audio
// past it that the worklet has not taken yet is dropped.
function endStreamingEncodedRoleAt(roleState, frame) {
  const encoded = roleState.encoded;
  let excessFrames = streamingDecodedThroughFrame(encoded) - frame;
  encoded.remainingFrames = Math.max(0, -excessFrames);
  encoded.decodedFrames -= Math.max(0, excessFrames);
  while (excessFrames > 0) {
    const tail = encoded.decodedPcm.at(-1);
    const tailFrames = tail.length / 2;
    if (tailFrames <= excessFrames) encoded.decodedPcm.pop();
    else encoded.decodedPcm[encoded.decodedPcm.length - 1] = tail.subarray(0, (tailFrames - excessFrames) * 2);
    excessFrames -= tailFrames;
  }
  encoded.eos = {
    type: 'eos',
    generation: roleState.generation,
    streamId: roleState.streamId,
    role: roleState.role,
    emittedFrames: 0,
    authoritativeTotalFrames: frame,
  };
  roleState.spliceFrame = frame;
  void pumpStreamingEncodedRole(roleState);
}

// The socket closed under a playing stream. Returns false when nothing can play on, and the
// engine restarts from the heard position as before.
function detachStreamingTransport(code) {
  const engine = streamingEngineState();
  const current = engine.roles.current;
  const encoded = current?.encoded;
  const wire = encoded?.wire;
  // A start on its way replaces this song: its received audio is not kept for a splice, which the
  // next socket would reopen before the pressed song (hosted FTC-PLAYBACK-OFFLINE-002).
  if (!wire || engine.pendingStart || STREAMING_REFUSED_CLOSE_CODES.has(code) || engine.mode === 'error'
      || engine.snapshot.ended || engine.pendingSeek
      || engine.pendingBufferedSeek || engine.loopContinuity || current.spliceFrame !== undefined) return false;
  const whole = Boolean(wire.serverless || wire.eos);
  const spliceFrame = whole ? null : wire.table && wholeThroughStreamingSeekTable(wire.table, {
    initialSkip: wire.initialSkip,
    initialTotal: wire.initialTotal,
    streamStart: wire.streamStart,
    receivedBytes: wire.receivedBytes,
  });
  const deliveredThrough = streamingDecodedThroughFrame(encoded) - encoded.decodedFrames;
  if (!whole && !(spliceFrame > deliveredThrough)) return false;

  wire.lost = true;
  forgetLostStreamingSocket();
  const heldSeekSeconds = engine.pendingPromotion?.requestedSeekSeconds;
  engine.pendingPromotion = null;
  engine.detached = {
    kind: whole ? 'offline' : 'splice',
    spliceFrame,
    failures: 0,
    timer: 0,
    // A paused player keeps what it received too, and tries the network again once played.
    paused: Boolean(engine.snapshot.paused),
  };
  // A successor still streaming died with the socket; it is prepared again on the next one. A
  // splice needs the successor's place, so there it always waits.
  const continuity = engine.roles.continuity;
  const continuityHere = continuity?.cachedTrack || continuity?.encoded?.wire.serverless
    || continuity?.encoded?.wire.eos;
  // A switch of the song's step not yet cut is given up: the next song it set aside is still pending.
  const switching = Boolean(continuity?.continuityOptions?.qualitySwitch);
  if (engine.qualitySwitch) releaseStreamingQualitySwitchHold(engine);
  if (continuity && (switching || !whole || !continuityHere)) {
    closeStreamingContinuityRole('socket-lost');
    if (!switching) {
      engine.pendingContinuityTrack = continuity.track;
      engine.pendingContinuityOptions = continuity.continuityOptions;
    }
  } else if (continuity) {
    continuity.local = true;
  }
  if (!whole) {
    endStreamingEncodedRoleAt(current, spliceFrame);
    engine.diagnostics.lastSpliceFrame = spliceFrame;
    // The cut stream's end waits for the rest of the track, whose timeline goes on from there.
    engine.node.port.postMessage({
      type: 'expect-continuity', generation: engine.generation, active: true, timelineStartFrame: spliceFrame,
    });
  } else if (engine.pendingContinuityTrack) {
    // The song's end waits for its successor instead of ending the queue.
    engine.node.port.postMessage({ type: 'expect-continuity', generation: engine.generation, active: true });
  }
  engine.diagnostics.transportDetaches = (Number(engine.diagnostics.transportDetaches) || 0) + 1;
  if (!engine.detached.paused) connectStreamingSocket();
  if (Number.isFinite(heldSeekSeconds)) void seekStreamingPlayback(heldSeekSeconds);
  publishStreamingDiagnostics();
  return true;
}

// Nothing may name the lost socket's streams on the next one.
function forgetLostStreamingSocket() {
  const engine = streamingEngineState();
  engine.lostStreamIds ??= new Set();
  for (const roleState of [engine.roles.current, engine.roles.continuity]) {
    if (!roleState) continue;
    engine.lostStreamIds.add(roleState.streamId);
    if (roleState.encoded?.wire.streamId) engine.lostStreamIds.add(roleState.encoded.wire.streamId);
  }
  engine.socket = null;
  engine.pendingControls = [];
}

// The socket was lost under a stream whose received audio cannot play on: a seek or a song start
// still waiting for the server, or audio with no seek table to splice at. The head stays at the
// place (a seek's or start's target) and waits there, silent, in the state the listener chose, and
// the song opens there on the next socket, however long the server takes to answer again, as an
// offline seek past the received audio does. The head never resets to the start, and the song goes
// on when the network is back. Stopping, with one retry while the network was still gone, lost the
// place and the play.
function detachAtStreamingPlace(code) {
  const engine = streamingEngineState();
  const seek = engine.pendingSeek;
  const track = (seek?.kind === 'replacement' ? engine.roles.continuity?.track : null) || engine.roles.current?.track;
  if (!track || STREAMING_REFUSED_CLOSE_CODES.has(code) || engine.mode === 'error' || engine.snapshot.ended) return false;
  const startSeconds = seek
    ? seek.startFrame / engine.sampleRate
    : Math.max(0, Number(engine.snapshot.currentTime) || 0);
  // A start on its way to playing is playing, though its snapshot says paused until it plays.
  const starting = engine.mode === 'starting' && engine.roles.current?.autoplay === true;
  // Another song's prepared start is restarted on the next socket; its press settles with that.
  const press = seek?.kind === 'replacement' && !seek.supersededByPress
    ? { resolve: seek.resolve, reject: seek.reject }
    : null;
  if (press) Object.assign(seek, { resolve: null, reject: null });
  // A start still on its way opens its song on the next socket itself: restarting the old song here
  // would supersede it (hosted FTC-PLAYBACK-OFFLINE-002).
  const inFlight = !press && engine.pendingStart;
  forgetLostStreamingSocket();
  giveUpStreamingCutoverToPress();
  engine.pendingPromotion = null;
  engine.detached = {
    kind: 'reopen',
    spliceFrame: null,
    failures: 0,
    timer: 0,
    paused: inFlight ? !inFlight.autoplay : Boolean(engine.snapshot.paused) && !starting,
  };
  engine.diagnostics.transportDetaches = (Number(engine.diagnostics.transportDetaches) || 0) + 1;
  // Connected first: the restart then asks this socket instead of opening one of its own.
  if (!engine.detached.paused) connectStreamingSocket();
  if (inFlight) {
    publishStreamingDiagnostics();
    return true;
  }
  const restart = jumpWhileDetached(track, startSeconds, `connection lost (${code ?? 'no code'})`);
  if (press) void restart.then(press.resolve, press.reject);
  publishStreamingDiagnostics();
  return true;
}

function stopStreamingReconnectTimers(detached) {
  window.clearTimeout(detached.timer);
  detached.timer = 0;
}

function endStreamingDetach({ resumed = false } = {}) {
  const engine = streamingEngineState();
  const detached = engine.detached;
  if (!detached) return;
  stopStreamingReconnectTimers(detached);
  engine.detached = null;
  if (resumed) engine.diagnostics.transportResumes = (Number(engine.diagnostics.transportResumes) || 0) + 1;
  publishStreamingDiagnostics();
}

function reconnectStreamingTransport() {
  const engine = streamingEngineState();
  const detached = engine.detached;
  if (!detached || detached.paused || engine.socket) return;
  window.clearTimeout(detached.timer);
  detached.timer = 0;
  connectStreamingSocket();
}

function scheduleStreamingReconnect() {
  const engine = streamingEngineState();
  const detached = engine.detached;
  if (!detached || detached.paused || engine.socket || detached.timer) return;
  const delays = STREAMING_RECONNECT_DELAYS_MS;
  const delay = delays[Math.min(detached.failures, delays.length) - 1];
  const timer = window.setTimeout(async () => {
    const down = await streamingServerIsDown();
    if (detached.timer !== timer || engine.detached !== detached) return;
    detached.timer = 0;
    if (down) scheduleStreamingReconnect();
    else reconnectStreamingTransport();
  }, delay);
  detached.timer = timer;
}

// Whether a retry would only fail again: the browser is offline, or the server's tunnel answers
// without it (502/530). Such a retry is skipped, not tried. Chromium delays every socket a page
// opens by 1-5 s once most of its recent handshakes failed (a failed or given-up handshake counts
// for two minutes), so a tunnel's minute of 530 handshakes made the sockets after it wait longer
// than their 4 s deadline, and one press played nothing for 8 s after the server answered. A
// question over HTTP is not delayed. A question nothing answers is no reason to skip: a frozen or
// overloaded network still gets its attempt.
async function streamingServerIsDown() {
  if (window.navigator?.onLine === false) return true;
  if (typeof fetch !== 'function') return false;
  const response = await askStreamingServer();
  return response?.status >= 500;
}

// A socket opened while detached closed again.
function loseStreamingReconnectSocket(code) {
  const engine = streamingEngineState();
  const detached = engine.detached;
  engine.socket = null;
  if (STREAMING_REFUSED_CLOSE_CODES.has(code)) {
    void failDetachedStreamingTransport();
    return;
  }
  // An offline seek's open waits for the next socket; anything else queued named this one.
  if (detached.kind !== 'reopen') engine.pendingControls = [];
  const continuity = engine.roles.continuity;
  if (continuity && !continuity.local) {
    engine.lostStreamIds.add(continuity.streamId);
    // The splice stream died with this socket; the cut stream still waits for its successor.
    closeStreamingContinuityRole('socket-lost', { releaseWorklet: false });
    engine.node.port.postMessage({
      type: 'drop-continuity', generation: continuity.generation, streamId: continuity.streamId,
    });
  }
  // A socket that opened and dropped again is a new loss: the next one is tried at once.
  if (detached.connected) {
    detached.connected = false;
    reconnectStreamingTransport();
    return;
  }
  detached.failures += 1;
  scheduleStreamingReconnect();
}

// The next socket is open.
function resumeStreamingTransport() {
  const engine = streamingEngineState();
  const detached = engine.detached;
  if (!detached) return;
  detached.failures = 0;
  detached.connected = true;
  // The server answers again: a claim waiting out its retry asks now, not on its timer.
  if (typeof retryUnansweredPlaybackClaimNow === 'function') retryUnansweredPlaybackClaimNow();
  if (detached.kind === 'splice') {
    maybeOpenStreamingSplice();
    return;
  }
  endStreamingDetach({ resumed: true });
  maybeSchedulePendingStreamingContinuity();
}

// Opens the rest of a cut track from its splice frame once the role it needs is free.
function maybeOpenStreamingSplice() {
  const engine = streamingEngineState();
  const detached = engine.detached;
  const current = engine.roles.current;
  if (detached?.kind !== 'splice' || !current || engine.roles.continuity || engine.pendingSeek
      || engine.pendingPromotion || engine.socket?.readyState !== WebSocket.OPEN) return false;
  const startSeconds = detached.spliceFrame / engine.sampleRate;
  const splice = openStreamingRole('continuity', current.track, detached.spliceFrame, {
    kind: 'splice', startSeconds, endSeconds: startSeconds,
  });
  if (!splice) return false;
  splice.measuredListenSession = current.measuredListenSession;
  return true;
}

// The worklet plays the splice stream from the cut stream's last frame on: the same song goes on.
function joinStreamingSplice(current, continuity, message) {
  const engine = streamingEngineState();
  continuity.boundaryNotified = true;
  if (continuity.continuityOptions.qualitySwitch) finishStreamingQualitySwitch(continuity);
  takeOverStreamingCurrentRole(current, continuity, Number(message.renderedFrame) || 0);
  engine.diagnostics.boundaryCapture = message.capture || null;
  Object.assign(engine.snapshot, {
    currentTime: message.timelineFrame / engine.sampleRate,
    renderedFrame: message.timelineFrame,
    ended: false,
  });
  refreshStreamingActiveRoles();
  engine.pendingPromotion = { generation: message.generation, streamId: continuity.streamId };
  promoteStreamingContinuityStream(continuity, current, message.generation);
  endStreamingDetach({ resumed: true });
}

// The received audio ran out while the network is still gone: the player waits silently where it
// is, however long, and plays on from there once the next socket opens.
function waitForStreamingTransport() {
  const engine = streamingEngineState();
  const detached = engine.detached;
  if (!detached || detached.paused) return;
  engine.mode = 'buffering';
  publishStreamingDiagnostics();
}

async function failDetachedStreamingTransport() {
  const engine = streamingEngineState();
  const track = engine.roles.current?.track;
  const startSeconds = Math.max(0, Number(engine.snapshot.currentTime) || 0);
  endStreamingDetach();
  await stopStreamingForLostTransport('Playback connection lost');
  if (!track) return;
  holdStreamingTransportRecovery({ track, startSeconds });
  engine.mode = 'error';
  refreshPlayerAfterStreamingTransportChange();
}

function pauseStreamingReconnect() {
  const detached = streamingEngineState().detached;
  if (!detached) return;
  detached.paused = true;
  stopStreamingReconnectTimers(detached);
}

// A press, ignored or not, is a fresh reason to try: an attempt begun before it may hang on the
// network that went (a song pressed after a 10 s outage played 8.4 s later).
function retryStreamingConnection() {
  const engine = streamingEngineState();
  if (!engine.detached || engine.socket?.readyState === WebSocket.OPEN) return;
  if (streamingSocketConnecting(engine.socket)) abandonStreamingConnectingSocket(engine.socket);
  resumeStreamingReconnect();
  reconnectStreamingTransport();
}

function resumeStreamingReconnect() {
  const detached = streamingEngineState().detached;
  if (!detached?.paused) return;
  detached.paused = false;
  reconnectStreamingTransport();
}

// While detached, a seek inside the audio here plays at once; past it, the track restarts there
// and its open waits for the next socket (jump, and wait at the target). A
// paused player stays paused there.
function seekStreamingAudioHere(detached, startFrame) {
  return detached.kind !== 'reopen'
    && (detached.spliceFrame === null || startFrame < detached.spliceFrame);
}

// A click shows its place at once and the first click moves the head there, CPU at 100% included.
// The restart that opens the song at the place can
// take a while on a loaded machine, so the head shows the place and the old audio stops at once,
// and the old audio's last reports do not move the head until the restart replaces it. A song still
// waiting to reopen has no old audio: it opens at the place, and its reports move the head.
function jumpWhileDetached(track, startSeconds, restartReason = 'jump without a connection') {
  const engine = streamingEngineState();
  const detached = engine.detached;
  stopStreamingReconnectTimers(detached);
  detached.kind = 'reopen';
  detached.spliceFrame = null;
  engine.node?.port.postMessage({ type: 'pause', generation: engine.generation });
  const startFrame = streamingFrames(startSeconds);
  Object.assign(engine.snapshot, { currentTime: startSeconds, requestedStartFrame: startFrame });
  engine.headHeldGeneration = retargetWaitingStreamingReopen(startFrame) ? null : engine.generation;
  waitForStreamingTransport();
  refreshPlayerAfterStreamingTransportChange();
  return startStreamingTrack(track, { startSeconds, autoplay: !detached.paused, keepDetached: true, restartReason });
}

// The song still waiting to reopen, its open not yet sent, opens at the new place. The restart
// that replaces it can wait a long time (for the server's answer about the song, or the decoders),
// and Play may come first: the song then opened at the old place (hosted FTC-PLAYBACK-OFFLINE-001).
function retargetWaitingStreamingReopen(startFrame) {
  const engine = streamingEngineState();
  const current = engine.roles.current;
  const open = current && engine.pendingControls?.find(
    (message) => message.type === 'open' && message.streamId === current.streamId,
  );
  if (!open) return false;
  open.startFrame = startFrame;
  current.startFrame = startFrame;
  engine.snapshot.timelineStartFrame = startFrame;
  return true;
}

/** The head was put at a place the old audio no longer reports: its reports do not move it. */
function streamingHeadHeld() {
  const engine = streamingEngineState();
  return engine.headHeldGeneration === engine.generation;
}

function streamingSocketConnecting(socket) {
  return socket?.readyState === (Number.isInteger(WebSocket.CONNECTING) ? WebSocket.CONNECTING : 0);
}

// Closes a socket presumed dead and handles it as lost now, instead of waiting for its close.
function giveUpStreamingSocket(socket, reason) {
  streamingEngineState().expectedSocketClose = socket;
  socket.close();
  void recoverUnexpectedStreamingSocketClose(socket, { code: 1006, reason });
}

// Gives up a reconnect attempt that has not opened: it counts as a lost reconnect.
function abandonStreamingConnectingSocket(socket, { timedOut = false } = {}) {
  const engine = streamingEngineState();
  if (!engine.detached || engine.socket !== socket || !streamingSocketConnecting(socket)) return;
  if (timedOut) engine.detached.abandonedConnects = (Number(engine.detached.abandonedConnects) || 0) + 1;
  giveUpStreamingSocket(socket, 'connect timeout');
}

// After a network change, a socket that has heard nothing for a moment is presumed lost: it is
// replaced rather than waited on until TCP gives up. Only Chromium reports a connection change;
// elsewhere the socket's own silence finds it.
function handleStreamingNetworkChange() {
  const engine = streamingEngineState();
  if (engine.detached) {
    // An attempt begun on the previous network is replaced by one on this network.
    abandonStreamingConnectingSocket(engine.socket);
    reconnectStreamingTransport();
    return;
  }
  const socket = engine.socket;
  if (socket?.readyState === WebSocket.OPEN
      && performance.now() - socket.lastHeardMs > STREAMING_SEEK_ANSWER_MS) replaceSilentStreamingSocket(socket);
}

// A laptop that keeps another network interface (a VPN or
// a virtual adapter) never reports `offline` when its Wi-Fi goes, and its socket stays open but
// silent. A socket that hears nothing, not even the server's heartbeat, is gone: it is replaced at
// once instead of waited on until the keepalive, so the received audio plays on, a seek past it
// waits silently at its target, and the next socket is tried at once. A seek past the received
// audio finds it sooner. Checked as audio renders and every half second.
function checkStreamingSocketLiveness({ readLate = false } = {}) {
  const engine = streamingEngineState();
  const socket = engine.socket;
  if (engine.detached || socket?.readyState !== WebSocket.OPEN) return;
  const silentMs = performance.now() - socket.lastHeardMs;
  const seek = engine.pendingSeek;
  const seekRole = seek && engine.roles.continuity?.streamId === seek.streamId ? engine.roles.continuity : null;
  // A switch is no seek past the received audio: the old song plays on while its open is answered.
  const seekWaits = Boolean(seekRole && seek.kind !== 'replacement'
    && !seekRole.local && !seekRole.metadataAccepted);
  if (silentMs <= (seekWaits ? STREAMING_SEEK_ANSWER_MS : STREAMING_SILENT_SOCKET_MS)) {
    engine.socketReadDeadline = null;
    return;
  }
  // A late page gets a moment to read its socket; until then neither the late message nor the backlog
  // of audio messages after it decides. The next check after that moment, an audio position or the
  // half-second interval, decides as on any page.
  if (seekWaits && readLate && engine.socketReadDeadline?.socket !== socket) {
    engine.socketReadDeadline = { socket, atMs: performance.now() + STREAMING_LATE_PAGE_READ_MS };
  }
  const deadline = engine.socketReadDeadline;
  if (seekWaits && deadline?.socket === socket && performance.now() < deadline.atMs) return;
  engine.socketReadDeadline = null;
  // Not even the heartbeat for 5 s: the socket is replaced, and the server is checked. Only health
  // checks that fail to connect or get no answer make it Server unavailable; a server too busy to
  // send its heartbeat but answering is not.
  if (!seekWaits && typeof confirmServerUnreachable === 'function') void confirmServerUnreachable();
  replaceSilentStreamingSocket(socket);
}

// How far the page is behind the audio thread whose message it reads.
function streamingPageReadsLate(message) {
  const behindSeconds = Number(streamingEngineState().context?.currentTime) - Number(message.contextTime);
  return behindSeconds * 1000 > STREAMING_HEARTBEAT_MS;
}

// Audio from a silent socket detaches as from any lost socket; with none, or with only a song's
// rate still asked of it, a new socket simply takes over and the question goes again on it. An
// open still unanswered (a seek past the received audio, a start) does not go again by itself, so
// the socket is then given up as lost and the seek or start restarts at its place.
function replaceSilentStreamingSocket(socket) {
  const engine = streamingEngineState();
  const openWaits = [engine.roles.current, engine.roles.continuity]
    .some((roleState) => roleState && !roleState.local && !roleState.metadataAccepted);
  if (engine.roles.current && (openWaits || !engine.sampleRateProbes?.size)) {
    giveUpStreamingSocket(socket, 'socket silent');
    return;
  }
  forgetLostStreamingSocket();
  engine.expectedSocketClose = socket;
  socket.close();
  connectStreamingSocket();
}

function watchStreamingSocketLiveness(socket) {
  let checkedAtMs = performance.now();
  const timer = setInterval(() => {
    if (streamingEngineState().socket !== socket || socket.readyState !== WebSocket.OPEN) {
      clearInterval(timer);
      return;
    }
    reportLongWaitingStreamingPress();
    // A check that ran late found a page too busy to have read what arrived: it decides nothing.
    const now = performance.now();
    const sinceLastMs = now - checkedAtMs;
    const late = sinceLastMs > 2 * STREAMING_LIVENESS_CHECK_MS;
    checkedAtMs = now;
    if (!late) {
      checkStreamingSocketLiveness({ readLate: sinceLastMs > STREAMING_LIVENESS_CHECK_MS + STREAMING_HEARTBEAT_MS });
    }
  }, STREAMING_LIVENESS_CHECK_MS);
}

// Offline, the open socket can deliver nothing, but with Wi-Fi off it may stay open and silent
// until the keepalive gives up on it. It is given up at once, so the received audio plays on and a
// seek past it waits silently at its target until the network is back.
function handleStreamingOffline() {
  const socket = streamingEngineState().socket;
  if (socket?.readyState === WebSocket.OPEN) giveUpStreamingSocket(socket, 'offline');
}

function watchStreamingNetwork() {
  const engine = streamingEngineState();
  if (engine.networkWatched) return;
  engine.networkWatched = true;
  window.addEventListener?.('offline', handleStreamingOffline);
  window.addEventListener?.('online', handleStreamingNetworkChange);
  window.navigator?.connection?.addEventListener?.('change', handleStreamingNetworkChange);
}

function observeStreamingFacadeCallback(result, source) {
  if (!result || typeof result.then !== 'function') return;
  void result.catch((error) => {
    if (error?.cancelledPress) return;
    failStreamingEngine('facade', error, source);
  });
}

function normalizeStreamingContinuityOptions(options = {}) {
  const kind = ['queued-next', 'short-loop', 'long-loop', 'whole-track-repeat', 'seek']
    .includes(options.kind) ? options.kind : 'queued-next';
  const startSeconds = Math.max(0, Number(options.startSeconds) || 0);
  const endSeconds = Math.max(startSeconds, Number(options.endSeconds) || 0);
  if (kind !== 'queued-next') return { kind, startSeconds, endSeconds };
  return {
    kind, startSeconds, endSeconds, consecutiveAlbumBoundary: options.consecutiveAlbumBoundary === true,
  };
}

function streamingContinuityIdentity(track, options) {
  return [String(track?.path || ''), options.kind, options.startSeconds, options.endSeconds].join(':');
}

function deferStreamingContinuity(track, options, generation, currentStreamId) {
  Promise.resolve().then(() => {
    const engine = streamingEngineState();
    if (engine.generation !== generation
        || engine.roles.current?.streamId !== currentStreamId
        || engine.pendingContinuityTrack !== track
        || engine.pendingContinuityOptions !== options) return;
    engine.pendingContinuityTrack = null;
    engine.pendingContinuityOptions = null;
    return scheduleStreamingContinuity(track, options);
  });
}

function protectedQueuedContinuityReady(engine, current, options) {
  if (options?.kind !== 'queued-next') return true;
  const currentAudible = current?.firstFrameNotified === true
    || (current?.seekTarget !== true && current?.boundaryNotified === true);
  return (current?.replacementPromotion !== true || !engine.pendingPromotion)
    && currentAudible
    && !engine.snapshot.paused
    && !engine.roles.continuity
    && (current.eosReceived === true
      || engine.diagnostics.bufferedFrames.current >= streamingFrames(1));
}

function maybeSchedulePendingStreamingContinuity() {
  const engine = streamingEngineState();
  if (engine.detached) return maybeOpenStreamingSplice();
  const current = engine.roles.current;
  const track = engine.pendingContinuityTrack;
  if (!current || !track || engine.pendingPromotion
      || engine.pendingSeek || engine.roles.continuity) return false;
  const options = engine.pendingContinuityOptions
    || normalizeStreamingContinuityOptions();
  if (!protectedQueuedContinuityReady(engine, current, options)) return false;
  deferStreamingContinuity(track, options, engine.generation, current.streamId);
  return true;
}

function closeStreamingContinuityRole(reason, { releaseWorklet = true } = {}) {
  const engine = streamingEngineState();
  const continuity = engine.roles.continuity;
  if (!continuity) return true;
  if (!closeStreamingRoleStream(continuity, reason)) return false;
  const options = continuity.continuityOptions;
  if (releaseWorklet && engine.node) {
    // A cut-over not made yet gives up its frames and its reservation, as a successor does.
    if (['queued-next', 'splice', 'seek'].includes(options?.kind)) {
      engine.node.port.postMessage({
        type: 'drop-continuity',
        generation: continuity.generation,
        streamId: continuity.streamId,
      });
    }
    if (options?.kind === 'queued-next' || options?.kind === 'splice') {
      engine.node.port.postMessage({
        type: 'expect-continuity',
        generation: continuity.generation,
        active: false,
      });
    } else {
      engine.node.port.postMessage({
        type: 'set-loop',
        generation: continuity.generation,
        active: false,
        kind: options.kind,
        startFrame: streamingFrames(options.startSeconds),
        endFrame: streamingFrames(options.endSeconds),
        retainedStreamId: continuity.streamId,
      });
    }
  }
  engine.roles.continuity = null;
  engine.pcmEvidenceByStream?.delete(continuity.streamId);
  engine.renderedPcmEvidenceByStream?.delete(continuity.streamId);
  engine.diagnostics.bufferedFrames.continuity = 0;
  engine.diagnostics.inFlightFrames.continuity = 0;
  engine.deferredCreditFrames ??= { current: 0, continuity: 0 };
  engine.deferredCreditFrames.continuity = 0;
  refreshStreamingActiveRoles();
  return true;
}

// Which client this socket plays for, so Play here elsewhere can ask it, and that it answers a yield
// (`yields=1`: paused, whether nothing of it sounds), as parameters after the socket's own. Never an
// engine's with its own claim: in the app that client's socket is the native player's, and only it
// can answer.
function streamingSocketClientQuery() {
  if (typeof currentPlaybackEngine === 'function' && currentPlaybackEngine().holdsOwnClaim) return '';
  const clientId = typeof getPlaybackOwnershipTabId === 'function' ? getPlaybackOwnershipTabId() : '';
  return clientId ? `&client_id=${encodeURIComponent(clientId)}&yields=1` : '';
}

// What sounds: the current role, which stays the old song until a switch cuts over. Its place is the
// seek's target once seeked, and the start's place before any audio.
function getSoundingStreamingPlayback() {
  const engine = streamingEngineState();
  // A switch closed the song heard before the pressed one sounded: that song, at its place, is still what was heard.
  if (engine.lastHeard) return engine.lastHeard;
  const track = engine.roles.current?.track;
  if (!track) return null;
  return {
    track,
    seconds: Math.max(0, Number(engine.snapshot.currentTime) || 0),
    durationSeconds: Number(engine.snapshot.duration) || Number(track.durationSeconds) || 0,
  };
}

// Play here elsewhere may start only after this tab is silent, so two tabs never play at the same
// time. Resolves once nothing more is rendered, to a function that resolves once what was
// rendered has left the output, true if it is still silent then. Null when the audio thread never said so.
async function silenceStreamingPlaybackForHandover() {
  const engine = streamingEngineState();
  // A start or resume on its way may not sound after this.
  engine.startRequestId = (Number(engine.startRequestId) || 0) + 1;
  const { context, node } = engine;
  if (!node || context?.state !== 'running') return async () => engine.snapshot.paused !== false;
  if (!engine.pendingSilence) {
    const pending = {};
    pending.promise = new Promise((resolve) => {
      const timer = setTimeout(() => pending.settle(false), STREAMING_SILENCE_ACK_MS);
      pending.settle = (silent) => {
        clearTimeout(timer);
        engine.pendingSilence = null;
        resolve(silent);
      };
    });
    engine.pendingSilence = pending;
    node.port.postMessage({ type: 'silence' });
  }
  if (!await engine.pendingSilence.promise) return null;
  // Counted from now, while the context still runs: a pause waits for it before it suspends, as suspending
  // cuts off what the output still holds, the fade among it, and would end this wait before it was heard.
  const playedOut = waitOutStreamingOutputLatency(context);
  engine.outputDrain = playedOut;
  void playedOut.finally(() => { if (engine.outputDrain === playedOut) engine.outputDrain = null; });
  return async () => {
    await playedOut;
    return engine.snapshot.paused !== false;
  };
}

// Tells the audio thread how long it may sound: not at all without a grant (a stream still loads), and
// never past the time allowed without the server.
function syncStreamingSoundPermission(node = streamingEngineState().node) {
  if (!node || typeof playbackSoundPermission !== 'function') return;
  node.port.postMessage({ type: 'may-sound', ...playbackSoundPermission() });
}

// What was rendered is heard only after the output's latency: "I am silent" waits that long. The audio
// thread counts that many more rendered frames and says so, and a context that stops running plays nothing
// more (this page's own pause waits for a handover's count before it suspends); a hidden tab's timers can wait
// up to a second, so the timer only settles what neither ends.
function waitOutStreamingOutputLatency(context) {
  if (context.state !== 'running') return Promise.resolve();
  const engine = streamingEngineState();
  const latencyMs = Math.ceil(((Number(context.baseLatency) || 0)
    + (Number(context.outputLatency) || STREAMING_UNKNOWN_OUTPUT_LATENCY_SECONDS)) * 1000)
    + STREAMING_OUTPUT_DRAIN_MARGIN_MS;
  const waits = [new Promise((resolve) => { setTimeout(resolve, latencyMs); })];
  let stopped = null;
  if (typeof context.addEventListener === 'function') {
    waits.push(new Promise((resolve) => {
      stopped = () => { if (context.state !== 'running') resolve(); };
      context.addEventListener('statechange', stopped);
    }));
  }
  let requestId = 0;
  if (engine.node && engine.context === context) {
    requestId = engine.nextDrainRequestId = (Number(engine.nextDrainRequestId) || 0) + 1;
    engine.pendingDrains ??= new Map();
    waits.push(new Promise((resolve) => { engine.pendingDrains.set(requestId, resolve); }));
    engine.node.port.postMessage({ type: 'drain', requestId,
      frames: Math.ceil((latencyMs / 1000) * (Number(context.sampleRate) || 0)) });
  }
  return Promise.race(waits).finally(() => {
    if (stopped) context.removeEventListener('statechange', stopped);
    if (requestId) engine.pendingDrains.delete(requestId);
  });
}

// For output that already ended: a suspended context has nothing left to play out.
async function drainStreamingOutput() {
  const { context } = streamingEngineState();
  if (context?.state === 'running') await waitOutStreamingOutputLatency(context);
}

// Tells the relay which client this tab is now and, given a new [node], hands it a port to that node.
function connectStreamingSilenceRelay(node = null) {
  const engine = streamingEngineState();
  if (typeof Worker !== 'function' || typeof MessageChannel !== 'function'
      || typeof PLAYBACK_OWNERSHIP_CHANNEL_NAME !== 'string'
      || typeof getPlaybackOwnershipTabId !== 'function') return;
  if (!node && !engine.silenceRelay) return;
  try {
    if (!engine.silenceRelay) {
      const url = URL.createObjectURL(new Blob([STREAMING_SILENCE_RELAY_SOURCE], { type: 'text/javascript' }));
      engine.silenceRelay = new Worker(url);
      URL.revokeObjectURL(url);
    }
    const message = { channel: PLAYBACK_OWNERSHIP_CHANNEL_NAME, clientId: getPlaybackOwnershipTabId() };
    if (!node) {
      engine.silenceRelay.postMessage(message);
      return;
    }
    const link = new MessageChannel();
    node.port.postMessage({ type: 'silence-port', port: link.port1 }, [link.port1]);
    engine.silenceRelay.postMessage({ ...message, port: link.port2 }, [link.port2]);
  } catch (error) {
    // Without it the page's own thread still silences this tab; playback never depends on the relay.
    engine.diagnostics.silenceRelayError = String(error?.message || error);
  }
}

// An answer that cannot be sent never fails playback.
function sendStreamingHandoverAnswer(message) {
  const { socket } = streamingEngineState();
  if (socket?.readyState !== WebSocket.OPEN) return false;
  try {
    socket.send(JSON.stringify(message));
    return true;
  } catch (_error) {
    return false;
  }
}

function sendStreamingControl(message) {
  const engine = streamingEngineState();
  // A lost socket's streams died with it: no control names them on another socket.
  if (engine.lostStreamIds?.has(message.streamId)) return true;
  const socket = engine.socket;
  if (!socket) {
    // An offline seek's stream opens on whichever socket connects next.
    if (engine.detached?.kind !== 'reopen') return false;
    engine.pendingControls.push(message);
    return true;
  }
  if (socket.readyState === WebSocket.OPEN) {
    // The server knows only the streams opened on this socket: a control naming another one (a
    // stream closed before its open ever left this page) is refused with 4400 and stops
    // the player. Such a stream needs nothing.
    socket.openedStreamIds ??= new Set();
    if (message.type === 'open') socket.openedStreamIds.add(message.streamId);
    else if (message.streamId !== undefined && !socket.openedStreamIds.has(message.streamId)) return true;
    try {
      socket.send(JSON.stringify(message));
      return true;
    } catch (error) {
      failStreamingEngine('socket', error, 'control-send-error');
      return false;
    }
  }
  const connectingState = Number.isInteger(WebSocket.CONNECTING) ? WebSocket.CONNECTING : 0;
  if (socket.readyState === connectingState) {
    engine.pendingControls ??= [];
    engine.pendingControls.push(message);
    return true;
  }
  failStreamingEngine(
    'socket',
    { message: 'Playback socket is not open for control delivery' },
    'control-send-error',
  );
  return false;
}

// A quiet socket (a long pause, a full buffer) keeps its proxies and NAT entries, as Android's
// ping does; the server answers nothing.
function keepStreamingSocketAlive(socket) {
  const timer = setInterval(() => {
    if (streamingEngineState().socket !== socket || socket.readyState !== WebSocket.OPEN) {
      clearInterval(timer);
      return;
    }
    sendStreamingControl({ type: 'keepalive' });
  }, STREAMING_KEEPALIVE_INTERVAL_MS);
}

function flushStreamingControls() {
  const engine = streamingEngineState();
  const controls = engine.pendingControls || [];
  engine.pendingControls = [];
  for (const message of controls) sendStreamingControl(message);
}

function streamingRoleCommittedCapacityFrames(roleState) {
  const engine = streamingEngineState();
  const capacityFrames = streamingRoleCapacityFrames(roleState);
  const fullCurrentCapacityFrames = streamingFrames(engine.limits.currentSeconds);
  return roleState?.role === 'current' && capacityFrames === fullCurrentCapacityFrames
    ? Math.max(1, capacityFrames - streamingFrames(STREAMING_MAX_CREDIT_SECONDS))
    : capacityFrames;
}

function grantStreamingCredit(roleState, requestedFrames) {
  if (!roleState || !Number.isInteger(requestedFrames) || requestedFrames <= 0) return 0;
  const engine = streamingEngineState();
  const role = roleState.role;
  const pendingSeek = engine.pendingSeek;
  const outgoingReplacementCurrent = pendingSeek?.kind === 'replacement'
      && pendingSeek.generation === engine.generation
      && role === 'current'
      && pendingSeek.currentStreamId === roleState.streamId
      && roleState.generation === engine.generation;
  const bufferedFrames = engine.diagnostics.bufferedFrames[role];
  const inFlightFrames = engine.diagnostics.inFlightFrames[role];
  if (outgoingReplacementCurrent) {
    const remainingSafetyFrames = Math.max(
      0,
      streamingFrames(STREAMING_REPLACEMENT_ACTIVE_OUTGOING_CUSHION_SECONDS)
        - bufferedFrames
        - inFlightFrames,
    );
    requestedFrames = Math.min(requestedFrames, remainingSafetyFrames);
    if (requestedFrames <= 0) return 0;
  }
  engine.deferredCreditFrames ??= { current: 0, continuity: 0 };
  if (engine.snapshot.paused) {
    if (outgoingReplacementCurrent) return 0;
    engine.deferredCreditFrames[role] += requestedFrames;
    return 0;
  }
  const committedCapacityFrames = streamingRoleCommittedCapacityFrames(roleState);
  const availableFrames = Math.max(
    0,
    committedCapacityFrames - bufferedFrames - inFlightFrames,
  );
  const serverAvailableFrames = Math.max(0, streamingFrames(STREAMING_MAX_CREDIT_SECONDS) - inFlightFrames);
  const frames = Math.min(requestedFrames, availableFrames, serverAvailableFrames);
  if (frames <= 0 || !roleState.encoded || roleState.eosReceived) return 0;
  roleState.encoded.localCreditFrames += frames;
  engine.diagnostics.inFlightFrames[role] += frames;
  void pumpStreamingEncodedRole(roleState);
  return frames;
}

function refillStreamingRoleCredit(roleState, missingFrames) {
  if (!roleState || !Number.isInteger(missingFrames) || missingFrames <= 0) return 0;
  const engine = streamingEngineState();
  const outgoingReplacementCurrent = roleState.role === 'current'
    && engine.pendingSeek?.kind === 'replacement'
    && engine.pendingSeek.generation === engine.generation
    && engine.pendingSeek.currentStreamId === roleState.streamId
    && roleState.generation === engine.generation;
  if (roleState.role !== 'current' || outgoingReplacementCurrent) {
    return grantStreamingCredit(roleState, missingFrames);
  }
  const inFlightFrames = engine.diagnostics.inFlightFrames.current;
  if (missingFrames < streamingFrames(STREAMING_MAX_CREDIT_SECONDS)
      || inFlightFrames > streamingFrames(STREAMING_CREDIT_LOW_WATER_SECONDS)) return 0;
  return grantStreamingCredit(roleState, streamingFrames(STREAMING_MAX_CREDIT_SECONDS) - inFlightFrames);
}

function continuityCreditNeedsOutgoingRenderCushion(roleState) {
  const engine = streamingEngineState();
  return roleState?.role === 'continuity'
    && roleState.continuityOptions?.kind === 'queued-next'
    && !engine.roles.current?.eosReceived
    && engine.diagnostics.bufferedFrames.current < streamingFrames(1);
}

// The playing song has audio to keep through a switch; one out of it, waiting to refill, has none.
function streamingOutgoingAudioPlays(engine, current) {
  return current?.eosReceived === true
    || (engine.diagnostics.bufferedFrames.current > 0 && !engine.diagnostics.buffering);
}

// A cut-over handed to the worklet cannot be taken back: resolves whether it was made. The press
// waiting on it is from then on the start on its way, whatever ends the cut-over.
function streamingCutoverSettled(pending) {
  pending.supersededByPress = true;
  return new Promise((settled) => {
    const { resolve, reject } = pending;
    pending.resolve = (roleState) => {
      resolve?.(roleState);
      settled(Boolean(roleState));
    };
    pending.reject = (error) => {
      reject?.(error);
      settled(false);
    };
  });
}

// What ends a cut-over a newer press waits on leaves that press to start its song afresh.
function giveUpStreamingCutoverToPress() {
  const engine = streamingEngineState();
  if (!engine.pendingSeek?.supersededByPress) return false;
  settlePendingStreamingCutover();
  engine.pendingSeek = null;
  return true;
}

function grantStreamingInitialCredit(roleState) {
  if (continuityCreditNeedsOutgoingRenderCushion(roleState)) {
    roleState.initialCreditDeferred = true;
    return 0;
  }
  roleState.initialCreditDeferred = false;
  return grantStreamingCredit(roleState, Math.min(
    streamingFrames(STREAMING_MAX_CREDIT_SECONDS),
    Number(roleState.targetBufferFrames) || streamingFrames(STREAMING_MAX_CREDIT_SECONDS),
  ));
}

function maybeGrantDeferredReplacementCredit() {
  const continuity = streamingEngineState().roles.continuity;
  if (!continuity?.initialCreditDeferred || !continuity.metadataAccepted) return 0;
  return grantStreamingInitialCredit(continuity);
}

function validateStreamingMetadata(message, roleState) {
  return message.generation === roleState.generation
    && message.streamId === roleState.streamId
    && message.role === roleState.role
    && message.sampleRate === streamingEngineState().sampleRate
    && message.channels === 2
    && streamingEngineState().encodedCodecs?.includes(message.codec)
    && Number.isInteger(message.skipFrames) && message.skipFrames >= 0
    && Number.isInteger(message.totalFrames) && message.totalFrames >= 0
    && Number.isInteger(message.provisionalTotalFrames)
    && message.provisionalTotalFrames >= 0
    && message.requestedStartFrame === roleState.startFrame
    && Number.isInteger(message.timelineStartFrame)
    && message.timelineStartFrame >= 0;
}

function handleStreamingControl(message) {
  const engine = streamingEngineState();
  // A heartbeat says only that the socket lives, which its arrival already recorded.
  if (!message || typeof message !== 'object' || message.type === 'heartbeat') return;
  if (message.type === 'probe-result') {
    settleStreamingSampleRateProbe(message.requestId, Number(message.sampleRate) || 0, {
      fallbackSampleRate: Number(message.fallbackSampleRate) || 0,
      sizeBytes: Number(message.sizeBytes) || 0,
      codec: typeof message.codec === 'string' ? message.codec : '',
    });
    return;
  }
  if (message.type === 'handover') {
    // It stops for nothing yet: the question may have waited behind audio until the press was over.
    sendStreamingHandoverAnswer({ type: 'handover-wanted', requestId: message.requestId });
    return;
  }
  if (message.type === 'handover-stop') {
    if (typeof answerPlaybackHandover === 'function') {
      void Promise.resolve(answerPlaybackHandover(message.requestId)).catch((error) => {
        console.warn('[AlbumHaven][Playback] Play here elsewhere was not answered.', error);
      });
    }
    return;
  }
  if (message.type === 'handover-done') {
    if (typeof settlePlaybackHandover === 'function') void settlePlaybackHandover(message.takenOver === true);
    return;
  }
  // Another client of this account took playback: what plays is read now, not at the next heartbeat.
  if (message.type === 'playback-claimed') {
    if (typeof handlePlaybackOwnershipEvent === 'function') void handlePlaybackOwnershipEvent();
    return;
  }
  if (message.type === 'handover-yield') {
    if (typeof yieldPausedPlaybackClaim === 'function') {
      void Promise.resolve(yieldPausedPlaybackClaim(message.requestId)).catch((error) => {
        console.warn('[AlbumHaven][Playback] A press elsewhere was not answered.', error);
      });
    } else {
      sendStreamingHandoverAnswer({ type: 'handover-declined', requestId: message.requestId });
    }
    return;
  }
  const roleState = streamingRoleForId(message.streamId);
  if (!roleState || message.generation !== engine.generation) {
    engine.diagnostics.staleMessages += 1;
    return;
  }
  if (message.type === 'rate-mismatch') {
    handleStreamingRateMismatch(roleState, message);
    return;
  }
  if (message.type === 'seek-table') {
    const table = parseStreamingSeekTable(message);
    if (!table) {
      failStreamingEngine('socket', { message: 'Invalid seek table' }, 'control-protocol-error');
      return;
    }
    if (roleState.encoded?.wire.streamId === message.streamId) roleState.encoded.wire.table = table;
    else roleState.pendingSeekTable = table;
    return;
  }
  if (message.type === 'metadata') {
    if (!validateStreamingMetadata(message, roleState)) {
      failStreamingEngine(
        'socket',
        { message: 'Invalid streaming metadata' },
        'metadata-protocol-error',
      );
      return;
    }
    roleState.metadataAccepted = true;
    if (roleState.waveformOnOpen) {
      roleState.waveformOnOpen = false;
      loadStreamingTrackWaveform(roleState.track);
    }
    // A kept track's metadata is the page's own and says nothing for the server.
    if (!roleState.local) {
      engine.timingRequested = message.timing === true;
      engine.unheardRequested = message.timingUnheard === true;
    }
    markStreamingPress('metadataMs', roleState);
    createStreamingEncodedRole(roleState, message);
    refillStreamingEncodedBytes(roleState);
    roleState.provisionalTotalFrames = message.provisionalTotalFrames;
    roleState.timelineStartFrame = message.timelineStartFrame;
    if (roleState.continuityOptions?.kind === 'seek') {
      roleState.targetBufferFrames = Math.min(
        roleState.targetBufferFrames,
        Math.max(0, message.provisionalTotalFrames - message.timelineStartFrame),
      );
    }
    if (roleState.role === 'current') {
      if (typeof setLocalStorageItem === 'function') {
        setLocalStorageItem(STREAMING_SAMPLE_RATE_STORAGE_KEY, String(message.sampleRate));
        if ((roleState.quality || 'original') === 'original') {
          rememberStreamingFormatRate(streamingRateFormat(roleState.track), message.sampleRate);
        }
      }
      Object.assign(engine.snapshot, {
        sampleRate: message.sampleRate,
        requestedStartFrame: message.requestedStartFrame,
        timelineStartFrame: message.timelineStartFrame,
        duration: message.provisionalTotalFrames / message.sampleRate,
        readyState: 1,
      });
    }
    grantStreamingInitialCredit(roleState);
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'promoted') {
    const pending = engine.pendingPromotion;
    if (!pending || pending.generation !== message.generation
        || pending.streamId !== message.streamId || message.role !== 'current') {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    const retainedSeekSeconds = Number.isFinite(pending.requestedSeekSeconds)
      ? pending.requestedSeekSeconds
      : null;
    engine.pendingPromotion = null;
    keepHeardStreamingWire(engine.roles.current);
    if (retainedSeekSeconds !== null) {
      void seekStreamingPlayback(retainedSeekSeconds);
    } else {
      maybeSchedulePendingStreamingContinuity();
    }
    return;
  }
  if (message.type === 'eos') {
    if (!streamingWireRoleAccepted(roleState, message.role)
        || !Number.isInteger(message.emittedFrames) || message.emittedFrames < 0
        || !Number.isInteger(message.authoritativeTotalFrames)
        || message.authoritativeTotalFrames < message.emittedFrames) {
      failStreamingEngine(
        'socket',
        { message: 'Invalid streaming end-of-stream event' },
        'eos-protocol-error',
      );
      return;
    }
    if (roleState.eosReceived) return;
    if (roleState.encoded && !roleState.encoded.delivered) {
      const { wire } = roleState.encoded;
      wire.eos = message;
      keepStreamingWire(wire, message, roleState.role);
      for (const follower of [...wire.followers]) {
        if (follower.delivered || !streamingRoleIsLive(follower.roleState)) continue;
        follower.eos = message;
        void pumpStreamingEncodedRole(follower.roleState);
      }
      return;
    }
    roleState.eosReceived = true;
    roleState.closed = true;
    engine.diagnostics.inFlightFrames[roleState.role] = 0;
    if (roleState.role === 'current' && !roleState.seekTarget && roleState.spliceFrame === undefined) {
      engine.snapshot.duration = message.authoritativeTotalFrames / engine.sampleRate;
    }
    engine.node.port.postMessage({
      type: 'eos',
      generation: message.generation,
      streamId: message.streamId,
      role: roleState.role,
      emittedFrames: message.emittedFrames,
      authoritativeTotalFrames: message.authoritativeTotalFrames,
    });
    if (roleState.role === 'current') {
      maybeGrantDeferredReplacementCredit();
      maybeSchedulePendingStreamingContinuity();
    }
    maybePrepareStreamingSeek(roleState);
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'error') {
    failStreamingEngine(
      'socket',
      { message: message.message || message.code || 'Streaming failed' },
      'server-error',
    );
    return;
  }
  failStreamingEngine(
    'socket',
    { message: `Unknown active streaming control: ${String(message.type)}` },
    'control-protocol-error',
  );
}

function leaveStreamingTrackForRateChange(track) {
  const engine = streamingEngineState();
  // One AudioContext has one rate, so this track starts its own context after `ended`.
  engine.sampleRateChangeNext = { generation: engine.generation, path: String(track.path || '') };
  engine.node?.port.postMessage({
    type: 'expect-continuity',
    generation: engine.generation,
    active: false,
  });
}

// The server opened nothing for a start at a guessed rate; once that start has returned, the
// same track starts again at the rate the server reported.
function restartStreamingStartAtTrackRate(roleState) {
  const engine = streamingEngineState();
  const { startSeconds, autoplay } = roleState.guessedStart;
  void Promise.resolve(engine.startInFlight).catch(() => {}).then(() => {
    if (engine.roles.current !== roleState) return null;
    engine.roles.current = null;
    refreshStreamingActiveRoles();
    return startStreamingTrack(roleState.track, {
      startSeconds,
      autoplay: autoplay && engine.mode !== 'paused',
      restartReason: 'sample rate guessed wrong',
    });
  }).catch((error) => failStreamingEngine('socket', error, 'rate-mismatch'));
}

function handleStreamingRateMismatch(roleState, message) {
  const engine = streamingEngineState();
  rememberStreamingTrackFormat(String(roleState.track?.path || ''), message.sampleRate, {
    fallbackSampleRate: Number(message.fallbackSampleRate) || 0,
    sizeBytes: 0,
  });
  const replacement = engine.pendingSeek;
  if (replacement?.kind === 'replacement' && replacement.streamId === roleState.streamId) {
    engine.roles.continuity = null;
    engine.pendingSeek = null;
    refreshStreamingActiveRoles();
    startStreamingTrack(roleState.track, {
      startSeconds: roleState.continuityOptions.startSeconds, restartReason: 'sample rate changed',
    })
      .then(replacement.resolve, replacement.reject);
    return;
  }
  if (roleState.role === 'current' && roleState.guessedStart && engine.roles.current === roleState) {
    restartStreamingStartAtTrackRate(roleState);
    return;
  }
  if (roleState.role !== 'continuity' || roleState.continuityOptions?.kind !== 'queued-next') {
    failStreamingEngine('socket', { message: 'The track sample rate changed' }, 'rate-mismatch');
    return;
  }
  engine.roles.continuity = null;
  engine.pcmEvidenceByStream?.delete(roleState.streamId);
  engine.diagnostics.bufferedFrames.continuity = 0;
  engine.diagnostics.inFlightFrames.continuity = 0;
  refreshStreamingActiveRoles();
  leaveStreamingTrackForRateChange(roleState.track);
}

// Where a press waited, reported once it sounds to a server that asks (`timing` in its metadata).
// A press keeps its track and a few numbers until then; only the numbers are ever sent.
function noteStreamingPress(track) {
  const engine = streamingEngineState();
  const path = String(track?.path || '');
  const last = engine.startTiming;
  // A start of the song whose start still waits (timed out, or not from its row) is one more press of it.
  const waiting = last?.path === path
    && [state.player.selectedTrack?.path, state.player.current?.path].includes(path);
  if (last && !waiting) reportUnheardStreamingPress('replaced');
  const pressedAtMs = performance.now();
  engine.startTiming = {
    path,
    presses: waiting ? last.presses + 1 : 1,
    firstPressedAtMs: waiting ? last.firstPressedAtMs : pressedAtMs,
    pressedAtMs,
    pressedAtEpochMs: Math.round(Date.now()),
    streamId: null,
    prepared: false,
    marks: {},
  };
}

// An ignored press starts nothing, so every time stays from the press that did.
function countIgnoredStreamingPress(path) {
  const timing = streamingEngineState().startTiming;
  if (timing?.path === path) timing.presses += 1;
}

// When the page sent a control, for a server that times them.
function streamingClientSendTime() {
  return streamingEngineState().timingRequested ? { clientSentAtEpochMs: Math.round(Date.now()) } : {};
}

// How a press that has not sounded ended, or that it still waits: numbers and one word from this list
// (replaced, paused, seek, stopped, waiting), to a server that asks (`timingUnheard`).
function reportUnheardStreamingPress(outcome) {
  const engine = streamingEngineState();
  const timing = engine.startTiming;
  if (!timing) return;
  if (outcome !== 'waiting') engine.startTiming = null;
  if (!engine.unheardRequested || engine.socket?.readyState !== WebSocket.OPEN) return;
  const now = performance.now();
  sendStreamingControl({
    type: 'unheard-report',
    outcome,
    prepared: timing.prepared,
    pressedStreamId: timing.streamId,
    presses: timing.presses,
    pressedAtEpochMs: timing.pressedAtEpochMs,
    firstPressMs: Math.max(0, Math.round(now - timing.firstPressedAtMs)),
    openMs: timing.marks.openMs ?? null,
    metadataMs: timing.marks.metadataMs ?? null,
    firstBytesMs: timing.marks.firstBytesMs ?? null,
    decodedMs: timing.marks.decodedMs ?? null,
    prepareMs: timing.marks.prepareMs ?? null,
    endedMs: Math.max(0, Math.round(now - timing.pressedAtMs)),
  });
}

function reportLongWaitingStreamingPress() {
  const timing = streamingEngineState().startTiming;
  if (!timing || timing.waitReported
      || performance.now() - timing.firstPressedAtMs < STREAMING_PRESS_WAIT_REPORT_MS) return;
  timing.waitReported = true;
  reportUnheardStreamingPress('waiting');
}

function followStreamingPress(roleState, prepared = false) {
  const timing = streamingEngineState().startTiming;
  if (!timing || timing.path !== String(roleState.track?.path || '')) return;
  if (!prepared && roleState.continuityOptions?.kind === 'queued-next') return;
  timing.streamId = roleState.streamId;
  timing.prepared = prepared;
  markStreamingPress('openMs', roleState);
}

function markStreamingPress(mark, roleState) {
  const timing = streamingEngineState().startTiming;
  if (!timing || timing.streamId !== roleState?.streamId) return;
  // A prepared track's bytes and frames were there before the press.
  if (timing.prepared && (mark === 'firstBytesMs' || mark === 'decodedMs')) return;
  timing.marks[mark] ??= Math.max(0, Math.round(performance.now() - timing.pressedAtMs));
  if (mark !== 'audibleMs') return;
  const engine = streamingEngineState();
  engine.startTiming = null;
  // Only over an open socket: a control that cannot be sent fails the engine, and this one only logs.
  if (!engine.timingRequested || engine.socket?.readyState !== WebSocket.OPEN) return;
  sendStreamingControl({
    type: 'start-report',
    generation: roleState.generation,
    audibleStreamId: roleState.streamId,
    prepared: timing.prepared,
    presses: timing.presses,
    pressedAtEpochMs: timing.pressedAtEpochMs,
    firstPressMs: Math.max(0, Math.round(performance.now() - timing.firstPressedAtMs)),
    openMs: timing.marks.openMs ?? null,
    metadataMs: timing.marks.metadataMs ?? null,
    firstBytesMs: timing.marks.firstBytesMs ?? null,
    decodedMs: timing.marks.decodedMs ?? null,
    audibleMs: timing.marks.audibleMs,
  });
}

function reportStreamingAudioOutput() {
  const engine = streamingEngineState();
  const context = engine.context;
  const now = performance.now();
  if (!context || now - (Number(engine.outputReportedAtMs) || 0)
      < STREAMING_OUTPUT_REPORT_INTERVAL_MS) return;
  const stats = context.playbackStats;
  const underruns = Number(stats?.underrunEvents) || 0;
  const alreadyReported = engine.outputReportedContext === context
    && underruns <= (Number(engine.outputReportedUnderruns) || 0);
  engine.outputReportedAtMs = now;
  if (alreadyReported) return;
  engine.outputReportedContext = context;
  engine.outputReportedUnderruns = underruns;
  engine.diagnostics.outputUnderruns = underruns;
  sendStreamingControl({
    type: 'output-report',
    sampleRate: engine.sampleRate,
    baseLatencyMs: Math.round((Number(context.baseLatency) || 0) * 1000),
    outputLatencyMs: Math.round((Number(context.outputLatency) || 0) * 1000),
    underruns,
    underrunMs: Math.round((Number(stats?.underrunDuration) || 0) * 1000),
    statsAvailable: Boolean(stats),
  });
}

function maybePrepareStreamingSeek(roleState) {
  const engine = streamingEngineState();
  const pendingSeek = engine.pendingSeek;
  if (roleState?.role !== 'continuity'
      || roleState.continuityOptions?.kind !== 'seek'
      || pendingSeek?.generation !== roleState.generation
      || pendingSeek.streamId !== roleState.streamId
      || pendingSeek.prepareSent
      || engine.diagnostics.bufferedFrames.continuity <= 0
      || (!roleState.eosReceived
        && engine.diagnostics.bufferedFrames.continuity < roleState.targetBufferFrames)) return;
  pendingSeek.prepareSent = true;
  // With the answer's time, this tells a late answer from a cut-over that was not made.
  markStreamingPress('prepareMs', roleState);
  engine.node.port.postMessage({
    type: 'prepare-seek',
    generation: roleState.generation,
    streamId: roleState.streamId,
    timelineStartFrame: pendingSeek.startFrame,
    // A switched-to track is buffered to its prepare target; it should not wait for more.
    ...(pendingSeek.kind === 'replacement' ? { primed: true } : {}),
  });
  publishStreamingDiagnostics();
}

/**
 * A press on the song still sounding gives up the switch waiting for the pressed one, as a seek does: its
 * start ends, its prepared stream goes, and the sounding song plays on with no gap. False once the cut-over
 * has been sent to the audio thread, which may already be making it.
 */
function cancelStreamingSwitch() {
  const engine = streamingEngineState();
  const pending = engine.pendingSeek;
  if (pending?.kind === 'replacement' && pending.prepareSent) return false;
  engine.startRequestId = (Number(engine.startRequestId) || 0) + 1;
  if (pending?.kind !== 'replacement') return true;
  if (engine.roles.continuity?.streamId === pending.streamId
      && !closeStreamingContinuityRole('switch-given-up')) return false;
  settlePendingStreamingCutover(Object.assign(
    new Error('Prepared track replacement was given up by a press on the playing song'), { cancelledPress: true },
  ));
  engine.pendingSeek = null;
  engine.waveformReadyIdentity = null;
  publishStreamingDiagnostics();
  return true;
}

function settlePendingStreamingCutover(error = null, roleState = null) {
  const pending = streamingEngineState().pendingSeek;
  if (typeof pending?.resolve !== 'function' && typeof pending?.reject !== 'function') return;
  const resolve = pending.resolve;
  const reject = pending.reject;
  pending.resolve = null;
  pending.reject = null;
  if (error) reject?.(error);
  else resolve?.(roleState);
}

function bufferedSeekKey({ generation, requestId, streamId, currentStreamId, timelineFrame, startFrame }) {
  return [
    Number(generation),
    Number(requestId),
    Number(streamId ?? currentStreamId),
    Number(timelineFrame ?? startFrame),
  ].join(':');
}

function findBufferedSeekForMessage(message) {
  const engine = streamingEngineState();
  const pending = engine.pendingBufferedSeek;
  if (pending && bufferedSeekKey(pending) === bufferedSeekKey(message)) {
    return { pending, active: true };
  }
  const superseded = engine.supersededBufferedSeek;
  return superseded && bufferedSeekKey(superseded) === bufferedSeekKey(message)
    ? { pending: superseded, active: false }
    : null;
}

function settlePendingBufferedSeek(outcome, { retainForAcknowledgement = false } = {}) {
  const engine = streamingEngineState();
  const pending = engine.pendingBufferedSeek;
  if (!pending) return false;
  engine.pendingBufferedSeek = null;
  pending.resolve(outcome);
  if (retainForAcknowledgement) engine.supersededBufferedSeek = pending;
  return true;
}

function discardSupersededBufferedSeek() {
  streamingEngineState().supersededBufferedSeek = null;
}

function acceptStreamingPcm(roleState, frameCount, pcm) {
  const engine = streamingEngineState();
  markStreamingPress('decodedMs', roleState);
  const role = roleState.role;
  const capacityFrames = streamingRoleCapacityFrames(roleState);
  const sequence = roleState.nextSequence;
  recordStreamingPcmEvidence(roleState, frameCount, pcm);
  roleState.nextSequence += 1;
  engine.diagnostics.inFlightFrames[role] -= frameCount;
  engine.diagnostics.bufferedFrames[role] += frameCount;
  if (role === 'current') {
    maybeGrantDeferredReplacementCredit();
    maybeSchedulePendingStreamingContinuity();
  }
  engine.node.port.postMessage({
    type: 'enqueue',
    generation: roleState.generation,
    streamId: roleState.streamId,
    role,
    sequence,
    frameCount,
    pcm,
  }, [pcm.buffer]);
  if (!roleState.eosReceived) {
    const targetFrames = Number(roleState.targetBufferFrames) || capacityFrames;
    const missingFrames = targetFrames
      - engine.diagnostics.bufferedFrames[role]
      - engine.diagnostics.inFlightFrames[role];
    refillStreamingRoleCredit(roleState, missingFrames);
  }
  maybeNotifyStreamingWaveformReady({ includeCommittedFrames: true });
  maybePrepareStreamingSeek(roleState);
  publishStreamingDiagnostics();
}

function sweepStreamingEncodedDecoders() {
  const engine = streamingEngineState();
  const live = [engine.roles.current?.encoded, engine.roles.continuity?.encoded];
  for (const encoded of [...(engine.encodedStreams || [])]) {
    if (live.includes(encoded) || encoded.pumping) continue;
    engine.encodedStreams.delete(encoded);
    if (typeof releaseStreamingDecoder === 'function') releaseStreamingDecoder(encoded.codec, encoded.decoder);
    else void encoded.decoder.ready.then(() => encoded.decoder.free()).catch(() => {});
  }
}

// One server stream's bytes as they arrive, kept so a seek inside them decodes here by the
// stream's seek table (playback_seek_table.lookup, pinned by tests/fixtures/playback-seek-table-v1.json).
function createStreamingWire(roleState, message) {
  return {
    streamId: roleState.streamId,
    codec: message.codec,
    track: roleState.track,
    quality: roleState.quality,
    streamStart: roleState.startFrame,
    initialSkip: message.skipFrames,
    initialTotal: message.totalFrames,
    nextSequence: 0,
    creditedBytes: Number(message.initialCreditBytes) || 0,
    lastArrivalMs: 0,
    // Counted apart from `size`, which stops at the kept-bytes limit.
    receivedBytes: 0,
    bytes: new Uint8Array(STREAMING_KEPT_INITIAL_BYTES),
    size: 0,
    table: roleState.pendingSeekTable || null,
    eos: null,
    followers: new Set(),
  };
}

function keepStreamingWireBytes(wire, chunk) {
  if (!wire.bytes) return;
  if (wire.size + chunk.length > STREAMING_KEPT_MAX_BYTES) {
    wire.bytes = null;
    return;
  }
  if (wire.size + chunk.length > wire.bytes.length) {
    let capacity = wire.bytes.length;
    while (capacity < wire.size + chunk.length) capacity *= 2;
    const grown = new Uint8Array(capacity);
    grown.set(wire.bytes.subarray(0, wire.size));
    wire.bytes = grown;
  }
  wire.bytes.set(chunk, wire.size);
  wire.size += chunk.length;
}

function upperBoundStreamingSample(samples, value) {
  let low = 0;
  let high = samples.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (samples[middle] <= value) low = middle + 1;
    else high = middle;
  }
  return low;
}

// `playback_seek_table.lookup`: where `target` decodes from in the bytes received so far.
function lookupStreamingSeekTable(table, { initialSkip, initialTotal, streamStart, target, receivedBytes, ended }) {
  const offsetInStream = target - streamStart;
  if (offsetInStream < 0 || offsetInStream >= initialTotal) return null;
  const kept = initialSkip + offsetInStream;
  const entry = Math.max(0, upperBoundStreamingSample(table.samples, Math.max(0, kept - table.prerollFrames)) - 1);
  const after = upperBoundStreamingSample(table.samples, kept);
  if (after >= table.samples.length || (table.offsets[after] > receivedBytes && !ended)) return null;
  return {
    prefixBytes: table.prefixBytes,
    byteOffset: table.offsets[entry],
    skipFrames: kept - table.samples[entry],
    totalFrames: initialTotal - offsetInStream,
  };
}

// `playback_seek_table.whole_through`: the track frame up to which `receivedBytes` decode whole, a
// full seek stride short of the last received seek point; null when none lies inside the stream.
function wholeThroughStreamingSeekTable(table, { initialSkip, initialTotal, streamStart, receivedBytes }) {
  const spare = upperBoundStreamingSample(table.offsets, receivedBytes) - 2;
  if (spare < 0) return null;
  const kept = table.samples[spare] - initialSkip;
  return kept > 0 ? streamStart + Math.min(kept, initialTotal) : null;
}

function parseStreamingSeekTable(message) {
  const { prefixBytes, prerollFrames, offsets, samples } = message;
  const integers = values => Array.isArray(values) && values.length > 0
    && values.every((value, index) => Number.isSafeInteger(value) && value >= 0
      && (index === 0 || value >= values[index - 1]));
  if (!Number.isSafeInteger(prefixBytes) || prefixBytes < 0
      || !Number.isSafeInteger(prerollFrames) || prerollFrames < 0
      || !integers(offsets) || !integers(samples) || offsets.length !== samples.length) return null;
  return { prefixBytes, prerollFrames, offsets, samples };
}

function createStreamingEncodedRole(
  roleState,
  message,
  wire = roleState.cachedWire || createStreamingWire(roleState, message),
) {
  const engine = streamingEngineState();
  const decoder = createStreamingDecoder(message.codec);
  const encoded = {
    codec: message.codec,
    decoder,
    ready: false,
    roleState,
    wire,
    skipFrames: message.skipFrames,
    remainingFrames: message.totalFrames,
    deliveredFrames: 0,
    queue: [],
    queuedBytes: 0,
    localCreditFrames: 0,
    decodedPcm: [],
    decodedFrames: 0,
    pumping: false,
    eos: null,
    flushed: false,
    delivered: false,
  };
  engine.encodedStreams ??= new Set();
  engine.encodedStreams.add(encoded);
  wire.followers.add(encoded);
  roleState.encoded = encoded;
  sweepStreamingEncodedDecoders();
  decoder.ready.then(() => {
    encoded.ready = true;
    return pumpStreamingEncodedRole(roleState);
  }).catch(() => failStreamingEncodedRole(roleState, 'decoder-unavailable', message.codec));
}

function streamingEncodedBufferBytes(roleState) {
  const engine = streamingEngineState();
  const sizeBytes = Number(engine.trackFormats?.get(String(roleState.track?.path || ''))?.sizeBytes);
  const durationSeconds = Number(roleState.track?.durationSeconds);
  const stepBitsPerSecond = STREAMING_STEP_BITS_PER_SECOND[roleState.quality];
  let bytesPerSecond = STREAMING_FALLBACK_BYTES_PER_SECOND;
  if (stepBitsPerSecond) bytesPerSecond = stepBitsPerSecond / 8;
  else if (sizeBytes > 0 && durationSeconds > 0) bytesPerSecond = sizeBytes / durationSeconds;
  return Math.min(
    STREAMING_ENCODED_BUFFER_MAX_BYTES,
    Math.max(
      STREAMING_ENCODED_BUFFER_MIN_BYTES,
      bytesPerSecond * STREAMING_ENCODED_BUFFER_SECONDS[roleState.role],
    ),
  );
}

function refillStreamingEncodedBytes(roleState) {
  const encoded = roleState.encoded;
  if (encoded.eos || roleState.closed) return;
  // The stream being left must not compete with the audio the listener just asked for.
  if (streamingEngineState().pendingSeek?.currentStreamId === roleState.streamId) return;
  // Nor must the stream a switch of the song's step leaves compete with the new step's.
  if (streamingEngineState().qualitySwitch?.currentStreamId === roleState.streamId) return;
  const { wire } = encoded;
  if (wire.eos) return;
  const frames = STREAMING_ENCODED_CREDIT_BYTES;
  while (streamingEncodedBufferBytes(roleState) - encoded.queuedBytes - wire.creditedBytes >= frames
      && wire.creditedBytes + frames <= STREAMING_ENCODED_CREDIT_WINDOW_BYTES) {
    if (!sendStreamingControl({
      type: 'credit',
      generation: roleState.generation,
      streamId: wire.streamId,
      frames,
    })) return;
    wire.creditedBytes += frames;
  }
}

function appendStreamingDecodedAudio(encoded, decoded) {
  const [left, right = left] = decoded.channelData;
  const skipped = Math.min(encoded.skipFrames, decoded.samplesDecoded);
  encoded.skipFrames -= skipped;
  const kept = Math.min(decoded.samplesDecoded - skipped, encoded.remainingFrames);
  if (kept <= 0) return;
  const pcm = new Float32Array(kept * 2);
  for (let frame = 0; frame < kept; frame += 1) {
    pcm[frame * 2] = left[skipped + frame];
    pcm[(frame * 2) + 1] = right[skipped + frame];
  }
  encoded.remainingFrames -= kept;
  encoded.decodedPcm.push(pcm);
  encoded.decodedFrames += kept;
}

function takeStreamingDecodedPcm(encoded, frameCount) {
  const pcm = new Float32Array(frameCount * 2);
  let written = 0;
  while (written < pcm.length) {
    const head = encoded.decodedPcm[0];
    const taken = Math.min(head.length, pcm.length - written);
    pcm.set(head.subarray(0, taken), written);
    written += taken;
    if (taken === head.length) encoded.decodedPcm.shift();
    else encoded.decodedPcm[0] = head.subarray(taken);
  }
  encoded.decodedFrames -= frameCount;
  return pcm;
}

function streamingRoleIsLive(roleState) {
  return roleState.generation === streamingEngineState().generation
    && streamingRoleForId(roleState.streamId) === roleState;
}

// The next bytes to decode, at most one slice, so the decoder only runs as far as the credit asks.
function takeStreamingEncodedSlice(queue) {
  const head = queue[0];
  if (head.length <= STREAMING_ENCODED_DECODE_SLICE_BYTES) return queue.shift();
  queue[0] = head.subarray(STREAMING_ENCODED_DECODE_SLICE_BYTES);
  return head.subarray(0, STREAMING_ENCODED_DECODE_SLICE_BYTES);
}

// Decoded frames the worklet may take: a switch of the song's step holds the playing stream at its
// splice frame, decoding and handing over nothing past it (`holdAtFrame`).
function streamingDeliverableFrames(encoded) {
  if (encoded.holdAtFrame === undefined) return encoded.decodedFrames;
  const deliveredThrough = streamingDecodedThroughFrame(encoded) - encoded.decodedFrames;
  return Math.max(0, Math.min(encoded.decodedFrames, encoded.holdAtFrame - deliveredThrough));
}

async function pumpStreamingEncodedRole(roleState) {
  const encoded = roleState.encoded;
  if (!encoded?.ready || encoded.pumping || !streamingRoleIsLive(roleState)) return;
  encoded.pumping = true;
  try {
    while (streamingRoleIsLive(roleState)) {
      const deliverableFrames = streamingDeliverableFrames(encoded);
      if (encoded.localCreditFrames > 0 && deliverableFrames > 0) {
        const frameCount = Math.min(encoded.localCreditFrames, deliverableFrames);
        encoded.localCreditFrames -= frameCount;
        encoded.deliveredFrames += frameCount;
        acceptStreamingPcm(roleState, frameCount, takeStreamingDecodedPcm(encoded, frameCount));
      } else if (!encoded.remainingFrames && encoded.queue.length) {
        // Every frame the role keeps is decoded (a cut stream's included): the rest is never decoded.
        encoded.queue = [];
        encoded.queuedBytes = 0;
      } else if (encoded.localCreditFrames > 0 && encoded.queue.length
          && !(streamingDecodedThroughFrame(encoded) >= encoded.holdAtFrame)) {
        const bytes = takeStreamingEncodedSlice(encoded.queue);
        encoded.queuedBytes -= bytes.length;
        appendStreamingDecodedAudio(encoded, await encoded.decoder.decode(bytes));
      } else if (encoded.eos && !encoded.flushed && !encoded.queue.length) {
        encoded.flushed = true;
        const flushed = await encoded.decoder.flush?.();
        if (flushed?.samplesDecoded) appendStreamingDecodedAudio(encoded, flushed);
      } else {
        break;
      }
      refillStreamingEncodedBytes(roleState);
    }
    if (streamingRoleIsLive(roleState) && encoded.eos && encoded.flushed
        && !encoded.decodedFrames && !encoded.queue.length) {
      finishStreamingEncodedRole(roleState);
    }
  } catch (_error) {
    failStreamingEncodedRole(roleState, 'decode-error', encoded.codec);
  } finally {
    encoded.pumping = false;
    sweepStreamingEncodedDecoders();
  }
}

function finishStreamingEncodedRole(roleState) {
  const encoded = roleState.encoded;
  if (encoded.remainingFrames > 0) reportStreamingDecoderFallback('short-decode', encoded.codec);
  const startFrame = encoded.eos.authoritativeTotalFrames - encoded.deliveredFrames
    - encoded.remainingFrames;
  const eos = {
    ...encoded.eos,
    streamId: roleState.streamId,
    role: roleState.role,
    emittedFrames: encoded.deliveredFrames,
    authoritativeTotalFrames: startFrame + encoded.deliveredFrames,
  };
  encoded.eos = null;
  encoded.delivered = true;
  handleStreamingControl(eos);
}

// Owner decision (2026-12-08): raw audio is never sent. A decoder that could not load gives up its own
// codec, whose songs then stream as FLAC; any other failure leaves only FLAC, or MP3 when FLAC failed.
const STREAMING_FALLBACK_CODECS = ['flac', 'mp3'];

function reportStreamingDecoderFallback(reason, failedCodec = null) {
  const engine = streamingEngineState();
  const listed = engine.encodedCodecs || [];
  engine.encodedCodecs = reason === 'decoder-unavailable'
    ? listed.filter((codec) => codec !== failedCodec)
    : STREAMING_FALLBACK_CODECS.filter((codec) => codec !== failedCodec && listed.includes(codec)).slice(0, 1);
  engine.diagnostics.decoderFallback = reason;
  sendStreamingControl({ type: 'decoder-fallback', reason });
}

function failStreamingEncodedRole(roleState, reason, failedCodec = null) {
  const engine = streamingEngineState();
  if (!streamingRoleIsLive(roleState)) return;
  reportStreamingDecoderFallback(reason, failedCodec);
  if (!STREAMING_FALLBACK_CODECS.some((codec) => engine.encodedCodecs.includes(codec))) {
    failStreamingEngine('decoder', new Error('No FLAC or MP3 decoder is left to play this song.'), reason);
    return;
  }
  const { track, continuityOptions } = roleState;
  if (roleState.role === 'continuity' && continuityOptions?.kind !== 'seek') {
    closeStreamingContinuityRole('decoder-fallback');
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = continuityOptions;
    maybeSchedulePendingStreamingContinuity();
    return;
  }
  if (giveUpStreamingCutoverToPress()) return;
  const replay = startStreamingTrack(track, {
    startSeconds: roleState.role === 'continuity'
      ? continuityOptions.startSeconds
      : Number(engine.snapshot.currentTime) || 0,
    autoplay: !engine.snapshot.paused,
    restartReason: `decoder failed (${reason})`,
  });
  void replay.catch((error) => failStreamingEngine('decoder', error, 'decoder-fallback-error'));
}

function handleStreamingEncodedBytes(view, buffer, failProtocol) {
  const engine = streamingEngineState();
  const generation = view.getUint32(8, false);
  const streamId = view.getUint32(12, false);
  const sequence = view.getUint32(16, false);
  const byteCount = view.getUint32(20, false);
  if (byteCount <= 0 || buffer.byteLength !== 24 + byteCount) {
    failProtocol('declared byte length does not match payload');
    return;
  }
  const roleState = streamingRoleForId(streamId);
  const wire = roleState?.encoded?.wire;
  if (!wire || wire.streamId !== streamId || generation !== engine.generation
      || generation !== roleState.generation || sequence !== wire.nextSequence) {
    engine.diagnostics.staleMessages += 1;
    return;
  }
  if (byteCount > wire.creditedBytes) {
    failProtocol('frame exceeds granted byte credit');
    return;
  }
  const now = performance.now();
  if (wire.lastArrivalMs) {
    engine.transferBytes = (Number(engine.transferBytes) || 0) + byteCount;
    engine.transferMs = (Number(engine.transferMs) || 0) + (now - wire.lastArrivalMs);
    if (engine.transferBytes > STREAMING_TRANSFER_WINDOW_BYTES) {
      engine.transferBytes /= 2;
      engine.transferMs /= 2;
    }
    // The last few seconds, and the last one, which a switch of the playing song's step follows.
    for (const [bytesKey, msKey, windowMs] of STREAMING_RECENT_TRANSFER_WINDOWS) {
      engine[bytesKey] = (Number(engine[bytesKey]) || 0) + byteCount;
      engine[msKey] = (Number(engine[msKey]) || 0) + (now - wire.lastArrivalMs);
      if (engine[msKey] > windowMs) {
        engine[bytesKey] /= 2;
        engine[msKey] /= 2;
      }
    }
  }
  markStreamingPress('firstBytesMs', roleState);
  wire.nextSequence += 1;
  wire.receivedBytes += byteCount;
  wire.creditedBytes -= byteCount;
  wire.lastArrivalMs = wire.creditedBytes > 0 ? now : 0;
  const chunk = new Uint8Array(buffer, 24, byteCount);
  keepStreamingWireBytes(wire, chunk);
  for (const follower of [...wire.followers]) {
    if (!streamingRoleIsLive(follower.roleState)) {
      wire.followers.delete(follower);
      continue;
    }
    follower.queue.push(chunk);
    follower.queuedBytes += byteCount;
    refillStreamingEncodedBytes(follower.roleState);
    void pumpStreamingEncodedRole(follower.roleState);
  }
}

// Every AHPC frame carries encoded bytes (version 2): raw audio is never sent (owner decision, 2026-12-08).
function handleStreamingFrame(buffer) {
  const failProtocol = (message) => failStreamingEngine(
    'socket',
    { message: `PCM protocol error: ${message}` },
    'pcm-protocol-error',
  );
  try {
    if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 24) {
      failProtocol('frame is shorter than the AHPC header');
      return;
    }
    const view = new DataView(buffer);
    if (view.getUint8(0) !== 65 || view.getUint8(1) !== 72
        || view.getUint8(2) !== 80 || view.getUint8(3) !== 67) {
      failProtocol('bad AHPC magic');
      return;
    }
    if (view.getUint8(4) !== 2) {
      failProtocol('unsupported AHPC version');
      return;
    }
    const roleCode = view.getUint8(5);
    if (roleCode !== 0 && roleCode !== 1) {
      failProtocol('invalid stream role');
      return;
    }
    if (view.getUint16(6, false) !== 0) {
      failProtocol('nonzero reserved flags');
      return;
    }
    handleStreamingEncodedBytes(view, buffer, failProtocol);
  } catch (error) {
    failProtocol(error?.message || 'frame decode failed');
  }
}

// Makes `continuity` the current role in the engine's books once the worklet plays it.
function takeOverStreamingCurrentRole(current, continuity, renderedFrameBase) {
  const engine = streamingEngineState();
  swapStreamingBackingCapacities(current, continuity);
  continuity.role = 'current';
  continuity.targetBufferFrames = streamingRoleCapacityFrames(continuity);
  continuity.acceptsPromotedContinuityWireRole = true;
  continuity.renderedFrameBase = renderedFrameBase;
  engine.roles.current = continuity;
  engine.roles.continuity = null;
  keepHeardStreamingWire(continuity);
  if (continuity.encoded) refillStreamingEncodedBytes(continuity);
  promoteStreamingPcmEvidence(continuity);
  engine.pcmEvidenceByStream?.delete(current.streamId);
  engine.renderedPcmEvidenceByStream?.delete(current.streamId);
  engine.diagnostics.bufferedFrames.current = engine.diagnostics.bufferedFrames.continuity;
  engine.diagnostics.inFlightFrames.current = engine.diagnostics.inFlightFrames.continuity;
  engine.diagnostics.bufferedFrames.continuity = 0;
  engine.diagnostics.inFlightFrames.continuity = 0;
  engine.deferredCreditFrames ??= { current: 0, continuity: 0 };
  engine.deferredCreditFrames.current = engine.deferredCreditFrames.continuity;
  engine.deferredCreditFrames.continuity = 0;
}

function handleStreamingWorkletMessage(message) {
  const engine = streamingEngineState();
  if (message?.type === 'silenced') {
    engine.pendingSilence?.settle(true);
    return;
  }
  if (message?.type === 'drained') {
    engine.pendingDrains?.get(message.requestId)?.();
    return;
  }
  if (!message || message.generation !== engine.generation) {
    engine.diagnostics.staleMessages += 1;
    return;
  }
  if (message.type === 'protocol-reject') {
    if (!streamingRoleForId(message.streamId)) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    engine.diagnostics.processorRejectCounts ??= {};
    const rejectKey = `${String(message.operation || 'unknown')}:${String(message.reason || 'unknown')}`;
    engine.diagnostics.processorRejectCounts[rejectKey]
      = (Number(engine.diagnostics.processorRejectCounts[rejectKey]) || 0) + 1;
    engine.diagnostics.lastProcessorReject = { ...message };
    publishStreamingDiagnostics();
    failStreamingEngine(
      'processor',
      {
        message: `AudioWorklet protocol rejection: ${String(message.operation || 'unknown')}`
          + ` (${String(message.reason || 'unknown')})`,
      },
      'processor-protocol-reject',
    );
    return;
  }
  if (message.type === 'boundary-padding') {
    const { edge, streamId, inspectedFrames, removableFrames, edgeRmsDb, contentRmsDb, confident } = message;
    engine.diagnostics.boundaryPadding = {
      ...engine.diagnostics.boundaryPadding,
      [edge]: { streamId, inspectedFrames, removableFrames, edgeRmsDb, contentRmsDb, confident },
    };
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'buffered-seek-reserved') {
    const match = findBufferedSeekForMessage(message);
    if (!match) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    match.pending.reserved = true;
    return;
  }
  if (message.type === 'buffered-seek-rejected') {
    const match = findBufferedSeekForMessage(message);
    if (!match) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    if (match.active) settlePendingBufferedSeek('rejected');
    else engine.supersededBufferedSeek = null;
    return;
  }
  if (message.type === 'buffered-seek-boundary') {
    const match = findBufferedSeekForMessage(message);
    const pending = match?.pending || null;
    const current = engine.roles.current;
    if (!pending || !pending.reserved || !current
        || pending.generation !== message.generation
        || pending.requestId !== message.requestId
        || pending.currentStreamId !== message.streamId
        || pending.startFrame !== message.timelineFrame
        || current.streamId !== message.streamId
        || !Number.isInteger(message.bufferedFrames) || message.bufferedFrames < 0
        || !Number.isInteger(message.skippedFrames) || message.skippedFrames < 0) {
      if (match && !match.active) engine.supersededBufferedSeek = null;
      engine.diagnostics.staleMessages += 1;
      return;
    }
    engine.diagnostics.bufferedFrames.current = Math.min(
      message.bufferedFrames,
      streamingRoleCapacityFrames(current),
    );
    if (match.active) {
      engine.diagnostics.seekCapture = message.capture || null;
      engine.diagnostics.seekSilentFrames = Number(message.silentFrames) || 0;
      const committedAtMs = performance.now();
      engine.diagnostics.seekCommittedAtMs = committedAtMs;
      engine.diagnostics.firstFrameAtMs = Math.max(
        committedAtMs,
        (Number(engine.diagnostics.firstFrameAtMs) || 0) + 0.001,
      );
    }
    engine.positionFacadeAtMs = 0;
    Object.assign(engine.snapshot, {
      currentTime: message.timelineFrame / engine.sampleRate,
      requestedStartFrame: message.timelineFrame,
      renderedFrame: Math.max(0, message.timelineFrame - (Number(current.startFrame) || 0)),
      ended: false,
      readyState: 4,
    });
    if (!current.eosReceived) {
      const targetFrames = Number(current.targetBufferFrames)
        || streamingRoleCommittedCapacityFrames(current);
      refillStreamingRoleCredit(current, Math.max(
        0,
        targetFrames
          - engine.diagnostics.bufferedFrames.current
          - engine.diagnostics.inFlightFrames.current,
      ));
    }
    publishStreamingDiagnostics();
    if (match.active) settlePendingBufferedSeek('committed');
    else engine.supersededBufferedSeek = null;
    return;
  }
  if (message.type === 'seek-boundary') {
    const pendingSeek = engine.pendingSeek;
    const current = engine.roles.current;
    const continuity = engine.roles.continuity;
    if (!pendingSeek || !current || !continuity
        || pendingSeek.generation !== message.generation
        || pendingSeek.currentStreamId !== message.outgoingStreamId
        || pendingSeek.streamId !== message.incomingStreamId
        || current.streamId !== message.outgoingStreamId
        || continuity.streamId !== message.incomingStreamId
        || !Number.isInteger(message.timelineFrame) || message.timelineFrame < 0) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    const wasPaused = engine.snapshot.paused;
    engine.diagnostics.cutoverPreparedFrames = engine.diagnostics.bufferedFrames.continuity;
    continuity.boundaryNotified = true;
    continuity.seekTarget = true;
    continuity.replacementPromotion = pendingSeek.kind === 'replacement';
    takeOverStreamingCurrentRole(current, continuity, Number(message.renderedFrame) || 0);
    engine.diagnostics.seekCapture = message.capture || null;
    engine.diagnostics.seekSilentFrames = Number(message.silentFrames) || 0;
    engine.diagnostics.seekCommittedAtMs = performance.now();
    engine.diagnostics.firstFrameAtMs = 0;
    Object.assign(engine.snapshot, {
      currentTime: message.timelineFrame / engine.sampleRate,
      requestedStartFrame: pendingSeek.startFrame,
      timelineStartFrame: pendingSeek.startFrame,
      renderedFrame: message.renderedFrame,
      paused: wasPaused,
      ended: false,
      readyState: 4,
    });
    if (pendingSeek.kind === 'replacement') {
      engine.snapshot.duration = Number(continuity.track?.durationSeconds) || 0;
      engine.snapshot.src = String(continuity.track?.src || '');
    }
    engine.pendingSeek = null;
    engine.pendingPromotion = {
      generation: message.generation,
      streamId: continuity.streamId,
      kind: pendingSeek.kind || 'seek',
    };
    // A cut stream still waits for the rest of its track at the splice frame.
    const spliceFrame = engine.detached?.kind === 'splice' ? engine.detached.spliceFrame : null;
    engine.node.port.postMessage({
      type: 'expect-continuity',
      generation: message.generation,
      active: spliceFrame !== null || Boolean(engine.pendingContinuityTrack),
      ...(spliceFrame !== null ? { timelineStartFrame: spliceFrame } : {}),
    });
    refreshStreamingActiveRoles();
    const promoted = promoteStreamingContinuityStream(continuity, current, message.generation);
    if (promoted && !continuity.eosReceived) {
      grantStreamingCredit(continuity, streamingRoleCapacityFrames(continuity));
    }
    pendingSeek.resolve?.(continuity);
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'boundary') {
    const continuity = engine.roles.continuity;
    const current = engine.roles.current;
    const loopState = engine.loopContinuity;
    if (loopState?.kind === 'short-loop'
        && message.incomingStreamId === loopState.streamId
        && (message.outgoingStreamId === loopState.streamId
          || message.outgoingStreamId === current?.streamId)) {
      promoteStreamingPcmEvidence(loopState);
      engine.diagnostics.boundaryCapture = message.capture || null;
      engine.snapshot.currentTime = Math.max(
        loopState.startSeconds,
        (Number(message.timelineFrame) || 0) / engine.sampleRate,
      );
      engine.snapshot.renderedFrame = Number(message.renderedFrame) || engine.snapshot.renderedFrame;
      return;
    }
    if (!current || !continuity || message.outgoingStreamId !== current.streamId
        || message.incomingStreamId !== continuity.streamId) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    if (continuity.boundaryNotified) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    if (continuity.continuityOptions?.kind === 'splice') {
      joinStreamingSplice(current, continuity, message);
      return;
    }
    continuity.boundaryNotified = true;
    const outgoingTrackPath = String(current.track?.path || '');
    const incomingTrackPath = String(continuity.track?.path || '');
    const outgoingDuration = Number(engine.snapshot.duration)
      || Number(current.track?.durationSeconds)
      || 0;
    const renderedFrameBase = Number.isInteger(current.renderedFrameBase)
      ? current.renderedFrameBase
      : 0;
    const boundaryRenderedFrame = Number.isInteger(message.renderedFrame)
      ? message.renderedFrame
      : renderedFrameBase;
    const outgoingFrame = Math.max(
      current.startFrame,
      current.startFrame + Math.max(0, boundaryRenderedFrame - renderedFrameBase),
    );
    const outgoingPlaybackSnapshot = {
      ...engine.snapshot,
      currentTime: Math.min(
        outgoingDuration || Number.POSITIVE_INFINITY,
        outgoingFrame / engine.sampleRate,
      ),
      duration: outgoingDuration,
      src: String(current.track?.src || engine.snapshot.src || ''),
    };
    engine.diagnostics.boundaryCapture = message.capture || null;
    takeOverStreamingCurrentRole(current, continuity, boundaryRenderedFrame);
    engine.waveformReadyIdentity = null;
    const promotedLoop = continuity.continuityOptions;
    const incomingBoundaryFrames = Number(message.capture?.incoming?.frames) || 0;
    const timelineFrame = Number.isInteger(message.timelineFrame) && message.timelineFrame >= 0
      ? message.timelineFrame
      : incomingBoundaryFrames;
    const timelineStartFrame = promotedLoop && promotedLoop.kind !== 'queued-next'
      ? streamingFrames((Number(promotedLoop.startSeconds) || 0))
      : 0;
    Object.assign(engine.snapshot, {
      currentTime: timelineFrame / engine.sampleRate,
      duration: Number(continuity.track?.durationSeconds) || 0,
      src: String(continuity.track?.src || ''),
      renderedFrame: incomingBoundaryFrames,
      timelineStartFrame,
      requestedStartFrame: timelineStartFrame,
      ended: false,
    });
    refreshStreamingActiveRoles();
    engine.pendingPromotion = {
      generation: message.generation,
      streamId: continuity.streamId,
    };
    if (promotedLoop && promotedLoop.kind !== 'queued-next') {
      engine.loopContinuity = {
        ...promotedLoop,
        streamId: continuity.streamId,
        track: continuity.track,
      };
      if (promotedLoop.kind !== 'short-loop') {
        engine.pendingContinuityTrack = continuity.track;
        engine.pendingContinuityOptions = { ...promotedLoop };
      }
    }
    promoteStreamingContinuityStream(continuity, current, message.generation);
    if (typeof handleStreamingPlaybackBoundary === 'function') {
      try {
        observeStreamingFacadeCallback(handleStreamingPlaybackBoundary({
          generation: message.generation,
          outgoingStreamId: message.outgoingStreamId,
          incomingStreamId: message.incomingStreamId,
          outgoingTrackPath,
          incomingTrackPath,
          outgoingPlaybackSnapshot,
          incomingListenSession: continuity.measuredListenSession || null,
          renderedFrame: message.renderedFrame,
          continuityKind: promotedLoop?.kind || 'queued-next',
        }), 'boundary-facade-error');
      } catch (error) {
        failStreamingEngine('facade', error, 'boundary-facade-error');
      }
    }
    return;
  }
  if (message.type === 'position') {
    const current = engine.roles.current;
    if (!current || message.streamId !== current.streamId
        || !Number.isInteger(message.timelineFrame) || message.timelineFrame < 0) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    checkStreamingSocketLiveness({ readLate: streamingPageReadsLate(message) });
    if (engine.roles.current !== current) return;
    // A seek's head shows its target; another song pressed meanwhile is not yet heard, so the song that
    // still sounds runs on in the player and is the place Play here elsewhere continues.
    const seekHoldsHead = engine.pendingSeek?.currentStreamId === current.streamId
      && engine.pendingSeek.kind !== 'replacement';
    if (seekHoldsHead || streamingHeadHeld()) return;
    const timelineFrame = streamingAbsoluteTimelineFrame(current, message.timelineFrame);
    const monotonicTimelineFrame = Math.max(
      timelineFrame,
      streamingFrames((Number(engine.snapshot.currentTime) || 0)),
    );
    engine.snapshot.currentTime = monotonicTimelineFrame / engine.sampleRate;
    reportStreamingAudioOutput();
    const observedAtMs = performance.now();
    const previousObservedAtMs = Number(engine.positionFacadeAtMs) || 0;
    if (typeof handleStreamingPlaybackPosition === 'function'
        && (!previousObservedAtMs || observedAtMs - previousObservedAtMs >= 250)) {
      engine.positionFacadeAtMs = observedAtMs;
      try {
        observeStreamingFacadeCallback(handleStreamingPlaybackPosition({
          generation: message.generation,
          streamId: current.streamId,
          trackPath: String(current.track?.path || ''),
          timelineFrame: monotonicTimelineFrame,
          currentTime: engine.snapshot.currentTime,
        }), 'position-facade-error');
      } catch (error) {
        failStreamingEngine('facade', error, 'position-facade-error');
      }
    }
    return;
  }
  if (message.type === 'ended') {
    const current = engine.roles.current;
    if (!current || message.streamId !== current.streamId
        || !Number.isInteger(message.timelineFrame) || message.timelineFrame < 0
        || current.endedNotified) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    const pendingReplacement = engine.pendingSeek;
    if (pendingReplacement?.kind === 'replacement'
        && pendingReplacement.generation === message.generation
        && pendingReplacement.currentStreamId === current.streamId
        && pendingReplacement.streamId === engine.roles.continuity?.streamId) {
      if (!engine.snapshot.paused) {
        syncStreamingSoundPermission();
        engine.node.port.postMessage({ type: 'play', generation: engine.generation });
      }
      return;
    }
    current.endedNotified = true;
    endStreamingDetach();
    const timelineFrame = streamingAbsoluteTimelineFrame(current, message.timelineFrame);
    const currentTime = timelineFrame / engine.sampleRate;
    Object.assign(engine.snapshot, {
      currentTime,
      renderedFrame: message.timelineFrame,
      paused: true,
      ended: true,
      readyState: 4,
    });
    if (engine.mode !== 'error') engine.mode = 'ended';
    if (typeof handleStreamingPlaybackEnded === 'function') {
      try {
        observeStreamingFacadeCallback(handleStreamingPlaybackEnded({
          generation: message.generation,
          streamId: current.streamId,
          trackPath: String(current.track?.path || ''),
          timelineFrame,
          currentTime,
          // A successor at another sample rate cannot continue gaplessly; it starts anew.
          startNextTrackPath: engine.sampleRateChangeNext?.generation === message.generation
            ? engine.sampleRateChangeNext.path
            : '',
        }), 'ended-facade-error');
      } catch (error) {
        failStreamingEngine('facade', error, 'ended-facade-error');
      }
    }
    return;
  }
  const roleState = streamingRoleForId(message.streamId);
  if (!roleState) {
    engine.diagnostics.staleMessages += 1;
    return;
  }
  if (message.type === 'first-frame') {
    if (roleState.firstFrameNotified) {
      engine.diagnostics.staleMessages += 1;
      return;
    }
    roleState.firstFrameNotified = true;
    engine.lastHeard = null;
    markStreamingPress('audibleMs', roleState);
    if (roleState.role === 'current') engine.pendingTransportRecovery = null;
    if (!engine.diagnostics.firstFrameAtMs) {
      engine.diagnostics.firstFrameAtMs = performance.now();
    }
    const firstFrameCurrentTime = roleState.seekTarget
      ? (roleState.startFrame + Math.max(
          0,
          message.renderedFrame - roleState.renderedFrameBase,
        )) / engine.sampleRate
      : streamingAbsoluteTimelineFrame(roleState, message.renderedFrame)
        / engine.sampleRate;
    Object.assign(engine.snapshot, {
      startedAtContextTime: message.contextTime,
      renderedFrame: message.renderedFrame,
      currentTime: firstFrameCurrentTime,
      readyState: 4,
    });
    engine.mode = 'playing';
    if (roleState.role === 'current' && typeof handleStreamingPlaybackFirstFrame === 'function') {
      try {
        observeStreamingFacadeCallback(handleStreamingPlaybackFirstFrame({
          generation: message.generation,
          streamId: message.streamId,
          trackPath: String(roleState.track?.path || ''),
          renderedFrame: message.renderedFrame,
          contextTime: message.contextTime,
        }), 'first-frame-facade-error');
      } catch (error) {
        failStreamingEngine('facade', error, 'first-frame-facade-error');
      }
    }
    if (roleState.role === 'current') maybeSchedulePendingStreamingContinuity();
    return;
  }
  if (message.type === 'buffering-start') {
    if (roleState.role !== 'current' || engine.diagnostics.buffering) return;
    engine.diagnostics.buffering = true;
    engine.mode = 'buffering';
    engine.stallStartedAtMs = performance.now();
    lowerStreamingQualityCeiling(roleState.quality);
    engine.lastStallAtMs = engine.stallStartedAtMs;
    grantStreamingCredit(roleState, streamingFrames(STREAMING_MAX_CREDIT_SECONDS));
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'buffering-end') {
    if (roleState.role !== 'current' || !engine.diagnostics.buffering) return;
    engine.diagnostics.buffering = false;
    if (!engine.snapshot.paused && engine.mode !== 'error') engine.mode = 'playing';
    sendStreamingControl({
      type: 'stall-report',
      generation: roleState.generation,
      streamId: roleState.streamId,
      durationMs: Math.max(0, Math.round(performance.now() - engine.stallStartedAtMs)),
      targetBufferFrames: Number(roleState.targetBufferFrames)
        || streamingRoleCommittedCapacityFrames(roleState),
      pageVisible: typeof document === 'undefined' || document.visibilityState !== 'hidden',
    });
    publishStreamingDiagnostics();
    return;
  }
  if (message.type === 'underrun') {
    engine.diagnostics.underruns += 1;
    if (roleState.role === 'current') waitForStreamingTransport();
    if (typeof breakMeasuredListenSegment === 'function') breakMeasuredListenSegment(roleState.measuredListenSession);
    return;
  }
  if (message.type === 'consumed' && streamingWireRoleAccepted(roleState, message.role)
      && Number.isInteger(message.frames) && message.frames >= 0
      && Number.isInteger(message.bufferedFrames) && message.bufferedFrames >= 0) {
    recordStreamingRenderedPcmEvidence(roleState, message);
    if (typeof recordMeasuredStreamingFrames === 'function') {
      recordMeasuredStreamingFrames(roleState, message, engine.sampleRate);
    }
    const capacityFrames = streamingRoleCapacityFrames(roleState);
    const reconciledBufferedFrames = message.frames === 0
      ? message.bufferedFrames
      : Math.max(
        message.bufferedFrames,
        engine.diagnostics.bufferedFrames[roleState.role] - message.frames,
      );
    engine.diagnostics.bufferedFrames[roleState.role] = Math.min(
      Math.max(0, reconciledBufferedFrames),
      capacityFrames,
    );
    if (roleState.role === 'current' && !streamingHeadHeld()) {
      engine.snapshot.currentTime = Math.max(
        0,
        (Number(engine.snapshot.currentTime) || 0) + (message.frames / engine.sampleRate),
      );
      const absoluteRenderedFrame = streamingFrames(engine.snapshot.currentTime);
      engine.snapshot.renderedFrame = !roleState.seekTarget && !roleState.continuityOptions
        ? Math.max(0, absoluteRenderedFrame - Math.max(0, Number(roleState.startFrame) || 0))
        : absoluteRenderedFrame;
    }
    maybeNotifyStreamingWaveformReady();
    if (typeof maybeSwitchStreamingQuality === 'function') maybeSwitchStreamingQuality(roleState);
    if (roleState.role === 'current' && !roleState.eosReceived && message.frames > 0) {
      const pendingReplacement = engine.pendingSeek;
      const restoringReplacementCushion = pendingReplacement?.kind === 'replacement'
        && pendingReplacement.generation === engine.generation
        && pendingReplacement.currentStreamId === roleState.streamId;
      if (restoringReplacementCushion) {
        grantStreamingCredit(
          roleState,
          streamingFrames(STREAMING_REPLACEMENT_ACTIVE_OUTGOING_CUSHION_SECONDS),
        );
      } else {
        const targetFrames = Number(roleState.targetBufferFrames)
          || streamingRoleCommittedCapacityFrames(roleState);
        const missingFrames = Math.max(
          0,
          targetFrames
            - engine.diagnostics.bufferedFrames.current
            - engine.diagnostics.inFlightFrames.current,
        );
        refillStreamingRoleCredit(roleState, missingFrames);
      }
    }
  }
}

function knownStreamingSampleRate(track) {
  return streamingEngineState().trackSampleRates?.get(String(track?.path || '')) || 0;
}

// The track says its format (its name is an opaque reference). A CUE track's `cue:` name has none:
// the server encodes its segment at the chosen step (owner rule, 2026-11-22), an MP3 sheet's
// segment staying MP3. Owner decisions (2026-12-08, 2026-12-09): FLAC, MP3, and OGG, Opus, AAC, WavPack
// and TTA the client decodes travel as themselves; the server sends any other file as FLAC of its audio.
function streamingTrackFormat(track) {
  return track?.cueSegmentRef ? 'cue' : String(track?.fileFormat || '').toLowerCase();
}

function streamingTrackBitsPerSecond(track) {
  const sizeBytes = Number(streamingEngineState().trackFormats?.get(String(track?.path || ''))?.sizeBytes) || 0;
  const durationSeconds = Number(track?.durationSeconds) || 0;
  return sizeBytes > 0 && durationSeconds > 0 ? (sizeBytes * 8) / durationSeconds : 0;
}

// Whether the track travels as its own bytes: an MP3, or an OGG, Opus, AAC, WavPack or TTA whose codec
// (named by its rate probe) the client decodes.
function streamingTrackSendsOwnBytes(track) {
  const engine = streamingEngineState();
  if (streamingTrackFormat(track) === 'mp3') return true;
  const codec = engine.trackFormats?.get(String(track?.path || ''))?.codec;
  return STREAMING_OWN_AUDIO_CODECS.includes(codec) && Boolean(engine.encodedCodecs?.includes(codec));
}

// The steps a track may stream at, best first, with the bits per second each sends (null: unknown).
function streamingQualitySteps(track) {
  const format = streamingTrackFormat(track);
  const sourceBits = streamingTrackBitsPerSecond(track) || null;
  if (streamingTrackSendsOwnBytes(track)) {
    // Its own bytes step down only to a rate below its own: never up, and an MP3 never to 320k.
    return [['original', sourceBits], ...(format === 'mp3' ? ['192', '128'] : ['320', '192', '128'])
      .filter((step) => sourceBits > STREAMING_STEP_BITS_PER_SECOND[step] * STREAMING_MP3_STEP_DOWN_MARGIN)
      .map((step) => [step, STREAMING_STEP_BITS_PER_SECOND[step]])];
  }
  if (!format) return [['original', sourceBits]];
  const originalBits = format === 'flac' || format === 'cue' || sourceBits === null
    ? sourceBits
    : Math.max(sourceBits, STREAMING_FLAC_OF_AUDIO_BITS_PER_SECOND);
  return [['original', originalBits],
    ...['320', '192', '128'].map((step) => [step, STREAMING_STEP_BITS_PER_SECOND[step]])];
}

// The lowest-numbered step a start may take: each stall lowers it one step below the step that
// stalled, and each minute without a stall lets it climb one step back.
function streamingQualityCeiling() {
  const engine = streamingEngineState();
  const lastStallAtMs = Number(engine.lastStallAtMs) || 0;
  if (!lastStallAtMs) return 0;
  const sinceStallMs = Math.max(0, performance.now() - lastStallAtMs);
  return Math.max(0, Math.max(1, Number(engine.qualityCeiling) || 0)
    - Math.floor(sinceStallMs / STREAMING_RECENT_STALL_MS));
}

function lowerStreamingQualityCeiling(stalledQuality) {
  const engine = streamingEngineState();
  const stalledStep = Math.max(0, STREAMING_QUALITY_LADDER.indexOf(stalledQuality || 'original'));
  engine.qualityCeiling = Math.min(
    STREAMING_QUALITY_LADDER.length - 1,
    Math.max(streamingQualityCeiling(), stalledStep + 1),
  );
}

// Chosen at a track's start or a seek only: the playing track keeps its step, so it never glitches.
function chooseStreamingQuality(track) {
  const engine = streamingEngineState();
  if (!engine.encodedCodecs?.includes('mp3')) return 'original';
  if (engine.roles.current?.track?.path === track?.path) {
    return engine.roles.current.quality || 'original';
  }
  const steps = streamingQualitySteps(track);
  const preference = engine.qualityPreference;
  if (preference === 'original') return 'original';
  if (STREAMING_QUALITY_LADDER.includes(preference)) {
    const preferred = STREAMING_QUALITY_LADDER.indexOf(preference);
    const ownBytes = streamingTrackSendsOwnBytes(track);
    return (steps.find(([step, bits]) => (step === 'original'
      ? ownBytes && !(bits > STREAMING_STEP_BITS_PER_SECOND[preference] * STREAMING_MP3_STEP_DOWN_MARGIN)
      : STREAMING_QUALITY_LADDER.indexOf(step) >= preferred)) || steps.at(-1))[0];
  }
  const ceiling = streamingQualityCeiling();
  const allowed = steps.filter(([step]) => STREAMING_QUALITY_LADDER.indexOf(step) >= ceiling);
  const candidates = allowed.length ? allowed : [steps.at(-1)];
  const transferSeconds = (Number(engine.transferMs) || 0) / 1000;
  if (!transferSeconds) return candidates[0][0];
  const measuredBitsPerSecond = (engine.transferBytes * 8) / transferSeconds;
  // A step of unknown rate (a track whose size was not read) is taken as fitting.
  return (candidates.find(([, bits]) => bits === null
    || bits * STREAMING_REQUIRED_HEADROOM <= measuredBitsPerSecond) || candidates.at(-1))[0];
}

// A track choosing its step from the measured connection needs its size, which the probe reads. An
// MP3 needs it only when the connection or a stall could step it below its own bytes.
function streamingQualityNeedsTrackSize(track) {
  const engine = streamingEngineState();
  const format = streamingTrackFormat(track);
  if (!format || !engine.encodedCodecs?.includes('mp3')
      || STREAMING_QUALITY_LADDER.includes(engine.qualityPreference)
      || !(Number(track?.durationSeconds) > 0) || streamingTrackBitsPerSecond(track) > 0) {
    return false;
  }
  const transferSeconds = (Number(engine.transferMs) || 0) / 1000;
  if (!streamingTrackSendsOwnBytes(track)) return transferSeconds > 0;
  const measuredBitsPerSecond = transferSeconds ? (engine.transferBytes * 8) / transferSeconds : Infinity;
  return streamingQualityCeiling() > 0
    || measuredBitsPerSecond < STREAMING_STEP_BITS_PER_SECOND['320'] * STREAMING_REQUIRED_HEADROOM;
}

// The format a remembered rate is kept for: a library's MP3s and FLACs often differ (Sandbox1,
// 2026-12-08: an MP3 after a 48 kHz FLAC was opened at 48 kHz, refused and opened again).
function streamingRateFormat(track) {
  const format = String(track?.fileFormat || '').toLowerCase();
  return /^[a-z0-9]{1,8}$/.test(format) ? format : '';
}

function validStreamingSampleRate(value) {
  const rate = Number(value);
  return Number.isInteger(rate) && rate >= 8_000 && rate <= 192_000 ? rate : 0;
}

function storedStreamingFormatRates() {
  try {
    const stored = JSON.parse(typeof getLocalStorageItem === 'function'
      ? getLocalStorageItem(STREAMING_RATE_BY_FORMAT_STORAGE_KEY) || '{}' : '{}');
    return stored && typeof stored === 'object' && !Array.isArray(stored) ? stored : {};
  } catch {
    return {};
  }
}

function rememberStreamingFormatRate(format, sampleRate) {
  if (!format || !validStreamingSampleRate(sampleRate) || typeof setLocalStorageItem !== 'function') return;
  const { [format]: _previous, ...others } = storedStreamingFormatRates();
  const kept = Object.entries(others).slice(-(STREAMING_RATE_FORMAT_LIMIT - 1));
  setLocalStorageItem(STREAMING_RATE_BY_FORMAT_STORAGE_KEY,
    JSON.stringify(Object.fromEntries([...kept, [format, sampleRate]])));
}

// The rate the library scanned for the track (its row carries it), else the rate the server named for
// its reference, else the rate this browser last played its format at, else the rate of the song
// loaded now, else the last one this browser played; 0 when it has played none. An idle graph's rate
// is no evidence: it was itself built on a guess.
function rememberedStreamingSampleRate(track = null) {
  const scanned = validStreamingSampleRate(track?.sampleRate);
  if (scanned) return scanned;
  const engine = streamingEngineState();
  const referenced = engine.referenceSampleRates?.get(String(track?.path || '')) || 0;
  if (referenced) return referenced;
  const format = streamingRateFormat(track);
  const formatRate = format ? validStreamingSampleRate(storedStreamingFormatRates()[format]) : 0;
  if (formatRate) return formatRate;
  if (engine.roles.current && engine.sampleRate) return engine.sampleRate;
  return typeof getLocalStorageItem === 'function'
    ? validStreamingSampleRate(getLocalStorageItem(STREAMING_SAMPLE_RATE_STORAGE_KEY))
    : 0;
}

// The native rate a playback reference's answer named, used only as the start's guess: the probe
// still owns the rate (and size) a stream is chosen by.
function rememberStreamingReferenceRate(path, sampleRate) {
  if (!path || !validStreamingSampleRate(sampleRate)) return;
  const engine = streamingEngineState();
  engine.referenceSampleRates ??= new Map();
  if (engine.referenceSampleRates.size >= STREAMING_MAX_KNOWN_TRACK_RATES) engine.referenceSampleRates.clear();
  engine.referenceSampleRates.set(String(path), sampleRate);
}

function guessedStreamingSampleRate() {
  return rememberedStreamingSampleRate() || STREAMING_GUESSED_SAMPLE_RATE;
}

function streamingPlaybackRate(track) {
  const engine = streamingEngineState();
  const nativeRate = knownStreamingSampleRate(track);
  if (chooseStreamingQuality(track) === 'original') return nativeRate;
  return engine.trackFormats?.get(String(track?.path || ''))?.fallbackSampleRate || nativeRate;
}

function rememberStreamingTrackFormat(path, sampleRate, format) {
  const engine = streamingEngineState();
  engine.trackSampleRates ??= new Map();
  engine.trackFormats ??= new Map();
  if (engine.trackSampleRates.size >= STREAMING_MAX_KNOWN_TRACK_RATES) {
    engine.trackSampleRates.clear();
    engine.trackFormats.clear();
  }
  engine.trackSampleRates.set(path, sampleRate);
  if (format) engine.trackFormats.set(path, format);
}

function settleStreamingSampleRateProbe(requestId, sampleRate, format = null) {
  const engine = streamingEngineState();
  if (engine.authorityCheck?.requestId === requestId) {
    const { prepared } = engine.authorityCheck;
    engine.authorityCheck = null;
    markStreamingPress('metadataMs', prepared);
    cutOverToAuthorizedStreamingTrack(prepared);
    return;
  }
  const probe = engine.sampleRateProbes?.get(requestId);
  if (!probe) return;
  engine.sampleRateProbes.delete(requestId);
  if (sampleRate > 0) rememberStreamingTrackFormat(probe.path, sampleRate, format);
  probe.resolve(sampleRate);
}

function requestStreamingSampleRate(track) {
  const known = knownStreamingSampleRate(track);
  if (known) return Promise.resolve(known);
  const engine = streamingEngineState();
  engine.sampleRateProbes ??= new Map();
  engine.nextSampleRateProbeId = (Number(engine.nextSampleRateProbeId) || 0) + 1;
  const requestId = engine.nextSampleRateProbeId;
  return new Promise((resolve) => {
    const probe = { path: String(track?.path || ''), name: streamingTrackName(track), resolve, socket: null };
    engine.sampleRateProbes.set(requestId, probe);
    if (!sendStreamingProbe(requestId, probe)) settleStreamingSampleRateProbe(requestId, 0);
  });
}

// How a control names its song: by its playback reference (a CUE track's `cue:` path names no
// file, its reference names the segment), else by the opaque reference the server gave it, else by its path.
function streamingTrackName(track) {
  if (track?.playbackRef) return { playbackRef: String(track.playbackRef) };
  const trackId = String(track?.trackId || '');
  return trackId ? { track: trackId } : { path: String(track?.path || '') };
}

// A probe sent to a socket that died without closing (a press on another song after the
// network returned waited forever) goes again on the socket that replaces it.
function sendStreamingProbe(requestId, probe) {
  probe.socket = streamingEngineState().socket;
  return sendStreamingControl({ type: 'probe', requestId, ...probe.name });
}

/** Probes still waiting that went to another socket go again on [socket], now open. */
function resendStreamingProbes(socket) {
  for (const [requestId, probe] of streamingEngineState().sampleRateProbes || []) {
    if (probe.socket !== socket) sendStreamingProbe(requestId, probe);
  }
}

async function retireStreamingAudioGraph() {
  const engine = streamingEngineState();
  const { context, node } = engine;
  engine.context = null;
  engine.node = null;
  engine.sampleRate = 0;
  if (node) {
    node.port.postMessage({ type: 'stop', generation: engine.generation, reason: 'sample-rate-change' });
    node.disconnect();
  }
  await context?.close();
}

// Asks the server, every STREAMING_REACHABILITY_TICK_MS while [socket] still tries to connect,
// whether it answers. An answer (not a tunnel's 5xx) replaces the attempt with a fresh one on the
// short deadline.
function probeStreamingReachability(socket) {
  if (typeof fetch !== 'function') return 0;
  let asking = false;
  const timer = setInterval(async () => {
    const engine = streamingEngineState();
    if (engine.socket !== socket || !streamingSocketConnecting(socket) || !engine.detached) {
      clearInterval(timer);
      return;
    }
    if (asking || performance.now() - socket.connectStartedMs < STREAMING_REACHABILITY_MIN_HANG_MS) return;
    asking = true;
    try {
      const response = await askStreamingServer();
      // Nothing answered, or a tunnel without its server did (502/530): not reachable yet.
      if (!response || response.status >= 500 || engine.socket !== socket || !streamingSocketConnecting(socket)) return;
      clearInterval(timer);
      engine.detached.abandonedConnects = 0;
      abandonStreamingConnectingSocket(socket);
      // The next attempt is on the network that answers: it is left to connect.
      engine.detached.probedReconnect = true;
      reconnectStreamingTransport();
    } finally {
      asking = false;
    }
  }, STREAMING_REACHABILITY_TICK_MS);
  return timer;
}

// Asks the server for the playback state: its response, or null when nothing answered in time.
async function askStreamingServer() {
  const abort = typeof AbortController === 'function' ? new AbortController() : null;
  const deadline = window.setTimeout(() => abort?.abort(), STREAMING_REACHABILITY_PROBE_MS);
  try {
    return await fetch('/playback/state', { cache: 'no-store', credentials: 'same-origin', signal: abort?.signal });
  } catch (_error) {
    return null;
  } finally {
    window.clearTimeout(deadline);
  }
}

// Opens the engine's playback socket; queued controls wait for it to open.
function connectStreamingSocket() {
  const engine = streamingEngineState();
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const socket = new WebSocket(`${protocol}//${window.location.host}/playback/pcm?heartbeat=${STREAMING_HEARTBEAT_MS}${streamingSocketClientQuery()}`);
  socket.binaryType = 'arraybuffer';
  const probed = Boolean(engine.detached?.probedReconnect);
  // An attempt begun once the server answered gets the longest deadline: Chromium delays a page's
  // sockets by seconds after its failed handshakes, and giving such a delayed attempt up counts as
  // one more failure, so short deadlines kept every attempt failing for as long as 16 s after the
  // network was back (and the queue's next song never came).
  const doublings = probed ? STREAMING_CONNECT_DEADLINE_DOUBLINGS
    : Math.min(Number(engine.detached?.abandonedConnects) || 0, STREAMING_CONNECT_DEADLINE_DOUBLINGS);
  const connectDeadline = engine.detached
    ? window.setTimeout(() => abandonStreamingConnectingSocket(socket, { timedOut: true }),
      STREAMING_CONNECT_DEADLINE_MS * 2 ** doublings)
    : 0;
  socket.connectStartedMs = performance.now();
  if (engine.detached) engine.detached.probedReconnect = false;
  const reachabilityProbe = engine.detached && !probed ? probeStreamingReachability(socket) : 0;
  socket.onopen = () => {
    window.clearTimeout(connectDeadline);
    clearInterval(reachabilityProbe);
    socket.lastHeardMs = performance.now();
    watchStreamingSocketLiveness(socket);
    flushStreamingControls();
    resendStreamingProbes(socket);
    keepStreamingSocketAlive(socket);
    if (engine.socket === socket) resumeStreamingTransport();
  };
  socket.onerror = (event) => {
    if (engine.socket !== socket) return;
    const detail = event?.error?.message || event?.message || 'Playback socket error';
    engine.diagnostics.lastSocketError = {
      message: String(detail),
      atMs: performance.now(),
    };
    publishStreamingDiagnostics();
  };
  socket.onclose = (event) => {
    window.clearTimeout(connectDeadline);
    clearInterval(reachabilityProbe);
    if (engine.expectedSocketClose === socket) {
      engine.expectedSocketClose = null;
      return;
    }
    if (engine.socket !== socket) return;
    void recoverUnexpectedStreamingSocketClose(socket, event)
      .catch((error) => console.error('Streaming socket recovery failed', error));
  };
  socket.onmessage = ({ data }) => {
    socket.lastHeardMs = performance.now();
    if (data instanceof ArrayBuffer) {
      handleStreamingFrame(data);
      return;
    }
    if (typeof data !== 'string') return;
    try {
      handleStreamingControl(JSON.parse(data));
    } catch (error) {
      failStreamingEngine('socket', error, 'json-protocol-error');
    }
  };
  engine.socket = socket;
  engine.pendingControls ??= [];
  watchStreamingNetwork();
  return socket;
}

async function prepareStreamingPlaybackEngine(sampleRate = 0) {
  const engine = streamingEngineState();
  const audioGraphReady = !sampleRate
    || (engine.context && engine.node && engine.sampleRate === sampleRate);
  if (audioGraphReady && engine.socket) return;
  if (engine.preparePromise) {
    await engine.preparePromise;
    return prepareStreamingPlaybackEngine(sampleRate);
  }
  const preparation = (async () => {
    const AudioContextType = window.AudioContext || window.webkitAudioContext;
    let context = null;
    let node = null;
    let socket = null;
    try {
      // The socket connects while the audio graph is built.
      if (!engine.socket) {
        socket = connectStreamingSocket();
        // A song waiting to reopen keeps its open for this socket, as a lost reconnect keeps it.
        if (engine.detached?.kind !== 'reopen') engine.pendingControls = [];
        engine.nextStreamId ??= 1;
      }
      if (!audioGraphReady) {
        await retireStreamingAudioGraph();
        // 'playback' asks for large output buffers; the default suits games and calls.
        context = new AudioContextType({ sampleRate, latencyHint: 'playback' });
        engine.context = context;
        engine.sampleRate = sampleRate;
        if (typeof observeBrowserPlaybackAudioContext === 'function') {
          observeBrowserPlaybackAudioContext(context);
        }
        await context.audioWorklet.addModule(STREAMING_WORKLET_URL);
        node = new AudioWorkletNode(context, STREAMING_PROCESSOR_NAME, {
          numberOfInputs: 0,
          numberOfOutputs: 1,
          outputChannelCount: [2],
          ...(typeof playbackSoundPermission === 'function'
            ? { processorOptions: { awaitsPermission: true } } : {}),
        });
        node.connect(context.destination);
        node.port.onmessage = ({ data }) => handleStreamingWorkletMessage(data);
        connectStreamingSilenceRelay(node);
        syncStreamingSoundPermission(node);
        node.onprocessorerror = (event) => {
          if (engine.node !== node) return;
          failStreamingEngine('processor', event, 'processor-error');
        };
        engine.node = node;
        engine.backingCapacityFrames = initialStreamingBackingCapacities();
      }
      if (socket) engine.mode = 'prepared';
    } catch (error) {
      if (engine.socket === socket) engine.socket = null;
      if (engine.node === node) engine.node = null;
      if (context && engine.context === context) {
        engine.context = null;
        engine.sampleRate = 0;
      }
      engine.mode = 'stopped';
      const cleanupErrors = [];
      if (socket) {
        try {
          engine.expectedSocketClose = socket;
          socket.close();
        } catch (cleanupError) {
          cleanupErrors.push(cleanupError);
        }
      }
      if (node) {
        try {
          node.disconnect();
        } catch (cleanupError) {
          cleanupErrors.push(cleanupError);
        }
      }
      if (context) {
        try {
          await context.close();
        } catch (cleanupError) {
          cleanupErrors.push(cleanupError);
        }
      }
      if (cleanupErrors.length) error.cleanupErrors = cleanupErrors;
      throw error;
    }
  })();
  engine.preparePromise = preparation;
  try {
    return await preparation;
  } finally {
    if (engine.preparePromise === preparation) engine.preparePromise = null;
  }
}

// The page's idle moment readies what a first press needs: verified decoders (so the first song
// streams compressed), the socket, and an audio graph at the likely rate (so its open goes out at
// the press). The graph stays suspended, rendering nothing, until a press resumes it. Inside the
// APK the native engine plays, so only the socket is readied there.
async function prepareIdleStreamingPlayback() {
  const engine = streamingEngineState();
  if (typeof isInsideAndroidShell === 'function' && isInsideAndroidShell()) {
    await prepareStreamingPlaybackEngine();
    return;
  }
  if (typeof ensureStreamingDecoders === 'function') void ensureStreamingDecoders();
  const startRequestId = engine.startRequestId;
  await prepareStreamingPlaybackEngine(guessedStreamingSampleRate());
  if (engine.startRequestId === startRequestId && !engine.pendingStart && !engine.roles.current
      && engine.context?.state === 'running') {
    await engine.context.suspend();
  }
}

function openStreamingRole(role, track, startFrame = 0, continuityOptions = null, quality = chooseStreamingQuality(track)) {
  const engine = streamingEngineState();
  const roleState = {
    role,
    track,
    generation: engine.generation,
    streamId: engine.nextStreamId,
    startFrame,
    renderedFrameBase: role === 'current' ? 0 : null,
    openedAtMs: 0,
    nextSequence: 0,
    metadataAccepted: false,
    continuityOptions,
    quality,
    backingCapacityFrames: ensureStreamingBackingCapacities()[role],
  };
  if (role === 'continuity') {
    const capacityFrames = streamingRoleCapacityFrames(roleState);
    const requestedFrames = continuityOptions?.kind === 'queued-next'
      ? streamingFrames(STREAMING_QUEUED_NEXT_PREPARE_SECONDS)
      : continuityOptions?.kind === 'seek'
        ? streamingFrames(STREAMING_SEEK_PREPARE_SECONDS)
      : continuityOptions?.kind === 'short-loop'
        ? Math.max(1, (streamingFrames(continuityOptions.endSeconds) - startFrame))
        : capacityFrames;
    roleState.targetBufferFrames = Math.min(capacityFrames, requestedFrames);
    roleState.continuityIdentity = streamingContinuityIdentity(track, continuityOptions);
  }
  engine.nextStreamId += 1;
  engine.roles[role] = roleState;
  if (role === 'current') resetStreamingPcmEvidence(roleState, { clearAll: true });
  else {
    engine.pcmEvidenceByStream ??= new Map();
    engine.pcmEvidenceByStream.set(roleState.streamId, createStreamingPcmEvidence(roleState));
  }
  engine.diagnostics.bufferedFrames[role] = 0;
  engine.diagnostics.inFlightFrames[role] = 0;
  refreshStreamingActiveRoles();
  roleState.openedAtMs = performance.now();
  followStreamingPress(roleState);
  const cached = takePrimedStreamingTrack(roleState);
  if (cached) {
    // A kept track plays with no server stream; its metadata follows as the server's would.
    roleState.local = true;
    roleState.cachedTrack = cached;
    engine.diagnostics.cachedStarts = (Number(engine.diagnostics.cachedStarts) || 0) + 1;
    queueMicrotask(() => deliverCachedStreamingRole(roleState));
    return roleState;
  }
  const accepted = sendStreamingControl({
    type: 'open',
    generation: roleState.generation,
    streamId: roleState.streamId,
    role,
    ...streamingTrackName(track),
    startFrame,
    sampleRate: engine.sampleRate,
    durationSeconds: Number(track.durationSeconds) || 0,
    ...(engine.encodedCodecs?.length ? { codecs: engine.encodedCodecs, seekTable: true } : {}),
    ...(roleState.quality && roleState.quality !== 'original' ? { quality: roleState.quality } : {}),
    ...streamingClientSendTime(),
  });
  if (!accepted) {
    if (engine.roles[role] === roleState) engine.roles[role] = null;
    engine.diagnostics.bufferedFrames[role] = 0;
    engine.diagnostics.inFlightFrames[role] = 0;
    engine.deferredCreditFrames ??= { current: 0, continuity: 0 };
    engine.deferredCreditFrames[role] = 0;
    refreshStreamingActiveRoles();
    return null;
  }
  return roleState;
}

// A whole stream from the track's first frame is kept for the next time it plays.
// Keeps a whole track once it is heard. A successor prepared ahead waits until it is promoted, so
// a song fetched and then skipped is never kept as recently played.
function keepStreamingWire(wire, eos, role) {
  // A CUE track's path and length stay the same when a correction moves it, so its bytes are never kept.
  if (wire.serverless || wire.streamStart !== 0 || !wire.bytes || wire.track?.cueSegmentRef
      || typeof keepStreamingCachedTrack !== 'function') return;
  if (role !== 'current') {
    wire.keepWhenHeard = eos;
    return;
  }
  wire.keepWhenHeard = null;
  keepStreamingCachedTrack(streamingTrackCacheKey(wire.track, wire.quality), {
    codec: wire.codec,
    sampleRate: streamingEngineState().sampleRate,
    skipFrames: wire.initialSkip,
    totalFrames: wire.initialTotal,
    authoritativeTotalFrames: eos.authoritativeTotalFrames,
    table: wire.table,
    bytes: wire.bytes.slice(0, wire.size),
  });
}

function keepHeardStreamingWire(roleState) {
  const wire = roleState?.encoded?.wire;
  if (wire?.keepWhenHeard) keepStreamingWire(wire, wire.keepWhenHeard, 'current');
}

// Loads `track` from the cache before a role opens it, so the open itself stays synchronous.
// No caller waits past the deadline: a browser cache that is slow or never answers leaves the
// track to stream from the server, and a late answer still primes it for a later open.
async function primeStreamingCachedTrack(track) {
  const engine = streamingEngineState();
  const key = streamingTrackCacheKey(track, chooseStreamingQuality(track));
  engine.primedTracks ??= new Map();
  if (engine.primedTracks.has(key)) return;
  const priming = loadStreamingCachedTrack(key).then((entry) => {
    if (!entry) return;
    engine.primedTracks.set(key, entry);
    while (engine.primedTracks.size > STREAMING_PRIMED_TRACKS) {
      engine.primedTracks.delete(engine.primedTracks.keys().next().value);
    }
    // Its rate is known, so its start needs no probe.
    rememberStreamingTrackFormat(String(track.path || ''), entry.sampleRate, {
      fallbackSampleRate: 0,
      sizeBytes: entry.bytes.length,
    });
  });
  let deadline = 0;
  await Promise.race([
    priming,
    new Promise((resolve) => {
      deadline = setTimeout(resolve, STREAMING_CACHED_TRACK_PRIME_DEADLINE_MS);
    }),
  ]);
  clearTimeout(deadline);
}

function mayPrimeStreamingCachedTrack() {
  return typeof loadStreamingCachedTrack === 'function';
}

// The kept track `roleState` opens and where its start decodes from, or null to stream it.
function takePrimedStreamingTrack(roleState) {
  const engine = streamingEngineState();
  if (!engine.primedTracks?.size || typeof streamingTrackCacheKey !== 'function') return null;
  const entry = engine.primedTracks.get(streamingTrackCacheKey(roleState.track, roleState.quality));
  if (!entry || entry.sampleRate !== engine.sampleRate || !engine.encodedCodecs?.includes(entry.codec)) return null;
  const window = roleState.startFrame === 0
    ? { prefixBytes: 0, byteOffset: 0, skipFrames: entry.skipFrames, totalFrames: entry.totalFrames }
    : entry.table && lookupStreamingSeekTable(entry.table, {
      initialSkip: entry.skipFrames,
      initialTotal: entry.totalFrames,
      streamStart: 0,
      target: roleState.startFrame,
      receivedBytes: entry.bytes.length,
      ended: true,
    });
  return window ? { entry, window } : null;
}

function deliverCachedStreamingRole(roleState) {
  if (!streamingRoleIsLive(roleState)) return;
  const { entry, window } = roleState.cachedTrack;
  const eos = {
    type: 'eos',
    generation: roleState.generation,
    streamId: roleState.streamId,
    role: roleState.role,
    emittedFrames: entry.authoritativeTotalFrames,
    authoritativeTotalFrames: entry.authoritativeTotalFrames,
  };
  roleState.cachedWire = {
    streamId: null,
    serverless: true,
    codec: entry.codec,
    track: roleState.track,
    quality: roleState.quality,
    streamStart: 0,
    initialSkip: entry.skipFrames,
    initialTotal: entry.totalFrames,
    nextSequence: 0,
    creditedBytes: 0,
    lastArrivalMs: 0,
    receivedBytes: entry.bytes.length,
    bytes: entry.bytes,
    size: entry.bytes.length,
    table: entry.table,
    eos,
    followers: new Set(),
  };
  handleStreamingControl({
    type: 'metadata',
    generation: roleState.generation,
    streamId: roleState.streamId,
    role: roleState.role,
    sampleRate: entry.sampleRate,
    channels: 2,
    codec: entry.codec,
    skipFrames: window.skipFrames,
    totalFrames: window.totalFrames,
    initialCreditBytes: 0,
    provisionalTotalFrames: entry.authoritativeTotalFrames,
    requestedStartFrame: roleState.startFrame,
    timelineStartFrame: roleState.startFrame,
  });
  const { encoded } = roleState;
  if (!encoded || encoded.wire !== roleState.cachedWire) return;
  if (window.prefixBytes > 0) encoded.queue.push(entry.bytes.subarray(0, window.prefixBytes));
  encoded.queue.push(entry.bytes.subarray(window.byteOffset));
  encoded.queuedBytes = encoded.queue.reduce((total, chunk) => total + chunk.length, 0);
  encoded.eos = eos;
  void pumpStreamingEncodedRole(roleState);
}

// A seek inside the bytes the current stream already received decodes here, with no round trip:
// a continuity role reading the same server stream from the seek table's window.
function openLocalStreamingSeekRole(current, startFrame, continuityOptions) {
  const engine = streamingEngineState();
  const wire = current.encoded?.wire;
  // A seek still waiting gives way to this one. A cut-over already handed to the audio thread can't,
  // and a seek that gives a switch up asks the server as before.
  const pending = engine.pendingSeek;
  if (pending && (pending.prepareSent || pending.kind === 'replacement')) return null;
  // A lost stream's bytes end at its splice: only a detached player, which splices there, reads them.
  if (!wire?.bytes || !wire.table
      || (wire.lost && !wire.eos && !engine.detached)) return null;
  const window = lookupStreamingSeekTable(wire.table, {
    initialSkip: wire.initialSkip,
    initialTotal: wire.initialTotal,
    streamStart: wire.streamStart,
    target: startFrame,
    receivedBytes: wire.size,
    ended: Boolean(wire.eos),
  });
  if (!window) return null;
  const roleState = {
    role: 'continuity',
    track: current.track,
    generation: engine.generation,
    streamId: engine.nextStreamId,
    startFrame,
    renderedFrameBase: null,
    openedAtMs: performance.now(),
    nextSequence: 0,
    metadataAccepted: true,
    local: true,
    continuityOptions,
    quality: current.quality,
    backingCapacityFrames: ensureStreamingBackingCapacities().continuity,
    provisionalTotalFrames: current.provisionalTotalFrames,
    timelineStartFrame: startFrame,
  };
  roleState.targetBufferFrames = Math.min(
    streamingRoleCapacityFrames(roleState),
    streamingFrames(STREAMING_SEEK_PREPARE_SECONDS),
    Math.max(0, roleState.provisionalTotalFrames - startFrame),
  );
  roleState.continuityIdentity = streamingContinuityIdentity(current.track, continuityOptions);
  engine.nextStreamId += 1;
  engine.roles.continuity = roleState;
  engine.pcmEvidenceByStream ??= new Map();
  engine.pcmEvidenceByStream.set(roleState.streamId, createStreamingPcmEvidence(roleState));
  engine.diagnostics.bufferedFrames.continuity = 0;
  engine.diagnostics.inFlightFrames.continuity = 0;
  engine.diagnostics.localSeeks = (Number(engine.diagnostics.localSeeks) || 0) + 1;
  refreshStreamingActiveRoles();
  createStreamingEncodedRole(roleState, {
    codec: current.encoded.codec,
    skipFrames: window.skipFrames,
    totalFrames: window.totalFrames,
  }, wire);
  const { encoded } = roleState;
  const kept = wire.bytes;
  if (window.prefixBytes > 0) encoded.queue.push(kept.slice(0, window.prefixBytes));
  if (wire.size > window.byteOffset) encoded.queue.push(kept.slice(window.byteOffset, wire.size));
  encoded.queuedBytes = encoded.queue.reduce((total, chunk) => total + chunk.length, 0);
  if (wire.eos) encoded.eos = wire.eos;
  grantStreamingInitialCredit(roleState);
  return roleState;
}

// A song's waveform is asked for once the server has answered its open: built at the press, it
// held the server's CPU while the song was still starting.
function loadStreamingWaveformOnceOpened(roleState) {
  if (roleState.metadataAccepted) loadStreamingTrackWaveform(roleState.track);
  else roleState.waveformOnOpen = true;
}

function loadStreamingTrackWaveform(track) {
  if (typeof loadPlayingWaveformPeaks !== 'function') return;
  try {
    const playingWaveform = loadPlayingWaveformPeaks(
      String(track?.path || ''),
      streamingEngineState().generation,
    );
    if (playingWaveform && typeof playingWaveform.catch === 'function') {
      void playingWaveform.catch(() => {});
    }
  } catch (_error) {
    // Waveform loading is optional and must never interrupt playback.
  }
}

// The pressed track already decoded to follow the playing one. A kept track opens as ever.
function preparedStreamingSuccessor(track, startSeconds) {
  const engine = streamingEngineState();
  const prepared = engine.roles.continuity;
  return !engine.pendingSeek
    && !(startSeconds > 0)
    && prepared?.continuityOptions?.kind === 'queued-next'
    && prepared.metadataAccepted
    && !prepared.local
    && prepared.startFrame === 0
    && prepared.track?.path === track.path
    && prepared.quality === chooseStreamingQuality(track)
    ? prepared
    : null;
}

// A press refreshes the listener's authority, as the open it saves would have. Until the server
// answers, the track stays the queued successor, which nothing cuts over to, behind a reservation
// that also keeps it from following the old song's end. A refusal closes the socket, as an open's.
function requestPreparedStreamingAuthority(prepared) {
  const engine = streamingEngineState();
  engine.nextSampleRateProbeId = (Number(engine.nextSampleRateProbeId) || 0) + 1;
  const requestId = engine.nextSampleRateProbeId;
  engine.authorityCheck = { requestId, prepared };
  followStreamingPress(prepared, true);
  return sendStreamingControl({
    type: 'probe', requestId, ...streamingTrackName(prepared.track), authorityOnly: true, ...streamingClientSendTime(),
  });
}

function cutOverToAuthorizedStreamingTrack(prepared) {
  const engine = streamingEngineState();
  const pending = engine.pendingSeek;
  // A later press, a pause or a seek took the switch over.
  if (pending?.kind !== 'replacement' || pending.streamId !== prepared.streamId) return;
  if (engine.roles.continuity !== prepared) {
    engine.pendingSeek = null;
    // Already playing: the old song reached its end before the press reached the worklet.
    if (engine.roles.current === prepared) pending.resolve?.(prepared);
    // Its stream went while the server answered.
    else void startStreamingTrack(prepared.track, { restartReason: 'prepared song gone' }).then(pending.resolve, pending.reject);
    return;
  }
  prepared.continuityOptions = { kind: 'seek', startSeconds: 0, endSeconds: 0 };
  prepared.continuityIdentity = streamingContinuityIdentity(prepared.track, prepared.continuityOptions);
  prepared.targetBufferFrames = Math.min(
    prepared.targetBufferFrames,
    streamingFrames(STREAMING_REPLACEMENT_PREPARE_SECONDS),
  );
  maybeGrantDeferredReplacementCredit();
  maybePrepareStreamingSeek(prepared);
}

// A start until its song's role opens: a socket lost meanwhile leaves the start to open it there.
// It names its song from the press on, while the song's rate is still asked too.
function startBrowserStreamingTrack(track, options = {}) {
  const engine = streamingEngineState();
  const pending = { autoplay: options.autoplay !== false, track };
  engine.pendingStart = pending;
  const start = openBrowserStreamingTrack(track, options, pending).finally(() => {
    if (engine.pendingStart === pending) engine.pendingStart = null;
  });
  // A start refused for its guessed rate runs again only once this one has settled.
  engine.startInFlight = start;
  return start;
}

const STREAMING_UNNAMED_START = 'not named';

// Why a song starts afresh, for the console: every start the player makes by itself names its reason. A start
// that names none, such as a press, is told only when it ends the playing audio. A switch that keeps the song
// sounding never comes here. Names no song.
function noteStreamingFreshStart(track, startSeconds, reason) {
  const engine = streamingEngineState();
  const current = engine.roles.current;
  const endsSound = Boolean(current) && engine.snapshot.paused === false;
  if (reason === STREAMING_UNNAMED_START && !endsSound) return;
  console.info(`[AlbumHaven][Playback] A song starts afresh: ${JSON.stringify({
    reason,
    endsSound,
    sameSong: current ? current.track?.path === track.path : null,
    playedToSeconds: Number(engine.snapshot.currentTime) || 0,
    startSeconds,
    generation: engine.generation,
    transport: streamingTransportState(engine),
    connectionsLost: Number(engine.diagnostics.transportDetaches) || 0,
  })}`);
}

async function openBrowserStreamingTrack(track, {
  startSeconds = 0,
  autoplay = true,
  allowSuspendedAutoplayFallback = false,
  onAutoplayStarted = null,
  keepTransportRecovery = false,
  keepDetached = false,
  restartReason = STREAMING_UNNAMED_START,
} = {}, pending = null) {
  const engine = streamingEngineState();
  settlePendingBufferedSeek('superseded', { retainForAcknowledgement: true });
  if (!keepTransportRecovery) engine.pendingTransportRecovery = null;
  engine.startRequestId = (Number(engine.startRequestId) || 0) + 1;
  const startRequestId = engine.startRequestId;
  // A start while the network is still gone (or the server not yet back) waits for the next socket
  // as an offline seek past the received audio does: it opens on whichever socket connects next,
  // with no second press. Any other start leaves the lost socket's audio behind.
  const detached = engine.detached;
  if (detached && !keepDetached && engine.socket?.readyState !== WebSocket.OPEN) {
    detached.kind = 'reopen';
    detached.spliceFrame = null;
    if (autoplay) retryStreamingConnection();
  } else if (!keepDetached) {
    endStreamingDetach();
  }
  if (mayPrimeStreamingCachedTrack()) {
    await primeStreamingCachedTrack(track);
    if (engine.startRequestId !== startRequestId) return null;
  }
  const canPrepareReplacement = () => {
    const current = engine.roles.current;
    const pendingPromotion = engine.pendingPromotion;
    // Promoted audio sounds from its boundary, before its first-frame report and the server's answer.
    const promotionAllowsReplacement = !pendingPromotion
      || (pendingPromotion.generation === engine.generation
        && pendingPromotion.streamId === current?.streamId);
    return autoplay
      // A restart at the place a lost socket left is a fresh start: the jump already paused the old
      // audio, so no switch from it could sound, even once the next socket opened meanwhile.
      && !keepDetached
      && current
      && (engine.diagnostics.firstFrameAtMs > 0 || current.boundaryNotified === true)
      && engine.node
      // Detached, a press waits silent at its place for the next socket.
      && !engine.detached
      && engine.socket?.readyState === WebSocket.OPEN
      && !engine.snapshot.paused
      && promotionAllowsReplacement;
  };
  // A switch to a track's start can open at this rate; the server refuses a wrong one.
  if (canPrepareReplacement() && !knownStreamingSampleRate(track)
      && (startSeconds > 0 || chooseStreamingQuality(track) !== 'original')) {
    await requestStreamingSampleRate(track);
    if (engine.startRequestId !== startRequestId) return null;
  }
  preparedReplacement: {
    // The playing song sounds until the pressed one does, however little of it is left, and a
    // press during a switch or seek takes over its cut-over.
    if (!canPrepareReplacement()
        || (knownStreamingSampleRate(track)
          && streamingPlaybackRate(track) !== engine.sampleRate)) break preparedReplacement;
    while (engine.pendingSeek?.prepareSent) {
      const made = await streamingCutoverSettled(engine.pendingSeek);
      if (engine.startRequestId !== startRequestId) return null;
      // Given up, it may still have reached the worklet: only a fresh start is sure of what sounds.
      if (!made) break preparedReplacement;
    }
    if (!canPrepareReplacement()
        || !streamingOutgoingAudioPlays(engine, engine.roles.current)) break preparedReplacement;
    cancelStreamingWaveformGeneration(engine.generation);
    const prepared = preparedStreamingSuccessor(track, startSeconds);
    if (prepared) {
      if (!requestPreparedStreamingAuthority(prepared)) return null;
      // Until then it follows nothing: not the old song's end, not as an album's next track.
      engine.node.port.postMessage({ type: 'expect-continuity', generation: engine.generation, active: false });
    } else if (engine.roles.continuity
        && !closeStreamingContinuityRole('replacement-target')) return null;
    settlePendingStreamingCutover(new Error('Prepared track replacement was superseded'));
    engine.pendingSeek = null;
    // A seek held for the promotion's answer belonged to the song this press leaves.
    if (engine.pendingPromotion) engine.pendingPromotion.requestedSeekSeconds = null;
    engine.pendingContinuityTrack = null;
    engine.pendingContinuityOptions = null;
    engine.loopContinuity = null;
    engine.waveformReadyIdentity = null;
    const startFrame = streamingFrames(Math.max(0, startSeconds));
    const replacement = prepared || openStreamingRole('continuity', track, startFrame, {
      kind: 'seek', startSeconds: Math.max(0, startSeconds), endSeconds: Math.max(0, startSeconds),
    });
    if (!replacement) return null;
    loadStreamingWaveformOnceOpened(replacement);
    if (!prepared) {
      replacement.targetBufferFrames = Math.min(
        streamingRoleCapacityFrames(replacement),
        streamingFrames(STREAMING_REPLACEMENT_PREPARE_SECONDS),
      );
    }
    const completion = new Promise((resolve, reject) => {
      engine.pendingSeek = {
        generation: engine.generation,
        currentStreamId: engine.roles.current.streamId,
        streamId: replacement.streamId,
        startFrame,
        prepareSent: false,
        kind: 'replacement',
        resolve,
        reject,
      };
    });
    engine.node.port.postMessage({
      type: 'reserve-seek', generation: engine.generation,
      streamId: replacement.streamId, timelineStartFrame: startFrame,
    });
    return completion;
  }
  if (engine.roles.current || engine.roles.continuity) {
    cancelStreamingWaveformGeneration(engine.generation);
  }
  const activeStop = engine.stopPromise;
  if (activeStop) {
    try {
      await activeStop;
    } catch (error) {
      engine.diagnostics.lastCleanupError = {
        name: error?.name || 'Error',
        message: error?.message || String(error),
      };
    }
  }
  if (engine.startRequestId !== startRequestId) return null;
  engine.lifecycleEpoch ??= 0;
  const lifecycleEpoch = engine.lifecycleEpoch;
  // An open names the codecs this browser decodes. One sent before they are known gets FLAC (no raw
  // audio is ever sent), which the metadata check cannot accept yet: a song restored at page load
  // waits for the check the idle moment started. Once known, no start waits for it again.
  if (!engine.encodedCodecs && typeof ensureStreamingDecoders === 'function') {
    try {
      await ensureStreamingDecoders();
    } catch (error) {
      if (engine.startRequestId !== startRequestId) return null;
      throw error;
    }
    if (engine.startRequestId !== startRequestId || engine.lifecycleEpoch !== lifecycleEpoch) return null;
  }
  let sampleRate = 0;
  // Only a start that is to sound guesses, and only from a rate this browser has played: nobody
  // waits on a paused one (a restore), whose refused guess would leave a second generation that
  // never draws its waveform while paused; and a blind guess would cost its own refused open.
  const guessedSampleRate = autoplay && !knownStreamingSampleRate(track)
    && chooseStreamingQuality(track) === 'original' && !streamingQualityNeedsTrackSize(track)
    ? rememberedStreamingSampleRate(track)
    : 0;
  try {
    if (guessedSampleRate) {
      sampleRate = guessedSampleRate;
    } else {
      await prepareStreamingPlaybackEngine();
      await requestStreamingSampleRate(track);
      sampleRate = streamingPlaybackRate(track);
    }
    if (engine.startRequestId === startRequestId && !sampleRate) {
      throw new Error('The track sample rate could not be read');
    }
  } catch (error) {
    if (engine.startRequestId !== startRequestId) return null;
    throw error;
  }
  if (engine.startRequestId !== startRequestId
      || engine.lifecycleEpoch !== lifecycleEpoch) return null;
  const oldRoles = [engine.roles.current, engine.roles.continuity].filter(Boolean);
  const heard = engine.roles.current;
  if (heard?.firstFrameNotified && engine.snapshot.paused === false) {
    engine.lastHeard = getSoundingStreamingPlayback();
  }
  noteStreamingFreshStart(track, startSeconds, restartReason);
  for (const roleState of oldRoles) {
    if (!closeStreamingRoleStream(roleState, 'replacement')) return null;
  }
  engine.generation += 1;
  engine.positionFacadeAtMs = 0;
  engine.roles.current = null;
  engine.roles.continuity = null;
  engine.pendingContinuityTrack = null;
  engine.pendingContinuityOptions = null;
  engine.pendingPromotion = null;
  settlePendingStreamingCutover(new Error('Prepared track replacement was superseded'));
  engine.pendingSeek = null;
  engine.loopContinuity = null;
  engine.waveformReadyIdentity = null;
  engine.mode = 'starting';
  engine.resumeSound = null;
  engine.diagnostics.firstFrameAtMs = 0;
  // A resume's marks exist only once a song resumes: the diagnostics written with every position stay small.
  delete engine.diagnostics.resumedAtMs;
  delete engine.diagnostics.resumeFirstFrameAtMs;
  engine.diagnostics.buffering = false;
  resetStreamingPcmEvidence(null, { clearAll: true });
  engine.diagnostics.bufferedFrames = { current: 0, continuity: 0 };
  engine.diagnostics.inFlightFrames = { current: 0, continuity: 0 };
  engine.deferredCreditFrames = { current: 0, continuity: 0 };
  try {
    await prepareStreamingPlaybackEngine(sampleRate);
  } catch (error) {
    if (engine.startRequestId !== startRequestId) return null;
    throw error;
  }
  if (engine.startRequestId !== startRequestId
      || engine.lifecycleEpoch !== lifecycleEpoch) return null;
  const startFrame = streamingFrames(Math.max(0, startSeconds));
  Object.assign(engine.snapshot, {
    currentTime: Math.max(0, startSeconds),
    duration: Number(track.durationSeconds) || 0,
    paused: true,
    ended: false,
    src: track.src || '',
    readyState: 0,
    sampleRate: engine.sampleRate,
    requestedStartFrame: startFrame,
    timelineStartFrame: startFrame,
  });
  // A socket lost while this start was on its way left the old song's splice behind: this song
  // opens whole, on whichever socket connects next.
  if (engine.detached && !keepDetached) {
    engine.detached.kind = 'reopen';
    engine.detached.spliceFrame = null;
  }
  const current = openStreamingRole('current', track, startFrame);
  if (!current) return null;
  current.autoplay = autoplay;
  if (engine.pendingStart === pending) engine.pendingStart = null;
  if (guessedSampleRate) current.guessedStart = { startSeconds: Math.max(0, startSeconds), autoplay };
  loadStreamingWaveformOnceOpened(current);
  engine.node.port.postMessage({
    type: 'configure',
    generation: engine.generation,
    sampleRate: engine.sampleRate,
    currentCapacityFrames: streamingFrames(engine.limits.currentSeconds),
    continuityCapacityFrames: streamingFrames(engine.limits.continuitySeconds),
    startupBufferFrames: streamingFrames(STREAMING_INITIAL_PLAYBACK_CUSHION_SECONDS),
  });
  if (!autoplay) {
    if (engine.context.state !== 'suspended') {
      await engine.context.suspend();
    }
    if (engine.startRequestId !== startRequestId || engine.roles.current !== current) return null;
    if (engine.mode !== 'error') engine.mode = 'paused';
    return current;
  }
  const autoplayContext = engine.context;
  const autoplayNode = engine.node;
  const autoplayLifecycleEpoch = engine.lifecycleEpoch;
  const autoplayGeneration = engine.generation;
  const resumePromise = resumeStreamingPlayback(startRequestId, onAutoplayStarted, current);
  let resumeSettled = false;
  let fallbackRetained = false;
  let settlementTimer = null;
  const trackedResumePromise = resumePromise.then((resumed) => {
    resumeSettled = true;
    return resumed;
  });
  void trackedResumePromise.catch((error) => {
    const rejectedRestoreIsCurrent = fallbackRetained
      && engine.context === autoplayContext
      && engine.node === autoplayNode
      && engine.lifecycleEpoch === autoplayLifecycleEpoch
      && engine.generation === autoplayGeneration
      && engine.startRequestId === startRequestId
      && engine.roles.current === current
      && engine.mode === 'paused'
      && engine.snapshot.paused === true
      && autoplayContext?.state === 'suspended';
    if (rejectedRestoreIsCurrent) {
      failStreamingEngine('context', error, 'context-resume-error');
    }
  });
  if (allowSuspendedAutoplayFallback) {
    try {
      await Promise.race([
        trackedResumePromise,
        new Promise((resolve) => {
          settlementTimer = window.setTimeout(resolve, STREAMING_RESTORE_AUTOPLAY_SETTLEMENT_MS);
        }),
      ]);
    } finally {
      if (settlementTimer !== null) window.clearTimeout(settlementTimer);
    }
    if (!resumeSettled) {
      const fallbackOwnsStart = engine.startRequestId === startRequestId;
      const blockedRestoreIsCurrent = fallbackOwnsStart
        && engine.context === autoplayContext
        && engine.node === autoplayNode
        && engine.lifecycleEpoch === autoplayLifecycleEpoch
        && engine.generation === autoplayGeneration
        && engine.roles.current === current
        && engine.mode !== 'error'
        && autoplayContext?.state === 'suspended';
      if (!blockedRestoreIsCurrent) return null;
      engine.mode = 'paused';
      fallbackRetained = true;
      return current;
    }
  }
  const resumed = await trackedResumePromise;
  if (engine.startRequestId !== startRequestId) return null;
  if (!resumed || engine.roles.current !== current) {
    const blockedRestoreIsCurrent = allowSuspendedAutoplayFallback
      && !resumed
      && engine.context === autoplayContext
      && engine.node === autoplayNode
      && engine.lifecycleEpoch === autoplayLifecycleEpoch
      && engine.generation === autoplayGeneration
      && engine.roles.current === current
      && engine.mode !== 'error'
      && autoplayContext?.state === 'suspended';
    if (!blockedRestoreIsCurrent) return null;
    engine.mode = 'paused';
    return current;
  }
  return current;
}

async function pauseBrowserStreaming() {
  const engine = streamingEngineState();
  reportUnheardStreamingPress('paused');
  const startRequestId = engine.startRequestId = (Number(engine.startRequestId) || 0) + 1;
  if (!engine.context || !engine.node) return;
  engine.resumeSound = null;
  settlePendingBufferedSeek('superseded', { retainForAcknowledgement: true });
  engine.snapshot.paused = true;
  pauseStreamingReconnect();
  engine.node.port.postMessage({ type: 'pause', generation: engine.generation });
  if (engine.pendingSeek?.kind === 'replacement') {
    const currentTrack = engine.roles.current?.track;
    const startSeconds = engine.snapshot.currentTime;
    settlePendingStreamingCutover();
    engine.pendingSeek = null;
    // Reconfigure the clock too: the replacement boundary may already be queued.
    return startStreamingTrack(currentTrack, { startSeconds, autoplay: false, restartReason: 'paused during a switch' });
  }
  // Silenced for Play here elsewhere: the fade is still in the output and must be heard out first.
  if (engine.outputDrain) {
    await engine.outputDrain;
    if (engine.startRequestId !== startRequestId) return;
  }
  await engine.context.suspend();
  if (engine.startRequestId === startRequestId && engine.mode !== 'error') engine.mode = 'paused';
}

/** [onFirstSound]: called once, on the resumed song's first audible rendered frame; a pause, seek, start or
 * cleanup before then drops it. */
async function resumeBrowserStreaming(
  expectedStartRequestId = null,
  onPlaybackStarted = null,
  expectedCurrentRole = null,
  onFirstSound = null,
) {
  const engine = streamingEngineState();
  const startRequestId = expectedStartRequestId
    ?? (Number(engine.startRequestId) || 0);
  const pendingRecovery = engine.pendingTransportRecovery;
  if (pendingRecovery && !engine.context && !engine.roles.current) {
    // Held until the restart plays: one lost before it opens keeps the place.
    delete engine.diagnostics.lastError;
    const recovered = await startStreamingTrack(pendingRecovery.track, {
      startSeconds: pendingRecovery.startSeconds,
      autoplay: true,
      onAutoplayStarted: onPlaybackStarted,
      keepTransportRecovery: true,
    });
    return Boolean(recovered && !engine.snapshot.paused);
  }
  if (!engine.context || !engine.node) await prepareStreamingPlaybackEngine();
  if ((Number(engine.startRequestId) || 0) !== startRequestId) return false;
  const context = engine.context;
  const node = engine.node;
  const lifecycleEpoch = engine.lifecycleEpoch;
  const generation = engine.generation;
  if (!context) return false;
  await context.resume();
  if (engine.context !== context || engine.node !== node
      || engine.lifecycleEpoch !== lifecycleEpoch || engine.generation !== generation
      || context.state !== 'running'
    || (Number(engine.startRequestId) || 0) !== startRequestId
      || (expectedCurrentRole !== null
        && (engine.roles.current !== expectedCurrentRole || engine.mode === 'error'))) {
    return false;
  }
  if (engine.snapshot.paused === false) return true;
  if (expectedStartRequestId === null) {
    engine.startRequestId = (Number(engine.startRequestId) || 0) + 1;
  }
  syncStreamingSoundPermission(node);
  // Diagnostics: a resume's first audible frame is stamped when the processor reports it
  // ([recordStreamingRenderedPcmEvidence]). A start's autoplay posts its play here too, before its song ever
  // sounded: only a song that already sounded resumes.
  if (engine.roles.current?.firstFrameNotified) {
    engine.diagnostics.resumedAtMs = performance.now();
    engine.diagnostics.resumeFirstFrameAtMs = 0;
  }
  engine.resumeSound = typeof onFirstSound === 'function' && engine.roles.current
    ? { streamId: engine.roles.current.streamId, onFirstSound }
    : null;
  node.port.postMessage({ type: 'play', generation });
  engine.snapshot.paused = false;
  resumeStreamingReconnect();
  maybeGrantDeferredReplacementCredit();
  maybeSchedulePendingStreamingContinuity();
  engine.deferredCreditFrames ??= { current: 0, continuity: 0 };
  for (const role of ['current', 'continuity']) {
    const roleState = engine.roles[role];
    const deferredFrames = engine.deferredCreditFrames[role];
    engine.deferredCreditFrames[role] = 0;
    if (!roleState || deferredFrames <= 0) continue;
    const grantedFrames = grantStreamingCredit(roleState, deferredFrames);
    engine.deferredCreditFrames[role] = deferredFrames - grantedFrames;
  }
  if (engine.mode !== 'error' && engine.roles.current) {
    engine.mode = engine.roles.current.firstFrameNotified ? 'playing' : 'starting';
  }
  if (typeof onPlaybackStarted === 'function') onPlaybackStarted();
  return true;
}
async function seekBrowserStreaming(seconds) {
  const engine = streamingEngineState();
  engine.diagnostics.seekRequestedAtMs = performance.now();
  // Stopped by a lost connection: the seek moves the place the next play starts at.
  const held = engine.pendingTransportRecovery;
  if (held && !engine.roles.current) {
    held.startSeconds = Math.max(0, Number(seconds) || 0);
    engine.snapshot.currentTime = held.startSeconds;
    publishStreamingDiagnostics();
    return null;
  }
  const currentTrack = engine.roles.current?.track;
  if (!currentTrack || !engine.node) return;
  const current = engine.roles.current;
  if (!current) return null;
  reportUnheardStreamingPress('seek');
  engine.resumeSound = null;
  settlePendingBufferedSeek('superseded', { retainForAcknowledgement: true });
  if (engine.pendingPromotion) {
    const pendingPromotion = engine.pendingPromotion;
    if (pendingPromotion.generation === engine.generation
        && pendingPromotion.streamId === current.streamId
        && current.boundaryNotified === true) {
      pendingPromotion.requestedSeekSeconds = Math.max(0, Number(seconds) || 0);
    }
    return null;
  }
  const startSeconds = Math.max(0, Number(seconds) || 0);
  const startFrame = streamingFrames(startSeconds);
  const detached = engine.detached;
  const offline = Boolean(detached) && engine.socket?.readyState !== WebSocket.OPEN;
  if (offline && !seekStreamingAudioHere(detached, startFrame)) {
    return jumpWhileDetached(currentTrack, startSeconds);
  }
  // The next socket is open: the seek asks it, and no splice is needed any more.
  if (detached && !offline) endStreamingDetach();
  const currentFrame = Math.round(
    Math.max(0, Number(engine.snapshot.currentTime) || 0) * engine.sampleRate,
  );
  const queuedContinuity = engine.roles.continuity;
  const bufferedSeekEligible = !offline
    && queuedContinuity?.continuityOptions?.kind === 'queued-next'
    && engine.diagnostics.bufferedFrames.continuity > 0
    && !engine.snapshot.paused
    && !engine.loopContinuity
    && !engine.pendingSeek
    && !engine.supersededBufferedSeek
    && startFrame >= currentFrame
    && startFrame - currentFrame < streamingRoleCapacityFrames(current)
    && startFrame - currentFrame < engine.diagnostics.bufferedFrames.current
    && startFrame < Math.round((Number(engine.snapshot.duration) || 0) * engine.sampleRate);
  if (bufferedSeekEligible) {
    const requestId = engine.nextBufferedSeekRequestId =
      (Number(engine.nextBufferedSeekRequestId) || 0) + 1;
    const outcome = new Promise((resolve) => {
      engine.pendingBufferedSeek = {
        generation: engine.generation,
        currentStreamId: current.streamId,
        requestId,
        startFrame,
        resolve,
      };
    });
    engine.diagnostics.seekRequestedAtMs = performance.now();
    engine.diagnostics.seekCapture = null;
    engine.diagnostics.seekSilentFrames = null;
    engine.diagnostics.seekCommittedAtMs = 0;
    engine.snapshot.requestedStartFrame = startFrame;
    engine.snapshot.currentTime = startSeconds;
    engine.node.port.postMessage({
      type: 'reserve-buffered-seek',
      generation: engine.generation,
      requestId,
      streamId: current.streamId,
      timelineFrame: startFrame,
    });
    publishStreamingDiagnostics();
    const result = await outcome;
    if (result === 'committed') return current;
    if (result === 'superseded') return null;
    if (engine.generation !== current.generation
        || engine.roles.current !== current) return null;
  }
  cancelStreamingWaveformGeneration(engine.generation);
  // A switch of the song's step gives way; the seek opens at the step it was switching to.
  const switchedQuality = typeof takeStreamingQualitySwitch === 'function' ? takeStreamingQualitySwitch() : null;
  const staleContinuity = engine.roles.continuity;
  const pendingQueuedOptions = engine.pendingContinuityOptions?.kind === 'queued-next'
    ? engine.pendingContinuityOptions
    : null;
  const activeQueuedOptions = staleContinuity?.continuityOptions?.kind === 'queued-next'
    ? staleContinuity.continuityOptions
    : null;
  const queuedTrack = pendingQueuedOptions
    ? engine.pendingContinuityTrack
    : activeQueuedOptions
      ? staleContinuity.track
      : null;
  const queuedOptions = (pendingQueuedOptions || activeQueuedOptions)
    ? { ...(pendingQueuedOptions || activeQueuedOptions) }
    : null;
  if (staleContinuity) {
    if (!closeStreamingRoleStream(staleContinuity, 'seek-replaced')) return null;
    engine.node.port.postMessage({
      type: 'drop-continuity',
      generation: staleContinuity.generation,
      streamId: staleContinuity.streamId,
    });
    engine.roles.continuity = null;
    engine.diagnostics.bufferedFrames.continuity = 0;
    engine.diagnostics.inFlightFrames.continuity = 0;
    engine.deferredCreditFrames.continuity = 0;
    refreshStreamingActiveRoles();
  }
  engine.positionFacadeAtMs = 0;
  engine.pendingContinuityTrack = queuedTrack;
  engine.pendingContinuityOptions = queuedOptions;
  engine.loopContinuity = null;
  engine.waveformReadyIdentity = null;
  const seekOptions = { kind: 'seek', startSeconds, endSeconds: startSeconds };
  const replacement = (!switchedQuality && openLocalStreamingSeekRole(current, startFrame, seekOptions))
    || (offline ? null : openStreamingRole('continuity', currentTrack, startFrame, seekOptions, switchedQuality || undefined));
  if (!replacement) return offline ? jumpWhileDetached(currentTrack, startSeconds) : null;
  // Audio read from a cut stream ends where the stream from the next socket will join it.
  if (offline && detached.spliceFrame !== null) endStreamingEncodedRoleAt(replacement, detached.spliceFrame);
  // A seek gives up the switch it interrupts: that press is cancelled, which is no playback failure.
  settlePendingStreamingCutover(Object.assign(
    new Error('Prepared track replacement was superseded by a seek'), { cancelledPress: true },
  ));
  engine.pendingSeek = {
    generation: engine.generation,
    currentStreamId: current.streamId,
    streamId: replacement.streamId,
    startFrame,
    prepareSent: false,
  };
  engine.node.port.postMessage({
    type: 'reserve-seek',
    generation: engine.generation,
    streamId: replacement.streamId,
    timelineStartFrame: startFrame,
  });
  engine.diagnostics.seekCapture = null;
  engine.diagnostics.seekSilentFrames = null;
  engine.diagnostics.seekCommittedAtMs = 0;
  engine.snapshot.requestedStartFrame = startFrame;
  engine.snapshot.currentTime = startSeconds;
  publishStreamingDiagnostics();
  return replacement;
}

async function scheduleBrowserStreamingContinuity(track, options = {}) {
  const engine = streamingEngineState();
  if (!engine.roles.current) return null;
  if (mayPrimeStreamingCachedTrack()) {
    await primeStreamingCachedTrack(track);
    if (!engine.roles.current) return null;
  }
  const normalized = normalizeStreamingContinuityOptions(options);
  if (normalized.kind === 'queued-next') {
    // Most albums share one rate, so an unknown track is opened at this rate and
    // the server refuses it if wrong. Only a stream stepped down to MP3 needs its rate first.
    if (!knownStreamingSampleRate(track) && chooseStreamingQuality(track) !== 'original') {
      return await requestStreamingSampleRate(track)
        ? scheduleStreamingContinuity(track, normalized)
        : null;
    }
    if (knownStreamingSampleRate(track) && streamingPlaybackRate(track) !== engine.sampleRate) {
      leaveStreamingTrackForRateChange(track);
      return null;
    }
  }
  const identity = streamingContinuityIdentity(track, normalized);
  if (engine.roles.continuity?.continuityIdentity === identity) {
    const prepared = engine.roles.continuity;
    // A queue that changed under the prepared successor may change whether it is consecutive.
    if (normalized.kind === 'queued-next'
        && prepared.continuityOptions.consecutiveAlbumBoundary !== normalized.consecutiveAlbumBoundary) {
      prepared.continuityOptions = normalized;
      engine.node.port.postMessage({
        type: 'expect-continuity',
        generation: engine.generation,
        active: true,
        consecutiveAlbumBoundary: normalized.consecutiveAlbumBoundary,
      });
    }
    return prepared;
  }
  // A switch of the playing song's step holds the role: the next song waits for it, and a loop takes the
  // role from a switch not yet cut.
  if (engine.qualitySwitch && (engine.qualitySwitch.streamId === null
      || engine.roles.continuity?.streamId === engine.qualitySwitch.streamId)
      && (normalized.kind === 'queued-next'
        || !giveUpStreamingQualitySwitch('loop', performance.now(), { restoreQueued: false }))) {
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = normalized;
    return null;
  }
  if (engine.pendingPromotion || engine.detached) {
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = normalized;
    // Offline, the song's end waits for its successor; a splice keeps its own expectation.
    if (engine.detached?.kind === 'offline' && normalized.kind === 'queued-next') {
      engine.node.port.postMessage({ type: 'expect-continuity', generation: engine.generation, active: true });
    }
    return null;
  }
  if (!protectedQueuedContinuityReady(engine, engine.roles.current, normalized)) {
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = normalized;
    return null;
  }
  if (!engine.diagnostics.firstFrameAtMs
      && engine.roles.current?.boundaryNotified !== true) {
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = normalized;
    return null;
  }
  if (engine.roles.continuity
      && normalized.kind === 'queued-next'
      && engine.roles.continuity.continuityOptions?.kind === 'queued-next') {
    engine.pendingContinuityTrack = track;
    engine.pendingContinuityOptions = normalized;
    return null;
  }
  if (engine.roles.continuity && !closeStreamingContinuityRole('continuity-replaced')) {
    return null;
  }
  const startFrame = streamingFrames(normalized.startSeconds);
  const continuity = openStreamingRole('continuity', track, startFrame, normalized);
  if (!continuity) return null;
  if (normalized.kind === 'queued-next') {
    engine.node.port.postMessage({
      type: 'expect-continuity',
      generation: engine.generation,
      active: true,
      consecutiveAlbumBoundary: normalized.consecutiveAlbumBoundary,
    });
  }
  if (normalized.kind !== 'queued-next') {
    engine.loopContinuity = {
      ...normalized,
      streamId: continuity.streamId,
      track,
    };
    engine.node.port.postMessage({
      type: 'set-loop',
      generation: engine.generation,
      active: true,
      kind: normalized.kind,
      startFrame,
      endFrame: streamingFrames(normalized.endSeconds),
      retainedStreamId: continuity.streamId,
    });
  }
  return continuity;
}

function setBrowserStreamingLoop(active, startSeconds = 0, endSeconds = 0) {
  const engine = streamingEngineState();
  if (!engine.node) return;
  const loop = engine.loopContinuity;
  const continuity = engine.roles.continuity;
  const message = {
    type: 'set-loop',
    generation: engine.generation,
    active: Boolean(active),
  };
  if (!active && loop) {
    message.kind = loop.kind;
    message.startFrame = streamingFrames(Math.max(0, startSeconds));
    message.endFrame = streamingFrames(Math.max(0, endSeconds));
    message.retainedStreamId = loop.streamId;
    if (continuity?.streamId === loop.streamId) {
      if (!closeStreamingContinuityRole('loop-disabled', { releaseWorklet: false })) return false;
    }
    engine.loopContinuity = null;
    engine.pendingContinuityTrack = null;
    engine.pendingContinuityOptions = null;
  } else if (active && continuity) {
    message.kind = loop?.kind || continuity.continuityOptions?.kind || 'long-loop';
    message.startFrame = streamingFrames(Math.max(0, startSeconds));
    message.endFrame = streamingFrames(Math.max(0, endSeconds));
    message.retainedStreamId = continuity.streamId;
  }
  engine.node.port.postMessage(message);
  return true;
}

async function cleanupStreamingResources(reason, {
  preserveError = false,
  preserveSnapshot = false,
  socketAlreadyClosed = false,
} = {}) {
  const engine = streamingEngineState();
  const roles = [engine.roles.current, engine.roles.continuity].filter(Boolean);
  const node = engine.node;
  const socket = engine.socket;
  const context = engine.context;
  reportUnheardStreamingPress('stopped');
  if (roles.length || engine.waveformReadyIdentity) {
    cancelStreamingWaveformGeneration(engine.generation);
  }
  settlePendingBufferedSeek('superseded');
  discardSupersededBufferedSeek();
  settlePendingStreamingCutover(new Error(`Prepared track replacement stopped: ${reason}`));
  for (const requestId of [...(engine.sampleRateProbes?.keys() || [])]) {
    settleStreamingSampleRateProbe(requestId, 0);
  }
  engine.context = null;
  engine.node = null;
  engine.socket = null;
  engine.sampleRate = 0;
  engine.lastHeard = null;
  engine.roles.current = null;
  engine.roles.continuity = null;
  engine.pendingContinuityTrack = null;
  engine.pendingContinuityOptions = null;
  engine.pendingPromotion = null;
  engine.pendingSeek = null;
  engine.loopContinuity = null;
  engine.waveformReadyIdentity = null;
  engine.pendingControls = [];
  engine.deferredCreditFrames = { current: 0, continuity: 0 };
  endStreamingDetach();
  const lostStreamIds = engine.lostStreamIds;
  engine.lostStreamIds = null;
  sweepStreamingEncodedDecoders();
  if (!preserveError) {
    engine.mode = 'stopped';
    delete engine.diagnostics.lastError;
  }
  engine.resumeSound = null;
  engine.diagnostics.firstFrameAtMs = 0;
  // A resume's marks exist only once a song resumes: the diagnostics written with every position stay small.
  delete engine.diagnostics.resumedAtMs;
  delete engine.diagnostics.resumeFirstFrameAtMs;
  engine.diagnostics.buffering = false;
  resetStreamingPcmEvidence(null, { clearAll: true });
  engine.diagnostics.bufferedFrames = { current: 0, continuity: 0 };
  engine.diagnostics.inFlightFrames = { current: 0, continuity: 0 };
  engine.diagnostics.activeRoles = [];
  Object.assign(engine.snapshot, {
    currentTime: preserveSnapshot ? engine.snapshot.currentTime : 0,
    duration: preserveSnapshot ? engine.snapshot.duration : 0,
    paused: true,
    ended: false,
    src: preserveSnapshot ? engine.snapshot.src : '',
    readyState: 0,
  });
  const cleanupErrors = [];
  if (socket && !socketAlreadyClosed && socket.readyState === WebSocket.OPEN) {
    for (const roleState of roles) {
      if (lostStreamIds?.has(roleState.streamId)) continue;
      try {
        socket.send(JSON.stringify({
          type: 'close',
          generation: roleState.generation,
          streamId: roleState.streamId,
          reason,
        }));
      } catch (error) {
        cleanupErrors.push(error);
      }
    }
  }
  if (node) {
    try {
      node.port.postMessage({ type: 'stop', generation: engine.generation, reason });
    } catch (error) {
      cleanupErrors.push(error);
    }
    try {
      node.disconnect();
    } catch (error) {
      cleanupErrors.push(error);
    }
  }
  if (socket && !socketAlreadyClosed) {
    try {
      engine.expectedSocketClose = socket;
      socket.close();
    } catch (error) {
      cleanupErrors.push(error);
    }
  }
  if (context) {
    try {
      await context.close();
    } catch (error) {
      cleanupErrors.push(error);
    }
  }
  if (cleanupErrors.length) {
    throw new AggregateError(cleanupErrors, 'Streaming cleanup failed');
  }
}

function beginStreamingCleanup(reason, options = {}) {
  const engine = streamingEngineState();
  if (engine.stopPromise) return engine.stopPromise;
  engine.lifecycleEpoch = (engine.lifecycleEpoch || 0) + 1;
  const cleanup = (async () => {
    const preparation = engine.preparePromise;
    if (preparation) {
      try {
        await preparation;
      } catch (_error) {
        // Preparation owns partial-resource cleanup and preserves the original rejection.
      }
    }
    await cleanupStreamingResources(reason, options);
  })();
  engine.stopPromise = cleanup;
  const clearStopPromise = () => {
    if (engine.stopPromise === cleanup) engine.stopPromise = null;
  };
  void cleanup.then(clearStopPromise, clearStopPromise);
  return cleanup;
}

async function stopBrowserStreaming(reason = 'stopped', options = {}) {
  streamingEngineState().pendingTransportRecovery = null;
  return beginStreamingCleanup(reason, options);
}
// Opened: its song has a stream (or a lost socket's restart held for the next Play). A reloaded page's
// paused restore is not opened until its role opens.
function browserStreamingOpened() {
  const engine = streamingEngineState();
  return Boolean(engine.roles.current || engine.pendingTransportRecovery);
}

function getBrowserStreamingSnapshot() {
  const engine = streamingEngineState();
  return {
    ...engine.snapshot,
    mode: engine.mode,
    generation: engine.generation,
    diagnostics: {
      ...engine.diagnostics,
      bufferedFrames: { ...engine.diagnostics.bufferedFrames },
      inFlightFrames: { ...engine.diagnostics.inFlightFrames },
      activeRoles: [...engine.diagnostics.activeRoles],
      pcmEvidence: engine.diagnostics.pcmEvidence ? {
        ...engine.diagnostics.pcmEvidence,
        samples: [...engine.diagnostics.pcmEvidence.samples],
      } : null,
      renderedPcmEvidence: engine.diagnostics.renderedPcmEvidence ? {
        ...engine.diagnostics.renderedPcmEvidence,
        samples: [...engine.diagnostics.renderedPcmEvidence.samples],
      } : null,
      roleOpenedAtMs: {
        current: Number(engine.roles.current?.openedAtMs || 0),
        continuity: Number(engine.roles.continuity?.openedAtMs || 0),
      },
      pendingSeek: engine.pendingSeek ? {
        generation: engine.pendingSeek.generation,
        currentStreamId: engine.pendingSeek.currentStreamId,
        streamId: engine.pendingSeek.streamId,
        startFrame: engine.pendingSeek.startFrame,
        prepareSent: Boolean(engine.pendingSeek.prepareSent),
        kind: String(engine.pendingSeek.kind || 'seek'),
      } : null,
      currentStreamId: engine.roles.current?.streamId || null,
      continuityStreamId: engine.roles.continuity?.streamId || null,
      currentSequence: engine.roles.current?.nextSequence || 0,
      continuitySequence: engine.roles.continuity?.nextSequence || 0,
      continuityMetadataAccepted: Boolean(engine.roles.continuity?.metadataAccepted),
      currentEosReceived: Boolean(engine.roles.current?.eosReceived),
      continuityEosReceived: Boolean(engine.roles.continuity?.eosReceived),
      continuityTargetBufferFrames: Number(engine.roles.continuity?.targetBufferFrames || 0),
      contextState: String(engine.context?.state || ''),
      transportState: streamingTransportState(engine),
    },
  };
}

// The contract (playback-engine.js) loads after this file and answers for whichever engine plays.
Object.defineProperty(window, '__ALBUM_HAVEN_STREAMING_DIAGNOSTICS__', {
  configurable: true,
  get: () => getStreamingPlaybackSnapshot(),
});
