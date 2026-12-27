// Reads product barcodes with the device camera, and draws QR codes. Both run in the browser with the vendored
// zxing-wasm build, loaded on first use; no picture leaves the device here.
const BARCODE_LIBRARY_BASE_URL = '/static/vendor/zxing-wasm/';
const BARCODE_SCAN_INTERVAL_MS = 200;
// A barcode that stays in view is read once; it counts again after it was out of view this long.
const BARCODE_OUT_OF_VIEW_MS = 1500;
const barcodeLibraries = new Map();

// `name` is reader or writer. Both builds answer to the same global, so each is taken as soon as its script has run.
function loadBarcodeLibrary(name) {
  if (!barcodeLibraries.has(name)) {
    barcodeLibraries.set(name, new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = `${BARCODE_LIBRARY_BASE_URL}${name}.js`;
      script.onload = () => {
        const library = window.ZXingWASM;
        // The build's default fetches its wasm from a public CDN; ours is served by this app.
        library.prepareZXingModule({ overrides: { locateFile: (file) => `${BARCODE_LIBRARY_BASE_URL}${file}` } });
        resolve(library);
      };
      script.onerror = () => { barcodeLibraries.delete(name); reject(new Error('The barcode reader could not be loaded.')); };
      document.head.append(script);
    }));
  }
  return barcodeLibraries.get(name);
}

// The digits of the first EAN or UPC barcode in a camera frame (ImageData) or a photo (Blob); '' when none.
async function readBarcodeDigits(source) {
  const reader = await loadBarcodeLibrary('reader');
  const found = await reader.readBarcodes(source, { formats: ['EANUPC'], tryHarder: true, maxNumberOfSymbols: 1 });
  return String(found.find((result) => result.isValid)?.text || '').replace(/\D/g, '');
}

// A QR code of `text` as SVG markup.
async function buildQrCodeSvg(text) {
  const writer = await loadBarcodeLibrary('writer');
  const { svg, error } = await writer.writeBarcode(text, { format: 'QRCode', scale: 4 });
  if (!svg) throw new Error(error || 'The QR code could not be drawn.');
  return svg.slice(svg.indexOf('<svg'));
}

// Shows the back camera in `video` and calls `onDigits` for every barcode that comes into view, until stopped.
// `onState` hears 'starting', 'ready', 'none' (no camera, or not allowed) or 'failed'. Returns the function that stops it.
function startBarcodeCamera(video, { onDigits, onState }) {
  let stream = null;
  let timer = null;
  let stopped = false;
  let last = { digits: '', seenAt: 0 };
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    stream?.getTracks().forEach((track) => track.stop());
    video.srcObject = null;
  };
  const frame = document.createElement('canvas');
  const look = async () => {
    if (stopped) return;
    if (!video.isConnected) { stop(); return; }
    if (video.videoWidth) {
      frame.width = video.videoWidth;
      frame.height = video.videoHeight;
      const context = frame.getContext('2d', { willReadFrequently: true });
      context.drawImage(video, 0, 0);
      try {
        const digits = await readBarcodeDigits(context.getImageData(0, 0, frame.width, frame.height));
        if (stopped) return;
        const now = Date.now();
        if (digits) {
          const again = digits === last.digits && now - last.seenAt < BARCODE_OUT_OF_VIEW_MS;
          last = { digits, seenAt: now };
          if (!again) onDigits(digits);
        }
      } catch {
        if (!stopped) onState('failed');
        return;
      }
    }
    timer = setTimeout(look, BARCODE_SCAN_INTERVAL_MS);
  };
  (async () => {
    onState('starting');
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 } }, audio: false });
    } catch {
      if (!stopped) onState('none');
      return;
    }
    if (stopped) { stream.getTracks().forEach((track) => track.stop()); return; }
    video.srcObject = stream;
    await video.play().catch(() => {});
    if (stopped) return;
    onState('ready');
    look();
  })();
  return stop;
}
