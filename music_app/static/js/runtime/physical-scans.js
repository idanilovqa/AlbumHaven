/* Scanning records: the full-screen scanner, the scanned list, and the QR code that opens the scanner on a phone.
   Every scan goes to the user's scanned list on the server, the same on every device; nothing enters the collection
   until the user adds it. */
const PHYSICAL_SCANNER_HASH = '#physical-scan';
const PHYSICAL_SCANNER_ADDRESS = '/?scan=1';
const PHYSICAL_SCANS_POLL_MS = 3000;
const PHYSICAL_PHOTO_LONGEST_SIDE = 1568;
const physicalScans = { items: [], readsPhotos: false, timer: null, scanner: null };

/* ---- The list ---- */

// What a scan still needs from the user: { text, tone, action, label }.
function physicalScanState(scan) {
  const editions = scan.editions;
  if (!scan.searched) return { text: 'Discogs did not answer', tone: 'warning', action: 'retry', label: 'Try again' };
  if (!editions.length) return { text: 'No edition found', tone: 'warning', action: 'search', label: 'Search' };
  if (editions.length > 1) {
    const owned = editions.some((edition) => edition.owned) ? ' · one is yours' : '';
    return { text: `${editions.length} editions match${owned}`, tone: '', action: 'choose', label: 'Choose' };
  }
  if (editions[0].owned) return { text: 'Already in your collection', tone: 'success', action: 'add', label: 'Add copy' };
  if (scan.yours.length) return { text: 'You have another edition', tone: 'warning', action: 'compare', label: 'Compare' };
  return { text: physicalEditionLine(editions[0]), tone: '', action: 'add', label: 'Add' };
}

function buildPhysicalScanRowHtml(scan) {
  const edition = scan.editions[0];
  const state = physicalScanState(scan);
  const title = edition ? [edition.artist, edition.title].filter(Boolean).join(' – ') : scan.query;
  const art = edition?.thumbnail_url ? `<img src="${escapeHtml(edition.thumbnail_url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : '';
  const attributes = (action) => ({ 'data-physical-scan-action': action, 'data-physical-scan-id': String(scan.id) });
  return `<div class="navigation-tree-item physical-edition-row physical-scan-row" role="listitem"><span class="navigation-tree-artwork physical-edition-row__art">${art}</span>`
    + `<span class="navigation-tree-label physical-edition-row__text"><span class="utility-list-item-title" data-hover-label>${escapeHtml(title)}</span>`
    + `<span class="utility-list-item-meta${state.tone ? ` is-${state.tone}` : ''}" data-hover-label>${escapeHtml(state.text)}</span></span>`
    + ButtonComponent.renderButton({ label: state.label, attributes: { ...attributes(state.action), 'aria-label': `${state.label}: ${title}` } })
    + ButtonComponent.renderActionButton({ presentation: 'bare', ariaLabel: `Remove ${title} from the scanned list`, title: 'Remove', icon: 'close', attributes: attributes('remove') })
    + '</div>';
}

// Redraws every shown copy of the list; one that did not change keeps its elements, and so its focus.
function renderPhysicalScans() {
  const draw = (element, scans) => {
    const html = scans.map(buildPhysicalScanRowHtml).join('');
    if (element.physicalScansHtml === html) return;
    element.physicalScansHtml = html;
    element.innerHTML = html;
  };
  document.querySelectorAll('[data-physical-scans]').forEach((element) => {
    draw(element, physicalScans.items);
    element.hidden = !physicalScans.items.length;
  });
  const scanner = physicalScans.scanner?.element;
  if (!scanner) return;
  draw(scanner.querySelector('[data-physical-last-scan]'), physicalScans.items.slice(0, 1));
  const count = scanner.querySelector('[data-physical-scan-action="list"]');
  count.textContent = `Scanned: ${physicalScans.items.length}`;
  count.hidden = !physicalScans.items.length;
  scanner.querySelector('[data-physical-scan-action="photograph"]').hidden = !physicalScans.readsPhotos || !physicalScans.scanner.live;
}

async function loadPhysicalScans() {
  const payload = await physicalCollectionFetch('/api/physical-collection/scans');
  physicalScans.items = payload.scans;
  physicalScans.readsPhotos = payload.reads_photos;
  renderPhysicalScans();
}

// Keeps a shown list the same as on the user's other devices while it is on screen.
function followPhysicalScans() {
  clearTimeout(physicalScans.timer);
  physicalScans.timer = setTimeout(async () => {
    if (!physicalScans.scanner && !document.querySelector('[data-physical-scans]')) return;
    if (!document.hidden) await loadPhysicalScans().catch(() => {});
    followPhysicalScans();
  }, PHYSICAL_SCANS_POLL_MS);
}

function showPhysicalScans() {
  renderPhysicalScans();
  loadPhysicalScans().catch((error) => showToast(physicalCollectionErrorText(error), 'error'));
  followPhysicalScans();
}

function physicalScanMessage(text) {
  document.querySelectorAll('[data-physical-scan-message]').forEach((element) => { element.textContent = text; });
}

// Sends one scan to the list and puts it on top. Null when that failed; the reason is shown.
async function sendPhysicalScan(request, waiting = 'Searching Discogs…') {
  physicalScanMessage(waiting);
  try {
    const { scan } = await request();
    physicalScans.items = [scan, ...physicalScans.items.filter((item) => item.id !== scan.id)];
    renderPhysicalScans();
    physicalScanMessage('');
    return scan;
  } catch (error) {
    physicalScanMessage({
      photo_unreadable: 'Nothing could be read in that photo. Try a closer, sharper one.',
      photo_reading_unavailable: 'Photos cannot be read right now. Scan the barcode or type the catalogue number.',
    }[error.code] || physicalCollectionErrorText(error));
    return null;
  }
}

const sendPhysicalBarcode = (text) => sendPhysicalScan(() => physicalCollectionFetch('/api/physical-collection/scans', { method: 'POST', body: { text } }));

// The user's own photo, made smaller. Drawing it anew leaves its place and time behind.
async function shrinkPhysicalPhoto(source) {
  const picture = source instanceof Blob ? await createImageBitmap(source) : source;
  const [width, height] = [picture.videoWidth || picture.width, picture.videoHeight || picture.height];
  const scale = Math.min(1, PHYSICAL_PHOTO_LONGEST_SIDE / Math.max(width, height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve, reject) => { canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('empty'))), 'image/jpeg', 0.85); });
}

// A photo file, or the camera's picture (a video element): its barcode when it has a readable one, and only then the
// text on the record, read by Claude.
async function scanPhysicalPhoto(source) {
  physicalScanMessage('Reading the photo…');
  let photo;
  let digits = '';
  try {
    photo = await shrinkPhysicalPhoto(source);
    digits = await readBarcodeDigits(source instanceof Blob ? source : photo);
  } catch {
    physicalScanMessage('That file could not be read as a photo.');
    return null;
  }
  if (digits) return sendPhysicalBarcode(digits);
  if (!physicalScans.readsPhotos) {
    physicalScanMessage('No barcode found in that photo. Try a closer, sharper one.');
    return null;
  }
  return sendPhysicalScan(async () => {
    const response = await fetch('/api/physical-collection/scans/photo', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'image/jpeg' }, body: photo });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(new Error('photo'), { code: String(payload?.error || '') });
    return payload;
  }, 'Reading what is printed on the record. This can take half a minute…');
}

function pickPhysicalPhoto(onPhoto) {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = 'image/*';
  input.addEventListener('change', () => { if (input.files?.[0]) onPhoto(input.files[0]); });
  input.click();
}

/* ---- Windows ---- */

function openPhysicalScansWindow(anchor) {
  openPhysicalWindow({
    title: 'Scanned', anchor, mode: 'search',
    bodyHtml: '<div class="physical-edition-list" data-physical-scans role="list" hidden></div>'
      + (physicalScans.scanner ? `<div class="physical-window-actions">${ButtonComponent.renderButton({ label: 'Continue scanning', variant: 'primary', attributes: { 'data-close-floating-window': '1' } })}</div>` : ''),
  });
  showPhysicalScans();
}

// After a step in its own window, the user is back where the list was: the scanner, or the Add record window.
function returnToPhysicalScans() {
  closeFloatingWindow({ restoreFocus: false });
  const add = document.querySelector('#physical-collection-page [data-physical-add]');
  if (!physicalScans.scanner && add) openPhysicalAddWindow(add);
}

async function dropPhysicalScan(scan) {
  physicalScans.items = physicalScans.items.filter((item) => item.id !== scan.id);
  renderPhysicalScans();
  await physicalCollectionFetch(`/api/physical-collection/scans/${scan.id}`, { method: 'DELETE' }).catch((error) => {
    if (error.code !== 'scan_not_found') loadPhysicalScans().catch(() => {});
  });
}

async function addScannedEdition(scan, releaseId) {
  if (await addPhysicalCopy(releaseId)) {
    await dropPhysicalScan(scan);
    return true;
  }
  return false;
}

// Add on an edition of a scan: another edition of the same album owned already is shown beside it first.
async function choosePhysicalScanEdition(scan, releaseId) {
  const edition = scan.editions.find((item) => item.release_id === releaseId);
  if (edition && !edition.owned && scan.yours.length) comparePhysicalScan(scan, edition);
  else if (await addScannedEdition(scan, releaseId)) returnToPhysicalScans();
}

function comparePhysicalScan(scan, edition) {
  const mine = scan.yours[0];
  const row = (label, item) => `<div class="physical-compare__side"><span class="utility-list-item-meta">${label}</span>${buildPhysicalEditionRowHtml(item, 'compare')}</div>`;
  const opened = openFloatingWindow({
    title: 'You have another edition',
    bodyHtml: `<div class="physical-compare" role="list">${row('Scanned', edition)}${row('Yours', mine)}</div><div class="physical-window-actions">`
      + `${ButtonComponent.renderButton({ label: 'Replace mine', attributes: { 'data-physical-compare': 'replace' } })}`
      + `${ButtonComponent.renderButton({ label: 'Keep both', variant: 'primary', attributes: { 'data-physical-compare': 'keep' } })}</div>`,
  });
  opened.body.addEventListener('click', async (event) => {
    const choice = event.target.closest('[data-physical-compare]')?.dataset.physicalCompare;
    if (!choice) return;
    if (choice === 'keep') {
      if (await addScannedEdition(scan, edition.release_id)) returnToPhysicalScans();
      return;
    }
    try {
      await physicalCollectionFetch(`/api/physical-collection/copies/${mine.copy_id}/edition`, { method: 'PUT', body: { release_id: edition.release_id } });
    } catch (error) {
      showToast(physicalCollectionErrorText(error), 'error');
      return;
    }
    physicalCollectionChanged();
    await dropPhysicalScan(scan);
    returnToPhysicalScans();
  });
}

function choosePhysicalScan(scan) {
  openPhysicalWindow({ title: `${scan.editions.length} editions match`, mode: 'search', bodyHtml: '<div class="physical-edition-list physical-choose" data-physical-editions role="list"></div>' });
  Object.assign(physicalCollection.window, { editions: scan.editions, scan });
  renderPhysicalWindowEditions();
}

/* ---- The scanner ---- */

// On a computer: a code that opens the scanner on the user's phone. It holds only this app's address.
async function showPhysicalScanChoices(panel) {
  panel.hidden = !panel.hidden;
  if (panel.hidden || panel.childElementCount) return;
  panel.innerHTML = '<div class="physical-scan-code" data-physical-scan-code role="img" aria-label="QR code that opens the scanner on your phone"></div>'
    + `<div class="physical-scan-choices__side"><p>Scan with your phone. Results appear here.</p>${ButtonComponent.renderButton({ label: 'Choose a photo', attributes: { 'data-physical-scan-action': 'file' } })}`
    + `${ButtonComponent.renderButton({ label: 'Use this camera', attributes: { 'data-physical-scan-action': 'scanner' } })}</div>`;
  try {
    panel.querySelector('[data-physical-scan-code]').innerHTML = await buildQrCodeSvg(`${window.location.origin}${PHYSICAL_SCANNER_ADDRESS}`);
  } catch (error) {
    panel.querySelector('[data-physical-scan-code]').textContent = error.message;
  }
}

function openPhysicalScanner() {
  if (physicalScans.scanner) return;
  closeFloatingWindow({ restoreFocus: false });
  if (window.location.hash !== PHYSICAL_SCANNER_HASH) {
    const url = new URL(window.location.href);
    url.hash = PHYSICAL_SCANNER_HASH;
    window.history.pushState(window.history.state, '', url);
  }
  const element = document.createElement('section');
  element.className = 'physical-scanner';
  element.setAttribute('role', 'dialog');
  element.setAttribute('aria-modal', 'true');
  element.setAttribute('aria-label', 'Scan');
  element.tabIndex = -1;
  element.innerHTML = '<header class="physical-scanner__bar">'
    + ButtonComponent.renderActionButton({ presentation: 'bare', ariaLabel: 'Back', title: 'Back', icon: 'back', attributes: { 'data-physical-scan-action': 'close' } })
    + `<h2>Scan</h2>${ButtonComponent.renderButton({ label: 'Scanned', attributes: { 'data-physical-scan-action': 'list', hidden: 'hidden' } })}</header>`
    + '<div class="physical-scanner__view"><video playsinline muted></video><p class="physical-scanner__hint" data-physical-scanner-hint role="status"></p></div>'
    + '<div class="physical-scanner__result"><p class="physical-scanner__message" data-physical-scan-message role="status"></p><div data-physical-last-scan role="list"></div>'
    + `<div class="physical-scanner__actions">${ButtonComponent.renderButton({ label: 'Read the sleeve', attributes: { 'data-physical-scan-action': 'photograph', hidden: 'hidden' } })}`
    + `${ButtonComponent.renderButton({ label: 'Choose a photo', attributes: { 'data-physical-scan-action': 'file' } })}</div></div>`;
  document.body.append(element);
  const video = element.querySelector('video');
  const scanner = { element, video, live: false, stop: null, returnFocus: document.activeElement };
  physicalScans.scanner = scanner;
  element.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    closePhysicalScanner();
  });
  scanner.stop = startBarcodeCamera(video, {
    onDigits: (digits) => { navigator.vibrate?.(40); sendPhysicalBarcode(digits); },
    onState: (state) => {
      scanner.live = state === 'ready';
      element.querySelector('[data-physical-scanner-hint]').textContent = {
        starting: 'Starting the camera…', ready: 'Point the camera at the barcode',
        none: 'The camera is not available or not allowed. Choose a photo of the barcode instead.', failed: 'The barcode reader could not be loaded.',
      }[state];
      renderPhysicalScans();
    },
  });
  physicalScanMessage('');
  element.focus({ preventScroll: true });
  showPhysicalScans();
}

function endPhysicalScanner() {
  const scanner = physicalScans.scanner;
  if (!scanner) return;
  physicalScans.scanner = null;
  scanner.stop();
  closeFloatingWindow({ restoreFocus: false });
  scanner.element.remove();
  if (scanner.returnFocus?.isConnected) scanner.returnFocus.focus({ preventScroll: true });
}

function closePhysicalScanner() {
  // The entry the scanner pushed is left by going back, which ends it.
  if (window.location.hash === PHYSICAL_SCANNER_HASH) window.history.back();
  else endPhysicalScanner();
}

// The scanner follows the address. The QR code's address, and a reload in the scanner, open it over the collection.
function openPhysicalScannerFromAddress() {
  const url = new URL(window.location.href);
  if (url.searchParams.get('scan') !== '1' && url.hash !== PHYSICAL_SCANNER_HASH) return;
  url.searchParams.delete('scan');
  url.hash = PHYSICAL_COLLECTION_HASH;
  window.history.replaceState(window.history.state, '', url);
  showPhysicalCollectionPage();
  openPhysicalScanner();
}

/* ---- Clicks ---- */

async function handlePhysicalScanAction(button) {
  const action = button.getAttribute('data-physical-scan-action');
  const scan = physicalScans.items.find((item) => item.id === Number(button.getAttribute('data-physical-scan-id')));
  if (action === 'scanner') openPhysicalScanner();
  else if (action === 'close') closePhysicalScanner();
  else if (action === 'list') openPhysicalScansWindow(button);
  else if (action === 'photograph') scanPhysicalPhoto(physicalScans.scanner.video);
  else if (action === 'file') pickPhysicalPhoto(async (file) => {
    const found = await scanPhysicalPhoto(file);
    // In the Add record window the read text goes into its search field, with its editions beneath.
    if (found && !physicalScans.scanner) physicalCollection.window?.showScan?.(found);
  });
  else if (!scan) return;
  else if (action === 'remove') dropPhysicalScan(scan);
  else if (action === 'retry') sendPhysicalBarcode(scan.query);
  else if (action === 'choose') choosePhysicalScan(scan);
  else if (action === 'compare') comparePhysicalScan(scan, scan.editions[0]);
  else if (action === 'add') addScannedEdition(scan, scan.editions[0].release_id);
  else if (action === 'search') {
    if (physicalCollection.window?.showScan) physicalCollection.window.showScan(scan);
    else openPhysicalAddWindow(button, scan);
  }
}
