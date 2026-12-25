// The pixel size an image file declares in its own header: PNG, JPEG, WebP and GIF, the formats the app
// serves as covers. Read from bytes the test fetched itself, so a page never has to load or decode an image
// only for a test to learn its size.

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function truncated(format) {
  return new Error(`The ${format} image ends before its header gives a size.`);
}

function pngSize(bytes) {
  if (bytes.length < 24 || bytes.toString('latin1', 12, 16) !== 'IHDR') throw truncated('PNG');
  return { format: 'png', width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20) };
}

function gifSize(bytes) {
  if (bytes.length < 10) throw truncated('GIF');
  return { format: 'gif', width: bytes.readUInt16LE(6), height: bytes.readUInt16LE(8) };
}

function jpegSize(bytes) {
  let offset = 2;
  while (offset + 4 <= bytes.length) {
    if (bytes[offset] !== 0xff) throw new Error('The JPEG image has a broken segment before its size.');
    const marker = bytes[offset + 1];
    if (marker === 0xff) { offset += 1; continue; }
    // Markers without a length: restarts, start and end of image, TEM.
    if ((marker >= 0xd0 && marker <= 0xd9) || marker === 0x01) { offset += 2; continue; }
    const isFrameHeader = marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
    if (isFrameHeader) {
      if (offset + 9 > bytes.length) break;
      return { format: 'jpeg', width: bytes.readUInt16BE(offset + 7), height: bytes.readUInt16BE(offset + 5) };
    }
    offset += 2 + bytes.readUInt16BE(offset + 2);
  }
  throw truncated('JPEG');
}

function webpSize(bytes) {
  const chunk = bytes.toString('latin1', 12, 16);
  if (chunk === 'VP8X') {
    if (bytes.length < 30) throw truncated('WebP');
    return { format: 'webp', width: bytes.readUIntLE(24, 3) + 1, height: bytes.readUIntLE(27, 3) + 1 };
  }
  if (chunk === 'VP8L') {
    if (bytes.length < 25 || bytes[20] !== 0x2f) throw truncated('WebP');
    const bits = bytes.readUInt32LE(21);
    return { format: 'webp', width: (bits & 0x3fff) + 1, height: ((bits >>> 14) & 0x3fff) + 1 };
  }
  if (chunk === 'VP8 ') {
    if (bytes.length < 30 || bytes[23] !== 0x9d || bytes[24] !== 0x01 || bytes[25] !== 0x2a) throw truncated('WebP');
    return { format: 'webp', width: bytes.readUInt16LE(26) & 0x3fff, height: bytes.readUInt16LE(28) & 0x3fff };
  }
  throw truncated('WebP');
}

export function readImageSize(body) {
  const bytes = Buffer.isBuffer(body) ? body : Buffer.from(body || []);
  let size;
  if (bytes.length >= 8 && bytes.subarray(0, 8).equals(PNG_SIGNATURE)) size = pngSize(bytes);
  else if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) size = jpegSize(bytes);
  else if (bytes.length >= 16 && bytes.toString('latin1', 0, 4) === 'RIFF' && bytes.toString('latin1', 8, 12) === 'WEBP') size = webpSize(bytes);
  else if (bytes.length >= 6 && /^GIF8[79]a$/u.test(bytes.toString('latin1', 0, 6))) size = gifSize(bytes);
  else {
    throw new Error(
      `The body is not a PNG, JPEG, WebP or GIF image: ${bytes.length} bytes starting ${bytes.subarray(0, 8).toString('hex') || '(nothing)'}.`,
    );
  }
  if (!(size.width > 0 && size.height > 0)) {
    throw new Error(`The ${size.format.toUpperCase()} image declares no positive size (${size.width} x ${size.height}).`);
  }
  return size;
}
