// Decodes the bytes a stream would send with the shipped decoder build, for conformance tests.
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

// The browser builds name a worker package that synchronous decoding never touches.
const moduleRequire = Module.prototype.require;
Module.prototype.require = function requireDecoderDependency(id) {
  return id === '@eshaz/web-worker' ? class {} : moduleRequire.call(this, id);
};

const VENDOR_DIR = path.join(__dirname, '../../../music_app/static/vendor/wasm-audio-decoders');
const BUILDS = {
  mp3: { file: 'mpg123-decoder.min.js', className: 'MPEGDecoder' },
  flac: { file: 'flac-decoder.min.js', className: 'FLACDecoder' },
  opus: { file: 'ogg-opus-decoder.min.js', className: 'OggOpusDecoder' },
  vorbis: { file: 'ogg-vorbis-decoder.min.js', className: 'OggVorbisDecoder' },
};
// ES modules whose `decoder()` makes a synchronous streaming decoder.
const MODULES = {
  wavpack: 'decode-wavpack/decode-wavpack.js',
  tta: 'decode-tta/decode-tta.js',
};

async function createDecoder(codec) {
  if (MODULES[codec]) {
    const module = await import(pathToFileURL(path.join(VENDOR_DIR, MODULES[codec])).href);
    const decoder = await module.decoder();
    const counted = (output) => ({ ...output, samplesDecoded: output.channelData[0]?.length || 0 });
    return {
      decode: (bytes) => counted(decoder.decode(bytes)),
      flush: () => counted(decoder.flush()),
      free: () => decoder.free(),
    };
  }
  const build = BUILDS[codec];
  const file = path.join(VENDOR_DIR, build.file);
  // The Opus build finds its own address from the script tag that loaded it and names the page's
  // Worker class, as in a page; synchronous decoding uses neither.
  globalThis.document = { currentScript: { tagName: 'SCRIPT', src: pathToFileURL(file).href } };
  globalThis.Worker ??= class {};
  const Decoder = require(file)[build.className];
  delete globalThis.document;
  const decoder = new Decoder();
  await decoder.ready;
  return decoder;
}

async function main() {
  const request = JSON.parse(fs.readFileSync(0, 'utf8'));
  const decoder = await createDecoder(request.codec);
  const bytes = fs.readFileSync(request.bytesPath);
  const left = [];
  const keep = async (output) => {
    if (output?.samplesDecoded) left.push(Float32Array.from(output.channelData[0]));
  };
  for (let offset = 0; offset < bytes.length; offset += 65_536) {
    await keep(await decoder.decode(bytes.subarray(offset, offset + 65_536)));
  }
  await keep(await decoder.flush?.());
  decoder.free();
  const frames = left.reduce((total, part) => total + part.length, 0);
  const output = Buffer.alloc(frames * 4);
  let written = 0;
  for (const part of left) {
    Buffer.from(part.buffer, part.byteOffset, part.byteLength).copy(output, written);
    written += part.byteLength;
  }
  fs.writeFileSync(request.outputPath, output);
  process.stdout.write(JSON.stringify({ frames }));
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
