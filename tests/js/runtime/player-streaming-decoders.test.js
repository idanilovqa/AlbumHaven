const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const vm = require('node:vm');

const decodersPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'player-streaming-decoders.js');
const appRoot = path.join(__dirname, '..', '..', '..', 'music_app');
const PAGE_ORIGIN = 'https://album-haven.test';

// The vendored file a page's decoder module address names, recorded as it loads.
function vendoredModuleUrl(url, imported) {
  const { pathname } = new URL(url);
  imported.push(pathname);
  return pathToFileURL(path.join(appRoot, pathname)).href;
}

// A module Worker runs the decoders' Worker source in a context of its own.
function moduleWorkerClass(pageContext, imported) {
  return class {
    constructor(_url, options) {
      assert.equal(options?.type, 'module');
      const self = { postMessage: (data) => setImmediate(() => this.onmessage({ data })) };
      const workerContext = vm.createContext({ self, URL, Set });
      const source = vm.runInContext('STREAMING_MODULE_WORKER_SOURCE', pageContext);
      vm.runInContext(source, workerContext, { importModuleDynamically: vm.constants.USE_MAIN_CONTEXT_DEFAULT_LOADER });
      this.receive = self;
      this.imported = imported;
      this.terminated = false;
    }

    postMessage(data) {
      const payload = data.op === 'open' ? vendoredModuleUrl(data.payload, this.imported) : data.payload;
      setImmediate(() => this.receive.onmessage({ data: { ...data, payload } }));
    }

    terminate() { this.terminated = true; }
  };
}

// A build's decoder classes. [failing] names classes whose decoders never start (a browser that cannot
// run a Worker); every other decoder answers the self-check clip exactly.
function loadDecoders({ failing = [], webAssembly = false, audioDecoder = null, wrong = [], moduleWorker = false } = {}) {
  const made = [];
  const scripts = [];
  const imported = [];
  const context = { console: { warn() {} }, setTimeout, atob: (text) => Buffer.from(text, 'base64').toString('binary'), Uint8Array, Promise };
  // A Node context has WebAssembly; the Opus and Vorbis builds are listed only where it runs.
  context.WebAssembly = webAssembly ? {} : undefined;
  if (audioDecoder) Object.assign(context, audioDecoder);
  const clips = {};
  const decoderClass = (className, codec) => class {
    constructor() {
      this.className = className;
      this.freed = false;
      this.resets = 0;
      this.ready = failing.includes(className) ? Promise.reject(new Error('no worker')) : Promise.resolve();
      this.ready.catch(() => {});
      made.push(this);
    }

    async decode() {
      const clip = clips[codec];
      const channel = new Float32Array(clip.frames);
      channel[0] = wrong.includes(codec) ? 0 : clip.magnitude;
      return { samplesDecoded: clip.frames, channelData: [channel, channel] };
    }

    async flush() { return { samplesDecoded: 0, channelData: [] }; }

    async reset() { this.resets += 1; }

    free() { this.freed = true; }
  };
  Object.assign(context, { URL, Blob, Float32Array, Map });
  context.window = {
    location: { href: `${PAGE_ORIGIN}/` },
    'mpg123-decoder': { MPEGDecoder: decoderClass('MPEGDecoder', 'mp3'), MPEGDecoderWebWorker: decoderClass('MPEGDecoderWebWorker', 'mp3') },
    'flac-decoder': { FLACDecoder: decoderClass('FLACDecoder', 'flac'), FLACDecoderWebWorker: decoderClass('FLACDecoderWebWorker', 'flac') },
  };
  const lazyBuilds = {
    'ogg-opus-decoder.min.js': ['ogg-opus-decoder', { OggOpusDecoder: decoderClass('OggOpusDecoder', 'opus'), OggOpusDecoderWebWorker: decoderClass('OggOpusDecoderWebWorker', 'opus') }],
    'ogg-vorbis-decoder.min.js': ['ogg-vorbis-decoder', { OggVorbisDecoder: decoderClass('OggVorbisDecoder', 'vorbis'), OggVorbisDecoderWebWorker: decoderClass('OggVorbisDecoderWebWorker', 'vorbis') }],
  };
  context.document = {
    createElement: () => ({}),
    head: {
      appendChild: (script) => {
        const file = script.src.split('/').pop().split('?')[0];
        scripts.push(file);
        if (lazyBuilds[file]) context.window[lazyBuilds[file][0]] = lazyBuilds[file][1];
        queueMicrotask(() => script.onload());
      },
    },
  };
  context.state = { player: { streaming: {} } };
  vm.createContext(context);
  if (moduleWorker) context.Worker = moduleWorkerClass(context, imported);
  vm.runInContext(fs.readFileSync(decodersPath, 'utf8'), context, { filename: decodersPath });
  context.importStreamingDecoderModule = (url) => import(vendoredModuleUrl(url, imported));
  Object.assign(clips, vm.runInContext('STREAMING_DECODER_SELF_CHECK_CLIPS', context));
  return { context, made, scripts, imported };
}

// WebCodecs' AudioDecoder, as a browser that decodes AAC offers it: each ADTS frame becomes 1024
// samples whose first value is the frame's length, so a test sees which frames it was given.
function webCodecs({ supported = true } = {}) {
  const configured = [];
  class EncodedAudioChunk {
    constructor({ type, timestamp, data }) { Object.assign(this, { type, timestamp, data }); }
  }
  class AudioDecoder {
    static async isConfigSupported(config) { return { supported, config }; }

    constructor({ output, error }) {
      this.output = output;
      this.error = error;
      this.state = 'unconfigured';
      this.decodeQueueSize = 0;
    }

    configure(config) { configured.push(config); this.state = 'configured'; }

    decode(chunk) {
      const value = chunk.data.length;
      queueMicrotask(() => this.output({
        numberOfFrames: 1024,
        numberOfChannels: 2,
        copyTo(plane) { plane.fill(0); plane[0] = value; },
        close() {},
      }));
    }

    async flush() {}

    reset() {}

    close() { this.state = 'closed'; }
  }
  return { configured, globals: { AudioDecoder, EncodedAudioChunk } };
}

function adtsFrame(payloadBytes) {
  const length = payloadBytes + 7;
  // AAC-LC, 44.1 kHz (index 4), stereo.
  return Uint8Array.from([0xFF, 0xF1, (1 << 6) | (4 << 2), (2 << 6) | (length >> 11), (length >> 3) & 0xFF,
    ((length & 7) << 5) | 0x1F, 0xFC, ...new Uint8Array(payloadBytes)]);
}

// At 4x CPU a press waited behind about 0.7 s of decoding a second on the
// page's thread. Songs decode in each build's Worker class; the pool hands a stream a started one.
test('songs decode in the build\'s Worker class, and the first stream takes a decoder started at warm-up', async () => {
  const { context, made } = loadDecoders();
  assert.deepEqual([...await context.ensureStreamingDecoders()], ['mp3', 'flac', 'tta']);
  await new Promise((resolve) => setImmediate(resolve));
  const warmed = made.filter(({ freed }) => !freed);
  assert.deepEqual(warmed.map(({ className }) => className), ['MPEGDecoderWebWorker', 'FLACDecoderWebWorker']);

  const decoder = context.createStreamingDecoder('mp3');
  assert.equal(decoder, warmed[0], 'the warm decoder, not a new Worker');
  await new Promise((resolve) => setTimeout(resolve, 5));
  const next = context.createStreamingDecoder('mp3');
  assert.notEqual(next, decoder);
  assert.equal(next.resets, 1, 'the stream of a switch also finds a decoder started and reset beforehand');
  assert.equal(next.className, 'MPEGDecoderWebWorker');
});

test('a browser that cannot start a decoder Worker decodes on the page instead', async () => {
  const { context } = loadDecoders({ failing: ['MPEGDecoderWebWorker'] });
  assert.deepEqual([...await context.ensureStreamingDecoders()], ['mp3', 'flac', 'tta']);
  assert.equal(context.createStreamingDecoder('mp3').className, 'MPEGDecoder');
  assert.equal(context.createStreamingDecoder('flac').className, 'FLACDecoderWebWorker');
});

test('a released decoder is reset for the next stream while the pool has room, and freed past it', async () => {
  const { context } = loadDecoders();
  await context.ensureStreamingDecoders();
  const streams = [0, 1, 2, 3].map(() => context.createStreamingDecoder('mp3'));
  const resetsBefore = streams.map(({ resets }) => resets);
  for (const decoder of streams) context.releaseStreamingDecoder('mp3', decoder);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(streams.map(({ resets, freed }, index) => [resets - resetsBefore[index], freed]),
    [[1, false], [1, false], [0, true], [0, true]]);
  assert.equal(context.createStreamingDecoder('mp3'), streams[1], 'the next stream takes a reset one');
});

// Owner decision (2026-12-08): OGG, Opus and AAC stream as their own bytes to a client that decodes
// them. The client lists only codecs it can decode, and each WebAssembly decoder loads only when a
// song of its codec plays.
test('a browser lists Opus and Vorbis without loading them, and AAC only where WebCodecs decodes it', async () => {
  const decodes = loadDecoders({ webAssembly: true, audioDecoder: webCodecs().globals });
  assert.deepEqual([...await decodes.context.ensureStreamingDecoders()], ['mp3', 'flac', 'opus', 'vorbis', 'wavpack', 'tta', 'aac']);
  assert.deepEqual(decodes.scripts, ['mpg123-decoder.min.js', 'flac-decoder.min.js'], 'nothing loaded before a song needs it');

  const noAac = loadDecoders({ webAssembly: true, audioDecoder: webCodecs({ supported: false }).globals });
  assert.deepEqual([...await noAac.context.ensureStreamingDecoders()], ['mp3', 'flac', 'opus', 'vorbis', 'wavpack', 'tta']);
});

test('an Opus or Vorbis decoder loads and checks itself when its first song plays, then decodes in its Worker', async () => {
  const { context, scripts } = loadDecoders({ webAssembly: true });
  await context.ensureStreamingDecoders();
  const decoder = context.createStreamingDecoder('opus');
  await decoder.ready;
  assert.deepEqual(scripts.slice(2), ['ogg-opus-decoder.min.js']);
  const decoded = await decoder.decode(new Uint8Array(4));
  assert.ok(decoded.samplesDecoded > 0);
  const second = context.createStreamingDecoder('opus');
  await second.ready;
  assert.deepEqual(scripts.slice(2), ['ogg-opus-decoder.min.js'], 'loaded once');
});

test('a decoder that fails its check when its first song plays is no longer listed', async () => {
  const { context } = loadDecoders({ webAssembly: true, wrong: ['vorbis'] });
  await context.ensureStreamingDecoders();
  const decoder = context.createStreamingDecoder('vorbis');
  await assert.rejects(decoder.ready);
  assert.deepEqual([...context.state.player.streaming.encodedCodecs], ['mp3', 'flac', 'opus', 'wavpack', 'tta']);
});

// Owner decision (2026-12-09): WavPack and TTA stream as their own bytes to a client that decodes
// them, with the pinned @audio decoders, which load and check themselves when a first song plays.
test('a WavPack or TTA decoder loads its module when its first song plays and decodes in a module Worker', async () => {
  const { context, imported } = loadDecoders({ webAssembly: true, moduleWorker: true });
  await context.ensureStreamingDecoders();
  assert.deepEqual(imported, [], 'nothing loaded before a song needs it');
  for (const codec of ['wavpack', 'tta']) {
    const decoder = context.createStreamingDecoder(codec);
    await decoder.ready;
    const clip = vm.runInContext(`STREAMING_DECODER_SELF_CHECK_CLIPS.${codec}`, context);
    const decoded = await decoder.decode(Buffer.from(clip.bytes, 'base64'));
    const flushed = await decoder.flush();
    assert.equal(decoded.samplesDecoded + flushed.samplesDecoded, clip.frames, codec);
    assert.equal(decoded.sampleRate, 44_100);
    assert.equal(vm.runInContext('streamingDecoderClassNames', context)[codec], 'ModuleWorker');
    const next = context.createStreamingDecoder(codec);
    await next.ready;
    assert.ok(next.worker, `${codec} decodes in its module Worker`);
    context.releaseStreamingDecoder(codec, next);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(next.worker.terminated, true, 'a module decoder has no reset, so it ends');
  }
  // The self-check's Worker, then each stream's own (the browser's cache serves the module again).
  assert.deepEqual(imported.map((file) => file.split('/').pop()),
    ['decode-wavpack.js', 'decode-wavpack.js', 'decode-wavpack.js', 'decode-tta.js', 'decode-tta.js', 'decode-tta.js']);
  assert.deepEqual([...context.state.player.streaming.encodedCodecs].slice(-2), ['wavpack', 'tta']);
});

test('a browser that cannot start a module Worker decodes WavPack and TTA on the page', async () => {
  const { context } = loadDecoders({ webAssembly: true });
  await context.ensureStreamingDecoders();
  for (const codec of ['wavpack', 'tta']) {
    const decoder = context.createStreamingDecoder(codec);
    await decoder.ready;
    const clip = vm.runInContext(`STREAMING_DECODER_SELF_CHECK_CLIPS.${codec}`, context);
    const decoded = await decoder.decode(Buffer.from(clip.bytes, 'base64'));
    assert.equal(decoded.samplesDecoded, clip.frames, codec);
    assert.equal(vm.runInContext('streamingDecoderClassNames', context)[codec], 'Module', `${codec} decodes on the page`);
  }
});

test('AAC decodes its ADTS frames with the browser\'s decoder, frames split across chunks included', async () => {
  const codecs = webCodecs();
  const { context } = loadDecoders({ webAssembly: true, audioDecoder: codecs.globals });
  await context.ensureStreamingDecoders();
  const decoder = context.createStreamingDecoder('aac');
  await decoder.ready;
  const bytes = new Uint8Array([...adtsFrame(100), ...adtsFrame(200), ...adtsFrame(300)]);
  const first = await decoder.decode(bytes.subarray(0, 150));
  const rest = await decoder.decode(bytes.subarray(150));
  const flushed = await decoder.flush();
  const values = [first, rest, flushed].flatMap(({ channelData, samplesDecoded }) => (
    Array.from({ length: samplesDecoded / 1024 }, (_, frame) => channelData[0][frame * 1024])));
  assert.deepEqual(values, [107, 207, 307], 'every frame once, whole and in order');
  assert.equal(first.samplesDecoded + rest.samplesDecoded + flushed.samplesDecoded, 3 * 1024);
  assert.deepEqual(codecs.configured.map(({ codec, sampleRate, numberOfChannels }) => [codec, sampleRate, numberOfChannels]),
    [['mp4a.40.2', 44_100, 2]]);
});

// WebCodecs' AudioDecoder as a browser that decodes FLAC offers it: each chunk decodes to the block
// size its frame header names, and the first sample of the first block carries `magnitude`.
function flacWebCodecs(magnitude) {
  const configured = [];
  const chunks = [];
  class EncodedAudioChunk {
    constructor({ type, timestamp, data }) { Object.assign(this, { type, timestamp, data }); }
  }
  class AudioDecoder {
    static async isConfigSupported(config) { return { supported: config.codec === 'flac', config }; }

    constructor({ output }) { this.output = output; this.state = 'unconfigured'; }

    configure(config) { configured.push(config); this.state = 'configured'; }

    decode(chunk) {
      chunks.push(chunk);
      const data = chunk.data;
      const code = data[2] >> 4;
      const sizeAt = 5;
      const frames = code === 6 ? data[sizeAt] + 1 : code === 7 ? ((data[sizeAt] << 8) | data[sizeAt + 1]) + 1
        : code === 1 ? 192 : code <= 5 ? 576 << (code - 2) : 256 << (code - 8);
      const first = chunks.length === 1;
      queueMicrotask(() => this.output({
        numberOfFrames: frames,
        numberOfChannels: 2,
        copyTo(plane) { plane.fill(0); if (first) plane[0] = magnitude; },
        close() {},
      }));
    }

    async flush() {}

    close() { this.state = 'closed'; }
  }
  return { configured, chunks, globals: { AudioDecoder, EncodedAudioChunk } };
}

// Owner decision (2026-12-08): raw audio is never sent. A browser whose FLAC build cannot run (no
// WebAssembly, as in iOS Lockdown Mode) decodes FLAC with its own decoder where it has one.
test('a browser whose FLAC build cannot run decodes FLAC with WebCodecs, frames split across chunks included', async () => {
  const probe = loadDecoders();
  const clip = vm.runInContext('STREAMING_DECODER_SELF_CHECK_CLIPS.flac', probe.context);
  const codecs = flacWebCodecs(clip.magnitude);
  const { context } = loadDecoders({ failing: ['FLACDecoderWebWorker', 'FLACDecoder'], audioDecoder: codecs.globals });
  assert.deepEqual([...await context.ensureStreamingDecoders()], ['mp3', 'flac', 'tta']);
  const [config] = codecs.configured;
  assert.equal(config.codec, 'flac');
  assert.equal(config.numberOfChannels, 2);
  assert.deepEqual([...config.description.subarray(0, 8)], [0x66, 0x4C, 0x61, 0x43, 0x80, 0, 0, 34]);

  const bytes = Uint8Array.from(Buffer.from(clip.bytes, 'base64'));
  const before = codecs.chunks.length;
  const decoder = context.createStreamingDecoder('flac');
  await decoder.ready;
  const parts = [bytes.subarray(0, 20), bytes.subarray(20, 4_000), bytes.subarray(4_000)];
  let frames = 0;
  for (const part of parts) frames += (await decoder.decode(part)).samplesDecoded;
  frames += (await decoder.flush()).samplesDecoded;
  assert.equal(frames, clip.frames, 'every frame once, whole, whatever the chunks');
  const chunks = codecs.chunks.slice(before);
  const audio = chunks.reduce((total, { data }) => total + data.length, 0);
  assert.equal(chunks[0].data[0], 0xFF);
  let header = 4;
  for (let last = 0; !last; header += 4 + ((bytes[header + 1] << 16) | (bytes[header + 2] << 8) | bytes[header + 3])) {
    last = bytes[header] & 0x80;
  }
  assert.equal(audio, bytes.length - header, 'the chunks hold every byte after the header, and nothing else');
  assert.ok(chunks.every(({ timestamp }, index) => index === 0 || timestamp > chunks[index - 1].timestamp));

  const none = loadDecoders({ failing: ['FLACDecoderWebWorker', 'FLACDecoder'] });
  assert.deepEqual([...await none.context.ensureStreamingDecoders()], ['mp3', 'tta'], 'no FLAC without a decoder for it');
});
