const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const processorPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'audio-worklets',
  'gapless-playback-processor.js',
);

const PROCESSOR_NAME = 'album-haven-gapless-playback';
const QUANTUM_FRAMES = 128;

function loadProcessorModule() {
  const registrations = [];
  const ports = [];
  const context = {
    AudioWorkletProcessor: class FakeAudioWorkletProcessor {
      constructor() {
        const events = [];
        this.port = {
          events,
          onmessage: null,
          postMessage(message) {
            events.push(structuredClone(message));
          },
        };
        ports.push(this.port);
      }
    },
    Float32Array,
    Math,
    Number,
    Object,
    currentTime: 0,
    registerProcessor(name, Processor) {
      registrations.push({ name, Processor });
    },
    sampleRate: 48_000,
    Date: { now: () => context.wallMs },
    wallMs: 1_000_000,
  };
  vm.createContext(context);
  const source = fs.readFileSync(processorPath, 'utf8');
  vm.runInContext(source, context, { filename: processorPath });
  return { context, ports, registrations };
}

function createProcessor({
  processorOptions = undefined,
  generation = 7,
  sampleRate = 48_000,
  currentCapacityFrames = 512,
  continuityCapacityFrames = 512,
  startupBufferFrames = 1,
} = {}) {
  const loaded = loadProcessorModule();
  loaded.context.sampleRate = sampleRate;
  const registration = loaded.registrations.find(({ name }) => name === PROCESSOR_NAME);
  assert.ok(registration, `${PROCESSOR_NAME} must be registered`);
  const processor = new registration.Processor(processorOptions && { processorOptions });
  const fixture = {
    ...loaded,
    generation,
    processor,
    port: processor.port,
    renderedFrames: 0,
    send(message) {
      assert.equal(typeof processor.port.onmessage, 'function');
      processor.port.onmessage({ data: message });
    },
    events(type) {
      return processor.port.events.filter((event) => event.type === type);
    },
  };
  fixture.send({
    type: 'configure',
    generation,
    sampleRate,
    currentCapacityFrames,
    continuityCapacityFrames,
    startupBufferFrames,
  });
  return fixture;
}

function stereoFrames(leftValues, rightValues = leftValues.map((value) => -value)) {
  assert.equal(leftValues.length, rightValues.length);
  const pcm = new Float32Array(leftValues.length * 2);
  for (let frame = 0; frame < leftValues.length; frame += 1) {
    pcm[frame * 2] = leftValues[frame];
    pcm[(frame * 2) + 1] = rightValues[frame];
  }
  return pcm;
}

function enqueue(fixture, {
  streamId,
  role,
  sequence,
  left,
  right,
  generation = fixture.generation,
  frameCount = left.length,
  pcm = stereoFrames(left, right),
}) {
  fixture.send({
    type: 'enqueue',
    generation,
    streamId,
    role,
    sequence,
    frameCount,
    pcm,
  });
}

function markEos(fixture, {
  streamId,
  role,
  emittedFrames,
  authoritativeTotalFrames = emittedFrames,
  generation = fixture.generation,
}) {
  fixture.send({
    type: 'eos',
    generation,
    streamId,
    role,
    emittedFrames,
    authoritativeTotalFrames,
  });
}

function renderQuantum(fixture) {
  const left = new Float32Array(QUANTUM_FRAMES);
  const right = new Float32Array(QUANTUM_FRAMES);
  fixture.context.currentTime = fixture.renderedFrames / fixture.context.sampleRate;
  assert.equal(fixture.processor.process([], [[left, right]]), true);
  fixture.renderedFrames += QUANTUM_FRAMES;
  return { left: [...left], right: [...right] };
}

const SILENCE_FADE_QUANTA = 3;

// Renders the fade to silence and returns its samples: each one no louder than the one before, ending at 0.
function renderSilenceFade(fixture) {
  const faded = [];
  for (let quantum = 0; quantum < SILENCE_FADE_QUANTA; quantum += 1) faded.push(...renderQuantum(fixture).left);
  for (let index = 1; index < faded.length; index += 1) {
    assert.ok(Math.abs(faded[index]) <= Math.abs(faded[index - 1]), `frame ${index} is no louder than the last`);
    assert.ok(Math.abs(faded[index] - faded[index - 1]) < 0.002, `frame ${index} steps smoothly`);
  }
  assert.equal(faded.at(-1), 0);
  return faded;
}

test('a relay port fades the music out without the page, then renders zeros', () => {
  const fixture = createProcessor({ currentCapacityFrames: 2048 });
  enqueue(fixture, { streamId: 1, role: 'current', sequence: 0, left: new Array(1024).fill(0.25) });
  fixture.send({ type: 'play', generation: 7 });
  const relay = {};
  fixture.send({ type: 'silence-port', port: relay });
  assert.equal(renderQuantum(fixture).left[0], 0.25);
  relay.onmessage({ data: 'silence' });
  assert.ok(renderSilenceFade(fixture)[0] > 0.24, 'the fade starts at the music, not at zero');
  assert.ok(renderQuantum(fixture).left.every((sample) => sample === 0));
  assert.equal(fixture.events('silenced').length, 0, 'a relay is not answered');
});

test('silence fades out whatever the generation and is answered after the last position', () => {
  const fixture = createProcessor({ currentCapacityFrames: 2048 });
  enqueue(fixture, { streamId: 1, role: 'current', sequence: 0, left: new Array(1024).fill(0.25) });
  fixture.send({ type: 'play', generation: 7 });
  assertRenderedNonSilentStereo(fixture);
  assertRenderedNonSilentStereo(fixture);
  fixture.send({ type: 'silence' });
  assert.equal(fixture.events('silenced').length, 0, 'not silent before the fade has played');
  renderSilenceFade(fixture);
  const last = fixture.port.events.at(-1);
  assert.equal(last.type, 'silenced');
  assert.equal(fixture.events('position').at(-1).timelineFrame, 256 + SILENCE_FADE_QUANTA * QUANTUM_FRAMES);
  assert.ok(renderQuantum(fixture).left.every((sample) => sample === 0));
});

test('a paused player is answered silent at once, and a pause during the fade ends it', () => {
  const paused = createProcessor({ currentCapacityFrames: 1024 });
  paused.send({ type: 'silence' });
  assert.equal(paused.port.events.at(-1).type, 'silenced');
  const fixture = createProcessor({ currentCapacityFrames: 2048 });
  enqueue(fixture, { streamId: 1, role: 'current', sequence: 0, left: new Array(1024).fill(0.25) });
  fixture.send({ type: 'play', generation: 7 });
  assertRenderedStereo(fixture, Array(QUANTUM_FRAMES).fill(0.25));
  fixture.send({ type: 'silence' });
  assertRenderedNonSilentStereo(fixture);
  fixture.send({ type: 'pause', generation: 7 });
  assert.ok(renderQuantum(fixture).left.every((sample) => sample === 0));
  assert.equal(fixture.events('silenced').length, 1);
});

test('a start during the fade answers the silence and plays at full level', () => {
  const fixture = createProcessor({ currentCapacityFrames: 2048 });
  enqueue(fixture, { streamId: 1, role: 'current', sequence: 0, left: new Array(1024).fill(0.25) });
  fixture.send({ type: 'play', generation: 7 });
  assertRenderedStereo(fixture, Array(QUANTUM_FRAMES).fill(0.25));
  fixture.send({ type: 'silence' });
  assertRenderedNonSilentStereo(fixture);
  fixture.send({ type: 'play', generation: 7 });
  assert.equal(fixture.events('silenced').length, 1);
  for (let quantum = 0; quantum < SILENCE_FADE_QUANTA + 1; quantum += 1) {
    assert.ok(renderQuantum(fixture).left.every((sample) => sample === 0.25));
  }
});

test('a drain is answered once that many more frames were rendered, playing or not', () => {
  const fixture = createProcessor({ currentCapacityFrames: 1024 });
  fixture.send({ type: 'drain', requestId: 4, frames: 300 });
  fixture.send({ type: 'drain', requestId: 5, frames: 0 });
  assertRenderedSilence(fixture);
  assert.deepEqual(fixture.events('drained').map((event) => event.requestId), [5]);
  assertRenderedSilence(fixture);
  assert.deepEqual(fixture.events('drained').map((event) => event.requestId), [5]);
  assertRenderedSilence(fixture);
  assert.deepEqual(fixture.events('drained').map((event) => event.requestId), [5, 4]);
  fixture.send({ type: 'drain', requestId: 6, frames: -1 });
  assertRenderedSilence(fixture);
  assert.equal(fixture.events('drained').length, 2, 'an invalid drain is ignored');
});

function assertRenderedStereo(fixture, expectedLeft, expectedRight = expectedLeft.map((value) => -value)) {
  const rendered = renderQuantum(fixture);
  assert.deepEqual(rendered.left, expectedLeft);
  assert.deepEqual(rendered.right, expectedRight);
  return rendered;
}

function assertRenderedSilence(fixture) {
  const silence = Array(QUANTUM_FRAMES).fill(0);
  return assertRenderedStereo(fixture, silence, silence);
}

function assertRenderedNonSilentStereo(fixture) {
  const rendered = renderQuantum(fixture);
  assert.equal(rendered.left.length, QUANTUM_FRAMES);
  assert.equal(rendered.right.length, QUANTUM_FRAMES);
  assert.ok(rendered.left.every(Number.isFinite));
  assert.ok(rendered.right.every(Number.isFinite));
  assert.ok(rendered.left.some((sample) => sample !== 0));
  assert.ok(rendered.right.some((sample) => sample !== 0));
  return rendered;
}

function sequence(start, count, step = 1) {
  return Array.from({ length: count }, (_unused, index) => start + (index * step));
}

function play(fixture) {
  fixture.send({ type: 'play', generation: fixture.generation });
}

test('registers the worklet under the committed processor name', () => {
  const { registrations } = loadProcessorModule();
  assert.equal(registrations.length, 1);
  assert.equal(registrations[0].name, PROCESSOR_NAME);
  assert.equal(typeof registrations[0].Processor, 'function');
});

test('renders the first current frame and reports its stable stream identity', () => {
  const fixture = createProcessor();
  const current = sequence(1 / 256, QUANTUM_FRAMES, 1 / 256);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: current });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left, current);
  assert.deepEqual(rendered.right, current.map((value) => -value));
  assert.deepEqual(fixture.events('first-frame'), [{
    type: 'first-frame',
    generation: 7,
    streamId: 41,
    renderedFrame: 0,
    contextTime: 0,
  }]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('keeps configured ring capacities fixed and rejects an enqueue that cannot fit', () => {
  const fixture = createProcessor({ currentCapacityFrames: 4, continuityCapacityFrames: 4 });
  fixture.send({
    type: 'configure',
    generation: 7,
    sampleRate: 48_000,
    currentCapacityFrames: 8,
    continuityCapacityFrames: 8,
  });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: [90, 91, 92, 93, 94],
  });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: [1, 2, 3, 4],
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left.slice(0, 4), [1, 2, 3, 4]);
  assert.deepEqual(rendered.left.slice(4), Array(124).fill(0));
});

test('keeps original capacities when a newer generation requests larger rings', () => {
  const fixture = createProcessor({ currentCapacityFrames: 4, continuityCapacityFrames: 4 });
  fixture.send({
    type: 'configure',
    generation: 8,
    sampleRate: 48_000,
    currentCapacityFrames: 8,
    continuityCapacityFrames: 8,
  });
  fixture.generation = 8;
  enqueue(fixture, {
    streamId: 51,
    role: 'current',
    sequence: 0,
    left: [90, 91, 92, 93, 94],
  });
  enqueue(fixture, {
    streamId: 51,
    role: 'current',
    sequence: 0,
    left: [1, 2, 3, 4],
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left.slice(0, 4), [1, 2, 3, 4]);
  assert.deepEqual(rendered.left.slice(4), Array(124).fill(0));
  assert.deepEqual(fixture.events('first-frame'), [{
    type: 'first-frame',
    generation: 8,
    streamId: 51,
    renderedFrame: 0,
    contextTime: 0,
  }]);
});

test('zero-fills a partial quantum and reports the exact ordinary underrun', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: sequence(1, 32),
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left.slice(0, 32), sequence(1, 32));
  assert.deepEqual(rendered.left.slice(32), Array(96).fill(0));
  assert.deepEqual(fixture.events('underrun'), [{
    type: 'underrun',
    generation: 7,
    streamId: 41,
    role: 'current',
    renderedFrame: 32,
    missingFrames: 96,
  }]);
});

test('startup silence is not an underrun until the current stream has rendered a first frame', () => {
  const fixture = createProcessor();
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left, Array(QUANTUM_FRAMES).fill(0));
  assert.equal(fixture.events('underrun').length, 0);

  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: sequence(1, QUANTUM_FRAMES),
  });
  assertRenderedStereo(fixture, sequence(1, QUANTUM_FRAMES));
  assertRenderedSilence(fixture);

  assert.equal(fixture.events('first-frame').length, 1);
  assert.equal(fixture.events('underrun').length, 1);
});

test('holds tiny post-start refills until the startup cushion is restored', () => {
 const fixture = createProcessor({
 currentCapacityFrames: 512,
 startupBufferFrames: 256,
 });
 enqueue(fixture, {
 streamId: 41,
 role: 'current',
 sequence: 0,
 left: sequence(1, 256),
 });
 play(fixture);

 assertRenderedStereo(fixture, sequence(1, 128));
 assertRenderedStereo(fixture, sequence(129, 128));
 assertRenderedSilence(fixture);
 const positionCountAtStarvation = fixture.events('position').length;

 enqueue(fixture, {
 streamId: 41,
 role: 'current',
 sequence: 1,
 left: sequence(257, 64),
 });
 assertRenderedSilence(fixture);
 assertRenderedSilence(fixture);

 assert.equal(fixture.processor.current.bufferedFrames, 64);
 assert.equal(fixture.processor.timelineFrame, 256);
 assert.equal(fixture.events('underrun').length, 1);
 assert.equal(fixture.events('buffering-start').length, 1);
 assert.equal(fixture.events('position').length, positionCountAtStarvation);

 enqueue(fixture, {
 streamId: 41,
 role: 'current',
 sequence: 2,
 left: sequence(321, 192),
 });
 assertRenderedStereo(fixture, sequence(257, 128));

 assert.equal(fixture.events('buffering-end').length, 1);
 assert.equal(fixture.processor.timelineFrame, 384);
});

test('pause writes silence without consuming buffered PCM', () => {
  const fixture = createProcessor();
  const frames = sequence(1, QUANTUM_FRAMES);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: frames });
  play(fixture);
  fixture.send({ type: 'pause', generation: 7 });

  const paused = renderQuantum(fixture);
  assert.deepEqual(paused.left, Array(QUANTUM_FRAMES).fill(0));
  assert.equal(fixture.events('consumed').length, 0);
  assert.equal(fixture.events('underrun').length, 0);

  play(fixture);
  const resumed = renderQuantum(fixture);
  assert.deepEqual(resumed.left, frames);
});

test('reports consumption by stable stream and remaining buffered frames', () => {
  const fixture = createProcessor({ currentCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: sequence(1, 192),
  });
  play(fixture);

  assertRenderedStereo(fixture, sequence(1, QUANTUM_FRAMES));

  const [consumed] = fixture.events('consumed');
  assert.deepEqual({
    type: consumed.type,
    generation: consumed.generation,
    streamId: consumed.streamId,
    role: consumed.role,
    frames: consumed.frames,
    bufferedFrames: consumed.bufferedFrames,
  }, {
    type: 'consumed',
    generation: 7,
    streamId: 41,
    role: 'current',
    frames: 128,
    bufferedFrames: 64,
  });
  assert.equal(consumed.audible, false);
  assert.equal(consumed.finiteSamples, 256);
  assert.equal(consumed.nonZeroSamples, 256);
  assert.equal(consumed.peakSample, 128);
  assert.deepEqual(consumed.samples.slice(0, 4), [1, -1, 2, -2]);
});

test('preserves frame order when a sequence refill wraps the current ring', () => {
  const fixture = createProcessor({ currentCapacityFrames: 192 });
  const initial = sequence(1, 192);
  const refill = sequence(193, 128);
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: initial,
  });
  play(fixture);

  const first = renderQuantum(fixture);
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 1,
    left: refill,
  });
  const second = renderQuantum(fixture);

  assert.deepEqual(first.left, initial.slice(0, QUANTUM_FRAMES));
  assert.deepEqual(second.left, [
    ...initial.slice(QUANTUM_FRAMES),
    ...refill.slice(0, 64),
  ]);
  assert.equal(new Set([...first.left, ...second.left]).size, 256);
  assert.equal(fixture.events('underrun').length, 0);
});

test('a generation reset drops buffered PCM and rejects stale enqueues', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(1) });
  fixture.send({
    type: 'configure',
    generation: 8,
    sampleRate: 48_000,
    currentCapacityFrames: 512,
    continuityCapacityFrames: 512,
  });
  fixture.generation = 8;
  enqueue(fixture, {
    generation: 7,
    streamId: 41,
    role: 'current',
    sequence: 1,
    left: Array(128).fill(2),
  });
  enqueue(fixture, {
    generation: 8,
    streamId: 51,
    role: 'current',
    sequence: 0,
    left: Array(128).fill(3),
  });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(3));
  assert.equal(fixture.events('first-frame')[0].streamId, 51);
});

test('seek-reset starts a new generation at its requested timeline frame', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(1) });
  fixture.send({
    type: 'seek-reset',
    generation: 8,
    streamId: 51,
    timelineStartFrame: 1_234,
  });
  fixture.generation = 8;
  enqueue(fixture, {
    generation: 7,
    streamId: 41,
    role: 'current',
    sequence: 1,
    left: Array(128).fill(2),
  });
  enqueue(fixture, {
    generation: 8,
    streamId: 51,
    role: 'current',
    sequence: 0,
    left: Array(128).fill(3),
  });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(3));
  assert.deepEqual(fixture.events('first-frame'), [{
    type: 'first-frame',
    generation: 8,
    streamId: 51,
    renderedFrame: 1_234,
    contextTime: 0,
  }]);
});

test('replacement generation discards every buffered sample from the prior track', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(256).fill(0.75),
  });
  play(fixture);
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0.75));

  fixture.send({
    type: 'configure',
    generation: fixture.generation + 1,
    sampleRate: 48_000,
    currentCapacityFrames: 512,
    continuityCapacityFrames: 512,
  });
  fixture.generation += 1;
  play(fixture);
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0));

  enqueue(fixture, {
    streamId: 51, role: 'current', sequence: 0, left: Array(128).fill(-0.5),
  });
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(-0.5));
});

test('prepared seek cuts over on the render clock without a silent frame', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array(256).fill(0.25),
  });
  play(fixture);
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0.25));

  enqueue(fixture, {
    streamId: 42,
    role: 'continuity',
    sequence: 0,
    left: Array(128).fill(-0.25),
  });
  fixture.send({
    type: 'prepare-seek',
    generation: fixture.generation,
    streamId: 42,
    timelineStartFrame: 144_000,
  });

  const rendered = renderQuantum(fixture);
  assert.deepEqual(rendered.left, Array(128).fill(-0.25));
  assert.equal(rendered.left.includes(0), false, 'the audible quantum contains no zero fill');
  assert.deepEqual(fixture.events('seek-boundary'), [{
    type: 'seek-boundary',
    generation: fixture.generation,
    outgoingStreamId: 41,
    incomingStreamId: 42,
    renderedFrame: 128,
    timelineFrame: 144_000,
    silentFrames: 0,
    capture: {
      outgoing: {
        frames: 64,
        left: new Float32Array(64).fill(0.25),
        right: new Float32Array(64).fill(-0.25),
      },
      incoming: {
        frames: 1,
        left: Float32Array.from({ length: 64 }, (_value, index) => (index === 0 ? -0.25 : 0)),
        right: Float32Array.from({ length: 64 }, (_value, index) => (index === 0 ? 0.25 : 0)),
      },
    },
  }]);
  assert.equal(fixture.events('underrun').length, 0);
  assert.equal(fixture.events('first-frame').at(-1).streamId, 42);
});

// A seek never stops playback, resets the head to the start or dims Play. The
// worklet cut over to the seek's stream; the engine, not yet told, still delivered the old stream's
// next chunk as current, and the worklet rejected it, which stopped playback.
test('a chunk or end of the stream a seek just replaced is dropped, and the seek plays on', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: Array(256).fill(0.25) });
  play(fixture);
  assertRenderedNonSilentStereo(fixture);
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: Array(256).fill(-0.25) });
  fixture.send({ type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 144_000 });
  assertRenderedNonSilentStereo(fixture);
  assert.equal(fixture.events('seek-boundary').length, 1);

  enqueue(fixture, { streamId: 41, role: 'current', sequence: 1, left: Array(128).fill(0.25) });
  fixture.send({ type: 'eos', generation: fixture.generation, streamId: 41, role: 'current', emittedFrames: 384, authoritativeTotalFrames: 384 });

  assert.deepEqual(fixture.events('protocol-reject'), [], 'the replaced stream is not a protocol error');
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(-0.25), 'the seek keeps playing');
});

test('buffered forward seek cuts within unread current PCM and preserves queued continuity', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array.from({ length: 384 }, (_value, index) => index + 1),
  });
  enqueue(fixture, {
    streamId: 42,
    role: 'continuity',
    sequence: 0,
    left: Array(128).fill(-0.25),
  });
  play(fixture);
  assert.deepEqual(renderQuantum(fixture).left, Array.from({ length: 128 }, (_value, index) => index + 1));

  fixture.send({
    type: 'reserve-buffered-seek',
    generation: fixture.generation,
    requestId: 1,
    streamId: 41,
    timelineFrame: 256,
  });

  assert.deepEqual(fixture.events('buffered-seek-reserved'), [{
    type: 'buffered-seek-reserved',
    generation: fixture.generation,
    requestId: 1,
    streamId: 41,
    timelineFrame: 256,
  }]);
  const rendered = renderQuantum(fixture);
  assert.deepEqual(rendered.left, Array.from({ length: 128 }, (_value, index) => index + 257));
  assert.equal(rendered.left.includes(0), false);
  assert.equal(fixture.processor.continuity.streamId, 42);
  assert.equal(fixture.processor.continuity.bufferedFrames, 128);
  assert.equal(fixture.events('underrun').length, 0);
  assert.equal(fixture.events('consumed').at(-1).frames, 128);
  assert.deepEqual(fixture.events('buffered-seek-boundary').map((event) => ({
    type: event.type,
    generation: event.generation,
    requestId: event.requestId,
    streamId: event.streamId,
    renderedFrame: event.renderedFrame,
    timelineFrame: event.timelineFrame,
    skippedFrames: event.skippedFrames,
    bufferedFrames: event.bufferedFrames,
    silentFrames: event.silentFrames,
    outgoing: Array.from(event.capture.outgoing.left).slice(0, event.capture.outgoing.frames),
    incoming: Array.from(event.capture.incoming.left).slice(0, event.capture.incoming.frames),
  })), [{
    type: 'buffered-seek-boundary',
    generation: fixture.generation,
    requestId: 1,
    streamId: 41,
    renderedFrame: 128,
    timelineFrame: 256,
    skippedFrames: 128,
    bufferedFrames: 128,
    silentFrames: 0,
    outgoing: Array.from({ length: 64 }, (_value, index) => index + 65),
    incoming: [257],
  }]);
});

test('buffered forward seek accepts the final unread frame through known EOS continuity', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array.from({ length: 255 }, (_value, index) => index + 1),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: Array(128).fill(-1),
  });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 255 });
  play(fixture);
  assertRenderedStereo(fixture, Array.from({ length: QUANTUM_FRAMES }, (_value, index) => index + 1));
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 2, streamId: 41, timelineFrame: 254,
  });

  const rendered = renderQuantum(fixture);

  assert.equal(rendered.left[0], 255);
  assert.deepEqual(rendered.left.slice(1), Array(127).fill(-1));
  assert.equal(rendered.left.includes(0), false);
  assert.equal(fixture.events('underrun').length, 0);
  assert.equal(fixture.events('buffered-seek-boundary').at(-1).timelineFrame, 254);
  assert.equal(fixture.processor.current.streamId, 42);
});

test('buffered forward seek rejects a target at the unread current PCM endpoint', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 2, streamId: 41, timelineFrame: 128,
  });

  assert.deepEqual(fixture.events('buffered-seek-rejected').at(-1), {
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 2,
    streamId: 41,
    timelineFrame: 128,
    reason: 'unavailable',
  });
  assert.equal(fixture.processor.pendingBufferedSeek, null);
});

test('buffered forward seek rejects when the target lacks one full render quantum', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(255).fill(0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 3, streamId: 41, timelineFrame: 128,
  });
  const rendered = renderQuantum(fixture);

  assert.deepEqual(fixture.events('buffered-seek-rejected').at(-1), {
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 3,
    streamId: 41,
    timelineFrame: 128,
    reason: 'target-unavailable',
  });
  assert.equal(fixture.processor.pendingBufferedSeek, null);
  assert.equal(rendered.left.includes(0), false);
  assert.equal(fixture.events('underrun').length, 0);
});

test('buffered forward seek rejects a target outside current ring capacity', () => {
  const fixture = createProcessor({ currentCapacityFrames: 256, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek',
    generation: fixture.generation,
    requestId: 2,
    streamId: 41,
    timelineFrame: 256,
  });

  assert.deepEqual(fixture.events('buffered-seek-rejected'), [{
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 2,
    streamId: 41,
    timelineFrame: 256,
    reason: 'unavailable',
  }]);
  assert.equal(fixture.events('buffered-seek-reserved').length, 0);
});

test('new buffered forward seek explicitly rejects the superseded request', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 3, streamId: 41, timelineFrame: 64,
  });
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 4, streamId: 41, timelineFrame: 80,
  });

  assert.deepEqual(fixture.events('buffered-seek-rejected'), [{
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 3,
    streamId: 41,
    timelineFrame: 64,
    reason: 'superseded',
  }]);
  assert.equal(fixture.processor.pendingBufferedSeek.requestId, 4);
});

test('prepared replacement seek explicitly rejects a reserved buffered seek', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: Array(128).fill(-0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 5, streamId: 41, timelineFrame: 64,
  });

  fixture.send({
    type: 'reserve-seek', generation: fixture.generation,
    streamId: 42, timelineStartFrame: 64,
  });

  assert.deepEqual(fixture.events('buffered-seek-rejected').at(-1), {
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 5,
    streamId: 41,
    timelineFrame: 64,
    reason: 'superseded',
  });
  assert.equal(fixture.processor.pendingBufferedSeek, null);
});

test('buffered forward seek rejects if queued continuity becomes current first', () => {
  const fixture = createProcessor({ currentCapacityFrames: 256, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: Array(128).fill(-0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 5, streamId: 41, timelineFrame: 64,
  });

  fixture.processor.promoteContinuity();
  assertRenderedStereo(fixture, Array(QUANTUM_FRAMES).fill(-0.25));

  assert.equal(fixture.processor.current.streamId, 42);
  assert.equal(fixture.events('buffered-seek-boundary').length, 0);
  assert.deepEqual(fixture.events('buffered-seek-rejected').at(-1), {
    type: 'buffered-seek-rejected',
    generation: fixture.generation,
    requestId: 5,
    streamId: 41,
    timelineFrame: 64,
    reason: 'stream-changed',
  });
});

test('loop activation rejects a reserved buffered forward seek', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(128).fill(0.25),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: Array(128).fill(-0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 5, streamId: 41, timelineFrame: 64,
  });
  fixture.send({
    type: 'set-loop', generation: fixture.generation, active: true,
    kind: 'long-loop', startFrame: 0, endFrame: 256, retainedStreamId: 42,
  });

  assert.deepEqual(fixture.events('buffered-seek-rejected'), [{
    type: 'buffered-seek-rejected', generation: fixture.generation,
    requestId: 5, streamId: 41, timelineFrame: 64, reason: 'loop-changed',
  }]);
  assert.equal(fixture.processor.pendingBufferedSeek, null);
});

test('pause rejects a reserved buffered forward seek before render', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 256 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: Array(256).fill(0.25),
  });
  play(fixture);
  fixture.send({
    type: 'reserve-buffered-seek', generation: fixture.generation,
    requestId: 6, streamId: 41, timelineFrame: 64,
  });

  fixture.send({ type: 'pause', generation: fixture.generation });
  const rendered = renderQuantum(fixture);

  assert.deepEqual(fixture.events('buffered-seek-rejected').at(-1), {
    type: 'buffered-seek-rejected', generation: fixture.generation,
    requestId: 6, streamId: 41, timelineFrame: 64, reason: 'paused',
  });
  assert.equal(fixture.processor.pendingBufferedSeek, null);
  assert.deepEqual(rendered.left, Array(128).fill(0));
  assert.equal(fixture.events('buffered-seek-boundary').length, 0);
});

test('initial playback waits for its configured PCM cushion before rendering the first frame', () => {
  const fixture = createProcessor({ startupBufferFrames: QUANTUM_FRAMES * 2 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array(QUANTUM_FRAMES).fill(0.25),
  });
  play(fixture);

  assertRenderedSilence(fixture);
  assert.equal(fixture.events('first-frame').length, 0);
  assert.equal(fixture.events('underrun').length, 0);

  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 1,
    left: Array(QUANTUM_FRAMES).fill(0.5),
  });
  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left, Array(QUANTUM_FRAMES).fill(0.25));
  assert.equal(fixture.events('first-frame').length, 1);
  assert.equal(fixture.events('underrun').length, 0);
});

function primedSeekFixture() {
  const fixture = createProcessor({
    currentCapacityFrames: 512,
    continuityCapacityFrames: 512,
    startupBufferFrames: QUANTUM_FRAMES * 3,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: Array(QUANTUM_FRAMES * 3).fill(0.25) });
  play(fixture);
  assertRenderedNonSilentStereo(fixture);
  fixture.send({ type: 'reserve-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0 });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: Array(QUANTUM_FRAMES).fill(-0.5) });
  return fixture;
}

test('a primed replacement plays at its cutover without waiting for the startup cushion', () => {
  const fixture = primedSeekFixture();
  fixture.send({
    type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0, primed: true,
  });

  assert.deepEqual(renderQuantum(fixture).left, Array(QUANTUM_FRAMES).fill(-0.5));
  assert.equal(fixture.events('seek-boundary').length, 1);
  assert.equal(fixture.events('first-frame').length, 2);
});

test('an unprimed seek target still waits for the startup cushion after its cutover', () => {
  const fixture = primedSeekFixture();
  fixture.send({ type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0 });

  assertRenderedSilence(fixture);
  assert.equal(fixture.events('seek-boundary').length, 1);
  assert.equal(fixture.events('first-frame').length, 1);
});

function drainedPrimedSeekFixture() {
  const fixture = primedSeekFixture();
  for (let quantum = 0; quantum < 3; quantum += 1) renderQuantum(fixture);
  assert.equal(fixture.events('buffering-start').length, 1, 'the old song ran dry while the switch waited');
  return fixture;
}

test('a primed replacement plays at its cutover although the old song ran dry waiting for it', () => {
  const fixture = drainedPrimedSeekFixture();
  fixture.send({
    type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0, primed: true,
  });

  assert.deepEqual(renderQuantum(fixture).left, Array(QUANTUM_FRAMES).fill(-0.5));
  assert.deepEqual(fixture.events('buffering-end').map(({ streamId }) => streamId), [42]);
  const types = fixture.port.events.map(({ type }) => type);
  assert.ok(types.indexOf('seek-boundary') < types.indexOf('buffering-end'),
    'the engine knows the new stream before it hears that it stopped buffering');
});

test('an unprimed seek target still refills after the old audio ran dry', () => {
  const fixture = drainedPrimedSeekFixture();
  fixture.send({ type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0 });

  assertRenderedSilence(fixture);
  assert.equal(fixture.events('buffering-end').length, 0);
});

test('a silenced player stays silent and reports no resumed audio when a primed replacement cuts over', () => {
  const fixture = drainedPrimedSeekFixture();
  fixture.send({ type: 'pause', generation: fixture.generation });
  fixture.send({
    type: 'prepare-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: 0, primed: true,
  });

  for (let quantum = 0; quantum < 3; quantum += 1) assertRenderedSilence(fixture);
  assert.equal(fixture.events('buffering-end').length, 0);
});

test('reserved seek retains the outgoing window from seek intent while preparation catches up', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: [
      ...Array(128).fill(0.125),
      ...Array(128).fill(-0.125),
    ],
  });
  play(fixture);
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0.125));

  fixture.send({
    type: 'reserve-seek',
    generation: fixture.generation,
    streamId: 42,
    timelineStartFrame: 144_000,
  });
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(-0.125));

  enqueue(fixture, {
    streamId: 42,
    role: 'continuity',
    sequence: 0,
    left: Array(128).fill(-0.25),
  });
  fixture.send({
    type: 'prepare-seek',
    generation: fixture.generation,
    streamId: 42,
    timelineStartFrame: 144_000,
  });

  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(-0.25));
  const [boundary] = fixture.events('seek-boundary');
  assert.ok(boundary);
  assert.deepEqual(
    Array.from(boundary.capture.outgoing.left).slice(0, boundary.capture.outgoing.frames),
    Array(64).fill(0.125),
  );
});

test('reserved seek target cannot become an ordinary EOS handoff before it is prepared', () => {
  const fixture = createProcessor({ currentCapacityFrames: 512, continuityCapacityFrames: 512 });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array(128).fill(0.25),
  });
  enqueue(fixture, {
    streamId: 42,
    role: 'continuity',
    sequence: 0,
    left: Array(128).fill(-0.25),
  });
  fixture.send({
    type: 'reserve-seek',
    generation: fixture.generation,
    streamId: 42,
    timelineStartFrame: 144_000,
  });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 128 });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0.25));
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0));
  assert.equal(fixture.events('boundary').length, 0);
  assert.equal(fixture.events('ended').length, 0);

  fixture.send({
    type: 'prepare-seek',
    generation: fixture.generation,
    streamId: 42,
    timelineStartFrame: 144_000,
  });
  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(-0.25));
  assert.equal(fixture.events('seek-boundary').length, 1);
  assert.equal(fixture.events('boundary').length, 0);
});

test('renders current EOS and continuity consecutively in one process call', () => {
  const fixture = createProcessor();
  const outgoing = sequence(1, 64);
  const incoming = sequence(101, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: outgoing });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: incoming });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left, [...outgoing, ...incoming]);
  assert.deepEqual(rendered.right, [...outgoing, ...incoming].map((value) => -value));
  assert.equal(new Set(rendered.left).size, QUANTUM_FRAMES, 'no frame is duplicated');
  assert.equal(fixture.events('underrun').length, 0);
  assert.deepEqual(fixture.events('boundary').map((event) => ({
    outgoingStreamId: event.outgoingStreamId,
    incomingStreamId: event.incomingStreamId,
    renderedFrame: event.renderedFrame,
  })), [{ outgoingStreamId: 41, incomingStreamId: 42, renderedFrame: 64 }]);
  const [boundary] = fixture.events('boundary');
  assert.deepEqual(Array.from(boundary.capture.outgoing.left), outgoing);
  assert.deepEqual(Array.from(boundary.capture.outgoing.right), outgoing.map((value) => -value));
  assert.deepEqual(Array.from(boundary.capture.incoming.left), incoming);
  assert.deepEqual(Array.from(boundary.capture.incoming.right), incoming.map((value) => -value));
  assert.ok(boundary.capture.outgoing.left.length <= 64);
  assert.ok(boundary.capture.incoming.left.length <= 64);
});

test('renders three consecutive tracks across two same-quantum boundaries without silence', () => {
  const fixture = createProcessor();
  const first = sequence(1, 64);
  const second = sequence(101, 128);
  const third = sequence(301, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: first });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: second });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: first.length });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: second.length });
  play(fixture);

  const firstBoundaryQuantum = renderQuantum(fixture);
  enqueue(fixture, { streamId: 43, role: 'continuity', sequence: 0, left: third });
  markEos(fixture, { streamId: 43, role: 'continuity', emittedFrames: third.length });
  const secondBoundaryQuantum = renderQuantum(fixture);

  assert.deepEqual(firstBoundaryQuantum.left, [...first, ...second.slice(0, 64)]);
  assert.deepEqual(secondBoundaryQuantum.left, [...second.slice(64), ...third]);
  assert.deepEqual(fixture.events('boundary').map((event) => ({
    outgoingStreamId: event.outgoingStreamId,
    incomingStreamId: event.incomingStreamId,
    renderedFrame: event.renderedFrame,
  })), [
    { outgoingStreamId: 41, incomingStreamId: 42, renderedFrame: 64 },
    { outgoingStreamId: 42, incomingStreamId: 43, renderedFrame: 192 },
  ]);
  assert.equal(fixture.events('underrun').length, 0);
  assert.equal([...firstBoundaryQuantum.left, ...secondBoundaryQuantum.left].includes(0), false);
});

test('emits terminal ended once when current EOS drains without continuity', () => {
  const fixture = createProcessor();
  fixture.send({
    type: 'seek-reset',
    generation: 8,
    streamId: 51,
    timelineStartFrame: 1_234,
  });
  fixture.generation = 8;
  enqueue(fixture, {
    generation: 8,
    streamId: 51,
    role: 'current',
    sequence: 0,
    left: sequence(1, 64),
  });
  markEos(fixture, {
    generation: 8,
    streamId: 51,
    role: 'current',
    emittedFrames: 64,
  });
  play(fixture);

  const terminalQuantum = renderQuantum(fixture);
  assertRenderedSilence(fixture);

  assert.deepEqual(terminalQuantum.left.slice(0, 64), sequence(1, 64));
  assert.deepEqual(terminalQuantum.left.slice(64), Array(64).fill(0));
  assert.deepEqual(fixture.events('ended'), [{
    type: 'ended',
    generation: 8,
    streamId: 51,
    timelineFrame: 1_298,
  }]);
});

test('a near-end seek waits for its promised queued successor instead of stopping playback', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 61,
    role: 'current',
    sequence: 0,
    left: sequence(1, 64),
  });
  markEos(fixture, { streamId: 61, role: 'current', emittedFrames: 64 });
  fixture.send({
    type: 'expect-continuity',
    generation: fixture.generation,
    active: true,
  });
  play(fixture);

  assertRenderedStereo(
    fixture,
    [...sequence(1, 64), ...Array(64).fill(0)],
    [...sequence(1, 64).map((value) => -value), ...Array(64).fill(0)],
  );
  assert.equal(fixture.events('underrun').length, 1);
  assert.equal(fixture.events('underrun')[0].missingFrames, 64);
  assert.equal(fixture.events('underrun')[0].renderedFrame, 64);
  assert.equal(fixture.events('ended').length, 0);
  assert.equal(fixture.processor.playing, true);

  enqueue(fixture, {
    streamId: 62,
    role: 'continuity',
    sequence: 0,
    left: sequence(101, 128),
  });
  const successorQuantum = renderQuantum(fixture);

  assert.deepEqual(successorQuantum.left, sequence(101, 128));
  assert.equal(fixture.events('boundary').length, 1);
  assert.equal(fixture.events('ended').length, 0);
});

test('cancelling a queued successor releases EOF only for the matching generation', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 61, role: 'current', sequence: 0, left: sequence(1, 64) });
  markEos(fixture, { streamId: 61, role: 'current', emittedFrames: 64 });
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: true });
  play(fixture);
  assertRenderedStereo(
    fixture,
    [...sequence(1, 64), ...Array(64).fill(0)],
    [...sequence(1, 64).map((value) => -value), ...Array(64).fill(0)],
  );
  assert.equal(fixture.events('ended').length, 0);
  fixture.send({ type: 'expect-continuity', generation: fixture.generation - 1, active: false });
  assertRenderedSilence(fixture);
  assert.equal(fixture.events('ended').length, 0, 'stale cancellation cannot release current EOF');
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: false });
  assertRenderedSilence(fixture);
  assert.deepEqual(fixture.events('ended'), [{
    type: 'ended', generation: fixture.generation, streamId: 61, timelineFrame: 64,
  }]);
  assert.equal(fixture.processor.playing, false);
  assertRenderedSilence(fixture);
  assert.equal(fixture.events('ended').length, 1);
});

test('an expected empty successor releases terminal playback after its EOS arrives', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 63,
    role: 'current',
    sequence: 0,
    left: sequence(1, 64),
  });
  markEos(fixture, { streamId: 63, role: 'current', emittedFrames: 64 });
  fixture.send({
    type: 'expect-continuity',
    generation: fixture.generation,
    active: true,
  });
  play(fixture);

  const outgoing = sequence(1, 64);
  const silence = Array(64).fill(0);
  assertRenderedStereo(
    fixture,
    [...outgoing, ...silence],
    [...outgoing.map((value) => -value), ...silence],
  );
  assert.equal(fixture.events('ended').length, 0);

  markEos(fixture, {
    streamId: 64,
    role: 'continuity',
    emittedFrames: 0,
    authoritativeTotalFrames: 0,
  });
  assertRenderedSilence(fixture);

  assert.equal(fixture.events('ended').length, 1);
  assert.equal(fixture.processor.playing, false);
});

test('continues the promoted stream with its next sequence under the current role', () => {
  const fixture = createProcessor();
  const outgoing = sequence(1, 64);
  const preparedHead = sequence(101, 64);
  const continuation = sequence(201, QUANTUM_FRAMES);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: outgoing });
  enqueue(fixture, {
    streamId: 42,
    role: 'continuity',
    sequence: 0,
    left: preparedHead,
  });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  play(fixture);

  const boundaryQuantum = renderQuantum(fixture);
  enqueue(fixture, {
    streamId: 42,
    role: 'current',
    sequence: 1,
    left: continuation,
  });
  const continuedQuantum = renderQuantum(fixture);

  assert.deepEqual(boundaryQuantum.left, [...outgoing, ...preparedHead]);
  assert.deepEqual(continuedQuantum.left, continuation);
  assert.deepEqual(fixture.events('first-frame').map(({ streamId }) => streamId), [41, 42]);
  assert.deepEqual(fixture.events('boundary').map(({ outgoingStreamId, incomingStreamId }) => ({
    outgoingStreamId,
    incomingStreamId,
  })), [{ outgoingStreamId: 41, incomingStreamId: 42 }]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('accepts exact zero-frame EOS as identity for a newly admitted empty continuity ring', () => {
  const fixture = createProcessor({ currentCapacityFrames: 64, continuityCapacityFrames: 64 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: sequence(1, 64),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: sequence(101, 64),
  });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  play(fixture);
  assertRenderedStereo(fixture, [...sequence(1, 64), ...sequence(101, 64)]);

  assert.equal(fixture.processor.current.streamId, 42);
  assert.equal(fixture.processor.continuity.streamId, null);
  assert.equal(fixture.processor.continuity.receivedFrames, 0);

  markEos(fixture, {
    streamId: 43,
    role: 'continuity',
    emittedFrames: 0,
    authoritativeTotalFrames: 0,
  });

  assert.equal(fixture.events('protocol-reject').length, 0);
  assert.equal(fixture.processor.continuity.streamId, 43);
  assert.equal(fixture.processor.continuity.receivedFrames, 0);
  assert.equal(fixture.processor.continuity.eos, true);
  assert.equal(fixture.processor.continuity.emittedFrames, 0);
  assert.equal(fixture.processor.continuity.authoritativeTotalFrames, 0);
});

test('rejects exact zero-frame EOS identity binding for an unbound current ring', () => {
  const fixture = createProcessor({ currentCapacityFrames: 64, continuityCapacityFrames: 64 });

  markEos(fixture, {
    streamId: 42,
    role: 'current',
    emittedFrames: 0,
    authoritativeTotalFrames: 0,
  });

  assert.deepEqual(
    fixture.events('protocol-reject').map(({ operation, reason }) => ({ operation, reason })),
    [{ operation: 'eos', reason: 'identity' }],
  );
  assert.equal(fixture.processor.current.streamId, null);
  assert.equal(fixture.processor.current.eos, false);
});

test('rejects continuity zero-frame EOS identity already owned by the current ring', () => {
  const fixture = createProcessor({ currentCapacityFrames: 64, continuityCapacityFrames: 64 });
  enqueue(fixture, {
    streamId: 42, role: 'current', sequence: 0, left: [1],
  });

  markEos(fixture, {
    streamId: 42,
    role: 'continuity',
    emittedFrames: 0,
    authoritativeTotalFrames: 0,
  });

  assert.deepEqual(
    fixture.events('protocol-reject').map(({ operation, reason }) => ({ operation, reason })),
    [{ operation: 'eos', reason: 'identity' }],
  );
  assert.equal(fixture.processor.continuity.streamId, null);
  assert.equal(fixture.processor.continuity.eos, false);
});

test('keeps mismatched identity and invalid EOS frame accounting loud', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 43, role: 'continuity', sequence: 0, left: [1],
  });

  markEos(fixture, {
    streamId: 44, role: 'continuity', emittedFrames: 0, authoritativeTotalFrames: 0,
  });
  markEos(fixture, {
    streamId: 43, role: 'continuity', emittedFrames: 0, authoritativeTotalFrames: 0,
  });
  markEos(fixture, {
    streamId: 43, role: 'continuity', emittedFrames: 1, authoritativeTotalFrames: 0,
  });

  assert.deepEqual(
    fixture.events('protocol-reject').map(({ operation, reason }) => ({ operation, reason })),
    [
      { operation: 'eos', reason: 'identity' },
      { operation: 'eos', reason: 'received-frames' },
      { operation: 'eos', reason: 'invalid-eos' },
    ],
  );
  assert.equal(fixture.processor.continuity.eos, false);
});

test('bounds boundary capture to the final 64 outgoing and first 64 incoming stereo frames', () => {
  const fixture = createProcessor({ currentCapacityFrames: 256, continuityCapacityFrames: 128 });
  const outgoing = sequence(1, 192);
  const incoming = sequence(301, 128);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: outgoing });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: incoming });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 192 });
  play(fixture);

  assertRenderedStereo(fixture, sequence(1, 128));
  const second = renderQuantum(fixture);
  const [boundary] = fixture.events('boundary');

  assert.deepEqual(second.left, [...outgoing.slice(128), ...incoming.slice(0, 64)]);
  assert.equal(boundary.renderedFrame, 192);
  assert.equal(boundary.capture.outgoing.left.length, 64);
  assert.equal(boundary.capture.outgoing.right.length, 64);
  assert.equal(boundary.capture.incoming.left.length, 64);
  assert.equal(boundary.capture.incoming.right.length, 64);
  assert.deepEqual(Array.from(boundary.capture.outgoing.left), outgoing.slice(-64));
  assert.deepEqual(Array.from(boundary.capture.incoming.left), incoming.slice(0, 64));
});

test('builds boundary capture from preallocated storage without render-time slicing', () => {
  const fixture = createProcessor();
  const outgoing = sequence(1, 64);
  const incoming = sequence(101, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: outgoing });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: incoming });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  fixture.processor.snapshotOutgoingCapture = () => {
    throw new Error('boundary rendering must not allocate an outgoing snapshot');
  };
  fixture.processor.boundaryIncomingLeft.slice = () => {
    throw new Error('boundary rendering must not slice incoming left capture');
  };
  fixture.processor.boundaryIncomingRight.slice = () => {
    throw new Error('boundary rendering must not slice incoming right capture');
  };
  play(fixture);

  const rendered = renderQuantum(fixture);
  const [boundary] = fixture.events('boundary');

  assert.deepEqual(rendered.left, [...outgoing, ...incoming]);
  assert.equal(boundary.capture.outgoing.frames, 64);
  assert.equal(boundary.capture.incoming.frames, 64);
  assert.equal(boundary.capture.outgoing.left.length, 64);
  assert.equal(boundary.capture.outgoing.right.length, 64);
  assert.equal(boundary.capture.incoming.left.length, 64);
  assert.equal(boundary.capture.incoming.right.length, 64);
  assert.deepEqual(Array.from(boundary.capture.outgoing.left), outgoing);
  assert.deepEqual(Array.from(boundary.capture.outgoing.right), outgoing.map((value) => -value));
  assert.deepEqual(Array.from(boundary.capture.incoming.left), incoming);
  assert.deepEqual(Array.from(boundary.capture.incoming.right), incoming.map((value) => -value));
});

test('rejects non-monotonic sequences without poisoning the next valid enqueue', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2] });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [90, 91] });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 1, left: [3, 4] });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left.slice(0, 4), [1, 2, 3, 4]);
});

test('rejects role conflicts and malformed enqueue fields', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 99, role: 'next', sequence: 0, left: [89] });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2] });
  enqueue(fixture, { streamId: 41, role: 'continuity', sequence: 0, left: [90] });
  enqueue(fixture, { streamId: 42, role: 'current', sequence: 0, left: [91] });
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 1,
    left: [92, 93],
    frameCount: 3,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 1, left: [3, 4] });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left.slice(0, 4), [1, 2, 3, 4]);
});

test('retains and repeats a loop no longer than five seconds', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 16,
    continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2, 3, 4] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: [5, 6, 7, 8] });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 4 });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 4 });
  fixture.send({
    type: 'set-loop',
    generation: 7,
    active: true,
    kind: 'short-loop',
    startFrame: 0,
    endFrame: 4,
    retainedStreamId: 42,
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left.slice(0, 20), [
    1, 2, 3, 4,
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
  ]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('an exact five-second loop uses immutable circular storage', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 16,
    continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2, 3, 4] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: [5, 6, 7, 8] });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 4 });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 4 });
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'short-loop',
    startFrame: 0, endFrame: 40_000, retainedStreamId: 42,
  });
  assert.equal(fixture.processor.shortLoopActive, true, 'five seconds belongs to circular-loop policy');

  const retained = Array.from(fixture.processor.retainedLoopSamples.slice(0, 8));
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 1, left: [90, 91, 92, 93] });
  assert.deepEqual(
    Array.from(fixture.processor.retainedLoopSamples.slice(0, 8)),
    retained,
    'EOS loop storage cannot be mutated by a late decoder chunk',
  );
});

test('short circular replay emits an exact boundary for each audible wrap', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 16,
    continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2, 3, 4] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: [5, 6, 7, 8] });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 4 });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 4 });
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'short-loop',
    startFrame: 0, endFrame: 4, retainedStreamId: 42,
  });
  play(fixture);

  const rendered = renderQuantum(fixture);
  const boundaries = fixture.events('boundary').slice(0, 3).map((event) => ({
    outgoingStreamId: event.outgoingStreamId,
    incomingStreamId: event.incomingStreamId,
    renderedFrame: event.renderedFrame,
  }));

  assert.deepEqual(rendered.left.slice(0, 16), [
    1, 2, 3, 4, 5, 6, 7, 8, 5, 6, 7, 8, 5, 6, 7, 8,
  ]);
  assert.deepEqual(boundaries, [
    { outgoingStreamId: 41, incomingStreamId: 42, renderedFrame: 4 },
    { outgoingStreamId: 42, incomingStreamId: 42, renderedFrame: 8 },
    { outgoingStreamId: 42, incomingStreamId: 42, renderedFrame: 12 },
  ]);
  const retainedConsumption = fixture.events('consumed')
    .find((event) => event.streamId === 42 && event.audible === true);
  assert.ok(retainedConsumption, 'retained loop output reports exact audible sample evidence');
  assert.equal(retainedConsumption.frames, 124);
  assert.equal(retainedConsumption.nonZeroSamples, 248);
  assert.ok(retainedConsumption.peakSample > 0);
  assert.equal(fixture.events('underrun').length, 0);
});

test('reserves a short-loop stream before PCM arrives and retains monotonic chunks', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 16,
    continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2, 3, 4] });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 4 });
  fixture.send({
    type: 'set-loop',
    generation: 7,
    active: true,
    kind: 'short-loop',
    startFrame: 0,
    endFrame: 4,
    retainedStreamId: 42,
  });
  enqueue(fixture, { streamId: 43, role: 'continuity', sequence: 0, left: [90] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: [5, 6] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 1, left: [7, 8] });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 4 });
  play(fixture);

  const first = renderQuantum(fixture);
  const second = renderQuantum(fixture);

  assert.deepEqual(first.left.slice(0, 20), [
    1, 2, 3, 4,
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
  ]);
  assert.deepEqual(second.left.slice(0, 16), [
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
    5, 6, 7, 8,
  ]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('disabling a prepared short loop releases continuity for an ordinary stream', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 16,
    continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: [1, 2, 3, 4] });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: [5, 6, 7, 8] });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 4 });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 4 });
  fixture.send({
    type: 'set-loop',
    generation: 7,
    active: true,
    kind: 'short-loop',
    startFrame: 0,
    endFrame: 4,
    retainedStreamId: 42,
  });
  fixture.send({
    type: 'set-loop',
    generation: 7,
    active: false,
    startFrame: 0,
    endFrame: 4,
    retainedStreamId: 42,
  });
  enqueue(fixture, { streamId: 43, role: 'continuity', sequence: 0, left: [9, 10, 11, 12] });
  markEos(fixture, { streamId: 43, role: 'continuity', emittedFrames: 4 });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left.slice(0, 8), [1, 2, 3, 4, 9, 10, 11, 12]);
  assert.deepEqual(fixture.events('boundary').map(({ outgoingStreamId, incomingStreamId }) => ({
    outgoingStreamId,
    incomingStreamId,
  })), [{ outgoingStreamId: 41, incomingStreamId: 43 }]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('promotes a prepared continuity stream for a loop longer than five seconds', () => {
  const fixture = createProcessor({ currentCapacityFrames: 64, continuityCapacityFrames: 64 });
  const outgoing = sequence(1, 64);
  const incoming = sequence(101, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: outgoing });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: incoming });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  fixture.send({
    type: 'set-loop',
    generation: 7,
    active: true,
    kind: 'long-loop',
    startFrame: 0,
    endFrame: 240_001,
    retainedStreamId: 42,
  });
  play(fixture);

  assert.deepEqual(renderQuantum(fixture).left, [...outgoing, ...incoming]);
  assert.deepEqual(fixture.events('boundary').map(({ outgoingStreamId, incomingStreamId }) => (
    { outgoingStreamId, incomingStreamId }
  )), [{ outgoingStreamId: 41, incomingStreamId: 42 }]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('a long loop switches at its configured end frame before source EOS', () => {
  const fixture = createProcessor({
    sampleRate: 8_000,
    currentCapacityFrames: 128,
    continuityCapacityFrames: 128,
  });
  const outgoingPastLoopEnd = sequence(1, 128);
  const loopHead = sequence(201, 128);
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: outgoingPastLoopEnd,
  });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: loopHead });
  fixture.processor.renderedFrames = 40_000;
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'long-loop',
    startFrame: 0, endFrame: 40_001, retainedStreamId: 42,
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left, [outgoingPastLoopEnd[0], ...loopHead.slice(0, 127)]);
  assert.deepEqual(fixture.events('boundary').map(({
    outgoingStreamId, incomingStreamId, renderedFrame, timelineFrame,
  }) => ({ outgoingStreamId, incomingStreamId, renderedFrame, timelineFrame })), [{
    outgoingStreamId: 41, incomingStreamId: 42, renderedFrame: 40_001, timelineFrame: 127,
  }]);
  assert.equal(fixture.events('position').at(-1).timelineFrame, 127);
  assert.equal(fixture.events('underrun').length, 0);
});

test('a long loop holds its exact end frame when the prepared head is late', () => {
  const fixture = createProcessor({ currentCapacityFrames: 256, continuityCapacityFrames: 128 });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: sequence(1, 256),
  });
  play(fixture);
  assertRenderedStereo(fixture, sequence(1, QUANTUM_FRAMES));
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'long-loop', startFrame: 0, endFrame: 128, retainedStreamId: 42,
  });

  const held = renderQuantum(fixture);

  assert.deepEqual(held.left, Array(QUANTUM_FRAMES).fill(0));
  assert.equal(fixture.processor.current.bufferedFrames, 128);
  assert.equal(fixture.processor.timelineFrame, 128);
  assert.deepEqual(fixture.events('underrun').slice(-1), [{
    type: 'underrun', generation: 7, streamId: 41, role: 'current',
    renderedFrame: 128, missingFrames: 128,
  }]);
});

test('disabling a short loop realigns its timeline to the audible source B point', () => {
  const fixture = createProcessor({
    sampleRate: 8_000, currentCapacityFrames: 16, continuityCapacityFrames: 40_000,
  });
  enqueue(fixture, {
    streamId: 41, role: 'current', sequence: 0, left: sequence(1, 12),
  });
  enqueue(fixture, {
    streamId: 42, role: 'continuity', sequence: 0, left: sequence(6, 5),
  });
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'short-loop', startFrame: 5, endFrame: 10, retainedStreamId: 42,
  });
  play(fixture);
  assertRenderedNonSilentStereo(fixture);
  assert.notEqual(fixture.processor.timelineFrame, 10);

  fixture.send({
    type: 'set-loop', generation: 7, active: false,
    kind: 'short-loop', startFrame: 5, endFrame: 10, retainedStreamId: 42,
  });

  assert.equal(fixture.processor.timelineFrame, 10);
});

test('repreparing the same active long loop preserves its loop-local timeline cursor', () => {
  const fixture = createProcessor({
    sampleRate: 48_000,
    currentCapacityFrames: 128,
    continuityCapacityFrames: 128,
  });
  enqueue(fixture, { streamId: 42, role: 'current', sequence: 0, left: [1] });
  fixture.processor.loopActive = true;
  fixture.processor.loopKind = 'long-loop';
  fixture.processor.loopStartFrame = 48_000;
  fixture.processor.loopEndFrame = 336_000;
  fixture.processor.timelineFrame = 48_000;
  fixture.processor.renderedFrames = 336_000;
  enqueue(fixture, { streamId: 43, role: 'continuity', sequence: 0, left: [2] });

  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'long-loop', startFrame: 48_000, endFrame: 336_000, retainedStreamId: 43,
  });

  assert.equal(fixture.processor.timelineFrame, 48_000);
});

test('whole-track repeat promotes a frame-zero head without duplicating the boundary sample', () => {
  const fixture = createProcessor({ currentCapacityFrames: 64, continuityCapacityFrames: 64 });
  const ending = sequence(1, 64);
  const repeatHead = sequence(101, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: ending });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: repeatHead });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  fixture.send({
    type: 'set-loop', generation: 7, active: true,
    kind: 'whole-track-repeat',
    startFrame: 0, endFrame: 11_520_000, retainedStreamId: 42,
  });
  play(fixture);

  const rendered = renderQuantum(fixture);

  assert.deepEqual(rendered.left, [...ending, ...repeatHead]);
  assert.equal(rendered.left[63], 64);
  assert.equal(rendered.left[64], 101, 'the next audible sample is repeat frame zero');
  assert.deepEqual(fixture.events('boundary').map(({ outgoingStreamId, incomingStreamId, renderedFrame }) => ({
    outgoingStreamId, incomingStreamId, renderedFrame,
  })), [{ outgoingStreamId: 41, incomingStreamId: 42, renderedFrame: 64 }]);
  assert.equal(fixture.events('underrun').length, 0);
});

test('a position says when it was rendered, so a late page can tell', () => {
  const fixture = createProcessor();
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: Array(256).fill(0.25) });
  play(fixture);
  assertRenderedNonSilentStereo(fixture);

  assert.equal(fixture.events('position').at(-1).contextTime, fixture.events('first-frame').at(-1).contextTime);
});

test('stop clears playback and reports the exact rendered position', () => {
  const fixture = createProcessor();
  enqueue(fixture, {
    streamId: 41,
    role: 'current',
    sequence: 0,
    left: Array(128).fill(1),
  });
  play(fixture);
  fixture.send({ type: 'stop', generation: 7, reason: 'ownership-lost' });

  assert.deepEqual(renderQuantum(fixture).left, Array(128).fill(0));
  assert.deepEqual(fixture.events('stopped'), [{
    type: 'stopped',
    generation: 7,
    reason: 'ownership-lost',
    renderedFrame: 0,
  }]);
  assert.equal(fixture.events('consumed').length, 0);
});


function measuredProcessorReceiver(fixture, initialSeconds) {
  const track = {path:'/owned/terminal',title:'Terminal',artist:'Artist'};
  const role = {role:'current',streamId:41,generation:fixture.generation,track,eosReceived:true};
  const engine = {generation:fixture.generation,roles:{current:role},context:{sampleRate:48000},sampleRate:48000,snapshot:{currentTime:0,duration:200},diagnostics:{staleMessages:0,underruns:0,bufferedFrames:{current:128},inFlightFrames:{current:0}}};
  const completions=[];const requests=[];
  const c={window:{},console,AbortController,setTimeout,clearTimeout,crypto:require('node:crypto'),state:{player:{current:track}},isoNow:()=> '2026-09-09T12:00:00Z',unixNowSeconds:()=>1788955200,getPlayerPlaybackSnapshot:()=>engine.snapshot,
    fetch:async(_url,options)=>{requests.push(JSON.parse(options.body));return {ok:true,json:async()=>({ok:true})};}};
  vm.createContext(c);
  for(const name of ['player-streaming-engine.js','playback-engine.js','player-listen-session-helpers.js'])vm.runInContext(fs.readFileSync(path.join(path.dirname(processorPath),'../runtime',name),'utf8'),c);
  c.streamingEngineState=()=>engine;c.streamingRoleForId=id=>id===41?role:null;
  c.streamingRoleCapacityFrames=()=>512;c.recordStreamingRenderedPcmEvidence=()=>{};c.maybeNotifyStreamingWaveformReady=()=>{};
  c.streamingAbsoluteTimelineFrame=(_role,frame)=>frame;c.observeStreamingFacadeCallback=promise=>completions.push(promise);
  c.failStreamingEngine=(_kind,error)=>{throw error;};
  c.startListenSession(track);const session=c.state.player.listenSession;
  session.measurement.total=initialSeconds;session.measurement.contiguous=initialSeconds;session.measurement.longest=initialSeconds;role.measuredListenSession=session;
  c.handleStreamingPlaybackEnded=()=>c.finalizeListenSession('ended',{session,skipCloseSegment:true,duration:200});
  return {c,session,requests,completions,deliver(){for(const message of fixture.port.events.filter(item=>['consumed','ended','underrun'].includes(item.type)))c.handleStreamingWorkletMessage(message);}};
}

test('processor terminal quantum credits rendered frames through engine before finalizing measurement',async()=>{
  const fixture=createProcessor();enqueue(fixture,{streamId:41,role:'current',sequence:0,left:sequence(1,64)});
  markEos(fixture,{streamId:41,role:'current',emittedFrames:64});play(fixture);
  const receiver=measuredProcessorReceiver(fixture,10);renderQuantum(fixture);receiver.deliver();await Promise.all(receiver.completions);
  assert.equal(receiver.session.measurement.total,10+64/48000);
  assert.equal(receiver.requests.length,1);assert.equal(receiver.requests[0].measured_listened_seconds,10.001);
});

test('processor partial underrun credits preceding frames before ending the measured contiguous segment',()=>{
  const fixture=createProcessor();enqueue(fixture,{streamId:41,role:'current',sequence:0,left:sequence(1,32)});play(fixture);
  const receiver=measuredProcessorReceiver(fixture,2);renderQuantum(fixture);receiver.deliver();
  assert.equal(receiver.session.measurement.total,2+32/48000);
  assert.equal(receiver.session.measurement.longest,2+32/48000);
  assert.equal(receiver.session.measurement.contiguous,0);
});

test('a spliced stream of the same track continues the timeline where the cut stream ended', () => {
  const fixture = createProcessor();
  const beforeCut = sequence(1, 64);
  const afterCut = sequence(101, 64);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: beforeCut });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64, authoritativeTotalFrames: 5_064 });
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: true, timelineStartFrame: 5_064 });
  play(fixture);

  // The splice stream is late: the cut stream's end waits for it instead of ending the track.
  const silence = Array(64).fill(0);
  assertRenderedStereo(fixture, [...beforeCut, ...silence], [...beforeCut.map((value) => -value), ...silence]);
  assert.equal(fixture.events('ended').length, 0);
  assert.equal(fixture.events('underrun').length, 1);

  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: afterCut });
  // It starts at its first frame: nothing skipped or repeated.
  assertRenderedStereo(fixture, [...afterCut, ...silence], [...afterCut.map((value) => -value), ...silence]);

  const [boundary] = fixture.events('boundary');
  assert.equal(boundary.incomingStreamId, 42);
  assert.equal(boundary.timelineFrame, 5_064 + 64, 'the timeline continues from the splice frame');
  assert.equal(fixture.events('position').at(-1).timelineFrame, 5_064 + 64);
});

// The received audio ran out before the server was back (FTC-PLAYBACK-OFFLINE-007): the splice joins
// on its first chunk, while the engine, not yet told, still sends the next ones as continuity.
test('chunks sent as continuity to a splice already joined play on as the current stream', () => {
  const fixture = createProcessor();
  const beforeCut = sequence(1, 64);
  const firstAfterCut = sequence(101, 64);
  const nextAfterCut = sequence(201, QUANTUM_FRAMES);
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: beforeCut });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64, authoritativeTotalFrames: 5_064 });
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: true, timelineStartFrame: 5_064 });
  play(fixture);
  const silence = Array(64).fill(0);
  assertRenderedStereo(fixture, [...beforeCut, ...silence], [...beforeCut.map((value) => -value), ...silence]);

  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: firstAfterCut });
  assertRenderedStereo(fixture, [...firstAfterCut, ...silence], [...firstAfterCut.map((value) => -value), ...silence]);
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 1, left: nextAfterCut });
  markEos(fixture, { streamId: 42, role: 'continuity', emittedFrames: 64 + QUANTUM_FRAMES });

  assert.deepEqual(fixture.events('protocol-reject'), []);
  assertRenderedStereo(fixture, nextAfterCut);
  assertRenderedSilence(fixture);
  assert.equal(fixture.events('ended').length, 1, 'the joined stream ends the track at its own end');
});

test('a later successor after a splice starts its own timeline at zero again', () => {
  const fixture = createProcessor();
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: true, timelineStartFrame: 5_000 });
  fixture.send({ type: 'expect-continuity', generation: fixture.generation, active: true });
  enqueue(fixture, { streamId: 41, role: 'current', sequence: 0, left: sequence(1, 64) });
  enqueue(fixture, { streamId: 42, role: 'continuity', sequence: 0, left: sequence(101, 64) });
  markEos(fixture, { streamId: 41, role: 'current', emittedFrames: 64 });
  play(fixture);

  assertRenderedStereo(fixture, [...sequence(1, 64), ...sequence(101, 64)]);

  assert.equal(fixture.events('boundary')[0].timelineFrame, 64);
});

test('bounded interaction: worklet seek commands copy one fixed boundary capture after 10,000 rendered quanta', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (quanta) => {
    const counter = createInteractionCounter();
    const fixture = createProcessor({ currentCapacityFrames: 512 });
    play(fixture);
    const left = Array(QUANTUM_FRAMES).fill(0.25);
    for (let quantum = 0; quantum < quanta; quantum += 1) {
      enqueue(fixture, { streamId: 41, role: 'current', sequence: quantum, left });
      assertRenderedStereo(fixture, left);
    }
    fixture.port.events.length = 0;
    const work = await counter.measure(() => {
      for (let step = 0; step < 10; step += 1) {
        fixture.send({ type: 'reserve-seek', generation: fixture.generation, streamId: 42, timelineStartFrame: step * 64 });
        const { left, right } = fixture.processor.pendingSeek.outgoingCapture;
        counter.count('itemsVisited', left.length + right.length);
      }
      counter.count('outputEmissions', fixture.port.events.length);
    });
    assert.equal(fixture.processor.pendingSeek.outgoingCapture.frames, 64, 'the capture holds the last 64 rendered frames');
    return work;
  };
  await measureScalePair({
    id: 'js:audio-worklets/gapless-playback-processor.js#GaplessPlaybackProcessor.constructor',
    small: 10,
    large: 10000,
    run,
    budgets: { itemsVisited: 1280, outputEmissions: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

// At 8 kHz the padding bounds are 512 edge frames (64 ms) and an 80-frame (10 ms) content window.
function createAlbumBoundaryFixture({ tail, head, consecutiveAlbumBoundary }) {
  const fixture = createProcessor({
    sampleRate: 8_000, currentCapacityFrames: 4_096, continuityCapacityFrames: 4_096,
  });
  const outgoing = [...Array(1_000).fill(0.25), ...tail];
  const incoming = [...head, ...Array(1_000).fill(0.5)];
  enqueue(fixture, { streamId: 81, role: 'current', sequence: 0, left: outgoing });
  markEos(fixture, { streamId: 81, role: 'current', emittedFrames: outgoing.length });
  fixture.send({
    type: 'expect-continuity', generation: fixture.generation, active: true, consecutiveAlbumBoundary,
  });
  enqueue(fixture, { streamId: 82, role: 'continuity', sequence: 0, left: incoming });
  markEos(fixture, { streamId: 82, role: 'continuity', emittedFrames: incoming.length });
  play(fixture);
  const rendered = [];
  while (rendered.length < outgoing.length + incoming.length) rendered.push(...renderQuantum(fixture).left);
  return { fixture, rendered };
}

function quietRunAfterOutgoingContent(rendered) {
  const firstQuiet = rendered.findIndex((sample) => Math.abs(sample) < 0.01);
  const resumed = rendered.findIndex((sample, index) => index > firstQuiet && sample === 0.5);
  return { firstQuiet, run: resumed - firstQuiet };
}

test('a natural consecutive-album handoff removes proven decoder padding from both edges', () => {
  const { fixture, rendered } = createAlbumBoundaryFixture({
    tail: Array(200).fill(0.0001), head: Array(150).fill(0), consecutiveAlbumBoundary: true,
  });

  assert.equal(rendered.indexOf(0.5), 1_000, 'the successor content follows the outgoing content directly');
  assert.ok(rendered.slice(0, 1_000).every((sample) => sample === 0.25));
  assert.ok(rendered.slice(1_000, 2_000).every((sample) => sample === 0.5));
  assert.deepEqual(fixture.events('boundary-padding').map(({ edge, streamId, removableFrames, confident }) => ({
    edge, streamId, removableFrames, confident,
  })), [
    { edge: 'suffix', streamId: 81, removableFrames: 200, confident: true },
    { edge: 'prefix', streamId: 82, removableFrames: 150, confident: true },
  ]);
  const [boundary] = fixture.events('boundary');
  assert.equal(boundary.outgoingStreamId, 81);
  assert.equal(boundary.incomingStreamId, 82);
  assert.equal(boundary.renderedFrame, 1_000);
  assert.equal(fixture.events('underrun').length, 0);
  assert.equal(fixture.processor.timelineFrame, 150 + 1_000, 'the successor timeline keeps its source position');
});

test('a successor not qualified as the next album track keeps every boundary frame', () => {
  const { fixture, rendered } = createAlbumBoundaryFixture({
    tail: Array(200).fill(0.0001), head: Array(150).fill(0), consecutiveAlbumBoundary: false,
  });

  assert.deepEqual(quietRunAfterOutgoingContent(rendered), { firstQuiet: 1_000, run: 350 });
  assert.equal(fixture.events('boundary-padding').length, 0);
  assert.equal(fixture.processor.timelineFrame, 150 + 1_000);
});

test('intentional silence longer than the padding bound keeps every boundary frame', () => {
  const { fixture, rendered } = createAlbumBoundaryFixture({
    tail: Array(800).fill(0), head: Array(800).fill(0), consecutiveAlbumBoundary: true,
  });

  assert.deepEqual(quietRunAfterOutgoingContent(rendered), { firstQuiet: 1_000, run: 1_600 });
  assert.deepEqual(fixture.events('boundary-padding').map(({ edge, removableFrames, confident }) => ({
    edge, removableFrames, confident,
  })), [
    { edge: 'suffix', removableFrames: 0, confident: false },
    { edge: 'prefix', removableFrames: 0, confident: false },
  ]);
});

test('a fade into the boundary keeps every frame because its edge is not far below the content', () => {
  const fadeOut = Array.from({ length: 2_000 }, (_unused, index) => 0.25 * (1 - ((index + 1) / 2_000)));
  const fadeIn = fadeOut.slice().reverse();
  const { fixture, rendered } = createAlbumBoundaryFixture({
    tail: fadeOut, head: fadeIn, consecutiveAlbumBoundary: true,
  });

  assert.deepEqual(rendered.slice(1_000, 5_000), [...fadeOut, ...fadeIn].map(Math.fround));
  assert.ok(fixture.events('boundary-padding').every(({ removableFrames, confident }) => (
    removableFrames === 0 && confident === false
  )));
});

test('a hard cut without quiet edges is left untouched', () => {
  const { fixture, rendered } = createAlbumBoundaryFixture({
    tail: [], head: [], consecutiveAlbumBoundary: true,
  });

  assert.equal(rendered.indexOf(0.5), 1_000);
  assert.ok(fixture.events('boundary-padding').every(({ removableFrames }) => removableFrames === 0));
});

// The shortened wait loads silently, and music stops 5 minutes after the
// server was last heard, enforced here so that a frozen page or a sleeping computer cannot outlast it.
function gatedPlayer() {
  const fixture = createProcessor({ processorOptions: { awaitsPermission: true }, currentCapacityFrames: 48_000 });
  fixture.send({ type: 'enqueue', generation: fixture.generation, streamId: 1, role: 'current', sequence: 0,
    frameCount: 48_000, pcm: new Float32Array(96_000).fill(0.5) });
  fixture.send({ type: 'play', generation: fixture.generation });
  return {
    ...fixture,
    sound() {
      const output = [new Float32Array(QUANTUM_FRAMES), new Float32Array(QUANTUM_FRAMES)];
      fixture.processor.process([], [output]);
      return output[0].some((sample) => sample !== 0);
    },
    permit: (forMs, untilMs = fixture.context.wallMs + forMs) => fixture.send({ type: 'may-sound', forMs, untilMs }),
  };
}

test('a playing stream renders and consumes nothing until it may sound', () => {
  const player = gatedPlayer();

  for (let quantum = 0; quantum < 20; quantum += 1) assert.equal(player.sound(), false);
  assert.equal(player.events('first-frame').length, 0);
  assert.equal(player.processor.current.bufferedFrames, 48_000, 'loaded, waiting');

  player.permit(300_000);

  assert.equal(player.sound(), true, 'the grant is all it waited for');
});

test('it falls silent after the allowed time of rendered audio, whatever the wall clock says', () => {
  const player = gatedPlayer();
  player.permit(8, player.context.wallMs + 3_600_000);

  assert.equal(player.sound(), true);
  assert.equal(player.sound(), true);
  assert.equal(player.sound(), true);
  assert.equal(player.sound(), false, '8 ms are three quanta');
});

test('it falls silent at the wall clock deadline, as after the computer slept', () => {
  const player = gatedPlayer();
  player.permit(300_000);
  assert.equal(player.sound(), true);

  player.context.wallMs += 300_001;

  assert.equal(player.sound(), false);
});

test('a permission that waited in the queue never counts from when it arrived', () => {
  const player = gatedPlayer();
  const until = player.context.wallMs + 300_000;
  player.context.wallMs += 300_001;

  player.permit(300_000, until);

  assert.equal(player.sound(), false);
});

test('a permission taken back silences the next quantum, and a new one plays on from that frame', () => {
  const player = gatedPlayer();
  player.permit(300_000);
  assert.equal(player.sound(), true);

  player.permit(0, 0);
  assert.equal(player.sound(), false);
  const held = player.processor.current.bufferedFrames;
  assert.equal(player.sound(), false);
  assert.equal(player.processor.current.bufferedFrames, held);

  player.permit(300_000);
  assert.equal(player.sound(), true);
});
