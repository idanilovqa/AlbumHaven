// Mid-song quality switching (owner decision, 2026-12-09): the playing song changes step without a
// pause. Once a switch begins, the playing stream is credited no more bytes. A step up splices at the end
// of the audio the worklet already holds. A step down first lets the bytes already credited arrive (on
// the one socket they would hold up the new stream's) and splices at the end of the received audio. The
// playing stream is held at the splice frame: nothing past it is decoded or handed over while a stream of
// the same song at the new step opens there. Once that stream's head is decoded, the playing stream is
// cut at the frame, as a network change cuts it (`endStreamingEncodedRoleAt`), and the worklet plays on
// from the new stream at that very frame (`joinStreamingSplice`); a switch given up instead releases the
// hold and the credit, losing nothing.
// Both streams decode the same source samples to the frame (each stream's skip trims an MP3's encoder
// delay, Opus pre-skip and AAC priming), so the switch needs no crossfade
// (test_playback_decoder_conformance.py proves each join).
// A step down comes before the received audio runs out; a step up only once the connection has
// carried the higher step with headroom for 5 s, and never within 10 s of a step down. One switch at
// a time, none in a song's last seconds, and none while a seek, loop, cut-over or network change is on
// its way. A prepared next song gives way for the switch and is prepared again after it.

const STREAMING_SWITCH_CHECK_MS = 500;
// At least this much audio plays before the splice frame: the new stream's head has that long to arrive
// and decode.
const STREAMING_SWITCH_MIN_LEAD_SECONDS = 2;
// A stream with no seek table splices this far short of its estimated received audio.
const STREAMING_SWITCH_ESTIMATE_MARGIN_SECONDS = 1;
// The playing stream is cut only while this much audio still plays before the splice frame,
const STREAMING_SWITCH_CUT_MARGIN_SECONDS = 0.5;
// and only once this much of the new stream waits decoded: until then the switch can still be given up.
const STREAMING_SWITCH_READY_SECONDS = 1;
// A connection that cannot carry the playing step steps down once less than this much audio is here.
const STREAMING_SWITCH_DOWN_AHEAD_SECONDS = 20;
const STREAMING_SWITCH_UP_HEADROOM_MS = 5_000;
const STREAMING_SWITCH_UP_AFTER_DOWN_MS = 10_000;
// No switch splices into a song's last seconds: its successor is prepared there.
const STREAMING_SWITCH_END_GUARD_SECONDS = 15;
const STREAMING_SWITCH_RETRY_MS = 10_000;
// A step up waits this long after any switch, so the connection's measure settles first.
const STREAMING_SWITCH_SETTLE_MS = 5_000;

// Called with each role's 'consumed' report: advances a switch in flight, else considers one.
function maybeSwitchStreamingQuality(roleState) {
  const engine = streamingEngineState();
  const now = performance.now();
  if (engine.qualitySwitch) {
    advanceStreamingQualitySwitch(engine, now);
    return;
  }
  if (roleState.role !== 'current' || now - (Number(engine.qualitySwitchCheckedAtMs) || 0) < STREAMING_SWITCH_CHECK_MS) return;
  engine.qualitySwitchCheckedAtMs = now;
  const current = engine.roles.current;
  if (!streamingQualitySwitchAllowed(engine, current, now)) return;
  const plan = planStreamingQualitySwitch(engine, current, now);
  if (plan) beginStreamingQualitySwitch(engine, current, plan);
}

function streamingQualitySwitchAllowed(engine, current, now) {
  const wire = current?.encoded?.wire;
  const continuityKind = engine.roles.continuity?.continuityOptions?.kind;
  return Boolean(wire) && !wire.serverless && !current.local && !current.cachedTrack
    && current.spliceFrame === undefined
    && (current.firstFrameNotified === true || current.boundaryNotified === true)
    && Boolean(engine.encodedCodecs?.includes('mp3'))
    && !STREAMING_QUALITY_LADDER.includes(engine.qualityPreference)
    && engine.mode === 'playing' && !engine.snapshot.paused && !engine.snapshot.ended
    && !engine.pendingSeek && !engine.pendingPromotion && !engine.pendingBufferedSeek
    && !engine.supersededBufferedSeek && !engine.detached && !engine.loopContinuity && !engine.pendingStart
    && (!continuityKind || continuityKind === 'queued-next')
    && now >= (Number(engine.qualitySwitchRetryAtMs) || 0);
}

// The connection's rate over its last few seconds of arrivals, or over the last one.
function streamingRecentBitsPerSecond(engine, window = 'recent') {
  const transferMs = Number(engine[`${window}TransferMs`]) || 0;
  return transferMs > 0 ? (engine[`${window}TransferBytes`] * 8) / (transferMs / 1000) : 0;
}

// The track frame up to which the stream's received bytes decode whole. A stream with no seek table (a
// FLAC encoded on the fly, a WAV image's say) is measured by the bytes per frame it has decoded so far.
function streamingReceivedThroughFrame(encoded) {
  const { wire } = encoded;
  if (wire.eos) return wire.streamStart + wire.initialTotal;
  if (wire.table) {
    return wholeThroughStreamingSeekTable(wire.table, {
      initialSkip: wire.initialSkip,
      initialTotal: wire.initialTotal,
      streamStart: wire.streamStart,
      receivedBytes: wire.receivedBytes,
    });
  }
  const decodedThrough = streamingDecodedThroughFrame(encoded);
  const decodedFrames = decodedThrough - wire.streamStart;
  const decodedBytes = wire.receivedBytes - encoded.queuedBytes;
  if (!(decodedFrames > 0) || !(decodedBytes > 0)) return null;
  return Math.min(wire.streamStart + wire.initialTotal,
    decodedThrough + Math.floor((encoded.queuedBytes * decodedFrames) / decodedBytes));
}

// The track frame up to which the role's audio is in the worklet.
function streamingDeliveredThroughFrame(encoded) {
  return streamingDecodedThroughFrame(encoded) - encoded.decodedFrames;
}

// The song's own step as it played: its rate (the graph's) and the bits per second it sent. A song
// started at a guessed rate, or a CUE track, has neither in the track's known format.
function streamingOwnStep(engine, current) {
  const own = engine.qualitySwitchOwnStep;
  return own?.path === String(current.track?.path || '') ? own : null;
}

// The rate a step plays at: a splice keeps the rate the graph runs at, so a step at another is never taken.
function streamingStepSampleRate(engine, current, step) {
  const native = knownStreamingSampleRate(current.track) || streamingOwnStep(engine, current)?.sampleRate || 0;
  if (step === 'original') return native;
  return engine.trackFormats?.get(String(current.track?.path || ''))?.fallbackSampleRate || native;
}

function planStreamingQualitySwitch(engine, current, now) {
  const { encoded } = current;
  const { wire } = encoded;
  const sampleRate = engine.sampleRate;
  const receivedThrough = streamingReceivedThroughFrame(encoded);
  const measured = streamingRecentBitsPerSecond(engine);
  if (!receivedThrough || !(measured > 0)) return null;
  const playhead = streamingFrames(Number(engine.snapshot.currentTime) || 0);
  const latest = streamingLatestSwitchFrame(wire);
  const playing = STREAMING_QUALITY_LADDER.indexOf(current.quality || 'original');
  // What the playing stream really sends: a step's nominal rate says nothing of FLAC's.
  const receivedSeconds = (receivedThrough - wire.streamStart) / sampleRate;
  const playingBits = receivedSeconds > 0 ? (wire.receivedBytes * 8) / receivedSeconds : 0;
  if (playing === 0) {
    engine.qualitySwitchOwnStep = { path: String(current.track?.path || ''), sampleRate, bitsPerSecond: playingBits };
  }
  // The own step's bitrate, when the track does not say it, is what it sent, or else FLAC's usual.
  const ownBits = streamingOwnStep(engine, current)?.bitsPerSecond || STREAMING_FLAC_OF_AUDIO_BITS_PER_SECOND;
  const steps = streamingQualitySteps(current.track)
    .filter(([step]) => streamingStepSampleRate(engine, current, step) === sampleRate)
    .map(([step, bits]) => [step, bits || (step === 'original' ? ownBits : bits)]);
  const aheadSeconds = (receivedThrough - playhead) / sampleRate;
  // A step down only while the received audio stops short of the song's last seconds; a step up even
  // when the rest of the song at the lower step has arrived.
  if (!wire.eos && receivedThrough <= latest && measured < playingBits
      && aheadSeconds < STREAMING_SWITCH_DOWN_AHEAD_SECONDS) {
    engine.qualityHeadroomSinceMs = 0;
    // A falling connection is judged by its last second too: the few-second rate still remembers better.
    const carried = Math.min(measured, streamingRecentBitsPerSecond(engine, 'last') || measured);
    const lower = steps.filter(([step]) => STREAMING_QUALITY_LADDER.indexOf(step) > playing);
    const target = lower.find(([, bits]) => bits && bits * STREAMING_REQUIRED_HEADROOM <= carried) || lower.at(-1);
    // Its splice frame is set once the bytes already credited have arrived.
    return target ? { quality: target[0], spliceFrame: null, down: true } : null;
  }
  const ceiling = streamingQualityCeiling();
  const higher = playing > 0 && steps.find(([step, bits]) => {
    const index = STREAMING_QUALITY_LADDER.indexOf(step);
    return index < playing && index >= ceiling && bits && bits * STREAMING_REQUIRED_HEADROOM <= measured;
  });
  const spliceFrame = streamingDeliveredThroughFrame(encoded);
  if (!higher || spliceFrame > latest || spliceFrame - playhead < streamingFrames(STREAMING_SWITCH_MIN_LEAD_SECONDS)) {
    engine.qualityHeadroomSinceMs = 0;
    return null;
  }
  engine.qualityHeadroomSinceMs ||= now;
  if (now - engine.qualityHeadroomSinceMs < STREAMING_SWITCH_UP_HEADROOM_MS
      || now - (Number(engine.qualitySwitchedAtMs) || -Infinity) < STREAMING_SWITCH_SETTLE_MS
      || now - (Number(engine.qualitySteppedDownAtMs) || -Infinity) < STREAMING_SWITCH_UP_AFTER_DOWN_MS) return null;
  return { quality: higher[0], spliceFrame, down: false };
}

// No switch splices past here: a song's last seconds are its successor's to prepare.
function streamingLatestSwitchFrame(wire) {
  return wire.streamStart + wire.initialTotal - streamingFrames(STREAMING_SWITCH_END_GUARD_SECONDS);
}

function beginStreamingQualitySwitch(engine, current, plan) {
  const queued = engine.roles.continuity;
  const setAside = queued ? { track: queued.track, options: queued.continuityOptions } : null;
  if (queued) {
    if (!closeStreamingContinuityRole('quality-switch')) return false;
    engine.pendingContinuityTrack = setAside.track;
    engine.pendingContinuityOptions = setAside.options;
  }
  engine.qualitySwitch = {
    generation: engine.generation,
    currentStreamId: current.streamId,
    streamId: null,
    from: current.quality || 'original',
    to: plan.quality,
    spliceFrame: null,
    down: plan.down,
    cut: false,
    setAside,
  };
  noteStreamingQualitySwitch(engine, 'begun');
  if (plan.spliceFrame !== null) openStreamingQualitySwitchStream(engine, current, plan.spliceFrame);
  return true;
}

// Opens the stream at the new step from [spliceFrame], holding the playing stream there.
function openStreamingQualitySwitchStream(engine, current, spliceFrame) {
  const quality = engine.qualitySwitch;
  const startSeconds = spliceFrame / engine.sampleRate;
  const incoming = openStreamingRole('continuity', current.track, spliceFrame, {
    kind: 'splice', startSeconds, endSeconds: startSeconds, qualitySwitch: true,
  }, quality.to);
  if (!incoming) {
    giveUpStreamingQualitySwitch('not-opened');
    return;
  }
  incoming.measuredListenSession = current.measuredListenSession;
  current.encoded.holdAtFrame = spliceFrame;
  Object.assign(quality, { streamId: incoming.streamId, spliceFrame });
}

// A step down's splice frame, once the bytes already credited to the playing stream have arrived: the
// end of its received audio. Null while they are on their way.
function streamingDrainedSpliceFrame(encoded) {
  const { wire } = encoded;
  if (wire.creditedBytes > 0 && !wire.eos) return null;
  const received = streamingReceivedThroughFrame(encoded);
  if (!received) return null;
  const margin = wire.table || wire.eos ? 0 : streamingFrames(STREAMING_SWITCH_ESTIMATE_MARGIN_SECONDS);
  // Never short of the audio already in the worklet, which may run a seek point past the table's read.
  return Math.min(Math.max(received - margin, streamingDeliveredThroughFrame(encoded)), streamingLatestSwitchFrame(wire));
}

function advanceStreamingQualitySwitch(engine, now) {
  const quality = engine.qualitySwitch;
  const current = engine.roles.current;
  const incoming = engine.roles.continuity;
  if (quality.generation !== engine.generation || current?.streamId !== quality.currentStreamId
      || (quality.streamId !== null && incoming?.streamId !== quality.streamId)) {
    // A seek, a press or a lost socket took the song or the role, and cleaned up after it.
    engine.qualitySwitch = null;
    return;
  }
  if (quality.cut) return;
  const playhead = streamingFrames(Number(engine.snapshot.currentTime) || 0);
  if (quality.streamId === null) {
    const spliceFrame = streamingDrainedSpliceFrame(current.encoded);
    if (spliceFrame === null) return;
    if (spliceFrame < streamingDeliveredThroughFrame(current.encoded)
        || spliceFrame - playhead < streamingFrames(STREAMING_SWITCH_MIN_LEAD_SECONDS)) {
      giveUpStreamingQualitySwitch('not-ready', now);
      return;
    }
    openStreamingQualitySwitchStream(engine, current, spliceFrame);
    return;
  }
  if (playhead + streamingFrames(STREAMING_SWITCH_CUT_MARGIN_SECONDS) > quality.spliceFrame) {
    giveUpStreamingQualitySwitch('not-ready', now);
    return;
  }
  if (!incoming.metadataAccepted
      || engine.diagnostics.bufferedFrames.continuity < streamingFrames(STREAMING_SWITCH_READY_SECONDS)) return;
  quality.cut = true;
  delete current.encoded.holdAtFrame;
  engine.node.port.postMessage({
    type: 'expect-continuity', generation: engine.generation, active: true, timelineStartFrame: quality.spliceFrame,
  });
  endStreamingEncodedRoleAt(current, quality.spliceFrame);
  noteStreamingQualitySwitch(engine, 'cut');
}

// Gives up a switch not yet cut: the playing stream plays on untouched. `restoreQueued: false` leaves
// the role to whatever asked for it instead of the next song set aside.
function giveUpStreamingQualitySwitch(reason, now = performance.now(), { restoreQueued = true } = {}) {
  const engine = streamingEngineState();
  const quality = engine.qualitySwitch;
  if (!quality || quality.cut) return false;
  const playing = releaseStreamingQualitySwitchHold(engine);
  engine.qualitySwitchRetryAtMs = now + STREAMING_SWITCH_RETRY_MS;
  if (quality.streamId !== null) closeStreamingContinuityRole(`quality-switch-${reason}`);
  if (playing) refillStreamingEncodedBytes(playing);
  noteStreamingQualitySwitch(engine, 'givenUp', reason);
  if (restoreQueued) {
    maybeSchedulePendingStreamingContinuity();
  } else if (quality.setAside && engine.pendingContinuityTrack === quality.setAside.track) {
    engine.pendingContinuityTrack = null;
    engine.pendingContinuityOptions = null;
  }
  return true;
}

// A seek ends the switch in flight; the step it was switching to is the step the seek opens at.
function takeStreamingQualitySwitch() {
  const engine = streamingEngineState();
  const quality = engine.qualitySwitch;
  if (!quality) return null;
  releaseStreamingQualitySwitchHold(engine);
  noteStreamingQualitySwitch(engine, 'givenUp', 'seek');
  return quality.to;
}

// Ends the switch in flight; the playing stream, held at the splice frame, plays on past it. Returns
// the playing stream when it plays on, so a give-up credits it again.
function releaseStreamingQualitySwitchHold(engine) {
  const quality = engine.qualitySwitch;
  engine.qualitySwitch = null;
  const current = engine.roles.current;
  if (!quality || quality.cut || current?.streamId !== quality.currentStreamId || !current.encoded) return null;
  delete current.encoded.holdAtFrame;
  void pumpStreamingEncodedRole(current);
  return current;
}

// The worklet plays the new stream: the switch is done.
function finishStreamingQualitySwitch(incoming) {
  const engine = streamingEngineState();
  const quality = engine.qualitySwitch;
  if (quality?.streamId !== incoming.streamId) return;
  engine.qualitySwitch = null;
  engine.qualityHeadroomSinceMs = 0;
  const now = performance.now();
  engine.qualitySwitchedAtMs = now;
  if (quality.down) engine.qualitySteppedDownAtMs = now;
  noteStreamingQualitySwitch(engine, 'joined');
}

function noteStreamingQualitySwitch(engine, event, reason = '') {
  const quality = engine.qualitySwitch;
  const counts = engine.diagnostics.qualitySwitches ??= { begun: 0, cut: 0, joined: 0, givenUp: 0 };
  counts[event] += 1;
  if (quality) Object.assign(counts, { from: quality.from, to: quality.to, spliceFrame: quality.spliceFrame });
  if (reason) counts.lastGivenUp = reason;
  publishStreamingDiagnostics();
}
