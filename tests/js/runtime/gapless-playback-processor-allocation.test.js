// The audio thread renders a quantum every ~2.7 ms and must not allocate per frame: per-frame arrays and
// per-quantum closures in the worklet made the browser report a steady ~17 output underruns a second
// while a song played (Sandbox1, 2026-12-08). Measured here: 100 s of audio caused 146 young-generation
// collections before, about 31 after.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { PerformanceObserver } = require('node:perf_hooks');
const test = require('node:test');

const processorPath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'audio-worklets', 'gapless-playback-processor.js',
);
const SAMPLE_RATE = 48_000;
const QUANTUM_FRAMES = 128;
const RENDERED_SECONDS = 100;
// A message the worklet posts per quantum is fine; anything allocated per frame is not.
const MAX_COLLECTIONS = 75;

// Loaded as plain code, not in a vm context, so its globals are as fast as an AudioWorkletGlobalScope's.
function loadProcessor() {
  let Processor = null;
  class FakeAudioWorkletProcessor {
    constructor() {
      this.posted = 0;
      this.port = { onmessage: null, postMessage: () => { this.posted += 1; } };
    }
  }
  // eslint-disable-next-line no-new-func
  new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', 'currentTime',
    fs.readFileSync(processorPath, 'utf8'))(
    FakeAudioWorkletProcessor, (_name, registered) => { Processor = registered; }, SAMPLE_RATE, 0,
  );
  return new Processor();
}

async function collectionsWhile(work) {
  let collections = 0;
  const observer = new PerformanceObserver((list) => { collections += list.getEntries().length; });
  observer.observe({ entryTypes: ['gc'] });
  work();
  // Entries are delivered after the work, on a later turn.
  await new Promise((resolve) => { setTimeout(resolve, 50); });
  observer.disconnect();
  return collections;
}

test('playing 100 s of a song allocates nothing per frame on the audio thread', async () => {
  const processor = loadProcessor();
  const send = (data) => processor.port.onmessage({ data });
  send({
    type: 'configure', generation: 7, sampleRate: SAMPLE_RATE, currentCapacityFrames: SAMPLE_RATE * 4,
    continuityCapacityFrames: 1024, startupBufferFrames: 1,
  });
  send({ type: 'play', generation: 7 });
  const chunkFrames = 4_800;
  const chunk = new Float32Array(chunkFrames * 2).fill(0.25);
  const left = new Float32Array(QUANTUM_FRAMES);
  const right = new Float32Array(QUANTUM_FRAMES);
  const quanta = Math.round((RENDERED_SECONDS * SAMPLE_RATE) / QUANTUM_FRAMES);
  let sounding = 0;
  let sequence = 0;
  let queuedFrames = 0;

  const collections = await collectionsWhile(() => {
    for (let quantum = 0; quantum < quanta; quantum += 1) {
      if (queuedFrames < QUANTUM_FRAMES * 4) {
        send({
          type: 'enqueue', generation: 7, streamId: 1, role: 'current', sequence, frameCount: chunkFrames, pcm: chunk,
        });
        sequence += 1;
        queuedFrames += chunkFrames;
      }
      assert.equal(processor.process([], [[left, right]]), true);
      queuedFrames -= QUANTUM_FRAMES;
      if (left[0] === 0.25 && right[QUANTUM_FRAMES - 1] === 0.25) sounding += 1;
    }
  });

  assert.equal(sounding, quanta, 'every quantum rendered the song');
  assert.ok(processor.posted <= quanta * 3, `at most a few messages a quantum: ${processor.posted}`);
  assert.ok(collections <= MAX_COLLECTIONS, `${collections} collections while rendering ${RENDERED_SECONDS} s`);
});
