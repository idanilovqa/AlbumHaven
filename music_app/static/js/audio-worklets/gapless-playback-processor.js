(() => {
  'use strict';

  const PROCESSOR_NAME = 'album-haven-gapless-playback';
  const CHANNELS = 2;
  const MAX_BOUNDARY_CAPTURE_FRAMES = 64;
  const MAX_GENERATION = 2_147_483_647;
  // Decoder padding at a natural consecutive-album boundary: an edge run of at most 64 ms whose
  // every frame stays below -40 dBFS and whose RMS sits at least 20 dB under the next 10 ms.
  const BOUNDARY_MAX_EDGE_SECONDS = 0.064;
  const BOUNDARY_CONTENT_SECONDS = 0.010;
  const BOUNDARY_ABSOLUTE_MAX_DBFS = -40;
  const BOUNDARY_MIN_CONTENT_DELTA_DB = 20;
  // Told to fall silent, it fades out over three render quanta (about 8 ms) instead of cutting the
  // waveform, which clicks.
  const SILENCE_FADE_FRAMES = 384;

  // What one render quantum consumed from up to two streams, kept in place: the audio thread renders
  // ~375 quanta a second and must not allocate per frame. Per-frame arrays and per-quantum closures
  // here made the browser report a steady ~17 output underruns a second (Sandbox1, 2026-12-08).
  function addConsumedSample(evidence, sample) {
    if (!Number.isFinite(sample)) return;
    evidence.finiteSamples += 1;
    const magnitude = Math.abs(sample);
    if (magnitude > 0) evidence.nonZeroSamples += 1;
    if (magnitude > evidence.peakSample) evidence.peakSample = magnitude;
    if (evidence.samples.length < 32) evidence.samples.push(sample);
  }

  function newConsumedEvidence() {
    return { finiteSamples: 0, nonZeroSamples: 0, peakSample: 0, samples: [] };
  }

  function isIntegerBetween(value, minimum, maximum = MAX_GENERATION) {
    return Number.isInteger(value) && value >= minimum && value <= maximum;
  }

  function createRing(capacityFrames) {
    return {
      samples: new Float32Array(capacityFrames * CHANNELS),
      capacityFrames,
      readFrame: 0,
      writeFrame: 0,
      bufferedFrames: 0,
      streamId: null,
      nextSequence: 0,
      receivedFrames: 0,
      eos: false,
      emittedFrames: 0,
      authoritativeTotalFrames: 0,
      firstFrameReported: false,
      // The engine already buffered this stream's start, so it plays without the startup cushion.
      primed: false,
      boundaryTailDecided: false,
    };
  }

  function clearRing(ring) {
    ring.readFrame = 0;
    ring.writeFrame = 0;
    ring.bufferedFrames = 0;
    ring.streamId = null;
    ring.nextSequence = 0;
    ring.receivedFrames = 0;
    ring.eos = false;
    ring.emittedFrames = 0;
    ring.authoritativeTotalFrames = 0;
    ring.firstFrameReported = false;
    ring.primed = false;
    ring.boundaryTailDecided = false;
  }

  function rmsDb(interleaved, startFrame, frameCount) {
    let sum = 0;
    for (let index = startFrame * CHANNELS; index < (startFrame + frameCount) * CHANNELS; index += 1) {
      sum += interleaved[index] * interleaved[index];
    }
    return 10 * Math.log10(sum / (frameCount * CHANNELS));
  }

  // `edge` is 'prefix' or 'suffix' of `interleaved`, which holds the frames nearest that edge in
  // playback order. Only a quiet run followed by real content within the bounds is removable.
  function classifyBoundaryPadding(interleaved, sampleRate, edge) {
    const frameCount = interleaved.length / CHANNELS;
    const maxEdgeFrames = Math.round(sampleRate * BOUNDARY_MAX_EDGE_SECONDS);
    const contentFrames = Math.round(sampleRate * BOUNDARY_CONTENT_SECONDS);
    const rejected = { removableFrames: 0, edgeRmsDb: 0, contentRmsDb: 0, confident: false };
    if (!Number.isInteger(frameCount) || !interleaved.every(Number.isFinite)) return rejected;
    // Suffix samples are read back to front so the run counts inward; the swapped channel order
    // does not matter because both channels are judged alike.
    const ordered = edge === 'suffix' ? interleaved.slice().reverse() : interleaved;
    const threshold = 10 ** (BOUNDARY_ABSOLUTE_MAX_DBFS / 20);
    let quietFrames = 0;
    while (quietFrames < frameCount && quietFrames <= maxEdgeFrames
        && Math.abs(ordered[quietFrames * CHANNELS]) < threshold
        && Math.abs(ordered[(quietFrames * CHANNELS) + 1]) < threshold) {
      quietFrames += 1;
    }
    if (quietFrames === 0 || quietFrames > maxEdgeFrames
        || quietFrames + contentFrames > frameCount) return rejected;
    const edgeRmsDb = rmsDb(ordered, 0, quietFrames);
    const contentRmsDb = rmsDb(ordered, quietFrames, contentFrames);
    const confident = contentRmsDb - edgeRmsDb >= BOUNDARY_MIN_CONTENT_DELTA_DB;
    return { removableFrames: confident ? quietFrames : 0, edgeRmsDb, contentRmsDb, confident };
  }

  // The next `frameCount` buffered frames, without consuming them.
  function copyRingFrames(ring, frameCount) {
    const copy = new Float32Array(frameCount * CHANNELS);
    for (let frame = 0; frame < frameCount; frame += 1) {
      const source = ((ring.readFrame + frame) % ring.capacityFrames) * CHANNELS;
      copy[frame * CHANNELS] = ring.samples[source];
      copy[(frame * CHANNELS) + 1] = ring.samples[source + 1];
    }
    return copy;
  }

  function appendInterleaved(ring, pcm, frameCount) {
    for (let frame = 0; frame < frameCount; frame += 1) {
      const target = ring.writeFrame * CHANNELS;
      const source = frame * CHANNELS;
      ring.samples[target] = pcm[source];
      ring.samples[target + 1] = pcm[source + 1];
      ring.writeFrame = (ring.writeFrame + 1) % ring.capacityFrames;
    }
    ring.bufferedFrames += frameCount;
    ring.receivedFrames += frameCount;
  }

  function takeFrame(ring, left, right, outputFrame) {
    const source = ring.readFrame * CHANNELS;
    left[outputFrame] = ring.samples[source];
    right[outputFrame] = ring.samples[source + 1];
    ring.readFrame = (ring.readFrame + 1) % ring.capacityFrames;
    ring.bufferedFrames -= 1;
  }

  class GaplessPlaybackProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      this.generation = 0;
      this.sampleRate = 0;
      this.configured = false;
      this.current = createRing(1);
      this.continuity = createRing(1);
      // Streams this generation's current ring played and left: the engine learns of a cutover by
      // message, so their next chunks may still arrive, and are dropped.
      this.retiredStreamIds = new Set();
      // The stream a cutover last made current: chunks the engine sent it as continuity before it
      // learned of the cutover still arrive, and continue the current ring.
      this.promotedStreamId = null;
      this.renderedFrames = 0;
      this.timelineFrame = 0;
      this.playing = false;
      this.startupBufferFrames = 1;
      this.underruns = 0;
      this.rebuffering = false;
      this.outgoingCaptureLeft = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.outgoingCaptureRight = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.outgoingCaptureCount = 0;
      this.outgoingCaptureWrite = 0;
      this.boundaryOutgoingLeft = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.boundaryOutgoingRight = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.boundaryIncomingLeft = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.boundaryIncomingRight = new Float32Array(MAX_BOUNDARY_CAPTURE_FRAMES);
      this.retainedLoopSamples = new Float32Array(CHANNELS);
      // Reused by every quantum (`recordConsumedSample`).
      this.consumedQuantum = {};
      this.loopActive = false;
      this.shortLoopActive = false;
      this.retainedLoopStreamId = null;
      this.retainedLoopFrames = 0;
      this.retainedLoopCapturedFrames = 0;
      this.retainedLoopReadFrame = 0;
      this.loopKind = '';
      this.loopStartFrame = 0;
      this.loopEndFrame = 0;
      this.shortLoopRendering = false;
      this.pendingSeek = null;
      this.pendingBufferedSeek = null;
      this.expectContinuity = false;
      this.continuityTimelineStartFrame = 0;
      this.consecutiveAlbumContinuity = false;
      // The player fails closed: nothing sounds without a grant still inside the time
      // allowed without the server. Kept here, so no frozen page or sleeping computer outlasts it.
      this.awaitsPermission = options?.processorOptions?.awaitsPermission === true;
      this.soundUntilWallMs = 0;
      this.soundFramesLeft = 0;
      // A fade to silence in progress: the frames it has left, and how many asked to hear when it ends.
      this.silenceFadeFrames = 0;
      this.silenceAnswers = 0;
      // Asked to say when this many more frames were rendered: what sounded before has left the output.
      this.drains = [];
      this.port.onmessage = ({ data }) => this.handleCommand(data);
    }

    // By the wall clock, which a computer's sleep cannot stop, and by the audio clock, which setting the
    // wall clock back cannot extend.
    permitSound(message) {
      const untilMs = Number(message.untilMs) || 0;
      const forMs = Math.min(Number(message.forMs) || 0, untilMs - Date.now());
      this.soundUntilWallMs = untilMs;
      this.soundFramesLeft = Math.max(0, Math.floor((forMs * sampleRate) / 1000));
    }

    // Time passes in every quantum, playing or not.
    maySound(frames) {
      if (!this.awaitsPermission) return true;
      if (this.soundFramesLeft <= 0) return false;
      this.soundFramesLeft -= frames;
      return Date.now() < this.soundUntilWallMs;
    }

    reset(generation, timelineStartFrame = 0) {
      this.generation = generation;
      this.retiredStreamIds.clear();
      this.promotedStreamId = null;
      clearRing(this.current);
      clearRing(this.continuity);
      this.renderedFrames = timelineStartFrame;
      this.timelineFrame = timelineStartFrame;
      this.playing = false;
      this.underruns = 0;
      this.rebuffering = false;
      this.outgoingCaptureCount = 0;
      this.outgoingCaptureWrite = 0;
      this.loopActive = false;
      this.shortLoopActive = false;
      this.retainedLoopStreamId = null;
      this.retainedLoopFrames = 0;
      this.retainedLoopCapturedFrames = 0;
      this.retainedLoopReadFrame = 0;
      this.loopKind = '';
      this.loopStartFrame = 0;
      this.loopEndFrame = 0;
      this.shortLoopRendering = false;
      this.pendingSeek = null;
      this.pendingBufferedSeek = null;
      this.expectContinuity = false;
      this.continuityTimelineStartFrame = 0;
      this.consecutiveAlbumContinuity = false;
    }

    handleCommand(message) {
      if (!message || typeof message !== 'object' || typeof message.type !== 'string') return;
      if (message.type === 'configure') {
        this.configure(message);
        return;
      }
      if (message.type === 'seek-reset') {
        this.seekReset(message);
        return;
      }
      if (message.type === 'may-sound') {
        this.permitSound(message);
        return;
      }
      if (message.type === 'silence-port') {
        // A Worker's port: it reaches the audio thread while the page's own thread is busy.
        this.silencePort = message.port;
        this.silencePort.onmessage = () => this.fadeToSilence(false);
        return;
      }
      if (message.type === 'silence') {
        // Whatever the generation: it fades out, then renders zeros. Every position rendered before the
        // answer was posted before it, so the page then knows the last frame it sent out.
        this.fadeToSilence(true);
        return;
      }
      if (message.type === 'drain') {
        if (isIntegerBetween(message.frames, 0)) this.drains.push({ requestId: message.requestId, frames: message.frames });
        return;
      }
      if (!this.configured || message.generation !== this.generation) return;
      if (message.type === 'enqueue') this.enqueue(message);
      else if (message.type === 'eos') this.markEos(message);
      else if (message.type === 'play') {
        // A start after a silence it still fades into: the silence was answered, and this plays.
        if (this.silenceFadeFrames) this.endSilenceFade();
        this.playing = true;
      }
      else if (message.type === 'pause') {
        this.playing = false;
        if (this.pendingBufferedSeek) {
          this.rejectBufferedSeek(this.pendingBufferedSeek, 'paused');
          this.pendingBufferedSeek = null;
        }
      }
      else if (message.type === 'set-loop') this.setLoop(message);
      else if (message.type === 'drop-continuity') this.dropContinuity(message);
      else if (message.type === 'reserve-seek') this.reserveSeek(message);
      else if (message.type === 'prepare-seek') this.prepareSeek(message);
      else if (message.type === 'reserve-buffered-seek') this.reserveBufferedSeek(message);
      else if (message.type === 'expect-continuity') {
        this.expectContinuity = message.active === true;
        // A stream spliced into the same track continues its timeline; a new track starts at zero.
        this.continuityTimelineStartFrame = isIntegerBetween(message.timelineStartFrame, 0, Number.MAX_SAFE_INTEGER)
          ? message.timelineStartFrame
          : 0;
        this.consecutiveAlbumContinuity = this.expectContinuity
          && message.consecutiveAlbumBoundary === true;
      }
      else if (message.type === 'stop') this.stop(message);
    }

    configure(message) {
      const startupBufferFrames = message.startupBufferFrames === undefined
        ? (this.configured
          ? this.startupBufferFrames
          : Math.min(message.currentCapacityFrames, 128))
        : message.startupBufferFrames;
      const startupCapacityFrames = this.configured
        ? this.current.capacityFrames
        : message.currentCapacityFrames;
      if (!isIntegerBetween(message.generation, 1)
          || !isIntegerBetween(message.sampleRate, 8_000, 192_000)
          || !isIntegerBetween(message.currentCapacityFrames, 1, 10_000_000)
          || !isIntegerBetween(message.continuityCapacityFrames, 1, 10_000_000)
          || !isIntegerBetween(startupBufferFrames, 1, startupCapacityFrames)) return;
      if (this.configured && message.generation <= this.generation) return;
      if (!this.configured) {
        this.current = createRing(message.currentCapacityFrames);
        this.continuity = createRing(message.continuityCapacityFrames);
        this.retainedLoopSamples = new Float32Array(message.continuityCapacityFrames * CHANNELS);
        this.configured = true;
      }
      this.sampleRate = message.sampleRate;
      this.startupBufferFrames = startupBufferFrames;
      this.reset(message.generation, 0);
    }

    seekReset(message) {
      if (!this.configured
          || !isIntegerBetween(message.generation, this.generation + 1)
          || !isIntegerBetween(message.streamId, 1)
          || !isIntegerBetween(message.timelineStartFrame, 0, Number.MAX_SAFE_INTEGER)) return;
      this.reset(message.generation, message.timelineStartFrame);
      this.current.streamId = message.streamId;
    }

    // The ring a message for [role] fills. Continuity naming the stream a cutover already promoted
    // belongs to the current ring.
    ringForMessage(role, streamId) {
      if (role === 'continuity' && streamId !== null && streamId === this.promotedStreamId
          && streamId === this.current.streamId) return this.current;
      return this.ringForRole(role);
    }

    ringForRole(role) {
      if (role === 'current') return this.current;
      if (role === 'continuity') return this.continuity;
      return null;
    }

    enqueue(message) {
      if (this.retiredStreamIds.has(message.streamId)) return;
      const ring = this.ringForMessage(message.role, message.streamId);
      let rejection = '';
      if (!ring) rejection = 'unknown-role';
      else if (!isIntegerBetween(message.streamId, 1)) rejection = 'invalid-stream';
      else if (!isIntegerBetween(message.sequence, 0, MAX_GENERATION)) rejection = 'invalid-sequence';
      else if (!isIntegerBetween(message.frameCount, 1, ring.capacityFrames)) rejection = 'invalid-frame-count';
      else if (!(message.pcm instanceof Float32Array)) rejection = 'invalid-pcm';
      else if (message.pcm.length !== message.frameCount * CHANNELS) rejection = 'pcm-length';
      else if (message.frameCount > ring.capacityFrames - ring.bufferedFrames) rejection = 'capacity';
      else if (ring.eos) rejection = 'after-eos';
      if (rejection) {
        this.port.postMessage({
          type: 'protocol-reject', generation: this.generation, operation: 'enqueue',
          reason: rejection, role: message.role, streamId: message.streamId,
          sequence: message.sequence, frameCount: message.frameCount,
          ringStreamId: ring?.streamId ?? null, ringSequence: ring?.nextSequence ?? null,
          ringBufferedFrames: ring?.bufferedFrames ?? null, ringReceivedFrames: ring?.receivedFrames ?? null,
        });
        return;
      }
      const other = ring === this.current ? this.continuity : this.current;
      if ((ring.streamId !== null && ring.streamId !== message.streamId)
          || (other.streamId !== null && other.streamId === message.streamId)
          || message.sequence !== ring.nextSequence) {
        this.port.postMessage({
          type: 'protocol-reject', generation: this.generation, operation: 'enqueue',
          reason: message.sequence !== ring.nextSequence ? 'sequence' : 'identity',
          role: message.role, streamId: message.streamId, sequence: message.sequence,
          frameCount: message.frameCount, ringStreamId: ring.streamId,
          ringSequence: ring.nextSequence, ringBufferedFrames: ring.bufferedFrames,
          ringReceivedFrames: ring.receivedFrames,
        });
        return;
      }
      if (ring.streamId === null) ring.streamId = message.streamId;
      appendInterleaved(ring, message.pcm, message.frameCount);
      if (message.role === 'continuity'
          && this.shortLoopActive
          && message.streamId === this.retainedLoopStreamId
          && this.retainedLoopCapturedFrames < this.retainedLoopFrames) {
        const retainedFrames = Math.min(
          message.frameCount,
          this.retainedLoopFrames - this.retainedLoopCapturedFrames,
        );
        for (let frame = 0; frame < retainedFrames; frame += 1) {
          const source = frame * CHANNELS;
          const target = (this.retainedLoopCapturedFrames + frame) * CHANNELS;
          this.retainedLoopSamples[target] = message.pcm[source];
          this.retainedLoopSamples[target + 1] = message.pcm[source + 1];
        }
        this.retainedLoopCapturedFrames += retainedFrames;
      }
      ring.nextSequence += 1;
    }

    markEos(message) {
      if (this.retiredStreamIds.has(message.streamId)) return;
      const ring = this.ringForMessage(message.role, message.streamId);
      const validEmittedFrames = isIntegerBetween(
        message.emittedFrames,
        0,
        Number.MAX_SAFE_INTEGER,
      );
      const validAuthoritativeFrames = isIntegerBetween(
        message.authoritativeTotalFrames,
        message.emittedFrames,
        Number.MAX_SAFE_INTEGER,
      );
      const canBindEmptyRing = message.role === 'continuity'
        && ring?.streamId === null
        && isIntegerBetween(message.streamId, 1)
        && this.current.streamId !== message.streamId
        && message.emittedFrames === 0
        && validAuthoritativeFrames
        && ring.receivedFrames === 0
        && ring.bufferedFrames === 0;
      if (!ring
          || (ring.streamId !== message.streamId && !canBindEmptyRing)
          || !validEmittedFrames
          || !validAuthoritativeFrames
          || message.emittedFrames !== ring.receivedFrames) {
        this.port.postMessage({
          type: 'protocol-reject', generation: this.generation, operation: 'eos',
          reason: !ring ? 'unknown-role'
            : ring.streamId !== message.streamId ? 'identity'
              : message.emittedFrames !== ring.receivedFrames ? 'received-frames' : 'invalid-eos',
          role: message.role, streamId: message.streamId,
          emittedFrames: message.emittedFrames,
          ringStreamId: ring?.streamId ?? null,
          ringReceivedFrames: ring?.receivedFrames ?? null,
          ringBufferedFrames: ring?.bufferedFrames ?? null,
        });
        return;
      }
      if (canBindEmptyRing) ring.streamId = message.streamId;
      ring.eos = true;
      ring.emittedFrames = message.emittedFrames;
      ring.authoritativeTotalFrames = message.authoritativeTotalFrames;
    }

    dropContinuity(message) {
      if (!isIntegerBetween(message.streamId, 1)
          || this.continuity.streamId !== message.streamId) return;
      clearRing(this.continuity);
      this.consecutiveAlbumContinuity = false;
      if (this.pendingSeek?.streamId === message.streamId) this.pendingSeek = null;
    }

    boundaryWindowFrames() {
      return Math.round(this.sampleRate * (BOUNDARY_MAX_EDGE_SECONDS + BOUNDARY_CONTENT_SECONDS));
    }

    reportBoundaryPadding(edge, streamId, inspectedFrames, decision) {
      this.port.postMessage({
        type: 'boundary-padding', generation: this.generation, edge, streamId, inspectedFrames,
        ...decision,
      });
    }

    // Before the outgoing tail of a natural consecutive-album handoff is heard, its proven
    // decoder padding is dropped; anything else keeps every frame.
    trimConsecutiveAlbumTail() {
      const ring = this.current;
      ring.boundaryTailDecided = true;
      if (!this.consecutiveAlbumContinuity || this.continuity.streamId === null
          || this.loopActive || this.pendingSeek || this.pendingBufferedSeek) return;
      const inspectedFrames = ring.bufferedFrames;
      const decision = classifyBoundaryPadding(
        copyRingFrames(ring, inspectedFrames), this.sampleRate, 'suffix',
      );
      ring.bufferedFrames -= decision.removableFrames;
      ring.writeFrame = (ring.writeFrame - decision.removableFrames + ring.capacityFrames)
        % ring.capacityFrames;
      this.reportBoundaryPadding('suffix', ring.streamId, inspectedFrames, decision);
    }

    // The promoted successor's proven leading padding is skipped; its timeline starts after it.
    trimConsecutiveAlbumHead() {
      const ring = this.current;
      const inspectedFrames = Math.min(ring.bufferedFrames, this.boundaryWindowFrames());
      const decision = classifyBoundaryPadding(
        copyRingFrames(ring, inspectedFrames), this.sampleRate, 'prefix',
      );
      ring.readFrame = (ring.readFrame + decision.removableFrames) % ring.capacityFrames;
      ring.bufferedFrames -= decision.removableFrames;
      this.timelineFrame = decision.removableFrames;
      this.reportBoundaryPadding('prefix', ring.streamId, inspectedFrames, decision);
    }

    prepareSeek(message) {
      if (!isIntegerBetween(message.streamId, 1)
          || !isIntegerBetween(message.timelineStartFrame, 0, Number.MAX_SAFE_INTEGER)
          || this.continuity.streamId !== message.streamId
          || this.continuity.bufferedFrames <= 0) return;
      this.pendingSeek = { ...this.pendingSeek, streamId: message.streamId,
        timelineStartFrame: message.timelineStartFrame, ready: true,
        primed: message.primed === true };
    }

    reserveSeek(message) {
      if (!isIntegerBetween(message.streamId, 1)
          || !isIntegerBetween(message.timelineStartFrame, 0, Number.MAX_SAFE_INTEGER)
          || (this.continuity.streamId !== null
            && this.continuity.streamId !== message.streamId)) return;
      if (this.pendingBufferedSeek) {
        this.rejectBufferedSeek(this.pendingBufferedSeek, 'superseded');
        this.pendingBufferedSeek = null;
      }
      this.pendingSeek = {
        streamId: message.streamId,
        timelineStartFrame: message.timelineStartFrame,
        ready: false,
        outgoingCapture: this.snapshotOutgoingCapture(),
      };
    }

    rejectBufferedSeek(message, reason) {
      this.port.postMessage({
        type: 'buffered-seek-rejected',
        generation: this.generation,
        requestId: message.requestId,
        streamId: message.streamId,
        timelineFrame: message.timelineFrame,
        reason,
      });
    }

    reserveBufferedSeek(message) {
      const deltaFrames = message.timelineFrame - this.timelineFrame;
      if (!isIntegerBetween(message.requestId, 1)
          || !isIntegerBetween(message.streamId, 1)
          || !isIntegerBetween(message.timelineFrame, 0, Number.MAX_SAFE_INTEGER)
          || message.streamId !== this.current.streamId
          || !this.playing
          || this.loopActive
          || this.pendingSeek
          || deltaFrames < 0
          || deltaFrames >= this.current.capacityFrames
          || deltaFrames >= this.current.bufferedFrames) {
        this.rejectBufferedSeek(message, 'unavailable');
        return;
      }
      if (this.pendingBufferedSeek) {
        this.rejectBufferedSeek(this.pendingBufferedSeek, 'superseded');
      }
      this.pendingBufferedSeek = {
        requestId: message.requestId,
        streamId: message.streamId,
        timelineFrame: message.timelineFrame,
        outgoingCapture: this.snapshotOutgoingCapture(),
      };
      this.port.postMessage({
        type: 'buffered-seek-reserved',
        generation: this.generation,
        requestId: message.requestId,
        streamId: message.streamId,
        timelineFrame: message.timelineFrame,
      });
    }

    setLoop(message) {
      if (typeof message.active !== 'boolean') return;
      if (!message.active) {
        if (this.pendingBufferedSeek) {
          this.rejectBufferedSeek(this.pendingBufferedSeek, 'loop-changed');
          this.pendingBufferedSeek = null;
        }
        const resumeTimelineFrame = this.shortLoopRendering
          ? this.loopEndFrame
          : this.timelineFrame;
        const preparedRetainedStreamId = this.retainedLoopStreamId;
        if (preparedRetainedStreamId !== null
            && this.continuity.streamId === preparedRetainedStreamId) {
          clearRing(this.continuity);
        }
        this.loopActive = false;
        this.shortLoopActive = false;
        this.retainedLoopStreamId = null;
        this.retainedLoopFrames = 0;
        this.retainedLoopCapturedFrames = 0;
        this.retainedLoopReadFrame = 0;
        this.loopKind = '';
        this.loopStartFrame = 0;
        this.loopEndFrame = 0;
        this.shortLoopRendering = false;
        this.timelineFrame = resumeTimelineFrame;
        return;
      }
      if (!isIntegerBetween(message.startFrame, 0, Number.MAX_SAFE_INTEGER)
          || !isIntegerBetween(message.endFrame, message.startFrame + 1, Number.MAX_SAFE_INTEGER)
          || !isIntegerBetween(message.retainedStreamId, 1)) return;
      const loopFrames = message.endFrame - message.startFrame;
      const acceptedKind = ['short-loop', 'long-loop', 'whole-track-repeat'].includes(message.kind)
        ? message.kind
        : (loopFrames <= this.sampleRate * 5 ? 'short-loop' : 'long-loop');
      const shortLoop = acceptedKind === 'short-loop';
      if ((this.continuity.streamId !== null
          && this.continuity.streamId !== message.retainedStreamId)
          || this.current.streamId === message.retainedStreamId) return;
      if (shortLoop && loopFrames > this.retainedLoopSamples.length / CHANNELS) return;
      if (this.pendingBufferedSeek) {
        this.rejectBufferedSeek(this.pendingBufferedSeek, 'loop-changed');
        this.pendingBufferedSeek = null;
      }
      if (this.continuity.streamId === null) {
        this.continuity.streamId = message.retainedStreamId;
      }

      const wasLoopActive = this.loopActive;
      this.loopActive = true;
      this.shortLoopActive = shortLoop;
      this.loopKind = acceptedKind;
      this.loopStartFrame = message.startFrame;
      this.loopEndFrame = message.endFrame;
      if (!wasLoopActive) {
        this.timelineFrame = Math.max(this.timelineFrame, this.renderedFrames);
      }
      this.retainedLoopStreamId = message.retainedStreamId;
      this.retainedLoopFrames = shortLoop ? loopFrames : 0;
      this.retainedLoopCapturedFrames = 0;
      this.retainedLoopReadFrame = 0;
      this.shortLoopRendering = false;
      this.pendingSeek = null;
      if (!shortLoop) return;
      const retainedFrames = Math.min(loopFrames, this.continuity.bufferedFrames);
      for (let frame = 0; frame < retainedFrames; frame += 1) {
        const sourceFrame = (this.continuity.readFrame + frame) % this.continuity.capacityFrames;
        const source = sourceFrame * CHANNELS;
        const target = frame * CHANNELS;
        this.retainedLoopSamples[target] = this.continuity.samples[source];
        this.retainedLoopSamples[target + 1] = this.continuity.samples[source + 1];
      }
      this.retainedLoopCapturedFrames = retainedFrames;
    }

    stop(message) {
      if (typeof message.reason !== 'string' || message.reason.length === 0 || message.reason.length > 256) return;
      this.playing = false;
      clearRing(this.current);
      clearRing(this.continuity);
      this.loopActive = false;
      this.shortLoopActive = false;
      this.retainedLoopStreamId = null;
      this.retainedLoopFrames = 0;
      this.retainedLoopCapturedFrames = 0;
      this.retainedLoopReadFrame = 0;
      this.loopKind = '';
      this.loopStartFrame = 0;
      this.loopEndFrame = 0;
      this.shortLoopRendering = false;
      this.expectContinuity = false;
      this.pendingBufferedSeek = null;
      this.port.postMessage({
        type: 'stopped',
        generation: this.generation,
        reason: message.reason,
        renderedFrame: this.renderedFrames,
      });
    }

    rememberOutgoing(leftSample, rightSample) {
      this.outgoingCaptureLeft[this.outgoingCaptureWrite] = leftSample;
      this.outgoingCaptureRight[this.outgoingCaptureWrite] = rightSample;
      this.outgoingCaptureWrite = (this.outgoingCaptureWrite + 1) % MAX_BOUNDARY_CAPTURE_FRAMES;
      this.outgoingCaptureCount = Math.min(MAX_BOUNDARY_CAPTURE_FRAMES, this.outgoingCaptureCount + 1);
    }

    copyOutgoingCapture() {
      this.boundaryOutgoingLeft.fill(0);
      this.boundaryOutgoingRight.fill(0);
      const start = (this.outgoingCaptureWrite - this.outgoingCaptureCount + MAX_BOUNDARY_CAPTURE_FRAMES)
        % MAX_BOUNDARY_CAPTURE_FRAMES;
      for (let index = 0; index < this.outgoingCaptureCount; index += 1) {
        const source = (start + index) % MAX_BOUNDARY_CAPTURE_FRAMES;
        this.boundaryOutgoingLeft[index] = this.outgoingCaptureLeft[source];
        this.boundaryOutgoingRight[index] = this.outgoingCaptureRight[source];
      }
      return this.outgoingCaptureCount;
    }

    snapshotOutgoingCapture() {
      const frames = this.copyOutgoingCapture();
      return {
        frames,
        left: this.boundaryOutgoingLeft.slice(),
        right: this.boundaryOutgoingRight.slice(),
      };
    }

    promoteContinuity() {
      const oldCurrent = this.current;
      if (oldCurrent.streamId !== null) this.retiredStreamIds.add(oldCurrent.streamId);
      this.current = this.continuity;
      this.continuity = oldCurrent;
      clearRing(this.continuity);
      this.promotedStreamId = this.current.streamId;
      this.outgoingCaptureCount = 0;
      this.outgoingCaptureWrite = 0;
    }

    commitPreparedSeek() {
      const pending = this.pendingSeek;
      if (!pending?.ready || this.continuity.streamId !== pending.streamId
          || this.continuity.bufferedFrames <= 0) return false;
      const outgoingStreamId = this.current.streamId;
      const renderedFrame = this.renderedFrames;
      const reservedOutgoing = pending.outgoingCapture || null;
      const outgoingFrames = reservedOutgoing?.frames ?? this.copyOutgoingCapture();
      this.boundaryIncomingLeft.fill(0);
      this.boundaryIncomingRight.fill(0);
      const incomingSource = this.continuity.readFrame * CHANNELS;
      this.boundaryIncomingLeft[0] = this.continuity.samples[incomingSource];
      this.boundaryIncomingRight[0] = this.continuity.samples[incomingSource + 1];
      this.promoteContinuity();
      this.current.primed = pending.primed === true;
      this.timelineFrame = pending.timelineStartFrame;
      this.pendingSeek = null;
      this.port.postMessage({
        type: 'seek-boundary',
        generation: this.generation,
        outgoingStreamId,
        incomingStreamId: this.current.streamId,
        renderedFrame,
        timelineFrame: this.timelineFrame,
        silentFrames: 0,
        capture: {
          outgoing: {
            frames: outgoingFrames,
            left: reservedOutgoing?.left || this.boundaryOutgoingLeft,
            right: reservedOutgoing?.right || this.boundaryOutgoingRight,
          },
          incoming: {
            frames: 1,
            left: this.boundaryIncomingLeft,
            right: this.boundaryIncomingRight,
          },
        },
      });
      if (this.rebuffering && this.playing && this.current.primed) {
        // A switched-to song is already filled to its head: the old song running dry is not its wait.
        this.rebuffering = false;
        this.port.postMessage({
          type: 'buffering-end', generation: this.generation, streamId: this.current.streamId,
          role: 'current', timelineFrame: this.timelineFrame,
        });
      }
      return true;
    }

    commitBufferedSeek(renderQuantumFrames) {
      const pending = this.pendingBufferedSeek;
      if (!pending) return false;
      if (this.current.streamId !== pending.streamId) {
        this.pendingBufferedSeek = null;
        this.rejectBufferedSeek(pending, 'stream-changed');
        return false;
      }
      const deltaFrames = pending.timelineFrame - this.timelineFrame;
      if (deltaFrames < 0) {
        this.pendingBufferedSeek = null;
        this.rejectBufferedSeek(pending, 'target-passed');
        return false;
      }
      const currentFramesFromTarget = this.current.bufferedFrames - deltaFrames;
      const continuityFramesNeeded = renderQuantumFrames - currentFramesFromTarget;
      if (continuityFramesNeeded > 0
          && (!this.current.eos
            || this.continuity.bufferedFrames < continuityFramesNeeded)) {
        this.pendingBufferedSeek = null;
        this.rejectBufferedSeek(pending, 'target-unavailable');
        return false;
      }
      this.current.readFrame = (this.current.readFrame + deltaFrames)
        % this.current.capacityFrames;
      this.current.bufferedFrames -= deltaFrames;
      this.timelineFrame = pending.timelineFrame;
      const incomingSource = this.current.readFrame * CHANNELS;
      this.boundaryIncomingLeft.fill(0);
      this.boundaryIncomingRight.fill(0);
      this.boundaryIncomingLeft[0] = this.current.samples[incomingSource];
      this.boundaryIncomingRight[0] = this.current.samples[incomingSource + 1];
      this.pendingBufferedSeek = null;
      const outgoing = pending.outgoingCapture || this.snapshotOutgoingCapture();
      this.port.postMessage({
        type: 'buffered-seek-boundary',
        generation: this.generation,
        requestId: pending.requestId,
        streamId: pending.streamId,
        renderedFrame: this.renderedFrames,
        timelineFrame: this.timelineFrame,
        skippedFrames: deltaFrames,
        bufferedFrames: this.current.bufferedFrames,
        silentFrames: 0,
        capture: {
          outgoing,
          incoming: {
            frames: 1,
            left: this.boundaryIncomingLeft,
            right: this.boundaryIncomingRight,
          },
        },
      });
      return true;
    }

    emitShortLoopBoundary(outgoingStreamId, renderedFrame) {
      const outgoingFrames = this.copyOutgoingCapture();
      this.boundaryIncomingLeft.fill(0);
      this.boundaryIncomingRight.fill(0);
      const source = this.retainedLoopReadFrame * CHANNELS;
      this.boundaryIncomingLeft[0] = this.retainedLoopSamples[source];
      this.boundaryIncomingRight[0] = this.retainedLoopSamples[source + 1];
      this.port.postMessage({
        type: 'boundary',
        generation: this.generation,
        outgoingStreamId,
        incomingStreamId: this.retainedLoopStreamId,
        renderedFrame,
        capture: {
          outgoing: {
            frames: outgoingFrames,
            left: this.boundaryOutgoingLeft,
            right: this.boundaryOutgoingRight,
          },
          incoming: {
            frames: 1,
            left: this.boundaryIncomingLeft,
            right: this.boundaryIncomingRight,
          },
        },
      });
      this.outgoingCaptureCount = 0;
      this.outgoingCaptureWrite = 0;
    }

    fadeToSilence(answer) {
      if (answer) this.silenceAnswers += 1;
      if (!this.playing) this.endSilenceFade();
      else if (!this.silenceFadeFrames) this.silenceFadeFrames = SILENCE_FADE_FRAMES;
    }

    endSilenceFade() {
      this.playing = false;
      this.silenceFadeFrames = 0;
      for (; this.silenceAnswers > 0; this.silenceAnswers -= 1) this.port.postMessage({ type: 'silenced' });
    }

    recordConsumedSample(ring, streamId, role, leftSample, rightSample, audible = false) {
      const consumed = this.consumedQuantum;
      if (!consumed.firstRing) {
        consumed.firstRing = ring;
        consumed.firstStreamId = streamId;
        consumed.firstRole = role;
        consumed.firstFrames = 1;
        consumed.firstAudible = audible;
        consumed.firstEvidence = newConsumedEvidence();
        addConsumedSample(consumed.firstEvidence, leftSample);
        addConsumedSample(consumed.firstEvidence, rightSample);
        return;
      }
      if (ring === consumed.firstRing && streamId === consumed.firstStreamId) {
        consumed.firstFrames += 1;
        consumed.firstAudible ||= audible;
        addConsumedSample(consumed.firstEvidence, leftSample);
        addConsumedSample(consumed.firstEvidence, rightSample);
        return;
      }
      if (!consumed.secondRing) {
        consumed.secondRing = ring;
        consumed.secondStreamId = streamId;
        consumed.secondEvidence = newConsumedEvidence();
      }
      consumed.secondFrames += 1;
      consumed.secondAudible ||= audible;
      addConsumedSample(consumed.secondEvidence, leftSample);
      addConsumedSample(consumed.secondEvidence, rightSample);
    }

    process(inputs, outputs) {
      const keepAlive = this.renderQuantum(inputs, outputs);
      const output = outputs[0];
      if (!output || output.length < 2) return keepAlive;
      const [left, right] = output;
      if (this.silenceFadeFrames > 0) {
        // Paused or stopped meanwhile, it already rendered zeros.
        if (!this.playing) this.endSilenceFade();
        else {
          for (let frame = 0; frame < left.length; frame += 1) {
            const gain = Math.max(0, this.silenceFadeFrames - frame - 1) / SILENCE_FADE_FRAMES;
            left[frame] *= gain;
            right[frame] *= gain;
          }
          this.silenceFadeFrames -= left.length;
          if (this.silenceFadeFrames <= 0) this.endSilenceFade();
        }
      }
      if (this.drains.length) {
        this.drains = this.drains.filter((drain) => {
          drain.frames -= left.length;
          if (drain.frames > 0) return true;
          this.port.postMessage({ type: 'drained', requestId: drain.requestId });
          return false;
        });
      }
      return keepAlive;
    }

    renderQuantum(_inputs, outputs) {
      const output = outputs[0];
      if (!output || output.length < 2) return true;
      const left = output[0];
      const right = output[1];
      left.fill(0);
      right.fill(0);
      this.commitPreparedSeek();
      this.commitBufferedSeek(left.length);
      const maySound = this.maySound(left.length);
      // Held, it consumes nothing: it goes on from this frame.
      if (!maySound || !this.playing || !this.configured) return true;
      if (!this.current.firstFrameReported && !this.current.primed && !this.current.eos
          && this.current.bufferedFrames < this.startupBufferFrames) return true;
      if (this.rebuffering) {
        const refillReady = this.current.bufferedFrames >= this.startupBufferFrames
          || this.current.eos;
        if (!refillReady) {
          this.renderedFrames += left.length;
          return true;
        }
        this.rebuffering = false;
        this.port.postMessage({
          type: 'buffering-end',
          generation: this.generation,
          streamId: this.current.streamId,
          role: 'current',
          timelineFrame: this.timelineFrame,
        });
      }
      const consumed = this.consumedQuantum;
      consumed.firstRing = null;
      consumed.firstStreamId = null;
      consumed.firstRole = 'current';
      consumed.firstFrames = 0;
      consumed.firstAudible = false;
      consumed.firstEvidence = null;
      consumed.secondRing = null;
      consumed.secondStreamId = null;
      consumed.secondFrames = 0;
      consumed.secondAudible = false;
      consumed.secondEvidence = null;
      let pendingPlaybackNotification = null;
      let pendingBufferingStart = false;
      let boundaryPending = false;
      let boundaryOutgoingStreamId = null;
      let boundaryIncomingStreamId = null;
      let boundaryRenderedFrame = 0;
      let boundaryOutgoingFrames = 0;
      let boundaryIncomingCount = 0;
      let outputFrame = 0;
      while (outputFrame < left.length) {
        if (this.loopActive && this.timelineFrame >= this.loopEndFrame) {
          if (this.shortLoopActive) {
            if (this.retainedLoopFrames <= 0
                || this.retainedLoopCapturedFrames !== this.retainedLoopFrames) {
              const missingFrames = left.length - outputFrame;
              this.underruns += 1;
              this.port.postMessage({
                type: 'underrun', generation: this.generation,
                streamId: this.current.streamId, role: 'current',
                renderedFrame: this.renderedFrames + outputFrame, missingFrames,
              });
              outputFrame = left.length;
              break;
            }
            const outgoingStreamId = this.shortLoopRendering
              ? this.retainedLoopStreamId
              : this.current.streamId;
            this.retainedLoopReadFrame = 0;
            this.emitShortLoopBoundary(
              outgoingStreamId,
              this.renderedFrames + outputFrame,
            );
            this.shortLoopRendering = true;
            this.timelineFrame = this.loopStartFrame;
            continue;
          }
          if (this.continuity.streamId !== null && this.continuity.bufferedFrames > 0) {
            boundaryOutgoingStreamId = this.current.streamId;
            boundaryIncomingStreamId = this.continuity.streamId;
            boundaryRenderedFrame = this.renderedFrames + outputFrame;
            boundaryOutgoingFrames = this.copyOutgoingCapture();
            boundaryPending = true;
            this.promoteContinuity();
            this.timelineFrame = this.loopStartFrame;
            continue;
          }
          const missingFrames = left.length - outputFrame;
          this.underruns += 1;
          this.port.postMessage({
            type: 'underrun', generation: this.generation,
            streamId: this.current.streamId, role: 'current',
            renderedFrame: this.renderedFrames + outputFrame, missingFrames,
          });
          outputFrame = left.length;
          break;
        }
        if (this.shortLoopRendering) {
          const retainedSource = this.retainedLoopReadFrame * CHANNELS;
          const loopLeft = this.retainedLoopSamples[retainedSource];
          const loopRight = this.retainedLoopSamples[retainedSource + 1];
          left[outputFrame] = loopLeft;
          right[outputFrame] = loopRight;
          this.recordConsumedSample(
            this.current,
            this.retainedLoopStreamId,
            'continuity',
            loopLeft,
            loopRight,
            true,
          );
          this.retainedLoopReadFrame = (this.retainedLoopReadFrame + 1) % this.retainedLoopFrames;
          this.rememberOutgoing(loopLeft, loopRight);
          this.timelineFrame += 1;
          outputFrame += 1;
          continue;
        }
        if (this.current.bufferedFrames === 0) {
          if (this.current.eos && this.pendingSeek
              && this.continuity.streamId === this.pendingSeek.streamId) {
            const missingFrames = left.length - outputFrame;
            this.underruns += 1;
            pendingPlaybackNotification = {
              type: 'underrun', generation: this.generation,
              streamId: this.current.streamId, role: 'current',
              renderedFrame: this.renderedFrames + outputFrame, missingFrames,
            };
            outputFrame = left.length;
            break;
          }
          if (this.current.eos && this.continuity.streamId !== null
              && this.continuity.bufferedFrames > 0) {
            boundaryOutgoingStreamId = this.current.streamId;
            boundaryIncomingStreamId = this.continuity.streamId;
            boundaryRenderedFrame = this.renderedFrames + outputFrame;
            boundaryOutgoingFrames = this.copyOutgoingCapture();
            boundaryPending = true;
            const consecutiveAlbum = this.consecutiveAlbumContinuity;
            this.promoteContinuity();
            this.expectContinuity = false;
            this.consecutiveAlbumContinuity = false;
            this.timelineFrame = this.continuityTimelineStartFrame;
            this.continuityTimelineStartFrame = 0;
            if (consecutiveAlbum) this.trimConsecutiveAlbumHead();
            continue;
          }
          if (this.current.eos && this.loopActive && this.shortLoopActive
              && this.current.streamId === this.retainedLoopStreamId
              && this.retainedLoopFrames > 0
              && this.retainedLoopCapturedFrames === this.retainedLoopFrames) {
            const retainedSource = this.retainedLoopReadFrame * CHANNELS;
            const loopLeft = this.retainedLoopSamples[retainedSource];
            const loopRight = this.retainedLoopSamples[retainedSource + 1];
            left[outputFrame] = loopLeft;
            right[outputFrame] = loopRight;
            this.recordConsumedSample(
              this.current,
              this.retainedLoopStreamId,
              'continuity',
              loopLeft,
              loopRight,
              true,
            );
            this.retainedLoopReadFrame = (this.retainedLoopReadFrame + 1) % this.retainedLoopFrames;
            if (boundaryPending && boundaryIncomingCount < MAX_BOUNDARY_CAPTURE_FRAMES) {
              this.boundaryIncomingLeft[boundaryIncomingCount] = loopLeft;
              this.boundaryIncomingRight[boundaryIncomingCount] = loopRight;
              boundaryIncomingCount += 1;
            }
            this.rememberOutgoing(loopLeft, loopRight);
            this.timelineFrame += 1;
            outputFrame += 1;
            continue;
          }
          if (this.current.eos) {
            if (this.expectContinuity && !this.continuity.eos) {
              if (this.current.firstFrameReported) {
                this.underruns += 1;
                pendingPlaybackNotification = {
                  type: 'underrun', generation: this.generation,
                  streamId: this.current.streamId, role: 'current',
                  renderedFrame: this.renderedFrames + outputFrame,
                  missingFrames: left.length - outputFrame,
                };
              }
              outputFrame = left.length;
              break;
            }
            pendingPlaybackNotification = {
              type: 'ended',
              generation: this.generation,
              streamId: this.current.streamId,
              timelineFrame: this.timelineFrame,
            };
            this.playing = false;
            break;
          }
          const missingFrames = left.length - outputFrame;
          if (this.current.firstFrameReported) {
            this.underruns += 1;
            this.rebuffering = true;
            pendingBufferingStart = true;
            pendingPlaybackNotification = {
              type: 'underrun',
              generation: this.generation,
              streamId: this.current.streamId,
              role: 'current',
              renderedFrame: this.renderedFrames + outputFrame,
              missingFrames,
            };
          }
          outputFrame = left.length;
          break;
        }

        const ring = this.current;
        if (ring.eos && !ring.boundaryTailDecided
            && ring.bufferedFrames <= this.boundaryWindowFrames()) {
          this.trimConsecutiveAlbumTail();
          continue;
        }
        if (!ring.firstFrameReported) {
          ring.firstFrameReported = true;
          this.port.postMessage({
            type: 'first-frame',
            generation: this.generation,
            streamId: ring.streamId,
            renderedFrame: this.renderedFrames + outputFrame,
            contextTime: currentTime,
          });
        }
        takeFrame(ring, left, right, outputFrame);
        const leftSample = left[outputFrame];
        const rightSample = right[outputFrame];
        const isBoundaryIncoming = boundaryPending && ring.streamId === boundaryIncomingStreamId;
        this.recordConsumedSample(
          ring,
          ring.streamId,
          isBoundaryIncoming ? 'continuity' : 'current',
          leftSample,
          rightSample,
        );
        if (isBoundaryIncoming && boundaryIncomingCount < MAX_BOUNDARY_CAPTURE_FRAMES) {
          this.boundaryIncomingLeft[boundaryIncomingCount] = leftSample;
          this.boundaryIncomingRight[boundaryIncomingCount] = rightSample;
          boundaryIncomingCount += 1;
        }
        this.rememberOutgoing(leftSample, rightSample);
        this.timelineFrame += 1;
        outputFrame += 1;
      }

      if (consumed.firstRing) {
        this.port.postMessage({
          type: 'consumed',
          generation: this.generation,
          streamId: consumed.firstStreamId,
          role: consumed.firstRole,
          frames: consumed.firstFrames,
          bufferedFrames: consumed.firstRing.bufferedFrames,
          audible: consumed.firstAudible,
          ...consumed.firstEvidence,
        });
      }
      if (consumed.secondRing) {
        this.port.postMessage({
          type: 'consumed',
          generation: this.generation,
          streamId: consumed.secondStreamId,
          role: 'continuity',
          frames: consumed.secondFrames,
          bufferedFrames: consumed.secondRing.bufferedFrames,
          audible: consumed.secondAudible,
          ...consumed.secondEvidence,
        });
      }
      if (boundaryPending && boundaryIncomingCount > 0) {
        this.port.postMessage({
          type: 'boundary',
          generation: this.generation,
          outgoingStreamId: boundaryOutgoingStreamId,
          incomingStreamId: boundaryIncomingStreamId,
          renderedFrame: boundaryRenderedFrame,
          timelineFrame: this.timelineFrame,
          capture: {
            outgoing: {
              frames: boundaryOutgoingFrames,
              left: this.boundaryOutgoingLeft,
              right: this.boundaryOutgoingRight,
            },
            incoming: {
              frames: boundaryIncomingCount,
              left: this.boundaryIncomingLeft,
              right: this.boundaryIncomingRight,
            },
          },
        });
      }
      // Credit this block before a terminal or interruption event closes its listen segment.
      if (pendingPlaybackNotification) this.port.postMessage(pendingPlaybackNotification);
      if (pendingBufferingStart) {
        this.port.postMessage({
          type: 'buffering-start',
          generation: this.generation,
          streamId: this.current.streamId,
          role: 'current',
          timelineFrame: this.timelineFrame,
        });
      }      if (this.current?.firstFrameReported && outputFrame > 0) {
        this.port.postMessage({
          type: 'position',
          generation: this.generation,
          streamId: this.current.streamId,
          timelineFrame: this.timelineFrame,
          contextTime: currentTime,
        });
      }
      this.renderedFrames += left.length;
      return true;
    }
  }

  registerProcessor(PROCESSOR_NAME, GaplessPlaybackProcessor);
})();
