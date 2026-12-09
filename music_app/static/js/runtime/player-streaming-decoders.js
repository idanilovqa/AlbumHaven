// Every client decodes with these pinned builds; AAC alone decodes with the browser's own decoder
// (WebCodecs), where the browser says it can (owner decision, 2026-12-08). Raw audio is never sent,
// so a browser whose FLAC build cannot run (no WebAssembly) decodes FLAC with WebCodecs where it can.
const STREAMING_DECODER_BASE_URL = '/static/vendor/wasm-audio-decoders/';
// Each build decodes in a Worker of its own (its `workerClassName`), so a song decoding never holds
// the page: on the page's thread a press waited behind about 0.7 s of decoding a second at 4x CPU
// (a press is instant even at 100% CPU). A browser that cannot start one
// decodes on the page's thread instead.
const STREAMING_DECODER_BUILDS = {
  mp3: { file: 'mpg123-decoder.min.js', global: 'mpg123-decoder', className: 'MPEGDecoder', workerClassName: 'MPEGDecoderWebWorker' },
  flac: { file: 'flac-decoder.min.js', global: 'flac-decoder', className: 'FLACDecoder', workerClassName: 'FLACDecoderWebWorker' },
  // Loaded, and checked, only when a song of its codec first plays; listed wherever WebAssembly runs.
  opus: { file: 'ogg-opus-decoder.min.js', global: 'ogg-opus-decoder', className: 'OggOpusDecoder', workerClassName: 'OggOpusDecoderWebWorker', lazy: true },
  vorbis: { file: 'ogg-vorbis-decoder.min.js', global: 'ogg-vorbis-decoder', className: 'OggVorbisDecoder', workerClassName: 'OggVorbisDecoderWebWorker', lazy: true },
};
const STREAMING_AAC_CODEC = 'mp4a.40.2';
const STREAMING_AAC_FRAME_SAMPLES = 1024;
const STREAMING_AAC_RATES = [96_000, 88_200, 64_000, 48_000, 44_100, 32_000, 24_000, 22_050, 16_000, 12_000, 11_025, 8_000, 7_350];
// How long a decode waits for the browser's decoder to hand back the frames it was given.
const STREAMING_WEBCODECS_OUTPUT_WAIT_MS = 20;
// The class name a codec decoding with the browser's own decoder is listed under.
const STREAMING_WEBCODECS_CLASS = 'WebCodecs';
const STREAMING_FLAC_STREAMINFO_BYTES = 34;
// Decoders kept ready, reset, per codec: a stream takes one instead of starting a Worker.
const STREAMING_DECODER_POOL_SIZE = 2;
const STREAMING_DECODER_SELF_CHECK_TOLERANCE = 0.01;
const STREAMING_DECODER_SELF_CHECK_CLIPS = {
  "mp3": {
    "bytes": "//tQZAAAAYsL0h08YAAAAA0goAABC0DNPlnGgAAAADSDAAAACv22AV6vV6vV7PHu/VkU/xviFhqxcy5qMREABAIBiD4f4IcTg/wQdOdPu6fOdPu6fdghhhAAhOAIC//2YPDhhAV6EJI8Chk34oDCIYMLL1Iw5SYAgPgZIDp8D1E+Ea/EaJEeo4f8T4RoLsO0YX/yRMi8XkS7/+PUyLxeMS6Xf/9IvF4FQWBr/iUJA0r+/u8EAUmA8CKYIQGZgcALmBgDaYTQnZkQFAmPl5OYc//7UmQQAPHiC0WHewAAAAANIOAAAQa0KxlA58LAAAA0gAAABJrxj3g5GB4A6YCQHIcCqMwEpO9DP+r////2f/t8AAolIgmB2rhQ7Fn5cZOYRChfgwHtTzRIC4AADKMzYYhOUdl6oq/ZV02udRP7//1q/fu/9NeCCKK6zLVNi1QILmJvGAyJkZksAIoYA8AXg0AGWBgCQSKd6j9v//kFWI6fbr1cm2zi//9R4AEBIYEwIAKBYMAcB8wOAGjAdDnMgkuEywehzocOYMugYwwcgAiE//tSZC2P8YsLRIAa+LAAAA0gAAABB2gtFhXsAAAAADSCgAAECUwPQFzPsoG3BXH//+3b/7dKIQAAADAQA+g+uu4wBgCPJgpPME0QJWAwARGzRmAvMHwA4y4SOzBBAQMgsoQwFwI/AyAMBhl+BmAwGkIBIX/hY+A0PDGgtn/iaClyCCtBzf/xH4YzFoFgEGDL//5bIkSBBxc5DhkP//xOA6x3jTIIiYlYiH///jMEaOMWMhhUsAAADYkFgkFgsFYYAADFgDJpGOeC3PgaCI8qwMz/+1JkTYAD8E1LJnqAAAAADSDAAAAP0QlZuSmAEAAANIMAAAAQBQE0b4JzD0wGImpdQ4GtwGGwA0wUwdUiZeDfQ3QYjEfBgFJzFFvhCYP4CIwN2gIGGAHSWr/C3sG1gvSFkgn0LRgxaitkkv+JCHhDpgteD9w1QGKQ2YOL+r/8+TpNFIrlWkxBTUUzLjEwMKqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqv/7UmQlj/AAAGkHAAAIAAANIOAAAQAAAaQAAAAgAAA0gAAABKqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",
    "frames": 5760,
    "magnitude": 189.017
  },
  "flac": {
    "bytes": "ZkxhQwAAACIEAAQAAADqAAGYCsRC8AAADcg4Ot8jxz5ldGCP1KLOJYo0BAAALAwAAABMYXZmNjMuMS4xMDEBAAAAFAAAAGVuY29kZXI9TGF2ZjYzLjEuMTAxgQAgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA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",
    "frames": 3528,
    "magnitude": 198.443
  },
  "opus": {
    "bytes": "T2dnUwACAAAAAAAAAAAAAAAAAAAAAAIotXIBE09wdXNIZWFkAQE4AYC7AAAAAABPZ2dTAAAAAAAAAAAAAAAAAAABAAAASZW+VAEuT3B1c1RhZ3MGAAAAZmZtcGVnAQAAABQAAABlbmNvZGVyPUxhdmMgbGlib3B1c09nZ1MABHgMAAAAAAAAAAAAAAIAAABB0kKuBHNJTTd4gXvGEXb0dQAAB47Kadu7zEjcFr2b01gneJO8N0Rezy2XAGmAEYAsAzirRWH9ibd+DRe/IKUrteorXtOnSNEY8gtcAU9foZYhrt7gUwDWZWU/H6bLuXe/l2LBEs+Nwn39AID/+saItt4QuE/GI2vqh8kFeJ4eoef8lU1OqhgKyl0HZEQ0lEU+ZmbKRO0fDURr80/MpVVFQZ608/wTOGV57ZnwG3+9PJJz1e6P66t2MqX0oQw1vqu7YZm/vXiZwl91nPxLOkWrWn59ezd8ArRKYfCJJ4fOUPvjwwTLr5lkfBcaM43rrroZm9vh1xm1yKF51hyzaOUrJZgMXL1kCBG7FNC7CA35/9sFeAYwZoFzxsBJuMvKRJiJHnq0KNHQAkK5JECH9JYZcJVbrbmAhqgEzU/Vh4pMN14U3YGEzWV1IQ==",
    "frames": 3192,
    "magnitude": 228.57
  },
  "vorbis": {
    "bytes": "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",
    "frames": 2646,
    "magnitude": 211.604
  }
};

function loadStreamingDecoderScript(file) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    const version = String(window.__ALBUM_HAVEN_RUNTIME_ASSET_VERSION__ || '');
    script.src = STREAMING_DECODER_BASE_URL + file
      + (version ? `?v=${encodeURIComponent(version)}` : '');
    script.onload = resolve;
    script.onerror = () => reject(new Error(`Failed to load ${file}`));
    document.head.appendChild(script);
  });
}

// The class each codec decodes with, once its self-check passed: the Worker one where it works.
const streamingDecoderClassNames = {};
const streamingDecoderPool = {};

function newStreamingDecoder(codec, className = streamingDecoderClassNames[codec]) {
  if (codec === 'aac') return new StreamingAacDecoder();
  if (className === STREAMING_WEBCODECS_CLASS) return new StreamingFlacDecoder();
  const { global } = STREAMING_DECODER_BUILDS[codec];
  return new window[global][className || STREAMING_DECODER_BUILDS[codec].className]();
}

// A decoder whose build loads, and checks itself, before its first song decodes.
function lazyStreamingDecoder(codec) {
  let decoder = null;
  return {
    ready: loadLazyStreamingDecoder(codec).then(() => {
      decoder = newStreamingDecoder(codec);
      return decoder.ready;
    }),
    decode: (bytes) => decoder.decode(bytes),
    flush: () => decoder.flush(),
    reset: () => decoder.reset(),
    free: () => decoder?.free(),
  };
}

const lazyStreamingDecoderLoads = {};

function loadLazyStreamingDecoder(codec) {
  lazyStreamingDecoderLoads[codec] ??= (async () => {
    await loadStreamingDecoderScript(STREAMING_DECODER_BUILDS[codec].file);
    const className = await verifiedStreamingDecoderClass(codec);
    if (!className) throw new Error(`The ${codec} decoder failed its self-check.`);
    streamingDecoderClassNames[codec] = className;
  })().catch((error) => {
    // Its songs stream as FLAC from now on.
    const engine = state.player.streaming;
    engine.encodedCodecs = (engine.encodedCodecs || []).filter((listed) => listed !== codec);
    console.warn(`[AlbumHaven][Playback] The ${codec} decoder is unavailable.`, error);
    throw error;
  });
  return lazyStreamingDecoderLoads[codec];
}

function createStreamingDecoder(codec) {
  if (STREAMING_DECODER_BUILDS[codec]?.lazy && !streamingDecoderClassNames[codec]) return lazyStreamingDecoder(codec);
  const pooled = streamingDecoderPool[codec]?.pop();
  if (!pooled) return newStreamingDecoder(codec);
  // The next stream (a switch's, while this one still plays) finds one started too.
  if (!streamingDecoderPool[codec].length) {
    setTimeout(() => {
      if (!streamingDecoderPool[codec].length) releaseStreamingDecoder(codec, newStreamingDecoder(codec));
    }, 0);
  }
  return pooled;
}

// A stream's decoder goes back to the pool, reset, while the pool has room; otherwise it ends.
function releaseStreamingDecoder(codec, decoder) {
  const pool = (streamingDecoderPool[codec] ??= []);
  if (pool.length >= STREAMING_DECODER_POOL_SIZE || typeof decoder.reset !== 'function') {
    void Promise.resolve(decoder.ready).then(() => decoder.free()).catch(() => {});
    return;
  }
  pool.push(decoder);
  void Promise.resolve(decoder.ready).then(() => decoder.reset()).catch(() => {
    pool.splice(pool.indexOf(decoder) >>> 0, 1);
    try { decoder.free(); } catch (_error) { /* already gone */ }
  });
}

async function streamingDecoderPassesSelfCheck(codec, className) {
  const clip = STREAMING_DECODER_SELF_CHECK_CLIPS[codec];
  const bytes = Uint8Array.from(atob(clip.bytes), (char) => char.charCodeAt(0));
  const decoder = newStreamingDecoder(codec, className);
  await decoder.ready;
  try {
    const decoded = await decoder.decode(bytes);
    const flushed = await decoder.flush?.();
    const frames = decoded.samplesDecoded + (flushed?.samplesDecoded || 0);
    let magnitude = 0;
    for (const output of [decoded, flushed]) {
      for (const sample of output?.channelData?.[0] || []) magnitude += Math.abs(sample);
    }
    return frames === clip.frames
      && Math.abs(magnitude - clip.magnitude) <= STREAMING_DECODER_SELF_CHECK_TOLERANCE;
  } finally {
    decoder.free();
  }
}

// FLAC with the browser's own decoder, checked on the same clip as the build.
async function verifiedWebCodecsFlac() {
  if (typeof AudioDecoder !== 'function' || typeof EncodedAudioChunk !== 'function') return null;
  try {
    return await streamingDecoderPassesSelfCheck('flac', STREAMING_WEBCODECS_CLASS) ? STREAMING_WEBCODECS_CLASS : null;
  } catch (_error) {
    return null;
  }
}

async function verifiedStreamingDecoderClass(codec) {
  const build = STREAMING_DECODER_BUILDS[codec];
  for (const className of [build.workerClassName, build.className]) {
    if (!className || typeof window[build.global]?.[className] !== 'function') continue;
    try {
      if (await streamingDecoderPassesSelfCheck(codec, className)) return className;
    } catch (_error) {
      // A Worker that cannot start leaves the page's thread to decode.
    }
  }
  return null;
}

async function detectVerifiedStreamingCodecs() {
  const codecs = [];
  for (const [codec, build] of Object.entries(STREAMING_DECODER_BUILDS)) {
    if (build.lazy) {
      if (typeof WebAssembly === 'object') codecs.push(codec);
      continue;
    }
    let className = null;
    try {
      await loadStreamingDecoderScript(build.file);
      className = await verifiedStreamingDecoderClass(codec);
      if (!className) console.warn(`[AlbumHaven][Playback] The ${codec} decoder failed its self-check.`);
    } catch (error) {
      console.warn(`[AlbumHaven][Playback] The ${codec} decoder is unavailable.`, error);
    }
    if (!className && codec === 'flac') className = await verifiedWebCodecsFlac();
    if (!className) continue;
    streamingDecoderClassNames[codec] = className;
    codecs.push(codec);
    // A first song finds its decoder started.
    releaseStreamingDecoder(codec, newStreamingDecoder(codec));
  }
  if (await browserDecodesStreamingAac()) codecs.push('aac');
  return codecs;
}

async function browserDecodesStreamingAac() {
  if (typeof AudioDecoder !== 'function' || typeof EncodedAudioChunk !== 'function') return false;
  try {
    const { supported } = await AudioDecoder.isConfigSupported({
      codec: STREAMING_AAC_CODEC, sampleRate: 44_100, numberOfChannels: 2,
    });
    return supported === true;
  } catch (_error) {
    return false;
  }
}

// A codec in the shape of the other decoders, decoded by the browser's own decoder (WebCodecs). A
// subclass cuts the bytes into the codec's frames (`split`), configuring the decoder at the first.
class StreamingWebCodecsDecoder {
  constructor() {
    this.ready = Promise.resolve();
    this.reset();
  }

  async decode(bytes) {
    const joined = new Uint8Array(this.pending.length + bytes.length);
    joined.set(this.pending);
    joined.set(bytes, this.pending.length);
    this.pending = joined.slice(this.split(joined, false));
    await this.settle();
    return this.take();
  }

  submit(data, frameSamples) {
    this.decoder.decode(new EncodedAudioChunk({
      type: 'key',
      timestamp: Math.round((this.samples * 1e6) / this.sampleRate),
      data,
    }));
    this.samples += frameSamples;
    this.frames += 1;
  }

  open(config) {
    this.sampleRate = config.sampleRate;
    this.decoder = new AudioDecoder({
      output: (data) => {
        this.outputs.push(data);
        this.outputFrames += 1;
        this.wake?.();
      },
      error: (error) => {
        this.error = error;
        this.wake?.();
      },
    });
    this.decoder.configure(config);
  }

  // Waits until the decoder has handed back every frame it was given, less those it holds back
  // (they come with later frames or the flush), so a decode returns what its bytes held.
  async settle() {
    while (!this.error && this.outputFrames + this.heldBack < this.frames) {
      const before = this.outputFrames;
      await new Promise((resolve) => {
        this.wake = resolve;
        setTimeout(resolve, STREAMING_WEBCODECS_OUTPUT_WAIT_MS);
      });
      this.wake = null;
      if (this.outputFrames === before) this.heldBack = this.frames - this.outputFrames;
    }
    if (this.error) throw this.error;
  }

  take() {
    const outputs = this.outputs;
    this.outputs = [];
    const samplesDecoded = outputs.reduce((total, data) => total + data.numberOfFrames, 0);
    const channels = outputs[0]?.numberOfChannels || 0;
    const channelData = Array.from({ length: channels }, () => new Float32Array(samplesDecoded));
    let written = 0;
    for (const data of outputs) {
      for (let channel = 0; channel < channels; channel += 1) {
        const plane = new Float32Array(data.numberOfFrames);
        data.copyTo(plane, { planeIndex: Math.min(channel, data.numberOfChannels - 1), format: 'f32-planar' });
        channelData[channel].set(plane, written);
      }
      written += data.numberOfFrames;
      data.close();
    }
    return { channelData, samplesDecoded, sampleRate: this.sampleRate };
  }

  async flush() {
    this.split(this.pending, true);
    this.pending = new Uint8Array(0);
    if (this.decoder) await this.decoder.flush();
    if (this.error) throw this.error;
    return this.take();
  }

  reset() {
    this.free();
    this.pending = new Uint8Array(0);
    this.samples = 0;
    this.frames = 0;
    this.outputFrames = 0;
    this.heldBack = 0;
    this.error = null;
  }

  free() {
    if (this.decoder && this.decoder.state !== 'closed') this.decoder.close();
    this.decoder = null;
    for (const data of this.outputs || []) data.close();
    this.outputs = [];
  }
}

// The server sends ADTS frames, which the browser's decoder takes as they are (WebCodecs reads ADTS
// when given no description).
class StreamingAacDecoder extends StreamingWebCodecsDecoder {
  split(bytes) {
    let offset = 0;
    while (offset + 7 <= bytes.length) {
      if (bytes[offset] !== 0xFF || (bytes[offset + 1] & 0xF6) !== 0xF0) throw new Error('ADTS sync lost');
      const length = ((bytes[offset + 3] & 3) << 11) | (bytes[offset + 4] << 3) | (bytes[offset + 5] >> 5);
      if (length < 7) throw new Error('ADTS frame too short');
      if (offset + length > bytes.length) break;
      if (!this.decoder) {
        this.open({
          codec: STREAMING_AAC_CODEC,
          sampleRate: STREAMING_AAC_RATES[(bytes[offset + 2] >> 2) & 0x0F],
          numberOfChannels: ((bytes[offset + 2] & 1) << 2) | (bytes[offset + 3] >> 6),
        });
      }
      this.submit(bytes.slice(offset, offset + length), STREAMING_AAC_FRAME_SAMPLES);
      offset += length;
    }
    return offset;
  }
}

const STREAMING_FLAC_CRC8 = Uint8Array.from({ length: 256 }, (_, value) => {
  let crc = value;
  for (let bit = 0; bit < 8; bit += 1) crc = crc & 0x80 ? ((crc << 1) ^ 0x07) & 0xFF : (crc << 1) & 0xFF;
  return crc;
});

// The block size of the FLAC frame whose header starts at `at`, or 0 when no whole, valid header
// (its CRC-8 included) starts there. FLAC frames carry no length: one ends where the next begins.
function streamingFlacBlockSize(bytes, at) {
  if (at + 5 > bytes.length || bytes[at] !== 0xFF || (bytes[at + 1] & 0xFE) !== 0xF8) return 0;
  const sizeCode = bytes[at + 2] >> 4;
  const rateCode = bytes[at + 2] & 0x0F;
  const channels = bytes[at + 3] >> 4;
  if (!sizeCode || rateCode === 15 || channels > 10 || ((bytes[at + 3] >> 1) & 7) === 3 || (bytes[at + 3] & 1)) return 0;
  // The frame or sample number, UTF-8 coded in one to seven bytes.
  const lead = bytes[at + 4];
  const numberBytes = lead < 0x80 ? 1 : [0xC0, 0xE0, 0xF0, 0xF8, 0xFC, 0xFE]
    .findIndex((prefix, index) => (lead & ~(0xFF >> (index + 3)) & 0xFF) === prefix) + 2;
  if (numberBytes === 1 && lead >= 0x80) return 0;
  let end = at + 4 + numberBytes;
  const sizeBytes = sizeCode === 6 ? 1 : sizeCode === 7 ? 2 : 0;
  end += sizeBytes + (rateCode === 12 ? 1 : rateCode === 13 || rateCode === 14 ? 2 : 0);
  if (end >= bytes.length) return 0;
  for (let index = at + 5; index < at + 4 + numberBytes; index += 1) {
    if ((bytes[index] & 0xC0) !== 0x80) return 0;
  }
  let crc = 0;
  for (let index = at; index < end; index += 1) crc = STREAMING_FLAC_CRC8[crc ^ bytes[index]];
  if (crc !== bytes[end]) return 0;
  const sizeAt = at + 4 + numberBytes;
  if (sizeCode === 1) return 192;
  if (sizeCode <= 5) return 576 << (sizeCode - 2);
  if (sizeCode === 6) return bytes[sizeAt] + 1;
  if (sizeCode === 7) return ((bytes[sizeAt] << 8) | bytes[sizeAt + 1]) + 1;
  return 256 << (sizeCode - 8);
}

// The server's FLAC opens with `fLaC` and its metadata blocks; their STREAMINFO is the decoder's
// description. Each frame goes to the decoder once the next frame's header is in (or at the flush).
class StreamingFlacDecoder extends StreamingWebCodecsDecoder {
  split(bytes, final) {
    let offset = 0;
    if (!this.decoder) {
      offset = this.openFromHeader(bytes);
      if (!offset) return 0;
    }
    if (offset < bytes.length && !streamingFlacBlockSize(bytes, offset) && bytes.length - offset >= 17) {
      throw new Error('FLAC sync lost');
    }
    while (offset < bytes.length) {
      const blockSize = streamingFlacBlockSize(bytes, offset);
      if (!blockSize) break;
      let next = offset + 2;
      while (next < bytes.length && !streamingFlacBlockSize(bytes, next)) next += 1;
      if (next >= bytes.length && !final) break;
      this.submit(bytes.slice(offset, next), blockSize);
      offset = next;
    }
    return offset;
  }

  // Configures the decoder from the stream's header; the first frame's offset, or 0 until it is in.
  openFromHeader(bytes) {
    if (bytes.length < 4) return 0;
    if (bytes[0] !== 0x66 || bytes[1] !== 0x4C || bytes[2] !== 0x61 || bytes[3] !== 0x43) throw new Error('FLAC stream marker missing');
    let offset = 4;
    let streaminfo = null;
    for (;;) {
      if (offset + 4 > bytes.length) return 0;
      const last = bytes[offset] & 0x80;
      const length = (bytes[offset + 1] << 16) | (bytes[offset + 2] << 8) | bytes[offset + 3];
      if (offset + 4 + length > bytes.length) return 0;
      if ((bytes[offset] & 0x7F) === 0 && length === STREAMING_FLAC_STREAMINFO_BYTES) {
        streaminfo = bytes.subarray(offset + 4, offset + 4 + length);
      }
      offset += 4 + length;
      if (last) break;
    }
    if (!streaminfo) throw new Error('FLAC STREAMINFO missing');
    const description = new Uint8Array(8 + STREAMING_FLAC_STREAMINFO_BYTES);
    description.set([0x66, 0x4C, 0x61, 0x43, 0x80, 0, 0, STREAMING_FLAC_STREAMINFO_BYTES]);
    description.set(streaminfo, 8);
    this.open({
      codec: 'flac',
      sampleRate: (streaminfo[10] << 12) | (streaminfo[11] << 4) | (streaminfo[12] >> 4),
      numberOfChannels: ((streaminfo[12] >> 1) & 7) + 1,
      description,
    });
    return offset;
  }
}

function ensureStreamingDecoders() {
  const engine = state.player.streaming;
  engine.decodersPromise ??= detectVerifiedStreamingCodecs().then((codecs) => {
    engine.encodedCodecs = codecs;
    return codecs;
  });
  return engine.decodersPromise;
}
