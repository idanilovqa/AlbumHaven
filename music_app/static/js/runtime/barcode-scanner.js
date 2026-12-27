// Reads a product barcode with the device camera. Decoding runs in the browser with the vendored
// zxing-wasm build, loaded on first use; no picture leaves the device.
const BARCODE_READER_BASE_URL = '/static/vendor/zxing-wasm/';
const BARCODE_SCAN_INTERVAL_MS = 200;
let barcodeReaderLoading = null;

function loadBarcodeReader() {
  barcodeReaderLoading ||= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = `${BARCODE_READER_BASE_URL}reader.js`;
    script.onload = () => {
      // The build's default fetches its wasm from a public CDN; ours is served by this app.
      window.ZXingWASM.prepareZXingModule({ overrides: { locateFile: (file) => `${BARCODE_READER_BASE_URL}${file}` } });
      resolve(window.ZXingWASM);
    };
    script.onerror = () => { barcodeReaderLoading = null; reject(new Error('The barcode reader could not be loaded.')); };
    document.head.append(script);
  });
  return barcodeReaderLoading;
}

// The digits of the first EAN or UPC barcode in a camera frame (ImageData) or a photo (Blob); '' when none.
async function readBarcodeDigits(source) {
  const reader = await loadBarcodeReader();
  const found = await reader.readBarcodes(source, { formats: ['EANUPC'], tryHarder: true, maxNumberOfSymbols: 1 });
  return String(found.find((result) => result.isValid)?.text || '').replace(/\D/g, '');
}

// Shows the camera inside `panel` until a barcode is read (`onDigits`) or the user cancels.
// Without a usable camera it asks for a photo instead. Returns the function that stops it.
function startBarcodeScan(panel, onDigits) {
  let stream = null;
  let timer = null;
  let stopped = false;
  const status = (text) => { const line = panel.querySelector('[data-barcode-status]'); if (line) line.textContent = text; };
  const stop = () => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    stream?.getTracks().forEach((track) => track.stop());
    panel.hidden = true;
    panel.innerHTML = '';
  };
  const finish = (digits) => { stop(); onDigits(digits); };
  panel.innerHTML = '<video class="barcode-scan__video" playsinline muted hidden></video>'
    + '<input type="file" accept="image/*" capture="environment" data-barcode-photo hidden>'
    + '<p class="barcode-scan__status" data-barcode-status role="status"></p>'
    + `<div class="barcode-scan__actions">${ButtonComponent.renderButton({ label: 'Use a photo', attributes: { 'data-barcode-use-photo': '1' } })}`
    + `${ButtonComponent.renderButton({ label: 'Cancel', attributes: { 'data-barcode-cancel': '1' } })}</div>`;
  panel.hidden = false;
  const video = panel.querySelector('video');
  const photo = panel.querySelector('[data-barcode-photo]');
  panel.querySelector('[data-barcode-cancel]').addEventListener('click', stop);
  panel.querySelector('[data-barcode-use-photo]').addEventListener('click', () => photo.click());
  photo.addEventListener('change', async () => {
    const file = photo.files?.[0];
    if (!file) return;
    status('Reading the photo…');
    try {
      const digits = await readBarcodeDigits(file);
      if (stopped) return;
      if (digits) finish(digits);
      else status('No barcode found in that photo. Try a closer, sharper one.');
    } catch (error) {
      if (!stopped) status(error.message);
    }
    photo.value = '';
  });
  const frame = document.createElement('canvas');
  const look = async () => {
    if (stopped) return;
    if (!panel.isConnected) { stop(); return; }
    if (video.videoWidth) {
      frame.width = video.videoWidth;
      frame.height = video.videoHeight;
      const context = frame.getContext('2d', { willReadFrequently: true });
      context.drawImage(video, 0, 0);
      try {
        const digits = await readBarcodeDigits(context.getImageData(0, 0, frame.width, frame.height));
        if (stopped) return;
        if (digits) { finish(digits); return; }
      } catch (error) {
        if (!stopped) status(error.message);
        return;
      }
    }
    timer = setTimeout(look, BARCODE_SCAN_INTERVAL_MS);
  };
  (async () => {
    if (!navigator.mediaDevices?.getUserMedia) { status('This device gives the app no live camera. Take or choose a photo of the barcode.'); return; }
    status('Starting the camera…');
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
    } catch {
      if (!stopped) status('The camera is not available or not allowed. Take or choose a photo of the barcode.');
      return;
    }
    if (stopped) { stream.getTracks().forEach((track) => track.stop()); return; }
    video.srcObject = stream;
    video.hidden = false;
    await video.play().catch(() => {});
    status('Point the camera at the barcode.');
    look();
  })();
  return stop;
}
