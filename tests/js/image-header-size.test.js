const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const zlib = require('node:zlib');

const helperUrl = pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', 'imageHeaderSize.js')).href;
const load = () => import(helperUrl);

function chunk(type, data) {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(zlib.crc32(body));
  return Buffer.concat([length, body, crc]);
}

// A complete PNG any decoder accepts: grey, 8 bit, every pixel zero.
function png(width, height) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  const rows = Buffer.alloc((width + 1) * height);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', zlib.deflateSync(rows)),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

function segment(marker, data) {
  const head = Buffer.alloc(4);
  head[0] = 0xff;
  head[1] = marker;
  head.writeUInt16BE(data.length + 2, 2);
  return Buffer.concat([head, data]);
}

// The start of a JPEG as a camera or the app's encoder writes it: an APP0 block, a quantisation table, then the frame header.
function jpeg(width, height, frameMarker = 0xc0) {
  const frame = Buffer.alloc(15);
  frame[0] = 8;
  frame.writeUInt16BE(height, 1);
  frame.writeUInt16BE(width, 3);
  frame[5] = 3;
  return Buffer.concat([
    Buffer.from([0xff, 0xd8]),
    segment(0xe0, Buffer.from('JFIF\0\x01\x01\0\0\x01\0\x01\0\0', 'latin1')),
    segment(0xdb, Buffer.alloc(65)),
    segment(frameMarker, frame),
    segment(0xda, Buffer.alloc(10)),
  ]);
}

function riff(chunkName, data) {
  const size = Buffer.alloc(4);
  size.writeUInt32LE(4 + 8 + data.length);
  const chunkSize = Buffer.alloc(4);
  chunkSize.writeUInt32LE(data.length);
  return Buffer.concat([Buffer.from('RIFF'), size, Buffer.from('WEBP'), Buffer.from(chunkName, 'latin1'), chunkSize, data]);
}

function webpLossy(width, height) {
  const data = Buffer.alloc(10);
  data.set([0x10, 0x00, 0x00, 0x9d, 0x01, 0x2a], 0);
  data.writeUInt16LE(width, 6);
  data.writeUInt16LE(height, 8);
  return riff('VP8 ', data);
}

function webpLossless(width, height) {
  const data = Buffer.alloc(5);
  data[0] = 0x2f;
  data.writeUInt32LE(((width - 1) | ((height - 1) << 14)) >>> 0, 1);
  return riff('VP8L', data);
}

function webpExtended(width, height) {
  const data = Buffer.alloc(10);
  data.writeUIntLE(width - 1, 4, 3);
  data.writeUIntLE(height - 1, 7, 3);
  return riff('VP8X', data);
}

function gif(width, height) {
  const data = Buffer.alloc(13);
  data.write('GIF89a', 'latin1');
  data.writeUInt16LE(width, 6);
  data.writeUInt16LE(height, 8);
  return data;
}

test('the size comes from the header of each format the app serves as a cover', async () => {
  const { readImageSize } = await load();

  assert.deepEqual(readImageSize(png(3, 2)), { format: 'png', width: 3, height: 2 });
  assert.deepEqual(readImageSize(jpeg(640, 480)), { format: 'jpeg', width: 640, height: 480 });
  assert.deepEqual(readImageSize(jpeg(1200, 900, 0xc2)), { format: 'jpeg', width: 1200, height: 900 }, 'a progressive JPEG');
  assert.deepEqual(readImageSize(webpLossy(480, 360)), { format: 'webp', width: 480, height: 360 });
  assert.deepEqual(readImageSize(webpLossless(500, 300)), { format: 'webp', width: 500, height: 300 });
  assert.deepEqual(readImageSize(webpExtended(2000, 1500)), { format: 'webp', width: 2000, height: 1500 });
  assert.deepEqual(readImageSize(gif(16, 9)), { format: 'gif', width: 16, height: 9 });
  assert.deepEqual(readImageSize(new Uint8Array(png(1, 1))), { format: 'png', width: 1, height: 1 }, 'bytes that are not a Buffer');
});

test('a file cut off before its size fails by naming its format', async () => {
  const { readImageSize } = await load();

  assert.throws(() => readImageSize(png(3, 2).subarray(0, 20)), /The PNG image ends before its header gives a size/u);
  const fullJpeg = jpeg(640, 480);
  assert.throws(() => readImageSize(fullJpeg.subarray(0, 40)), /The JPEG image ends before its header gives a size/u);
  assert.throws(() => readImageSize(fullJpeg.subarray(0, 95)), /The JPEG image ends before its header gives a size/u, 'cut inside the frame header');
  assert.throws(() => readImageSize(webpLossy(480, 360).subarray(0, 24)), /The WebP image ends before its header gives a size/u);
  assert.throws(() => readImageSize(webpExtended(20, 15).subarray(0, 26)), /The WebP image ends before its header gives a size/u);
  assert.throws(() => readImageSize(gif(16, 9).subarray(0, 8)), /The GIF image ends before its header gives a size/u);
});

test('a body that is not an image fails with its length and first bytes', async () => {
  const { readImageSize } = await load();

  assert.throws(
    () => readImageSize(Buffer.from('<!doctype html><title>Sign in</title>')),
    /The body is not a PNG, JPEG, WebP or GIF image: 37 bytes starting 3c21646f63747970\./u,
  );
  assert.throws(() => readImageSize(Buffer.from('{"detail":"Not found"}')), /is not a PNG, JPEG, WebP or GIF image: 22 bytes/u);
  assert.throws(() => readImageSize(Buffer.alloc(0)), /0 bytes starting \(nothing\)/u);
  assert.throws(() => readImageSize(undefined), /0 bytes starting \(nothing\)/u);
});

test('an image whose header declares no area fails', async () => {
  const { readImageSize } = await load();

  assert.throws(() => readImageSize(png(0, 2)), /The PNG image declares no positive size \(0 x 2\)/u);
  assert.throws(() => readImageSize(jpeg(640, 0)), /The JPEG image declares no positive size \(640 x 0\)/u);
  assert.throws(() => readImageSize(gif(0, 0)), /The GIF image declares no positive size/u);
});
