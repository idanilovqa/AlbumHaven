import zlib from 'node:zlib';

// Decodes the 8-bit, non-interlaced RGB/RGBA PNG that Playwright screenshots
// produce into an RGBA pixel buffer, so painted pixels are read in Node instead
// of drawing the screenshot back into the application page.
const SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function paeth(left, up, upLeft) {
  const estimate = left + up - upLeft;
  const toLeft = Math.abs(estimate - left);
  const toUp = Math.abs(estimate - up);
  const toUpLeft = Math.abs(estimate - upLeft);
  if (toLeft <= toUp && toLeft <= toUpLeft) return left;
  return toUp <= toUpLeft ? up : upLeft;
}

export function decodePng(buffer) {
  if (!buffer.subarray(0, 8).equals(SIGNATURE)) throw new Error('Screenshot is not a PNG image.');
  let offset = 8;
  let header = null;
  const compressed = [];
  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset);
    const type = buffer.toString('ascii', offset + 4, offset + 8);
    const data = buffer.subarray(offset + 8, offset + 8 + length);
    if (type === 'IHDR') {
      header = {
        width: data.readUInt32BE(0), height: data.readUInt32BE(4),
        bitDepth: data[8], colorType: data[9], interlace: data[12],
      };
    } else if (type === 'IDAT') {
      compressed.push(data);
    } else if (type === 'IEND') {
      break;
    }
    offset += length + 12;
  }
  if (!header || header.bitDepth !== 8 || header.interlace !== 0 || ![2, 6].includes(header.colorType)) {
    throw new Error(`Unsupported screenshot PNG format: ${JSON.stringify(header)}`);
  }
  const channels = header.colorType === 6 ? 4 : 3;
  const stride = header.width * channels;
  const raw = zlib.inflateSync(Buffer.concat(compressed));
  const rgba = Buffer.alloc(header.width * header.height * 4);
  let previous = Buffer.alloc(stride);
  for (let y = 0; y < header.height; y += 1) {
    const filter = raw[y * (stride + 1)];
    const line = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    const row = Buffer.alloc(stride);
    for (let x = 0; x < stride; x += 1) {
      const left = x >= channels ? row[x - channels] : 0;
      const up = previous[x];
      const upLeft = x >= channels ? previous[x - channels] : 0;
      const predictor = filter === 0 ? 0
        : filter === 1 ? left
          : filter === 2 ? up
            : filter === 3 ? (left + up) >> 1
              : filter === 4 ? paeth(left, up, upLeft)
                : NaN;
      if (Number.isNaN(predictor)) throw new Error(`Unsupported PNG filter ${filter}.`);
      row[x] = (line[x] + predictor) & 0xff;
    }
    for (let x = 0; x < header.width; x += 1) {
      const target = (y * header.width + x) * 4;
      rgba[target] = row[x * channels];
      rgba[target + 1] = row[x * channels + 1];
      rgba[target + 2] = row[x * channels + 2];
      rgba[target + 3] = channels === 4 ? row[x * channels + 3] : 255;
    }
    previous = row;
  }
  return { width: header.width, height: header.height, data: rgba };
}

export function parseCssRgb(value) {
  const channels = String(value || '').match(/[\d.]+/g);
  if (!/^rgba?\(/u.test(String(value || '').trim()) || !channels || channels.length < 3) {
    throw new Error(`Expected a computed rgb() colour, got "${value}".`);
  }
  return channels.slice(0, 3).map(Number);
}
