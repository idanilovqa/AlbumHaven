function getCoverLookupModalElements() {
  return {
    overlay: document.getElementById('cover-lookup-modal'),
    body: document.getElementById('cover-lookup-modal-body'),
    subtitle: document.getElementById('cover-lookup-modal-subtitle'),
    status: document.getElementById('cover-lookup-modal-status'),
    findBetter: document.getElementById('cover-lookup-find-better-button'),
    saveRemote: document.getElementById('cover-lookup-save-remote-button'),
    pastedUrls: document.getElementById('cover-lookup-pasted-urls'),
  };
}

function loadCoverLookupDrawerHoverIcon(button) {
  const icon = button?.querySelector?.('.cover-lookup-drawer-glyph-hover[data-src]');
  const src = String(icon?.dataset?.src || '').trim();
  if (!src) return false;
  icon.src = src;
  delete icon.dataset.src;
  return true;
}

const coverLookupDrawerButton = document.getElementById?.('cover-lookup-drawer-button');
coverLookupDrawerButton?.addEventListener?.('mouseenter', () => {
  loadCoverLookupDrawerHoverIcon(coverLookupDrawerButton);
});
coverLookupDrawerButton?.addEventListener?.('focus', () => {
  loadCoverLookupDrawerHoverIcon(coverLookupDrawerButton);
});

const MAX_COVER_LOOKUP_STAGED_IMAGES = 8;
const MAX_COVER_LOOKUP_IMAGE_BYTES = 32 * 1024 * 1024;
const COVER_LOOKUP_ALBUM_IMAGE_PRELOAD_TIMEOUT_MS = 2000;
const COVER_LOOKUP_SHEET_DISMISS_DISTANCE = 72;
const COVER_LOOKUP_ORDERED_HOLD_MS = 550;
// A hand holding still drifts a few pixels; only a real drag ends a long press before it lands.
const COVER_LOOKUP_ORDERED_HOLD_MOVE_TOLERANCE_PX = 12;
// Owner (2026-11-17): the interrupted notice belongs to its card, not to the browser. It shows whenever an
// interrupted card is open; its X hides it only for that opening.
const coverLookupDismissedInterruptionNotices = new Set();
// Earlier versions kept one localStorage key per interrupted task under this prefix and never removed
// it; the first interrupted card a page shows clears them.
const COVER_LOOKUP_INTERRUPTION_NOTICE_KEY_PREFIX = 'albumhaven.coverLookup.interruptionNotice.';
let coverLookupLegacyNoticesCleared = false;

function applyCoverLookupTaskModalStatus(task) {
  const modal = state.coverLookup.modal;
  const status = String(task?.status || '');
  if (['pending', 'running'].includes(status)) {
    modal.statusText = String(task?.message || task?.progress_label || '');
    modal.statusTone = getCoverLookupStatusTone(task);
    modal.failureNotice = '';
    return;
  }
  modal.failureNotice = '';
  const taskId = String(task?.id || '').trim();
  if (String(task?.result_kind || '') !== 'interrupted' || !taskId) {
    // Why a cover looks wrong stands in the block at the top.
    modal.statusText = isWrongCoverNotification(task) ? '' : String(task?.message || task?.progress_label || '');
    modal.statusTone = getCoverLookupStatusTone(task);
    return;
  }
  modal.statusText = '';
  modal.statusTone = 'neutral';
  if (!coverLookupLegacyNoticesCleared && typeof removeLocalStorageItemsWithPrefix === 'function') {
    coverLookupLegacyNoticesCleared = true;
    removeLocalStorageItemsWithPrefix(COVER_LOOKUP_INTERRUPTION_NOTICE_KEY_PREFIX);
  }
  if (coverLookupDismissedInterruptionNotices.has(taskId)) return;
  modal.failureNotice = 'Previous cover lookup was interrupted.';
}

function dismissCoverLookupInterruptionNotice() {
  const taskId = String(state.coverLookup.modal.taskId || '').trim();
  if (taskId) coverLookupDismissedInterruptionNotices.add(taskId);
  state.coverLookup.modal.failureNotice = '';
}

function buildCoverLookupModalStatusHtml(taskRunning) {
  if (taskRunning) return '';
  const modal = state.coverLookup.modal;
  if (modal.failureNotice) {
    // Owner (2026-11-17): the close X belongs to the alert itself, inside it while it is expanded.
    return buildSmallAlertHtml({
      severity: 'warning',
      message: modal.failureNotice,
      className: 'cover-lookup-inline-notice',
      dismiss: { ariaLabel: 'Dismiss cover lookup notice', attributes: { 'data-dismiss-cover-lookup-notice': '1' } },
    });
  }
  const statusText = String(modal.statusText || '');
  if (!statusText) return '';
  return String(modal.statusTone || '') === 'error'
    ? buildSmallAlertHtml({ severity: 'error', message: statusText })
    : escapeHtml(statusText);
}

function isCoverLookupMobileSheet(overlay) {
  return Boolean(overlay?.classList?.contains?.('is-mobile-sheet'));
}

function bindCoverLookupMobileSheetSwipe(overlay) {
  const header = overlay?.querySelector?.('.cover-lookup-modal-header');
  const body = overlay?.querySelector?.('.cover-lookup-modal-body');
  const bindTarget = (target, canStart) => {
    if (!target || target.dataset.coverLookupSheetSwipeBound === '1') return;
    target.dataset.coverLookupSheetSwipeBound = '1';
    let startX = 0;
    let startY = 0;
    let dragY = 0;
    let dragging = false;
    const reset = () => {
      dragY = 0;
      dragging = false;
      overlay.style?.removeProperty?.('--cover-lookup-sheet-drag-y');
    };
    target.addEventListener('touchstart', (event) => {
      if (
        !isCoverLookupMobileSheet(overlay)
        || event.touches.length !== 1
        || !canStart()
      ) return;
      startX = event.touches[0].clientX;
      startY = event.touches[0].clientY;
      dragY = 0;
      dragging = true;
    }, { passive: true });
    target.addEventListener('touchmove', (event) => {
      if (!dragging || !isCoverLookupMobileSheet(overlay) || event.touches.length !== 1) return;
      const dx = event.touches[0].clientX - startX;
      const dy = Math.max(0, event.touches[0].clientY - startY);
      if (dy <= Math.abs(dx)) {
        reset();
        return;
      }
      dragY = dy;
      overlay.style?.setProperty?.('--cover-lookup-sheet-drag-y', `${dy}px`);
      event.preventDefault();
    }, { passive: false });
    target.addEventListener('touchend', () => {
      const dismiss = dragging
        && isCoverLookupMobileSheet(overlay)
        && dragY >= COVER_LOOKUP_SHEET_DISMISS_DISTANCE;
      reset();
      if (dismiss) closeCoverLookupModal();
    });
    target.addEventListener('touchcancel', reset);
  };
  bindTarget(header, () => true);
  bindTarget(body, () => Number(body.scrollTop || 0) <= 0);
}

// Owner (11-28): a user's PASTED IMAGES stay with the album between opens. The server keeps the pasting user's
// images per album (at most 10, each removed after 7 days unused); a kept image is shown from its own URL.
const COVER_LOOKUP_PASTED_IMAGES_URL = '/utilities/cover-lookup/pasted-images';

// The picture a PASTED IMAGES card shows and saves: the pasted data, or the kept image's URL after a reopen.
function coverLookupPastedImageUrl(item) {
  return String(item?.data_url || item?.preview_url || '').trim();
}

function coverLookupAlbumId(album) {
  const albumId = Number(album?.album_id ?? album?.id);
  return Number.isInteger(albumId) && albumId > 0 ? albumId : 0;
}

function coverLookupPastedImagesRequest(body) {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

async function readCoverLookupPastedImagesResponse(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Pasted images are unavailable.');
  return data;
}

function keptCoverLookupPastedImage(albumId, item) {
  return {
    id: `kept-${item.id}`,
    stored_id: String(item.id),
    filename: String(item.filename || 'Pasted image'),
    album: 'Pasted image',
    resolution: '',
    width: Number(item.width || 0) || 0,
    height: Number(item.height || 0) || 0,
    mime_type: String(item.mime_type || ''),
    size_bytes: Number(item.size_bytes || 0) || 0,
    preview_url: `${COVER_LOOKUP_PASTED_IMAGES_URL}/${albumId}/${encodeURIComponent(String(item.id))}`,
  };
}

// Kept images a running save is turning into the album cover (`<album id>:<image id>`): the server still lists
// one until that save ends, but it is no longer one of the user's PASTED IMAGES.
const coverLookupKeptImagesBeingSaved = new Set();

// A kept image's decoded picture, or null when the server no longer has it: such an image is never a broken card.
function loadCoverLookupKeptPicture(item) {
  if (typeof Image !== 'function') return Promise.resolve(null);
  const image = new Image();
  image.src = item.preview_url;
  return image.decode().then(() => image, () => null);
}

// The LOCAL card already showing this picture (the album's cover a kept image was saved as, for one), once the
// LOCAL previews have loaded.
async function findCoverLookupLocalCardShowingPicture(picture) {
  const previews = Array.from(document.querySelectorAll?.(
    '#cover-lookup-modal [data-cover-lookup-item-key^="local:"] img.cover-lookup-art-preview-image',
  ) || []);
  await Promise.all(previews.map((preview) => preview.decode?.().catch(() => {})));
  const cardKey = findCoverLookupCardShowing(
    coverLookupPictureFingerprint(picture, picture.naturalWidth, picture.naturalHeight),
  );
  return cardKey.startsWith('local:') ? cardKey : '';
}

// Forgets a kept image: one the user removed, or one already among the album's LOCAL images (never listed twice).
function forgetCoverLookupKeptImage(albumId, imageId) {
  fetch('/utilities/cover-lookup/pasted-images/delete', coverLookupPastedImagesRequest({
    album_id: albumId, image_id: imageId,
  })).then(readCoverLookupPastedImagesResponse).catch((error) => {
    console.warn('[AlbumHaven][CoverLookup] Failed to forget a pasted image.', error);
  });
}

async function loadCoverLookupPastedImages(album, session) {
  const albumId = coverLookupAlbumId(album);
  if (!albumId || typeof fetch !== 'function') return;
  try {
    const data = await readCoverLookupPastedImagesResponse(await fetch(
      '/utilities/cover-lookup/pasted-images/list', coverLookupPastedImagesRequest({ album_id: albumId }),
    ));
    if (session !== coverLookupModalSession) return;
    const current = Array.isArray(state.coverLookup.modal.pastedImages) ? state.coverLookup.modal.pastedImages : [];
    const shown = new Set(current.map((item) => item.stored_id).filter(Boolean));
    // Newest first, like images pasted in this opening.
    const listed = (Array.isArray(data.items) ? data.items : []).slice().reverse()
      .filter((item) => !shown.has(String(item?.id || ''))
        && !coverLookupKeptImagesBeingSaved.has(`${albumId}:${String(item?.id || '')}`))
      .map((item) => keptCoverLookupPastedImage(albumId, item));
    const pictures = await Promise.all(listed.map(loadCoverLookupKeptPicture));
    const localCopies = await Promise.all(pictures.map((picture) => (
      picture ? findCoverLookupLocalCardShowingPicture(picture) : ''
    )));
    if (session !== coverLookupModalSession) return;
    listed.forEach((item, index) => {
      if (localCopies[index]) forgetCoverLookupKeptImage(albumId, item.stored_id);
    });
    // Images pasted or removed while the pictures loaded stay as the user left them.
    const latest = Array.isArray(state.coverLookup.modal.pastedImages) ? state.coverLookup.modal.pastedImages : [];
    const showing = new Set(latest.map((item) => item.stored_id).filter(Boolean));
    const kept = listed.filter((item, index) => pictures[index] && !localCopies[index]
      && !showing.has(item.stored_id)
      && !coverLookupKeptImagesBeingSaved.has(`${albumId}:${item.stored_id}`));
    if (!kept.length) return;
    state.coverLookup.modal.pastedImages = [...latest, ...kept];
    renderCoverLookupModal();
  } catch (error) {
    console.warn('[AlbumHaven][CoverLookup] Failed to load kept pasted images.', error);
  }
}

// Keeps newly extracted images for this user and album. A copy the server already keeps is not shown twice,
// and an eleventh image drops the oldest with a short note.
async function keepCoverLookupPastedImages(album, items) {
  const albumId = coverLookupAlbumId(album);
  if (!albumId || !items.length || typeof fetch !== 'function') return;
  const session = coverLookupModalSession;
  for (const item of items) {
    let data;
    try {
      data = await readCoverLookupPastedImagesResponse(await fetch(
        '/utilities/cover-lookup/pasted-images',
        coverLookupPastedImagesRequest({
          album_id: albumId, data_url: item.data_url, filename: item.filename, width: item.width, height: item.height,
        }),
      ));
    } catch (error) {
      // The picture stays on screen for this opening; say it will not come back instead of failing silently.
      console.warn('[AlbumHaven][CoverLookup] Failed to keep a pasted image.', error);
      if (session !== coverLookupModalSession) return;
      state.coverLookup.modal.manualStatusText = "This pasted image couldn't be kept for later openings.";
      state.coverLookup.modal.manualStatusTone = 'error';
      renderCoverLookupModal();
      continue;
    }
    if (session !== coverLookupModalSession) return;
    const storedId = String(data.item?.id || '');
    const evicted = new Set((data.evicted_ids || []).map(String));
    let images = state.coverLookup.modal.pastedImages || [];
    const copy = images.find((image) => image !== item && image.stored_id === storedId);
    if (!images.includes(item)) {
      // Removed before the server kept it: the removal had no id to forget, so forget it now, unless another
      // card shows the same kept image.
      if (storedId && !copy) forgetCoverLookupKeptImage(albumId, storedId);
    } else if (copy) {
      images = images.filter((image) => image !== item);
      if (String(item.object_url || '').startsWith('blob:')) URL.revokeObjectURL(item.object_url);
      state.coverLookup.modal.suggestedCardKey = `pasted:${copy.id}`;
    } else {
      item.stored_id = storedId;
    }
    if (evicted.size) {
      images = images.filter((image) => !evicted.has(String(image.stored_id || '')));
      state.coverLookup.modal.manualStatusText = 'Only the 10 newest pasted images are kept; the oldest was removed.';
      state.coverLookup.modal.manualStatusTone = 'neutral';
    }
    state.coverLookup.modal.pastedImages = images;
    if (copy || evicted.size) renderCoverLookupModal();
  }
}

function revokeCoverLookupPastedImageUrls() {
  const items = [
    ...(Array.isArray(state.coverLookup.modal.pastedImages) ? state.coverLookup.modal.pastedImages : []),
    ...(Array.isArray(state.coverLookup.modal.manualImageAttachments) ? state.coverLookup.modal.manualImageAttachments : []),
  ];
  items.forEach((item) => {
    const objectUrl = String(item?.object_url || '').trim();
    if (objectUrl.startsWith('blob:')) {
      try {
        URL.revokeObjectURL(objectUrl);
      } catch (_error) {
        // Ignore revoked or invalid object URLs.
      }
    }
  });
}

function buildCoverLookupPastedImageId() {
  return `pasted:${Date.now()}:${Math.random().toString(36).slice(2, 10)}`;
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('Failed to read pasted image.'));
    reader.readAsDataURL(file);
  });
}

// Owner (sandbox2): a pasted copy of a local image is that image, whatever its format. Pictures compare by their
// decoded pixels: a 16x16 grey thumbnail with its brightness and contrast evened out. Measured on real covers and
// detailed test pictures, the same file read as a pasted bitmap or as a card's <img>, and its 480 px previews and
// re-encoded copies, differ by at most about 0.07 on average; different covers by 0.3 or more.
const COVER_LOOKUP_PICTURE_SIDE = 16;
const COVER_LOOKUP_SAME_PICTURE_DISTANCE = 0.1;
const COVER_LOOKUP_SAME_PICTURE_ASPECT = 0.02;

// Owner (sandbox2, 11-28): one large drawImage step samples a detailed cover differently from a pasted bitmap
// than from the card's <img> (about 0.09 apart for the same file at 32x32), so a paste stopped matching its own
// LOCAL or PASTED card. The picture is halved step by step on both paths, then sampled at twice the thumbnail
// side and averaged 2x2, which leaves the same file 0 apart and its previews well inside the match distance.
function coverLookupThumbnailPixels(picture, width, height) {
  const sample = COVER_LOOKUP_PICTURE_SIDE * 2;
  let source = picture;
  let sourceWidth = width;
  let sourceHeight = height;
  while (sourceWidth > sample * 2 || sourceHeight > sample * 2) {
    const step = document.createElement('canvas');
    step.width = Math.max(sample, Math.round(sourceWidth / 2));
    step.height = Math.max(sample, Math.round(sourceHeight / 2));
    const stepContext = step.getContext('2d');
    if (!stepContext) return null;
    stepContext.imageSmoothingQuality = 'high';
    stepContext.drawImage(source, 0, 0, step.width, step.height);
    source = step;
    sourceWidth = step.width;
    sourceHeight = step.height;
  }
  const canvas = document.createElement('canvas');
  canvas.width = sample;
  canvas.height = sample;
  const context = canvas.getContext('2d', { willReadFrequently: true });
  if (!context) return null;
  context.imageSmoothingQuality = 'high';
  context.drawImage(source, 0, 0, sample, sample);
  const rgba = context.getImageData(0, 0, sample, sample).data;
  const grey = (x, y) => {
    const index = (y * sample + x) * 4;
    return 0.299 * rgba[index] + 0.587 * rgba[index + 1] + 0.114 * rgba[index + 2];
  };
  const pixels = [];
  for (let y = 0; y < sample; y += 2) {
    for (let x = 0; x < sample; x += 2) {
      pixels.push((grey(x, y) + grey(x + 1, y) + grey(x, y + 1) + grey(x + 1, y + 1)) / 4);
    }
  }
  return pixels;
}

function coverLookupPictureFingerprint(picture, width, height) {
  if (!width || !height || typeof document === 'undefined') return null;
  try {
    const grey = coverLookupThumbnailPixels(picture, width, height);
    if (!grey) return null;
    const mean = grey.reduce((sum, value) => sum + value, 0) / grey.length;
    const spread = Math.sqrt(grey.reduce((sum, value) => sum + (value - mean) ** 2, 0) / grey.length) || 1;
    return { aspect: width / height, pixels: grey.map((value) => (value - mean) / spread) };
  } catch (_error) {
    return null;
  }
}

function isSameCoverLookupPicture(left, right) {
  if (!left || !right) return false;
  if (Math.abs(left.aspect - right.aspect) / right.aspect > COVER_LOOKUP_SAME_PICTURE_ASPECT) return false;
  const distance = left.pixels.reduce((sum, value, index) => sum + Math.abs(value - right.pixels[index]), 0)
    / left.pixels.length;
  return distance <= COVER_LOOKUP_SAME_PICTURE_DISTANCE;
}

// A LOCAL, OTHER ART or PASTED IMAGES card is named by its item key: `local:<cover ref>` or `pasted:<image id>`.
function parseCoverLookupCardKey(key) {
  const match = /^(local|pasted):(.+)$/.exec(String(key || ''));
  return match ? { kind: match[1], ref: match[2] } : null;
}

function coverLookupCardKeyMatches(left, right) {
  const a = parseCoverLookupCardKey(left);
  const b = parseCoverLookupCardKey(right);
  if (!a || !b || a.kind !== b.kind) return false;
  return a.kind === 'local' ? coverLookupLocalPathMatches(a.ref, b.ref) : a.ref === b.ref;
}

function isSuggestedCoverLookupCard(kind, ref) {
  const suggested = String(state.coverLookup.modal.suggestedCardKey || '');
  return Boolean(suggested && ref) && coverLookupCardKeyMatches(suggested, `${kind}:${ref}`);
}

// The LOCAL, OTHER ART or PASTED IMAGES card already showing this picture, read from its loaded preview; a card
// still loading never matches.
function findCoverLookupCardShowing(fingerprint) {
  if (!fingerprint || typeof document === 'undefined') return '';
  const cards = document.querySelectorAll?.(
    '#cover-lookup-modal [data-cover-lookup-item-key^="local:"], #cover-lookup-modal [data-cover-lookup-item-key^="pasted:"]',
  ) || [];
  for (const card of cards) {
    const image = card.querySelector('img.cover-lookup-art-preview-image');
    if (!image?.complete || !image.naturalWidth) continue;
    if (image.__coverLookupFingerprintSource !== image.currentSrc) {
      image.__coverLookupFingerprintSource = image.currentSrc;
      image.__coverLookupFingerprint = coverLookupPictureFingerprint(image, image.naturalWidth, image.naturalHeight);
    }
    if (isSameCoverLookupPicture(fingerprint, image.__coverLookupFingerprint)) {
      return String(card.getAttribute('data-cover-lookup-item-key') || '');
    }
  }
  return '';
}

async function addPastedImageToCoverLookup(file) {
  if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allows('library.covers.upload')) return;
  if (!(file instanceof Blob) || !String(file.type || '').startsWith('image/')) {
    throw new Error('Choose an image file.');
  }
  if (Number(file.size || 0) > MAX_COVER_LOOKUP_IMAGE_BYTES) {
    throw new Error('Images must be 32 MB or smaller.');
  }
  // PASTED IMAGES are kept by the server (the oldest leaves past 10); this bounds one Extract.
  const stagedCount = Array.isArray(state.coverLookup.modal.manualImageAttachments)
    ? state.coverLookup.modal.manualImageAttachments.length : 0;
  if (stagedCount >= MAX_COVER_LOOKUP_STAGED_IMAGES) {
    throw new Error(`You can stage up to ${MAX_COVER_LOOKUP_STAGED_IMAGES} images.`);
  }
  const dataUrl = await fileToDataUrl(file);
  if (!dataUrl) {
    throw new Error('Failed to read pasted image.');
  }
  const objectUrl = URL.createObjectURL(file);
  let width = 0;
  let height = 0;
  let fingerprint = null;
  if (typeof createImageBitmap === 'function') {
    let bitmap;
    try {
      bitmap = await createImageBitmap(file);
      width = Number(bitmap?.width || 0) || 0;
      height = Number(bitmap?.height || 0) || 0;
      fingerprint = coverLookupPictureFingerprint(bitmap, width, height);
    } catch (_error) {
      // The preview remains usable when this browser cannot decode dimensions here.
    } finally {
      bitmap?.close?.();
    }
  }
  const nextItem = {
    id: buildCoverLookupPastedImageId(),
    filename: String(file.name || 'Pasted image').trim() || 'Pasted image',
    album: 'Pasted image',
    resolution: '',
    width,
    height,
    object_url: objectUrl,
    data_url: dataUrl,
    mime_type: String(file.type || 'image/png').trim() || 'image/png',
    size_bytes: Number(file.size || 0) || 0,
    fingerprint,
  };
  state.coverLookup.modal.manualImageAttachments = [
    ...(Array.isArray(state.coverLookup.modal.manualImageAttachments)
      ? state.coverLookup.modal.manualImageAttachments : []),
    nextItem,
  ];
  state.coverLookup.modal.manualStatusText = '';
  state.coverLookup.modal.manualStatusTone = 'neutral';
  renderCoverLookupModal();
  return true;
}

async function addCoverLookupFiles(files) {
  const candidates = Array.from(files || []);
  if (!candidates.length) return 0;

  state.coverLookup.modal.manualPendingCount =
    Math.max(0, Number(state.coverLookup.modal.manualPendingCount || 0)) + candidates.length;
  renderCoverLookupModal();
  let added = 0;
  try {
    for (const file of candidates) {
      await addPastedImageToCoverLookup(file);
      added += 1;
    }
  } finally {
    state.coverLookup.modal.manualPendingCount = Math.max(
      0,
      Number(state.coverLookup.modal.manualPendingCount || 0) - candidates.length,
    );
    renderCoverLookupModal();
  }
  return added;
}

function removePastedImageFromCoverLookup(imageId) {
  const id = String(imageId || '').trim();
  const items = Array.isArray(state.coverLookup.modal.pastedImages)
    ? state.coverLookup.modal.pastedImages : [];
  const removed = items.find(item => String(item?.id || '') === id);
  if (!removed) return false;
  const objectUrl = String(removed.object_url || '').trim();
  if (objectUrl.startsWith('blob:')) URL.revokeObjectURL(objectUrl);
  state.coverLookup.modal.pastedImages = items.filter(item => String(item?.id || '') !== id);
  const albumId = coverLookupAlbumId(state.coverLookup.modal.album);
  if (removed.stored_id && albumId && typeof fetch === 'function') forgetCoverLookupKeptImage(albumId, removed.stored_id);
  if (String(state.coverLookup.modal.pendingPastedImageId || '') === id) {
    state.coverLookup.modal.pendingPastedImageId = '';
  }
  renderCoverLookupModal();
  return true;
}

function removeCoverLookupPendingAttachment(imageId) {
  const id = String(imageId || '').trim();
  const items = Array.isArray(state.coverLookup.modal.manualImageAttachments)
    ? state.coverLookup.modal.manualImageAttachments : [];
  const removed = items.find(item => String(item?.id || '') === id);
  if (!removed) return false;
  const objectUrl = String(removed.object_url || '').trim();
  if (objectUrl.startsWith('blob:')) URL.revokeObjectURL(objectUrl);
  state.coverLookup.modal.manualImageAttachments = items.filter(
    item => String(item?.id || '') !== id,
  );
  renderCoverLookupModal();
  return true;
}

function extractCoverLookupPendingAttachments() {
  const attachments = Array.isArray(state.coverLookup.modal.manualImageAttachments)
    ? state.coverLookup.modal.manualImageAttachments : [];
  let matchedCardKey = '';
  const staged = [];
  for (const item of attachments) {
    const stagedCopy = staged.find((earlier) => isSameCoverLookupPicture(item.fingerprint, earlier.fingerprint));
    const cardKey = stagedCopy ? `pasted:${stagedCopy.id}` : findCoverLookupCardShowing(item.fingerprint);
    if (!cardKey) {
      staged.push(item);
      continue;
    }
    // The lookup already shows this picture: point at that card instead of staging a copy.
    matchedCardKey = cardKey;
    const objectUrl = String(item.object_url || '').trim();
    if (objectUrl.startsWith('blob:')) URL.revokeObjectURL(objectUrl);
  }
  if (matchedCardKey) state.coverLookup.modal.suggestedCardKey = matchedCardKey;
  state.coverLookup.modal.pastedImages = [
    ...staged,
    ...(Array.isArray(state.coverLookup.modal.pastedImages)
      ? state.coverLookup.modal.pastedImages : []),
  ];
  state.coverLookup.modal.manualImageAttachments = [];
  keepCoverLookupPastedImages(state.coverLookup.modal.album, staged);
  return matchedCardKey;
}

// Owner (sandbox2): after Extract, the gallery scrolls to the card a pasted copy matched.
function revealCoverLookupCard(cardKey) {
  if (!cardKey || typeof document === 'undefined') return;
  const card = Array.from(document.querySelectorAll('#cover-lookup-modal [data-cover-lookup-item-key]'))
    .find((node) => coverLookupCardKeyMatches(node.getAttribute('data-cover-lookup-item-key'), cardKey));
  card?.scrollIntoView?.({ block: 'center', inline: 'nearest', behavior: 'smooth' });
}

async function handleCoverLookupClipboardPaste(clipboardData) {
  const items = Array.from(clipboardData?.items || []);
  const imageItem = items.find((item) => String(item?.type || '').startsWith('image/'));
  if (!imageItem || typeof imageItem.getAsFile !== 'function') {
    return false;
  }
  const file = imageItem.getAsFile();
  if (!(file instanceof Blob)) {
    return false;
  }
  await addPastedImageToCoverLookup(file);
  return true;
}

function getCoverLookupDeleteConfirmElements() {
  return {
    overlay: document.getElementById('cover-lookup-delete-confirm-modal'),
    text: document.getElementById('cover-lookup-delete-confirm-text'),
  };
}

function buildCoverLookupAlbumSubtitleHtml(album) {
  if (!album) return '';
  const artist = album.display_artist || album.album_artist;
  const title = album.display_title || album.name;
  const year = album.display_year || album.year;
  return [
    artist
      ? `<span class="cover-lookup-modal-subtitle-meta">${escapeHtml(artist)}</span>` : '',
    title
      ? `<button class="ui-text-link cover-lookup-modal-album-link" type="button" data-open-cover-lookup-album-details="1">${escapeHtml(title)}</button>` : '',
    year
      ? `<span class="cover-lookup-modal-subtitle-meta">${escapeHtml(year)}</span>` : '',
  ].filter(Boolean).join('<span class="cover-lookup-modal-subtitle-separator" aria-hidden="true"> · </span>');
}

function openCoverLookupAlbumDetails() {
  const album = state.coverLookup.modal.album;
  if (!album) return;
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
    state.coverLookup.drawerScrollTop = Number(
      document.getElementById('cover-lookup-drawer-body')?.scrollTop || 0,
    );
    state.coverLookup.returnToDrawerAfterAlbumDetails = true;
    state.coverLookup.drawerOpen = false;
    renderCoverLookupDrawer({ preserveClosedScroll: true });
  }
  closeCoverLookupModal();
  openTrackModal(
    Array.isArray(album.tracks) && album.tracks.length
      ? album
      : { ...album, preview_only: true },
  );
}

function buildTrackPathSignature(album) {
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  return tracks.map((track) => String(track?.path || '')).filter(Boolean).sort().join('::');
}

// A card asks for the server's 480 px preview: several providers offer no thumbnail, and their
// originals reached several megabytes. The lightbox keeps the original.
function buildRemoteCoverLookupImageUrl(url, key = '', { preview = false } = {}) {
  const raw = String(url || '').trim();
  if (!raw) return '';
  const params = new URLSearchParams({ url: raw });
  if (key) params.set('key', String(key));
  if (preview) params.set('size', '480');
  return `/utilities/cover-lookup/remote-image?${params.toString()}`;
}

function buildRemoteCoverLookupDisplayUrl(item, preferredUrl, key = '', options = {}) {
  const raw = String(preferredUrl || '').trim();
  if (!raw) return '';
  return buildRemoteCoverLookupImageUrl(raw, key, options);
}

function buildCoverLookupSearchQuery(album) {
  // A corrected artist, never the credited name the card shows without one.
  const artist = album?.artist_corrected && album.display_artist || album?.album_artist;
  return [artist || '', album?.display_title || album?.name || '', album?.display_year || album?.year || '', 'album cover']
    .filter(Boolean)
    .join(' ')
    .trim();
}

function buildCoverLookupImageSearchUrl(engine, album) {
  const query = encodeURIComponent(buildCoverLookupSearchQuery(album));
  if (engine === 'yandex') {
    return `https://yandex.com/images/search?text=${query}`;
  }
  return `https://www.google.com/search?tbm=isch&q=${query}`;
}

function logCoverLookupTaskDebug(context, task) {
  if (!task || typeof task !== 'object') return;
  const possibleMatches = Array.isArray(task.possible_matches) ? task.possible_matches : [];
  console.log(`[AlbumHaven][CoverLookup] ${context}`, {
    id: String(task.id || ''),
    status: String(task.status || ''),
    progress: Number(task.progress || 0),
    progress_label: String(task.progress_label || ''),
    message: String(task.message || ''),
    possible_matches_count: possibleMatches.length,
    possible_matches: possibleMatches,
  });
}

function reconcileCoverLookupRemoteSelection(possibleMatches, { suggestFirst = false } = {}) {
  const matches = Array.isArray(possibleMatches) ? possibleMatches : [];
  const selectedRemoteId = String(state.coverLookup.modal.selectedRemoteId || '');
  const selectedMatchExists = selectedRemoteId
    && matches.some((candidate) => String(candidate?.id || '') === selectedRemoteId);
  if (selectedMatchExists) return;
  state.coverLookup.modal.selectedRemoteId = '';
  if (
    String(state.coverLookup.modal.pendingLocalRef || '')
    || String(state.coverLookup.modal.pendingPastedImageId || '')
  ) {
    return;
  }
  const selectableMatches = matches.filter((candidate) => (
    String(candidate?.id || '').trim()
    && String(candidate?.art_kind || 'cover') === 'cover'
    && !Boolean(candidate?.display_only)
  ));
  // Owner (11-08): nothing is pre-selected. An unsaved automatic pick is only suggested (the green
  // suggestion frame), so the gallery never shows "Selected" for a cover that is not the album's.
  if (selectableMatches.length && suggestFirst && !state.coverLookup.modal.suggestedRemoteId) {
    state.coverLookup.modal.suggestedRemoteId = String(selectableMatches[0].id);
  }
}

function normalizeCoverLookupCandidateSnapshot(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const searchGeneration = String(value.search_generation || '').trim();
  const diagnostic = String(value.diagnostic || '').trim();
  if (!searchGeneration && !diagnostic) return null;
  return {
    ...value,
    search_generation: searchGeneration,
    diagnostic,
    search_kind: String(value.search_kind || '').trim(),
    status: String(value.status || '').trim(),
    revision: Math.max(0, Number(value.revision || 0) || 0),
    updated_at: String(value.updated_at || '').trim(),
    best_candidate_id: String(value.best_candidate_id || '').trim(),
    has_unseen_automatic_improvement: Boolean(
      value.has_unseen_automatic_improvement ?? value.unseen_automatic_improvement,
    ),
    candidates: sanitizeCoverLookupPossibleMatches(value.candidates),
  };
}

function coverLookupCandidateGenerationKey(value) {
  const generation = String(value || '').trim();
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(generation)
    ? generation.replaceAll('-', '').toLowerCase()
    : generation;
}

function getCoverLookupCandidateSource(task, candidateSnapshot) {
  const normalizedTask = task && typeof task === 'object' ? task : null;
  const normalizedSnapshot = normalizeCoverLookupCandidateSnapshot(candidateSnapshot);
  if (!normalizedTask) {
    return normalizedSnapshot ? {
      candidates: normalizedSnapshot.candidates,
      generation: normalizedSnapshot.search_generation,
      bestCandidateId: normalizedSnapshot.best_candidate_id,
      revision: normalizedSnapshot.revision,
      status: normalizedSnapshot.status,
    } : null;
  }
  const taskGeneration = String(normalizedTask.search_generation || normalizedTask.id || '').trim();
  const taskCandidates = sanitizeCoverLookupPossibleMatches(normalizedTask.possible_matches);
  const snapshotOwnedByTask = coverLookupCandidateGenerationKey(normalizedSnapshot?.search_generation)
    === coverLookupCandidateGenerationKey(taskGeneration);
  if (
    normalizedSnapshot
    && !snapshotOwnedByTask
    && taskCandidates.length === 0
  ) {
    return {
      candidates: normalizedSnapshot.candidates,
      generation: normalizedSnapshot.search_generation,
      bestCandidateId: normalizedSnapshot.best_candidate_id,
      revision: normalizedSnapshot.revision,
      status: normalizedSnapshot.status,
    };
  }
  if (
    normalizedSnapshot
    && snapshotOwnedByTask
    && (
      taskCandidates.length === 0
      || coverLookupCandidateTimestamp(normalizedSnapshot.updated_at)
        > coverLookupCandidateTimestamp(normalizedTask.candidate_updated_at)
    )
  ) {
    const retainedRetry = Number(normalizedTask.retained_candidate_count || 0) > 0
      && ['pending', 'running'].includes(String(normalizedTask.status || '').trim());
    return {
      candidates: retainedRetry
        ? sanitizeCoverLookupPossibleMatches([...taskCandidates, ...normalizedSnapshot.candidates])
        : normalizedSnapshot.candidates,
      generation: normalizedSnapshot.search_generation,
      bestCandidateId: normalizedSnapshot.best_candidate_id,
      revision: normalizedSnapshot.revision,
      status: retainedRetry ? normalizedTask.status : normalizedSnapshot.status,
    };
  }
  return {
    candidates: taskCandidates,
    generation: taskGeneration,
    bestCandidateId: String(normalizedTask.best_candidate_id || '').trim(),
    revision: Math.max(0, Number(normalizedTask.candidate_revision || 0) || 0),
    status: String(normalizedTask.status || '').trim(),
  };
}

// The cover a lookup notification shows: its best candidate, or its first cover when the task names none.
function getCoverLookupShownCandidate(candidates, bestCandidateId) {
  const covers = (Array.isArray(candidates) ? candidates : [])
    .filter((candidate) => String(candidate?.art_kind || 'cover').trim() === 'cover');
  const bestId = String(bestCandidateId || '').trim();
  return covers.find((candidate) => bestId && String(candidate?.id || '').trim() === bestId) || covers[0] || null;
}

function coverLookupShortEdge(width, height) {
  return Math.min(Number(width) || 0, Number(height) || 0);
}

// INT-028: a cover is suggested only after a recent cover search for this album that the user has not acted
// on yet (or for an album with no cover at all), and only when it is sharper than the current cover (never
// the same or a lower resolution). What the cover check suggests in place of a doubted cover needs neither.
function isCoverLookupSuggestable(candidate, { awaitsDecision, currentCoverEdge }) {
  return Boolean(awaitsDecision && candidate)
    && String(candidate?.art_kind || 'cover') === 'cover'
    && !candidate?.display_only
    && (!currentCoverEdge || coverLookupShortEdge(candidate?.width, candidate?.height) > currentCoverEdge);
}

// The suggestion both the notification card and Cover Look Up show (the green frame), or null.
function getCoverLookupSuggestion(candidates, bestCandidateId, rule) {
  const shown = getCoverLookupShownCandidate(candidates, bestCandidateId);
  return isCoverLookupSuggestable(shown, rule) ? shown : null;
}

function coverLookupCandidateTimestamp(value) {
  const timestamp = Date.parse(String(value || '').trim());
  return Number.isFinite(timestamp) ? timestamp : 0;
}

function applyCoverLookupCandidateSource(candidateSource) {
  if (!candidateSource) return;
  const modal = state.coverLookup.modal;
  const generation = coverLookupCandidateGenerationKey(candidateSource.generation);
  const overrideGeneration = coverLookupCandidateGenerationKey(modal.remoteSelectionOverrideGeneration);
  const overrideCandidateId = String(
    modal.remoteSelectionOverrideCandidateId || modal.selectedRemoteId || '',
  );
  const overrideUrl = normalizeCoverLookupCandidateUrl(
    modal.remoteSelectionOverrideUrl || '',
  ).toLowerCase();
  const candidateMatchesOverride = (candidate) => (
    overrideUrl
      ? normalizeCoverLookupCandidateUrl(candidate?.url).toLowerCase() === overrideUrl
      : String(candidate?.id || '') === overrideCandidateId
  );
  const previousGeneration = coverLookupCandidateGenerationKey(modal.candidateGeneration);
  const previousRevision = Math.max(0, Number(modal.candidateRevision || 0) || 0);
  const previousMatches = sanitizeCoverLookupPossibleMatches(modal.possibleMatches);
  const retainedOverride = previousMatches.find(candidateMatchesOverride);
  const incomingRevision = Math.max(0, Number(candidateSource.revision || 0) || 0);
  if (
    previousGeneration === generation
    && incomingRevision > 0
    && previousRevision > 0
    && incomingRevision < previousRevision
  ) return;
  modal.candidateGeneration = generation;
  modal.candidateRevision = previousGeneration === generation
    ? Math.max(previousRevision, incomingRevision)
    : incomingRevision;
  let possibleMatches = sanitizeCoverLookupPossibleMatches(candidateSource.candidates).map((candidate) => ({
    ...candidate,
    _coverLookupGeneration: generation,
  }));
  if (previousGeneration && previousGeneration === generation) {
    const sameCandidate = (previous, candidate) => (
      (previous.id && String(previous.id) === String(candidate.id || ''))
      || (
        normalizeCoverLookupCandidateUrl(previous.url)
        && normalizeCoverLookupCandidateUrl(previous.url).toLowerCase()
          === normalizeCoverLookupCandidateUrl(candidate.url).toLowerCase()
      )
    );
    if (!(
      previousMatches.length === possibleMatches.length
      && previousMatches.every((previous, index) => sameCandidate(previous, possibleMatches[index]))
    )) {
      possibleMatches = sanitizeCoverLookupPossibleMatches([
        ...previousMatches.map((previous) => possibleMatches.find((candidate) => (
          sameCandidate(previous, candidate)
        )) || previous),
        ...possibleMatches,
      ]);
    }
  }
  let retainedPreviousMatches = false;
  if (
    possibleMatches.length === 0
    && previousGeneration
    && previousGeneration !== generation
    && ['pending', 'running'].includes(String(candidateSource.status || '').trim())
  ) {
    possibleMatches = previousMatches;
    retainedPreviousMatches = true;
  }
  // The suggestion is the cover the notification shows: the lookup's best cover, or its first cover when
  // the task names none. It stays marked whatever the user selects, so it is identifiable in the gallery.
  const bestCandidateId = String(candidateSource.bestCandidateId || '').trim();
  const checkedCandidateId = candidateSource.candidates.find((candidate) => candidate.id === modal.coverCheck?.suggested_id)?.id;
  const shownCandidateId = String(
    getCoverLookupShownCandidate(candidateSource.candidates, checkedCandidateId || bestCandidateId)?.id || '',
  ).trim();
  const suggestionTask = (state.coverLookup.tasks || []).find((item) => String(item?.id || '') === String(modal.taskId || ''));
  const activeLocalCover = (modal.localCovers || []).find((cover) => cover?.is_active);
  const hasCurrentCover = Boolean(activeLocalCover || String(modal.album?.cover_ref || '').trim()
    || String(modal.album?.remote_cover_url || '').trim());
  const searchAwaitsDecision = !hasCurrentCover
    || (Boolean(suggestionTask) && !isActionedCoverLookupNotification(suggestionTask));
  const suggestionRule = {
    awaitsDecision: searchAwaitsDecision,
    currentCoverEdge: coverLookupShortEdge(
      activeLocalCover?.width ?? modal.album?.local_cover_width,
      activeLocalCover?.height ?? modal.album?.local_cover_height,
    ),
  };
  const isSelectableSuggestion = (matches, candidateId) => Boolean(candidateId) && matches.some((candidate) => (
    String(candidate?.id || '') === candidateId && isCoverLookupSuggestable(
      candidate, candidateId === checkedCandidateId ? { awaitsDecision: true } : suggestionRule,
    )
  ));
  const hasExplicitRemoteSelection = Boolean(overrideGeneration && overrideCandidateId);
  if (hasExplicitRemoteSelection) {
    const incomingOverride = possibleMatches.find(candidateMatchesOverride);
    const selectedOverride = overrideGeneration !== generation
      ? (retainedOverride || incomingOverride)
      : incomingOverride;
    if (selectedOverride) {
      const selectedOverrideId = String(selectedOverride.id || '');
      const selectedOverrideUrl = normalizeCoverLookupCandidateUrl(selectedOverride.url).toLowerCase();
      const selectedOverrideIsPresent = possibleMatches.some((candidate) => (
        String(candidate?.id || '') === selectedOverrideId
        && normalizeCoverLookupCandidateUrl(candidate?.url).toLowerCase() === selectedOverrideUrl
      ));
      if (!selectedOverrideIsPresent) {
        possibleMatches = [selectedOverride, ...possibleMatches.filter((candidate) => (
          String(candidate?.id || '') !== selectedOverrideId
          && (
            !selectedOverrideUrl
            || normalizeCoverLookupCandidateUrl(candidate?.url).toLowerCase() !== selectedOverrideUrl
          )
        ))];
      }
    }
    modal.possibleMatches = possibleMatches;
    modal.suggestedRemoteId = isSelectableSuggestion(possibleMatches, shownCandidateId) ? shownCandidateId : '';
    modal.selectedRemoteId = String(selectedOverride?.id || '');
    return;
  }
  modal.possibleMatches = possibleMatches;
  if (retainedPreviousMatches) {
    const previousSuggestion = String(modal.suggestedRemoteId || '');
    modal.suggestedRemoteId = isSelectableSuggestion(possibleMatches, previousSuggestion) ? previousSuggestion : '';
    modal.selectedRemoteId = '';
    return;
  }
  const hasPendingNonRemoteSelection = Boolean(
    String(modal.pendingLocalRef || '')
    || String(modal.pendingPastedImageId || '')
    || (modal.localCovers || []).some((cover) => Boolean(cover?.is_active))
    || String(modal.activeLocalSelectionRef || '')
    || String(getCoverLookupActiveLocalRef() || '')
  );
  const bestCandidateIsSelectable = isSelectableSuggestion(possibleMatches, bestCandidateId);
  const task = (state.coverLookup.tasks || []).find((item) => (
    String(item?.id || '') === String(modal.taskId || '')
  ));
  const hasManualChoice = coverLookupArtboxStore().hasManualChoice(modal.album)
    || Boolean(task && isActionedCoverLookupNotification(task))
    || Boolean(modal.pendingLocalRef || modal.pendingPastedImageId);
  modal.suggestedRemoteId = isSelectableSuggestion(possibleMatches, shownCandidateId) ? shownCandidateId : '';
  if (hasPendingNonRemoteSelection) {
    modal.selectedRemoteId = '';
    return;
  }
  // An unchosen cover is only suggested, never pre-selected: the user picks it, then saves.
  if (bestCandidateIsSelectable && !hasManualChoice) {
    modal.selectedRemoteId = '';
    return;
  }
  reconcileCoverLookupRemoteSelection(possibleMatches, { suggestFirst: !hasManualChoice && searchAwaitsDecision && !hasCurrentCover });
}

function applyCoverLookupGalleryPayload(gallery, { confirmLocalInventory = true } = {}) {
  if (!gallery || typeof gallery !== 'object') return;
  gallery = splitCoverLookupLocalArt(
    reconcileCoverLookupLocalInventory(state.coverLookup.modal.album, gallery, confirmLocalInventory),
  );
  if (gallery.album && typeof gallery.album === 'object' && state.coverLookup.modal.album) {
    const album = state.coverLookup.modal.album;
    const previousId = String(album.album_id || album.id || '');
    const currentId = String(gallery.album.album_id || gallery.album.id || '');
    const previousKey = String(album.key || '');
    const currentKey = String(gallery.album.key || '');
    if (currentKey && ((previousId && currentId && previousId !== currentId)
      || (previousKey && previousKey !== currentKey))) {
      album.album_ref = currentKey;
    }
    // An undone correction takes its artist along; a credited name stays.
    if (gallery.album.artist_corrected === false && album.artist_corrected) delete album.display_artist;
    Object.assign(album, gallery.album);
  }
  if (gallery.local_listing_version) state.coverLookup.modal.localListingVersion = String(gallery.local_listing_version);
  // Only the server says it: a kept copy, or this page's own change of the cover, makes an older one untrue.
  if (!confirmLocalInventory) state.coverLookup.modal.coverCheck = null;
  else if ('cover_check' in gallery) state.coverLookup.modal.coverCheck = gallery.cover_check || null;
  if (Object.prototype.hasOwnProperty.call(gallery, 'local_inventory_pending')) {
    state.coverLookup.modal.localInventoryPending = Boolean(gallery.local_inventory_pending);
    state.coverLookup.modal.galleryError = String(gallery.local_inventory_error || '');
  }
  if ((gallery.local_inventory_complete !== false || gallery.local_inventory_available) && Array.isArray(gallery.local_covers)) {
    // A folder being re-indexed after a save or delete still has a listing, with this page's own changes laid
    // over it; the next opening shows it at once instead of placeholders while the index catches up.
    cacheCoverLookupGalleryPayload(state.coverLookup.modal.album, gallery);
    const incomingLocalCovers = Array.isArray(gallery.local_covers) ? gallery.local_covers : [];
    const savedSource = String(gallery.selected_source_cover_ref || '');
    const candidates = [...incomingLocalCovers, ...(Array.isArray(gallery.other_art) ? gallery.other_art : [])];
    const incomingActiveLocalCover = !gallery.remote_cover
      ? candidates.find(cover => savedSource && String(cover?.candidate_cover_ref || '') === savedSource)
        || candidates.find(cover => Boolean(cover?.is_active) && cover?.candidate_cover_ref)
      : null;
    // The gallery names the album cover's shown file: the artbox it is chosen for reads it (owner 2026-12-11).
    if (incomingActiveLocalCover && coverLookupArtboxStore().showsGalleryCover) {
      state.coverLookup.modal.activeLocalSelectionRef = String(incomingActiveLocalCover.candidate_cover_ref);
      const revision = String(incomingActiveLocalCover.cover_revision || '').trim();
      if (revision && !state.coverLookup.modal.saving
          && revision === String(state.coverLookup.modal.album?.cover_revision || '').trim()) {
        markAlbumCoverRefsFresh([{ cover_ref: incomingActiveLocalCover.candidate_cover_ref, cover_revision: revision }]);
      }
    }
    // Owner 2026-11-16: every real file is a choice, byte-identical copies included.
    state.coverLookup.modal.localCovers = incomingLocalCovers;
    state.coverLookup.modal.otherArt = Array.isArray(gallery.other_art) ? gallery.other_art : [];
    state.coverLookup.modal.localInventoryLoaded = gallery.local_inventory_complete !== false;
  }
  if ('remote_cover' in gallery && coverLookupArtboxStore().showsGalleryCover) {
    state.coverLookup.modal.remoteCover = gallery.remote_cover || null;
    // B10/UI-2: when the saved cover is a linked remote one, no local file stays selected from an earlier listing.
    if (gallery.remote_cover) state.coverLookup.modal.activeLocalSelectionRef = '';
  }
  const task = gallery.task && typeof gallery.task === 'object' ? gallery.task : null;
  const candidateSnapshot = normalizeCoverLookupCandidateSnapshot(gallery.candidate_snapshot);
  state.coverLookup.modal.candidateSnapshot = candidateSnapshot;
  const candidateSource = getCoverLookupCandidateSource(task, candidateSnapshot);
  if (candidateSource) {
    const previousGeneration = String(state.coverLookup.modal.candidateGeneration || '').trim();
    applyCoverLookupCandidateSource(candidateSource);
    const firstLoadOfGeneration = previousGeneration !== String(candidateSource.generation || '').trim();
    const terminalCandidateSource = ['completed', 'failed', 'canceled'].includes(
      String(candidateSource.status || '').trim(),
    );
    const hasActiveLocalCover = state.coverLookup.modal.localCovers.some((cover) => Boolean(cover?.is_active));
    if (
      firstLoadOfGeneration
      && terminalCandidateSource
      && hasActiveLocalCover
      && !state.coverLookup.modal.remoteCover
      && !state.coverLookup.modal.remoteSelectionOverrideGeneration
    ) {
      state.coverLookup.modal.selectedRemoteId = '';
      state.coverLookup.modal.remoteSelectionOverrideGeneration = '';
      state.coverLookup.modal.remoteSelectionOverrideCandidateId = '';
      state.coverLookup.modal.remoteSelectionOverrideUrl = '';
    }
  }
  const hasExplicitRemoteSelection = Boolean(
    String(state.coverLookup.modal.remoteSelectionOverrideGeneration || '').trim()
    && String(state.coverLookup.modal.remoteSelectionOverrideCandidateId || '').trim()
  );
  if (state.coverLookup.modal.remoteCover && !hasExplicitRemoteSelection) {
    state.coverLookup.modal.selectedRemoteId = '';
  }
  if (task) {
    const possibleMatchCount = Math.max(0, Number(task.possible_match_count || 0) || 0);
    const taskCandidatesHydrated = Array.isArray(task.possible_matches)
      && task.possible_matches.length >= possibleMatchCount;
    const candidateSnapshotHydrated = Boolean(candidateSnapshot)
      && coverLookupCandidateGenerationKey(candidateSnapshot.search_generation)
        === coverLookupCandidateGenerationKey(task.search_generation || task.id)
      && ['completed', 'failed', 'canceled'].includes(String(candidateSnapshot.status || ''))
      && candidateSnapshot.revision > 0;
    const terminalCandidatesPending = ['completed', 'failed', 'canceled'].includes(
      String(task.status || ''),
    ) && !taskCandidatesHydrated
      && !candidateSnapshotHydrated
      && possibleMatchCount > (candidateSource?.candidates.length || 0);
    if (!terminalCandidatesPending) applyCoverLookupTaskModalStatus(task);
    logCoverLookupTaskDebug('Gallery payload task update.', task);
  } else if (candidateSnapshot) {
    state.coverLookup.modal.statusText = String(candidateSnapshot.diagnostic || '');
    state.coverLookup.modal.statusTone = candidateSnapshot.status === 'failed' ? 'error' : 'neutral';
  }
}

async function markCoverLookupAutomaticImprovementSeen(candidateSnapshot) {
  const snapshot = normalizeCoverLookupCandidateSnapshot(candidateSnapshot);
  const album = state.coverLookup.modal.album;
  const session = coverLookupModalSession;
  const sourceAlbum = state.coverLookup.modal.sourceAlbum || album;
  const sourceSnapshot = sourceAlbum?.cover_candidate_snapshot;
  const sourceKey = buildCoverLookupGalleryCacheKey(sourceAlbum);
  const albumSnapshot = album?.cover_candidate_snapshot;
  const modalSnapshot = state.coverLookup.modal.candidateSnapshot;
  const automaticRevision = Math.max(0, Number(snapshot?.automatic_improvement_revision || 0) || 0);
  const seenRevision = Math.max(0, Number(snapshot?.seen_automatic_improvement_revision || 0) || 0);
  if (
    !album
    || !snapshot
    || !Boolean(snapshot.has_unseen_automatic_improvement)
    || automaticRevision <= seenRevision
  ) return;
  const seenToken = `${snapshot.search_generation}:${automaticRevision}`;
  if (String(state.coverLookup.modal.seenCandidateImprovementToken || '') === seenToken) return;
  state.coverLookup.modal.seenCandidateImprovementToken = seenToken;
  const requestOwner = {};
  coverLookupSeenRequests.set(sourceAlbum, requestOwner);
  try {
    const response = await fetch('/utilities/cover-lookup/gallery/mark-seen', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to mark cover candidate update as seen');
    }
    const markedSnapshot = normalizeCoverLookupCandidateSnapshot(data.candidate_snapshot) || {
      ...snapshot,
      seen_automatic_improvement_revision: automaticRevision,
      has_unseen_automatic_improvement: false,
    };
    const ownsResource = coverLookupSeenRequests.get(sourceAlbum) === requestOwner
      && sourceAlbum.cover_candidate_snapshot === sourceSnapshot;
    const ownsModal = ownsResource && session === coverLookupModalSession
      && state.coverLookup.modal.album === album
      && state.coverLookup.modal.seenCandidateImprovementToken === seenToken
      && state.coverLookup.modal.candidateSnapshot === modalSnapshot;
    const overlay = getCoverLookupModalElements().overlay;
    const albumIsOpen = (state.coverLookup.modal.sourceAlbum || state.coverLookup.modal.album) === sourceAlbum
      && overlay && !overlay.hidden;
    if (ownsResource && album.cover_candidate_snapshot === albumSnapshot
        && (!albumIsOpen || ownsModal)) {
      album.cover_candidate_snapshot = markedSnapshot;
      if (sourceAlbum.cover_candidate_snapshot === sourceSnapshot
          && sourceKey === buildCoverLookupGalleryCacheKey(sourceAlbum)
          && sourceKey === buildCoverLookupGalleryCacheKey(album)) {
        sourceAlbum.cover_candidate_snapshot = markedSnapshot;
      }
    }
    if (!ownsModal) return;
    state.coverLookup.modal.candidateSnapshot = markedSnapshot;
    if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
      const lookupButton = document.querySelector('[data-open-track-modal-cover-lookup]');
      if (lookupButton) {
        lookupButton.classList?.remove('has-unseen-automatic-improvement');
        lookupButton.setAttribute?.('aria-label', 'Open cover art look up gallery');
      }
    }
  } catch (error) {
    if (coverLookupSeenRequests.get(sourceAlbum) === requestOwner
        && session === coverLookupModalSession && state.coverLookup.modal.album === album
        && state.coverLookup.modal.seenCandidateImprovementToken === seenToken) {
      state.coverLookup.modal.seenCandidateImprovementToken = '';
    }
    console.warn('[AlbumHaven][CoverLookup] Failed to mark automatic candidate update as seen.', error);
  } finally {
    if (coverLookupSeenRequests.get(sourceAlbum) === requestOwner) coverLookupSeenRequests.delete(sourceAlbum);
  }
}

// The file the artbox shows as its one cover; the second artbox's is its own saved one, never the album cover's.
function getCoverLookupActiveLocalRef() {
  return coverLookupArtboxStore().activeLocalRef();
}

function getAlbumCoverActiveLocalRef() {
  const retainedPath = String(state.coverLookup.modal.activeLocalSelectionRef || '');
  if (retainedPath) return retainedPath;
  if (state.coverLookup.modal.remoteCover && typeof state.coverLookup.modal.remoteCover === 'object') {
    return '';
  }
  const localCandidates = [
    ...(Array.isArray(state.coverLookup.modal.localCovers) ? state.coverLookup.modal.localCovers : []),
    ...(Array.isArray(state.coverLookup.modal.otherArt) ? state.coverLookup.modal.otherArt : []),
  ];
  const activeItem = localCandidates.find((item) => Boolean(item?.is_active) && item?.candidate_cover_ref);
  if (activeItem?.candidate_cover_ref) {
    return String(activeItem.candidate_cover_ref);
  }
  return String(
    state.coverLookup.modal.album?.cover_ref
      || state.coverLookup.modal.album?.art_path
      || ''
  );
}

// CoverSourceBadge: a provider's bare mark on Album Details and Cover Look Up cards; hover, focus or tap opens
// its legal line and one link back to the release page (approved mockup cover-source-badges v003, owner
// 2026-11-19). Icons are the providers' own files; sources and terms in static/images/icons/ notices.
const COVER_SOURCE_NEUTRAL_MARK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"></circle><circle cx="12" cy="12" r="2.4"></circle><path d="M12 3a9 9 0 0 1 9 9"></path></svg>';
const COVER_SOURCE_PROVIDERS = Object.freeze({
  apple: Object.freeze({
    label: 'Apple Music',
    legal: ['Cover art from Apple Music.', 'Apple and Apple Music are trademarks of Apple Inc., registered in the U.S. and other countries.'],
    linkLabel: 'Listen on Apple Music',
    search: (query) => `https://music.apple.com/search?term=${query}`,
    icon: '/static/images/icons/applemusic-icon-color.png',
  }),
  spotify: Object.freeze({
    label: 'SPOTIFY',
    legal: ['Cover art from Spotify.'],
    linkLabel: 'Open on Spotify',
    search: (query) => `https://open.spotify.com/search/${query}`,
    // Spotify forbids its mark on top of artwork, so Album Details shows it beneath the cover.
    beneathArt: true,
    icon: '/static/images/icons/spotify-icon-green.svg',
  }),
  deezer: Object.freeze({
    label: 'Deezer',
    legal: ['Cover art from Deezer.'],
    linkLabel: 'Open on Deezer',
    search: (query) => `https://www.deezer.com/search/${query}`,
    icon: '/static/images/icons/deezer-icon-color-144.png',
  }),
  bandcamp: Object.freeze({
    label: 'Bandcamp',
    legal: ['Cover art from Bandcamp.'],
    linkLabel: 'Open on Bandcamp',
    search: (query) => `https://bandcamp.com/search?q=${query}&item_type=a`,
    icon: '/static/images/icons/bandcamp-button-circle-aqua-64.png',
  }),
  discogs: Object.freeze({
    label: 'Discogs',
    legal: ['Data provided by Discogs.', 'Album Haven uses Discogs’ API but is not affiliated with, sponsored or endorsed by Discogs. ‘Discogs’ is a trademark of Zink Media, LLC.'],
    linkLabel: 'Data provided by Discogs',
    search: (query) => `https://www.discogs.com/search/?q=${query}&type=release`,
    // Black or white by the cover's brightness under the mark (owner accepted the brand risk 2026-11-19).
    toneAware: true,
    icon: '/static/images/icons/discogs-favicon-32.png',
  }),
  cover_art_archive: Object.freeze({
    label: 'Cover Art Archive',
    legal: ['Cover art from the Cover Art Archive.', 'Image © its copyright owner.'],
    linkLabel: 'Open release on MusicBrainz',
    search: (query) => `https://musicbrainz.org/search?query=${query}&type=release`,
    icon: '/static/images/icons/coverartarchive-icon.svg',
  }),
  youtube_music: Object.freeze({
    label: 'YouTube Music',
    legal: ['Cover art from YouTube Music.'],
    linkLabel: 'Open on YouTube Music',
    search: (query) => `https://music.youtube.com/search?q=${query}`,
    icon: '/static/images/icons/youtubemusic-favicon-32.png',
  }),
  genius: Object.freeze({
    label: 'Genius',
    legal: ['Cover art from Genius.'],
    linkLabel: 'Open on Genius',
    search: (query) => `https://genius.com/search?q=${query}`,
    // No published brand guidelines: neutral mark until the owner clears Genius' own mark.
    mark: COVER_SOURCE_NEUTRAL_MARK,
    neutral: true,
  }),
});

// A cover found on a web page (source "web") has the badge of the service whose page it is, and any other site a
// general one with the site's name. Spotify's and Apple's marks stand only for pictures from their own services.
const COVER_SOURCE_OF_SITE = Object.freeze({
  'bandcamp.com': 'bandcamp', 'discogs.com': 'discogs', 'deezer.com': 'deezer', 'genius.com': 'genius',
});

function coverSourceOfBadge(source, albumUrl) {
  const key = String(source || '').trim().toLowerCase();
  if (key !== 'web') return { key, provider: COVER_SOURCE_PROVIDERS[key] };
  const page = coverSourceReleasePageUrl(albumUrl);
  if (!page) return { key };
  const site = new URL(page).hostname.replace(/^www\./, '');
  const known = COVER_SOURCE_OF_SITE[site.split('.').slice(-2).join('.')];
  return known ? { key: known, provider: COVER_SOURCE_PROVIDERS[known] } : { key, provider: {
    label: site, legal: [`Cover art found on ${site}.`], linkLabel: `Open on ${site}`, mark: COVER_SOURCE_NEUTRAL_MARK, neutral: true,
  } };
}

function getRemoteCoverSourceLabel(source, fallback = '') {
  return COVER_SOURCE_PROVIDERS[String(source || '').trim().toLowerCase()]?.label
    || String(fallback || source || '').trim();
}

function coverSourceReleasePageUrl(value) {
  const text = String(value || '').trim();
  if (!/^https?:\/\//i.test(text)) return '';
  try {
    const url = new URL(text);
    // A release page, never the picture itself.
    return /\.(?:jpe?g|png|gif|webp|avif|bmp)$/i.test(url.pathname) ? '' : url.href;
  } catch (_error) {
    return '';
  }
}

function coverArtArchiveReleaseMbid(imageUrl) {
  const match = String(imageUrl || '').match(
    /(?:coverartarchive\.org\/release\/|archive\.org\/(?:download|details)\/mbid-)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i,
  );
  return match ? match[1].toLowerCase() : '';
}

// The page a badge links to: the stored release page, a MusicBrainz release built from a Cover Art Archive
// image's MBID, or else the provider's search for artist and album.
function resolveCoverSourceReleaseUrl({ source, albumUrl, imageUrl, artist, album } = {}) {
  const key = String(source || '').trim().toLowerCase();
  const provider = COVER_SOURCE_PROVIDERS[key];
  if (!provider) return '';
  const stored = coverSourceReleasePageUrl(albumUrl);
  if (stored) return stored;
  if (key === 'cover_art_archive') {
    const mbid = coverArtArchiveReleaseMbid(imageUrl);
    if (mbid) return `https://musicbrainz.org/release/${mbid}`;
  }
  const query = [artist, album].map((part) => String(part || '').trim()).filter(Boolean).join(' ');
  return provider.search(encodeURIComponent(query));
}

// placement: 'over' (Album Details, on the art), 'beneath' (Album Details, under the art) or 'inline' (cards).
function buildCoverSourceBadgeHtml(config = {}) {
  const { key, provider } = coverSourceOfBadge(config.source, config.albumUrl);
  if (!provider) return '';
  const placement = ['over', 'beneath', 'inline'].includes(config.placement) ? config.placement : 'inline';
  const href = key === 'web' ? coverSourceReleasePageUrl(config.albumUrl) : resolveCoverSourceReleaseUrl({ ...config, source: key });
  const legalHtml = provider.legal
    .map((line) => `<span class="cover-source-badge__legal">${escapeHtml(line)}</span>`)
    .join('');
  const classes = [
    'cover-source-badge',
    `cover-source-badge--${placement}`,
    `is-${key.replaceAll('_', '-')}`,
    provider.neutral ? 'is-neutral' : '',
  ].filter(Boolean).join(' ');
  const toneAttr = provider.toneAware && placement === 'over' ? ' data-cover-source-tone="dark"' : '';
  return `<span class="${classes}" data-cover-source-badge="${escapeHtml(key)}"${toneAttr}>`
    + `<button type="button" class="cover-source-badge__trigger" aria-expanded="false" aria-label="${escapeHtml(`${provider.legal[0]} ${provider.linkLabel}`)}">`
    + `<span class="cover-source-badge__mark" aria-hidden="true">${provider.icon
      ? `<img src="${provider.icon}" alt="" width="24" height="24" decoding="async">` : provider.mark}</span></button>`
    + `<span class="cover-source-badge__popover" role="tooltip" data-trigger-anchor-context="content">${legalHtml}`
    // Which edition of the album this cover is from.
    + (config.edition ? `<span class="cover-source-badge__legal" data-cover-source-edition="1">${escapeHtml(`Edition: ${config.edition}`)}</span>` : '')
    + `<a class="cover-source-badge__link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(provider.linkLabel)} ↗</a>`
    + '</span></span>';
}

function coverSourceBadgeSitsBeneathArt(source) {
  return COVER_SOURCE_PROVIDERS[String(source || '').trim().toLowerCase()]?.beneathArt === true;
}

// Album Details: the badge for the shown cover, over the art or (Spotify) beneath it.
function buildTrackModalCoverSourceBadge(source, context = {}) {
  const key = String(source || '').trim().toLowerCase();
  if (!key) return '';
  return buildCoverSourceBadgeHtml({
    ...context,
    source: key,
    placement: coverSourceBadgeSitsBeneathArt(key) ? 'beneath' : 'over',
  });
}

// Mean Rec. 709 luma of RGBA pixels, 0..255; transparent pixels are skipped.
function coverSourceToneFromPixels(data) {
  let total = 0;
  let count = 0;
  for (let index = 0; index + 3 < (data?.length || 0); index += 4) {
    if (data[index + 3] < 16) continue;
    total += (0.2126 * data[index]) + (0.7152 * data[index + 1]) + (0.0722 * data[index + 2]);
    count += 1;
  }
  if (!count) return 'dark';
  return total / count >= 150 ? 'light' : 'dark';
}

// Samples the cover area under an over-art mark once per loaded image (a 12x12 draw of its top-left
// corner); a cover the canvas may not read keeps the default white mark.
function applyCoverSourceBadgeTone(root) {
  const badge = root?.querySelector?.('.cover-source-badge--over[data-cover-source-tone]');
  const image = root?.querySelector?.('.track-modal-cover-visual img');
  if (!badge || !image) return;
  const sample = () => {
    if (!image.naturalWidth || !image.naturalHeight) return;
    try {
      const canvas = document.createElement('canvas');
      canvas.width = 12;
      canvas.height = 12;
      const context = canvas.getContext('2d', { willReadFrequently: true });
      const side = Math.max(1, Math.round(Math.min(image.naturalWidth, image.naturalHeight) * 0.16));
      context.drawImage(image, 0, 0, side, side, 0, 0, 12, 12);
      badge.setAttribute('data-cover-source-tone', coverSourceToneFromPixels(context.getImageData(0, 0, 12, 12).data));
    } catch (_error) {
      badge.setAttribute('data-cover-source-tone', 'dark');
    }
  };
  if (image.complete && image.naturalWidth) sample();
  else image.addEventListener('load', sample, { once: true });
}

let openCoverSourceBadge = null;
function setCoverSourceBadgeOpen(badge, open) {
  badge.classList.toggle('is-open', open);
  badge.querySelector('.cover-source-badge__trigger')?.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function closeCoverSourceBadge() {
  if (openCoverSourceBadge) setCoverSourceBadgeOpen(openCoverSourceBadge, false);
  openCoverSourceBadge = null;
}

// Touch opens a badge with a tap; neither the tap nor its link selects the card or opens the lightbox.
function handleCoverSourceBadgeClick(event) {
  const badge = event.target?.closest?.('.cover-source-badge');
  if (!badge) {
    closeCoverSourceBadge();
    return false;
  }
  event.stopPropagation();
  if (event.target.closest('.cover-source-badge__link')) return true;
  event.preventDefault();
  const open = openCoverSourceBadge !== badge;
  closeCoverSourceBadge();
  if (open) {
    setCoverSourceBadgeOpen(badge, true);
    openCoverSourceBadge = badge;
  }
  return true;
}

function hasPendingLocalCoverSelection() {
  const modal = state.coverLookup.modal;
  const pendingPath = String(modal.pendingLocalRef || '');
  if (!pendingPath) return false;
  if (pendingPath !== getCoverLookupActiveLocalRef()) return true;
  if (modal.fallbackLocalSelectionPending) return true;
  // Clicking a cover the app applied automatically confirms it as the user's own choice.
  return coverLookupArtboxStore().appliedAutomatically(modal.album);
}

function handleCoverSourceBadgeKeyDown(event) {
  if (event.key !== 'Escape' || !openCoverSourceBadge) return false;
  closeCoverSourceBadge();
  return true;
}

function coverLookupHasManualLinks() {
  return collectManualCoverLookupUrls().length > 0;
}

function coverLookupHasManualInput() {
  const attachments = Array.isArray(state.coverLookup.modal.manualImageAttachments)
    ? state.coverLookup.modal.manualImageAttachments : [];
  return attachments.length > 0 || Boolean(String(state.coverLookup.modal.manualUrlText || '').trim());
}

function syncCoverLookupManualControlsUi() {
  const input = document.getElementById('cover-lookup-pasted-urls');
  const submitButton = document.querySelector('[data-add-cover-lookup-remote="1"]');
  const findBetterButton = document.getElementById('cover-lookup-find-better-button');
  const task = (state.coverLookup.tasks || []).find((item) => String(item?.id || '') === String(state.coverLookup.modal.taskId || '')) || null;
  const searchControlsDisabled = Boolean(state.coverLookup.modal.manualBusy || (task && ['pending', 'running'].includes(String(task.status || ''))));
  if (input instanceof HTMLTextAreaElement) {
    input.disabled = searchControlsDisabled;
  }
  if (submitButton instanceof HTMLButtonElement) {
    ButtonComponent.setDisabled(submitButton, searchControlsDisabled || !coverLookupHasManualInput());
  }
  if (findBetterButton instanceof HTMLButtonElement) {
    ButtonComponent.setDisabled(findBetterButton, searchControlsDisabled);
  }
}

// BUGFIX-22: a remote pick needs no Save only when it already is the art being edited. A lookup's recorded
// choice is not that: an interrupted save records it without the album ever showing it.
function isCoverLookupSavedRemoteCover(candidate) {
  if (!candidate) return false;
  const savedUrl = normalizeCoverLookupCandidateUrl(state.coverLookup.modal.remoteCover?.url).toLowerCase();
  return Boolean(savedUrl) && [candidate.url, candidate.thumbnail_url]
    .some((url) => normalizeCoverLookupCandidateUrl(url).toLowerCase() === savedUrl);
}

function syncCoverLookupSaveButton() {
  const saveButton = document.getElementById('cover-lookup-save-remote-button');
  if (!saveButton) return;
  const mutationPending = isCoverLookupMutationBlockingControls();
  getCoverLookupModalElements().overlay?.querySelectorAll?.('[data-delete-local-cover], [data-undo-added-covers]').forEach(button => {
    ButtonComponent.setDisabled(button, mutationPending);
  });
  const selectedRemoteId = String(state.coverLookup.modal.selectedRemoteId || '');
  const pendingPastedImageId = String(state.coverLookup.modal.pendingPastedImageId || '');
  const selectedRemote = selectedRemoteId
    ? (state.coverLookup.modal.possibleMatches || []).find((item) => String(item?.id || '') === selectedRemoteId)
    : null;
  const hasRemoteSelection = Boolean(selectedRemoteId) && !isCoverLookupSavedRemoteCover(selectedRemote);
  const hasLocalSelection = hasPendingLocalCoverSelection();
  // Staged pasted images save only where the artbox's store takes them (the album cover's).
  const hasPastedSelection = Boolean(pendingPastedImageId) && coverLookupArtboxStore().takesPastedImages;
  const orderedSelections = Array.isArray(state.coverLookup.modal.orderedCoverSelections)
    ? state.coverLookup.modal.orderedCoverSelections : [];
  const hasOrderedSelection = hasChangedOrderedCoverSelection(orderedSelections);
  saveButton.hidden = false;
  const fallbackAlreadyApplied = Boolean(
    state.coverLookup.modal.fallbackLocalSelectionPending && hasLocalSelection,
  );
  // A single choice that already is the album's only cover has nothing to save (BUGFIX-22).
  const onlyEntry = orderedSelections.length === 1 ? orderedSelections[0]?.reference : null;
  const baselineCount = (() => {
    try { return JSON.parse(String(state.coverLookup.modal.orderedCoverBaseline || '[]')).length; } catch (_error) { return 0; }
  })();
  const repeatsSavedCover = Boolean(onlyEntry) && baselineCount <= 1 && (
    (onlyEntry.kind === 'remote' && !hasRemoteSelection)
    || (onlyEntry.kind === 'local' && !hasLocalSelection)
  );
  // Each artbox saves one ordered selection, no cover included (owner 2026-11-16, 2026-12-11). A deletion's
  // applied fallback needs no save: Save then only closes the dialog.
  const hasChoice = (hasOrderedSelection && !repeatsSavedCover) || clearsSavedCovers()
    || hasPastedSelection || fallbackAlreadyApplied;
  ButtonComponent.setDisabled(saveButton, (mutationPending && !fallbackAlreadyApplied) || Boolean(state.coverLookup.modal.saving) || !hasChoice);
  saveButton.textContent = state.coverLookup.modal.saving ? 'Saving…' : 'Save';
}

function isCompletedCoverLookupTask(task) {
  return ['completed', 'failed', 'canceled'].includes(String(task?.status || ''));
}

function isActionedCoverLookupNotification(task) {
  return isCompletedCoverLookupTask(task) && Boolean(task?.notification_action_taken);
}

// Owner rule: a save looks saved when the server accepts it. Until then the album's cards show the newer
// picture, so neither that save nor one accepted before it says Art chosen there.
// Task id -> the unaccepted saves shown on that card: a render looks up, it never scans.
const coverLookupUnacceptedSaveCards = new Map();

function awaitsCoverLookupSaveAcceptance(task) {
  return coverLookupUnacceptedSaveCards.has(String(task?.id || ''));
}

function withholdCoverLookupArtChosen(mutation) {
  mutation.cardIds = mutation.cardIds || new Set();
  for (const task of state.coverLookup.tasks || []) {
    const id = String(task?.id || '');
    if (!id || !((mutation.taskId && mutation.taskId === id) || coverLookupTaskOwnsAlbum(task, mutation.album))) continue;
    mutation.cardIds.add(id);
    coverLookupUnacceptedSaveCards.set(id, (coverLookupUnacceptedSaveCards.get(id) || new Set()).add(mutation));
  }
}

function allowCoverLookupArtChosen(mutation) {
  mutation.cardIds?.forEach((id) => {
    const saves = coverLookupUnacceptedSaveCards.get(id);
    saves?.delete(mutation);
    if (!saves?.size) coverLookupUnacceptedSaveCards.delete(id);
  });
}

function isCoverLookupSavePending(task) {
  return ['pending', 'running'].includes(String(task?.status || ''))
    && String(task?.job_kind || task?.job_contract?.job_kind || '') === 'save_remote_selection';
}

function isActiveCoverLookupSearchTask(task) {
  return ['pending', 'running'].includes(String(task?.status || ''))
    && !isCoverLookupSavePending(task);
}

function getCoverLookupStatusTone(task) {
  if (!task || typeof task !== 'object') {
    return 'neutral';
  }
  const status = String(task.status || '').trim();
  if (status === 'failed') {
    return 'error';
  }
  return 'neutral';
}

// Owner 2026-12-11: both artboxes open this one Cover Look Up, with one selection, save and stack. The artbox it was
// opened for (`artboxSlot`) only chooses whose saved covers it reads and where Save writes them: its store. The
// second artbox's store lives with the second artbox (album-additional-artbox.js).
const ALBUM_COVER_ARTBOX_STORE = Object.freeze({
  showsGalleryCover: true,
  takesPastedImages: true,
  otherArtboxLabel: 'In the second artbox',
  otherArtboxHint: 'Deselect cover in the second artbox first',
  seed: (album) => seedOrderedCoverSelectionFromAlbum(album),
  load: (album) => loadOrderedCoverSelectionForAlbum(album),
  activeLocalRef: () => getAlbumCoverActiveLocalRef(),
  hasManualChoice: (album) => album?.cover_selection_origin === 'user',
  appliedAutomatically: (album) => album?.cover_selection_origin === 'automatic',
  holdsInOtherArtbox: (item, kind) => typeof isCoverLookupItemInSecondArtbox === 'function'
    && isCoverLookupItemInSecondArtbox(item, kind),
  // The two below are judged only where the second artbox exists (album-additional-artbox.js).
  holdsAsOwnSavedCover: (album, item, kind) => isCoverLookupItemInSavedFirstArtbox(album, item, kind),
  // The album payload lists the saved covers without their files; only the saved selection's answer names them.
  ownSavedCoversKnown: (modal) => modal.savedCoverCardsPending !== true
    && (modal.album?.selected_covers_loaded === true || modal.orderedSelectionLoaded === true),
  otherArtboxPictures: (modal) => secondArtboxPictures(modal),
  save: () => saveAlbumCoverFromLookup(),
});

function coverLookupArtboxStore() {
  const slot = Number(state.coverLookup.modal.artboxSlot) || 0;
  return (typeof ADDITIONAL_ARTBOX_COVER_STORES === 'object' && ADDITIONAL_ARTBOX_COVER_STORES[slot])
    || ALBUM_COVER_ARTBOX_STORE;
}

function applyCoverLookupSelectionIntent(entry, options = {}) {
  const key = String(entry?.key || '').trim();
  if (!key || !entry?.reference || typeof entry.reference !== 'object') return false;
  const modal = state.coverLookup.modal;
  const current = Array.isArray(modal.orderedCoverSelections)
    ? modal.orderedCoverSelections : [];
  const index = current.findIndex((item) => String(item?.key || '') === key);

  // Long press, in either artbox (owner 2026-12-09, 2026-12-11). With one checkmark or none, the pressed cover becomes #1
  // and any other choice ends. With no number left, or only the pressed cover's, numbered mode ends and the pressed
  // cover is the one checkmark, chosen as a click chooses it (`chooseSingle`), so the single-cover marks and Save
  // follow it and never an earlier pick. Otherwise a long press changes nothing.
  if (options.held) {
    if (!modal.orderedSelectionMode) {
      modal.orderedCoverSelections = [{ key, reference: { ...entry.reference } }];
      modal.orderedSelectionMode = true;
      modal.noCoverChosen = false;
      modal.orderedCoverMutationId = '';
      syncCoverLookupSelectionUi();
      return true;
    }
    if (current.length > 1 || (current.length === 1 && index !== 0)) return false;
    modal.orderedSelectionMode = false;
    modal.noCoverChosen = false;
    modal.orderedCoverSelections = [];
    if (typeof options.chooseSingle === 'function') {
      options.chooseSingle();
    } else {
      modal.orderedCoverSelections = [{ key, reference: { ...entry.reference } }];
      modal.orderedCoverMutationId = '';
    }
    syncCoverLookupSelectionUi();
    return true;
  }

  // Owner 2026-11-16: no cover is a valid choice, so clicking the only ticked cover unticks it, whether a click
  // recorded it or it was ticked before any click (`untick`, see isUnrecordedTickedCoverLookupChoice).
  if (!modal.orderedSelectionMode) {
    modal.noCoverChosen = options.untick === true || (index === 0 && current.length === 1);
    modal.orderedCoverSelections = modal.noCoverChosen ? [] : [{ key, reference: { ...entry.reference } }];
    if (modal.noCoverChosen) {
      modal.pendingLocalRef = '';
      modal.selectedRemoteId = '';
    }
  } else if (index >= 0) {
    modal.orderedCoverSelections = current.filter((_item, itemIndex) => itemIndex !== index);
  } else {
    if (current.length >= 3) return false;
    modal.orderedCoverSelections = [...current, { key, reference: { ...entry.reference } }];
  }
  modal.orderedCoverMutationId = '';
  syncCoverLookupSelectionUi();
  return true;
}

// A cover shown as the one checkmark before any click recorded it: the album's current cover when Cover Look Up
// opens, whatever chose it (the app automatically included, owner 2026-12-09), or an online cover chosen for it.
// Read before a click changes the choice; mirrors the single-cover marks. A suggestion only is never ticked here.
function isUnrecordedTickedCoverLookupChoice(kind, id) {
  const modal = state.coverLookup.modal;
  if (!id || modal.orderedSelectionMode || isNoCoverLookupChoice()
      || (Array.isArray(modal.orderedCoverSelections) && modal.orderedCoverSelections.length)) return false;
  const selectedRemoteId = String(modal.selectedRemoteId || '');
  if (kind === 'remote') return selectedRemoteId === String(id);
  if (selectedRemoteId || String(modal.pendingPastedImageId || '')) return false;
  return coverLookupLocalPathMatches(String(modal.pendingLocalRef || '') || getCoverLookupActiveLocalRef(), id);
}

function coverLookupSelectionEntryForCard(card) {
  const key = String(card?.getAttribute?.('data-cover-selection-key') || '');
  if (!key) return null;
  const existing = (state.coverLookup.modal.orderedCoverSelections || [])
    .find((item) => String(item?.key || '') === key);
  if (existing) return existing;
  if (card.classList?.contains?.('is-active') && state.coverLookup.modal.currentCoverToken) {
    return {
      key,
      reference: {
        retain_current: true,
        expected_primary: String(state.coverLookup.modal.currentCoverToken),
      },
    };
  }
  const localRef = String(card.getAttribute?.('data-select-local-cover') || '');
  if (localRef) return { key, reference: { kind: 'local', candidate_cover_ref: localRef } };
  const candidateId = String(card.getAttribute?.('data-select-remote-cover') || '');
  const candidate = (state.coverLookup.modal.possibleMatches || [])
    .find((item) => String(item?.id || '') === candidateId);
  const generation = String(
    candidate?._coverLookupGeneration
    || candidate?.candidate_generation
    || state.coverLookup.modal.candidateGeneration
    || '',
  );
  return candidateId && generation ? {
    key,
    reference: { kind: 'remote', candidate_id: candidateId, candidate_generation: generation },
  } : null;
}

function consumeCoverLookupHeldSelectionClick(card) {
  const key = String(card?.getAttribute?.('data-cover-selection-key') || '');
  if (!key || key !== String(state.coverLookup.modal.suppressOrderedSelectionClickKey || '')) {
    return false;
  }
  state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
  return true;
}

function bindCoverLookupOrderedSelectionHold(overlay) {
  if (!overlay || typeof overlay.addEventListener !== 'function') return;
  if (!overlay.dataset) overlay.dataset = {};
  if (overlay.dataset.orderedSelectionHoldBound === '1') return;
  overlay.dataset.orderedSelectionHoldBound = '1';
  let gesture = null;
  const clear = () => {
    if (gesture?.timer) window.clearTimeout(gesture.timer);
    gesture = null;
  };
  // The timer shows the long press while the button is still down. Under a busy main thread it can run before a
  // quick release is handled, so the release decides from the two events' own timestamps: a shorter press is a click
  // and undoes what the timer did; a long one the starved timer missed is applied now.
  const hold = () => {
    if (!gesture || gesture.held) return;
    const { card } = gesture;
    const before = snapshotCoverLookupSelection();
    gesture.held = applyCoverLookupSelectionIntent(gesture.entry, {
      held: true,
      chooseSingle: () => chooseCoverLookupCard(card),
    });
    if (!gesture.held) return;
    gesture.undo = before;
    // The click its release makes would undo the long press.
    state.coverLookup.modal.suppressOrderedSelectionClickKey = gesture.entry.key;
  };
  const begin = (card, origin = {}) => {
    clear();
    const entry = coverLookupSelectionEntryForCard(card);
    if (!entry) return;
    gesture = {
      card,
      entry,
      pointerId: origin.pointerId,
      x: Number(origin.clientX || 0),
      y: Number(origin.clientY || 0),
      pressedAt: Number(origin.timeStamp),
      held: false,
      undo: null,
      timer: 0,
    };
    gesture.timer = window.setTimeout(hold, COVER_LOOKUP_ORDERED_HOLD_MS);
  };
  const finish = (event) => {
    const pressedFor = Number(event.timeStamp) - gesture.pressedAt;
    if (pressedFor >= COVER_LOOKUP_ORDERED_HOLD_MS) hold();
    else if (pressedFor >= 0 && gesture.held) {
      restoreCoverLookupSelection(gesture.undo);
      state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
      gesture.held = false;
    }
    const finished = gesture;
    clear();
    return finished;
  };
  overlay.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.isPrimary === false) return;
    // A long press swallows only the click its own release makes; that click may never have reached the card.
    state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
    const card = event.target?.closest?.('[data-cover-selection-key]');
    if (card && event.target?.closest?.('button, a, input, textarea, select')) return;
    if (card) begin(card, event);
    else clear();
  });
  overlay.addEventListener('pointermove', (event) => {
    if (!gesture || gesture.held || event.pointerId !== gesture.pointerId) return;
    if (Math.hypot(Number(event.clientX || 0) - gesture.x, Number(event.clientY || 0) - gesture.y)
        > COVER_LOOKUP_ORDERED_HOLD_MOVE_TOLERANCE_PX) {
      clear();
    }
  });
  overlay.addEventListener('pointerup', (event) => {
    if (gesture && event.pointerId === gesture.pointerId) finish(event);
  });
  overlay.addEventListener('pointercancel', clear);
  overlay.addEventListener('keydown', (event) => {
    if (event.repeat || !['Enter', ' ', 'Spacebar'].includes(event.key)) return;
    const card = event.target?.closest?.('[data-cover-selection-key]');
    if (card && event.target?.closest?.('button, a, input, textarea, select')) return;
    if (!card) return;
    event.preventDefault();
    begin(card, event);
  });
  overlay.addEventListener('keyup', (event) => {
    if (!gesture || !['Enter', ' ', 'Spacebar'].includes(event.key)) return;
    event.preventDefault();
    const finished = finish(event);
    // A key makes no click of its own: a long press has nothing to swallow, a short one clicks.
    if (finished.held) state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
    else finished.card.click?.();
  });
}

// What a long press may change, restored when its release proves it was a click.
const COVER_LOOKUP_SELECTION_FIELDS = [
  'orderedCoverSelections', 'orderedSelectionMode', 'orderedCoverMutationId', 'noCoverChosen',
  'pendingLocalRef', 'pendingPastedImageId', 'selectedRemoteId', 'activeLocalSelectionRef',
  'fallbackLocalSelectionPending', 'remoteSelectionOverrideGeneration',
  'remoteSelectionOverrideCandidateId', 'remoteSelectionOverrideUrl',
];

function snapshotCoverLookupSelection() {
  const modal = state.coverLookup.modal;
  return Object.fromEntries(COVER_LOOKUP_SELECTION_FIELDS.map((field) => [field, modal[field]]));
}

function restoreCoverLookupSelection(snapshot) {
  Object.assign(state.coverLookup.modal, snapshot);
  syncCoverLookupSelectionUi();
}

// The card's single choice, as clicking it makes it, except that a long press never unticks the pressed cover.
function chooseCoverLookupCard(card) {
  const localRef = String(card?.getAttribute?.('data-select-local-cover') || '');
  if (localRef) return selectLocalCoverFromLookup(localRef, { chooseOnly: true });
  const candidateId = String(card?.getAttribute?.('data-select-remote-cover') || '');
  if (candidateId) return selectRemoteCoverFromLookup(candidateId, { chooseOnly: true });
  const imageId = String(card?.getAttribute?.('data-select-pasted-cover') || '');
  if (imageId) return selectPastedCoverFromLookup(imageId);
  return undefined;
}

function orderedCoverSelectionEntry(reference) {
  const selectionId = String(reference?.selection_id || '').trim();
  if (!selectionId) return null;
  const kind = String(reference?.kind || '').trim();
  const key = kind === 'local' && reference?.candidate_cover_ref
    ? `local:${reference.candidate_cover_ref}`
    : kind === 'remote' && reference?.candidate_id
      ? `remote:${reference.candidate_id}`
      : kind === 'remote' && reference?.url
        ? `remote-url:${normalizeCoverLookupCandidateUrl(reference.url)}`
      : `saved:${selectionId}`;
  return { key, reference: { selection_id: selectionId } };
}

// A changed ordered selection can be saved, including an empty one: the explicit "no cover" choice, which
// exists only once the album's saved selection has loaded (owner 2026-11-16).
function hasChangedOrderedCoverSelection(selections) {
  const modal = state.coverLookup.modal;
  if (!selections.length && modal.orderedSelectionLoaded !== true) return false;
  return orderedCoverSelectionSignature(selections) !== String(modal.orderedCoverBaseline || '[]');
}

function orderedCoverSelectionSignature(selections) {
  return JSON.stringify((Array.isArray(selections) ? selections : []).map((item) => item.reference));
}

function orderedCoverAlbumId(album) {
  const albumId = Number(album?.selected_covers_album_id || album?.album_id || 0);
  return Number.isInteger(albumId) && albumId > 0 ? albumId : 0;
}

// The fields a cover save changes on an album: its cover and its cover selection, never its identity or tracks.
// The saved album's cover fields, with the art quality the server measured on the saved art: the replaced
// cover's flag would bring its poor-art alert back over the new cover (FTC-COVERS-032).
function savedAlbumCoverFields(savedAlbum) {
  return Object.fromEntries(Object.entries(savedAlbum || {}).filter(([field]) => field === 'poor_art_quality'
    || ['cover_', 'remote_cover_', 'local_cover_', 'selected_cover'].some((prefix) => field.startsWith(prefix))));
}

// The albums' covers as the server has them now, by album key, on every copy the page holds, mounted or not; what
// already shows its cover is not drawn again.
function showSavedAlbumCovers(savedAlbums) {
  const savedFieldsByKey = new Map([...savedAlbums].map(([key, album]) => [key, savedAlbumCoverFields(album)]));
  const openAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
  const changedAlbums = new Map();
  listHeldAlbums().forEach((album) => {
    const albumKey = getAlbumRequestKey(album);
    const savedFields = savedFieldsByKey.get(albumKey);
    if (!savedFields) return;
    // A field the server no longer sends belongs to the replaced cover.
    const fields = { ...Object.fromEntries(Object.keys(savedAlbumCoverFields(album)).map((field) => [field, null])), ...savedFields };
    if (Object.keys(fields).every((field) => (
      JSON.stringify(album[field] ?? null) === JSON.stringify(fields[field] ?? null)
    ))) return;
    Object.assign(album, fields);
    changedAlbums.set(albumKey, album);
  });
  if (!changedAlbums.size) return;
  preserveDocumentScrollPosition(() => {
    changedAlbums.forEach((album) => refreshRenderedAlbumCoverOnly(album));
    if (openAlbum && changedAlbums.has(getAlbumRequestKey(openAlbum)) && getTrackModalElements().overlay?.hidden === false
      && !albumDetailsShowsCovers(document.getElementById('track-modal-cover'), openAlbum)) {
      renderTrackModalRelease(openAlbum);
    }
  });
}

function applyOrderedCoverSlotsToAlbum(album, slots, revision, loaded = true, savedCover = null) {
  if (!album) return;
  const albumId = orderedCoverAlbumId(album);
  const aliases = [album, ...(state.modalReleases || [])].filter((candidate, index, items) => (
    candidate && items.indexOf(candidate) === index && (
      candidate === album
      || (albumId && orderedCoverAlbumId(candidate) === albumId)
      || (album?.key && candidate?.key === album.key)
    )
  ));
  // A save's server album names the album's cover now: the old one is no longer in use anywhere (FTC-COVERS-063).
  const coverFields = savedAlbumCoverFields(savedCover);
  // Any other copy of the album still holding an older selection shows this one (owner 2026-12-07).
  if (albumId && revision !== undefined) rememberConfirmedAlbumCoverSelection(albumId, revision, slots);
  aliases.forEach((candidate) => {
    Object.assign(candidate, coverFields);
    candidate.selected_covers = slots.map((slot) => ({ ...slot }));
    candidate.selected_covers_loaded = loaded;
    if (albumId) candidate.selected_covers_album_id = albumId;
    if (revision !== undefined) candidate.selected_covers_revision = Math.max(0, Number(revision) || 0);
  });
  const current = state.modalReleases?.[state.modalReleaseIndex] || null;
  // Every opening of Cover Look Up reads the saved covers again. The same answer draws nothing: a redraw replaced the
  // cover's buttons and the track list under the pointer, and a press on Cover Look Up then waited for the new
  // button (FTC-COVERS-019P, run 50936223650: 379 ms).
  const alreadyShown = !savedCover && typeof albumDetailsShowsCovers === 'function'
    && albumDetailsShowsCovers(document.getElementById('track-modal-cover'), current);
  if (current && aliases.includes(current) && !alreadyShown && typeof renderTrackModalRelease === 'function') {
    renderTrackModalRelease(current);
  }
}

// Only a stack of two or three covers is shown and saved as the ordered selection. One saved cover is the
// album's cover, which the gallery marks by the card it came from, and saves through the single-cover save,
// exactly as on main (owner, 2026-12-05): reopening never moves the tick to another card.
function shownSavedCoverSelections(selections) {
  return selections.length > 1 ? selections : [];
}

function seedOrderedCoverSelectionFromAlbum(album) {
  if (album?.selected_covers_loaded !== true || !Array.isArray(album.selected_covers)) return false;
  const savedSelections = album.selected_covers.map(orderedCoverSelectionEntry).filter(Boolean);
  const selections = shownSavedCoverSelections(savedSelections);
  state.coverLookup.modal.savedCoverStackSize = savedSelections.length;
  state.coverLookup.modal.orderedCoverSelections = selections;
  state.coverLookup.modal.orderedSelectionMode = selections.length > 1;
  state.coverLookup.modal.orderedCoversRevision = Math.max(0, Number(album.selected_covers_revision || 0) || 0);
  state.coverLookup.modal.orderedCoverBaseline = orderedCoverSelectionSignature(selections);
  state.coverLookup.modal.orderedSelectionLoaded = true;
  return true;
}

async function loadOrderedCoverSelectionForAlbum(album, { asSelection = true } = {}) {
  const albumId = orderedCoverAlbumId(album);
  if (!albumId) return false;
  // The album payload lists its saved covers by selection only (ordered_cover_presentation.py): which card each one
  // is stays unknown until this read names them, and a kept choice is never judged before then (owner 2026-12-09).
  state.coverLookup.modal.savedCoverCardsPending = true;
  try {
    const response = await fetch(`/albums/${albumId}/selected-covers`);
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Cover selection is unavailable.');
    if (state.coverLookup.modal.album && state.coverLookup.modal.album !== album) return false;
    const savedSelections = (Array.isArray(data.selected_covers) ? data.selected_covers : [])
      .map(orderedCoverSelectionEntry)
      .filter(Boolean);
    const selections = shownSavedCoverSelections(savedSelections);
    // A choice made while this read was in flight is the user's and stays.
    const userChose = orderedCoverSelectionSignature(state.coverLookup.modal.orderedCoverSelections)
      !== String(state.coverLookup.modal.orderedCoverBaseline || '[]');
    const revision = Math.max(0, Number(data.selected_covers_revision || 0) || 0);
    if (asSelection) {
      state.coverLookup.modal.savedCoverStackSize = savedSelections.length;
      if (!userChose) {
        state.coverLookup.modal.orderedCoverSelections = selections;
        state.coverLookup.modal.orderedSelectionMode = selections.length > 1;
      }
      state.coverLookup.modal.orderedCoversRevision = revision;
      state.coverLookup.modal.currentCoverToken = String(data.current_cover_token || '');
      state.coverLookup.modal.orderedCoverMutationId = '';
      state.coverLookup.modal.orderedCoverBaseline = orderedCoverSelectionSignature(selections);
      state.coverLookup.modal.orderedSelectionLoaded = true;
    }
    const libraryId = Number(album.selected_covers_library_id || 0);
    const slots = (Array.isArray(data.selected_covers) ? data.selected_covers : []).map((item) => ({
      ...item,
      ...(libraryId > 0 && item?.selection_id && !item?.image_url ? {
        image_url: selectedCoverImageUrl(libraryId, albumId, item.selection_id),
      } : {}),
    }));
    state.coverLookup.modal.savedCoverCardsPending = false;
    applyOrderedCoverSlotsToAlbum(album, slots, revision);
    // Each card is built again with its saved covers known, so a shared saved choice keeps its number.
    renderCoverLookupModal();
    return true;
  } catch (error) {
    console.warn('[AlbumHaven][CoverLookup] Failed to load ordered cover selection.', error);
    // Choices save only through the album's cover selection, so say why Save stays unavailable.
    if (state.coverLookup.modal.album === album) {
      state.coverLookup.modal.statusText = 'This album’s cover choice could not be loaded. Reopen to try again.';
      state.coverLookup.modal.statusTone = 'error';
      if (typeof renderCoverLookupModal === 'function') renderCoverLookupModal();
    }
    return false;
  }
}

function selectedCoverImageUrl(libraryId, albumId, selectionId) {
  return `/cover?${new URLSearchParams({
    library_id: String(libraryId),
    album_id: String(albumId),
    selection_id: String(selectionId),
  })}`;
}

async function saveOrderedCoverSelection() {
  const modal = state.coverLookup.modal;
  const album = modal.album;
  const albumId = orderedCoverAlbumId(album);
  const selections = Array.isArray(modal.orderedCoverSelections)
    ? modal.orderedCoverSelections : [];
  if (!albumId || modal.saving || !(hasChangedOrderedCoverSelection(selections) || clearsSavedCovers())) return false;
  const mutationId = String(modal.orderedCoverMutationId || crypto.randomUUID());
  // The lookup that published the chosen online cover, else the one Cover Look Up was opened from.
  const lookupTaskId = String(modal.remoteSelectionOverrideGeneration || modal.taskId || '').trim();
  // Closing or reopening Cover Look Up starts a new session: this save then updates the album only.
  const session = coverLookupModalSession;
  // A refresh may replace modal.album with a newer copy of the same album; only the session says whose modal it is.
  const ownsModal = () => session === coverLookupModalSession;
  modal.orderedCoverMutationId = mutationId;
  modal.saving = true;
  // The album keeps its saved covers until the server confirms this choice: a cover that is still
  // downloading or saving never shows as the album's selection, even after Cover Look Up reopens.
  syncCoverLookupSaveButton();
  const deadline = typeof AbortController === 'function' ? new AbortController() : null;
  const deadlineTimer = deadline ? setTimeout(() => deadline.abort(), ORDERED_COVER_SAVE_DEADLINE_MS) : null;
  try {
    const response = await fetch(`/albums/${albumId}/selected-covers`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      ...(deadline ? { signal: deadline.signal } : {}),
      body: JSON.stringify({
        expected_revision: Math.max(0, Number(modal.orderedCoversRevision || 0) || 0),
        mutation_id: mutationId,
        references: selections.map((item) => ({ ...item.reference })),
        // The lookup notification this choice answers; the server marks it Art chosen.
        ...(lookupTaskId ? { lookup_task_id: lookupTaskId } : {}),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Failed to save cover selection.');
    window.AlbumHavenAppCopy?.forgetCovers([data.selected_cover_ref]);
    const libraryId = Number(album.selected_covers_library_id || 0);
    const saved = (Array.isArray(data.selected_covers) ? data.selected_covers : []).map((item) => ({
      ...item,
      ...(libraryId > 0 ? {
        image_url: selectedCoverImageUrl(libraryId, albumId, item.selection_id),
      } : {}),
    }));
    const shownAlbum = ownsModal() ? modal.album : album;
    try {
      // The artboxes show the pictures the chosen cards already decoded, from the render the saved slots start
      // below (owner 2026-12-09).
      if (ownsModal()) {
        decodedCoverLookupCardPictures(selections).forEach((picture, index) => {
          if (picture && saved[index]) saved[index].preview_url = picture;
        });
      }
      rememberSavedOrderedFrontCover(shownAlbum, saved);
    } catch (error) {
      // The save is confirmed; the artboxes then load the saved previews.
      console.warn('[AlbumHaven][CoverLookup] Saved cover pictures could not be shown at once.', error);
    }
    // Like the single-cover save, the album takes its saved cover from the server's updated album.
    const updatedAlbums = Array.isArray(data.updated_albums) && data.updated_albums.length
      ? data.updated_albums : [data.updated_album].filter(Boolean);
    const savedCover = findCoverLookupAlbumReplacement(album, updatedAlbums) || updatedAlbums[0] || null;
    for (const savedAlbum of new Set([album, shownAlbum])) {
      applyOrderedCoverSlotsToAlbum(savedAlbum, saved, data.selected_covers_revision, true, savedCover);
      savedAlbum.selected_covers_album_id = albumId;
    }
    try {
      showSavedOrderedCoverEverywhere(shownAlbum, saved);
    } catch (error) {
      // The save is confirmed; a view that could not refresh catches up on its next render.
      console.warn('[AlbumHaven][CoverLookup] Saved cover could not refresh every view.', error);
    }
    // The server answered the lookup notification this choice came from.
    const answeredTaskId = String(data.lookup_task?.id || '').trim();
    if (answeredTaskId) {
      markCoverLookupTaskActionTaken(answeredTaskId, album, { persist: false });
      renderCoverLookupDrawer({ taskIds: [answeredTaskId] });
    }
    if (!ownsModal()) return true;
    modal.orderedCoversRevision = album.selected_covers_revision;
    modal.orderedCoverSelections = selections.map((entry, index) => ({
      key: entry.key,
      reference: { selection_id: String(saved[index]?.selection_id || '') },
    }));
    modal.orderedCoverBaseline = orderedCoverSelectionSignature(modal.orderedCoverSelections);
    modal.orderedCoverMutationId = '';
    closeCoverLookupModal();
    return true;
  } catch (error) {
    console.error('[AlbumHaven][CoverLookup] Failed to save ordered cover selection.', error);
    const message = deadline?.signal.aborted
      ? ORDERED_COVER_SAVE_DEADLINE_MESSAGE
      : (error.message || 'Failed to save cover selection.');
    if (typeof showToast === 'function') showToast(message, 'error', 6000);
    if (ownsModal()) {
      modal.statusText = message;
      modal.statusTone = 'error';
      if (typeof renderCoverLookupModal === 'function') renderCoverLookupModal();
    }
    return false;
  } finally {
    if (deadlineTimer !== null) clearTimeout(deadlineTimer);
    if (ownsModal()) {
      modal.saving = false;
      syncCoverLookupSaveButton();
    }
  }
}

// Longer than every server bound on a save (downloads, lock waits), so a slow but working save
// still finishes; past it the dialog stops "Saving" and says what to do.
const ORDERED_COVER_SAVE_DEADLINE_MS = 60000;
const ORDERED_COVER_SAVE_DEADLINE_MESSAGE = 'Saving the cover took too long and was stopped. '
  + 'Reopen Cover Look Up to see whether it was saved, then save again if needed.';

// The picture each chosen card shows, decoded, in selection order; '' for a card whose picture has not decoded, or
// that shows a cache blob, which may be released.
function decodedCoverLookupCardPictures(selections) {
  const modal = typeof document !== 'undefined' ? document.getElementById('cover-lookup-modal') : null;
  if (!modal?.querySelectorAll) return [];
  const cards = new Map([...modal.querySelectorAll('[data-cover-selection-key]')]
    .map((card) => [String(card.getAttribute('data-cover-selection-key') || ''), card]));
  return selections.map((entry) => {
    const image = cards.get(String(entry?.key || ''))?.querySelector('.cover-lookup-art-preview-image');
    const src = image?.complete && image.naturalWidth > 0 ? String(image.currentSrc || '') : '';
    return /^https?:/.test(src) ? src : '';
  });
}

function savedOrderedCoverSignature(album) {
  return getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
}

// The display-size preview the stack's rear covers and the gallery use (owner 2026-12-07): the full original,
// maybe a large scan, left the artbox loading long after the save. Right after the save it is the picture the
// lookup card already decoded (owner 2026-12-09).
function rememberSavedOrderedFrontCover(album, saved) {
  const primarySrc = saved.length ? albumDetailsCoverPreviewUrl(resolveAlbumDetailsCoverSlots({
    selected_covers_loaded: true, selected_covers: saved.slice(0, 1),
  })[0]) : '';
  if (primarySrc) state.coverLookup.optimisticAlbumCovers[savedOrderedCoverSignature(album)] = { src: primarySrc, coverRef: '' };
  // The gallery card shows the card's decoded picture by its address, as after a single-cover save: fetching it
  // again through the cover cache drew a shown picture anew (FTC-COVERS-067).
  if (saved[0]?.preview_url && typeof galleryCoverPreviewCache !== 'undefined') {
    galleryCoverPreviewCache.showDecodedAddress(primarySrc);
  }
}

// After a confirmed save, the gallery card, Album Details and every other view of the album show
// the saved primary cover at once. Saved-cover URLs are never cached, so they show the committed file.
function showSavedOrderedCoverEverywhere(album, saved) {
  if (typeof refreshCoverLookupAlbumArtwork !== 'function') return;
  const signature = savedOrderedCoverSignature(album);
  if (!saved.length) {
    // The explicit "no cover" choice: the album shows no artwork at once, not after a reload.
    delete state.coverLookup.optimisticAlbumCovers[signature];
    refreshCoverLookupAlbumArtwork(album, [{
      ...album, cover_ref: null, cover_preview_url: null, cover_path: null, cover_revision: null,
      remote_cover_url: null, remote_cover_thumbnail_url: null,
    }], { orderedSelection: true });
    return;
  }
  if (typeof invalidateCoverLookupGalleryCache === 'function') invalidateCoverLookupGalleryCache(album);
  // A cover.jpg rewritten by this save must not be served from a cached URL anywhere else either.
  if (typeof markAlbumCoverRefsFresh === 'function') markAlbumCoverRefsFresh([album]);
  refreshCoverLookupAlbumArtwork(album, [{ ...album, cover_preview_url: null }], { orderedSelection: true });
}

// A numbered stack of two or three covers is marked by the ordered selection.
function usesNumberedCoverLookupSelection() {
  return Boolean(state.coverLookup.modal.orderedSelectionMode);
}

// The only ticked cover was clicked again: the explicit "no cover" choice, so no card reads Selected.
function isNoCoverLookupChoice() {
  const modal = state.coverLookup.modal;
  return Boolean(modal.noCoverChosen)
    && !(Array.isArray(modal.orderedCoverSelections) && modal.orderedCoverSelections.length);
}

// "No cover" for an artbox that has saved covers empties it on Save.
function clearsSavedCovers() {
  return isNoCoverLookupChoice() && Number(state.coverLookup.modal.savedCoverStackSize || 0) > 0;
}

function syncCoverLookupSelectionUi() {
  const modal = document.getElementById('cover-lookup-modal');
  if (!modal || modal.hidden) return;
  const orderedSelections = Array.isArray(state.coverLookup.modal.orderedCoverSelections)
    ? state.coverLookup.modal.orderedCoverSelections : [];
  // Only a numbered stack marks cards by the ordered selection. One cover is marked exactly as on main, by the
  // pending local, remote or pasted choice.
  if (usesNumberedCoverLookupSelection()) {
    const limitReached = orderedSelections.length >= 3;
    modal.querySelectorAll('[data-cover-selection-key]').forEach((card) => {
      const key = String(card.getAttribute('data-cover-selection-key') || '');
      const index = orderedSelections.findIndex((item) => String(item?.key || '') === key);
      const selected = index >= 0;
      card.classList.toggle('is-active', selected);
      card.classList.toggle('is-selection-limited', limitReached && !selected);
      card.setAttribute('aria-pressed', selected ? 'true' : 'false');
      if (limitReached && !selected) {
        card.setAttribute('aria-disabled', 'true');
        card.setAttribute('tabindex', '-1');
      } else {
        card.removeAttribute('aria-disabled');
        card.setAttribute('tabindex', '0');
      }
      let check = card.querySelector('.cover-lookup-art-check');
      if (selected && !check) {
        check = document.createElement('span');
        check.className = 'cover-lookup-art-check';
        card.querySelector('.cover-lookup-art-preview')?.appendChild(check);
      }
      if (selected) check.innerHTML = String(index + 1);
      else check?.remove();
      const actionLabel = card.querySelector('.cover-lookup-art-action-label');
      if (actionLabel) {
        actionLabel.textContent = selected ? `Selected ${index + 1}` : 'Select';
      }
    });
    markCoverLookupArtboxPictures(modal);
    syncCoverLookupSaveButton();
    return;
  }
  const selectedRemoteId = String(state.coverLookup.modal.selectedRemoteId || '');
  const pendingLocalRef = String(state.coverLookup.modal.pendingLocalRef || '');
  const pendingPastedImageId = String(state.coverLookup.modal.pendingPastedImageId || '');
  const noCoverChosen = isNoCoverLookupChoice();
  modal.querySelectorAll('[data-select-local-cover]').forEach((card) => {
    const localPath = String(card.getAttribute('data-select-local-cover') || '');
    const shouldBeActive = !noCoverChosen && !selectedRemoteId && !pendingPastedImageId && (
      pendingLocalRef
        ? localPath === pendingLocalRef
        : card.hasAttribute('data-cover-lookup-local-active')
    );
    card.classList.toggle('is-active', shouldBeActive);
    card.classList.toggle('is-suggested', isSuggestedCoverLookupCard('local', localPath));
    if (shouldBeActive) {
      card.setAttribute('data-cover-lookup-local-active', '1');
    } else {
      card.removeAttribute('data-cover-lookup-local-active');
    }
    let check = card.querySelector('.cover-lookup-art-check');
    if (shouldBeActive && !check) {
      check = document.createElement('span');
      check.className = 'cover-lookup-art-check';
      card.querySelector('.cover-lookup-art-preview')?.appendChild(check);
    }
    // A cover that leaves numbered mode still selected trades its number for the checkmark.
    if (shouldBeActive) check.innerHTML = '&#10003;';
    else check?.remove();
    const actionLabel = card.querySelector('.cover-lookup-art-action-label');
    if (actionLabel) {
      actionLabel.textContent = shouldBeActive ? 'Selected' : 'Select';
    }
  });
  modal.querySelectorAll('[data-select-remote-cover]').forEach((card) => {
    const cardId = String(card.getAttribute('data-select-remote-cover') || '');
    const isActive = cardId === selectedRemoteId;
    const suggestedRemoteId = String(state.coverLookup.modal.suggestedRemoteId || '');
    const isSuggested = Boolean(suggestedRemoteId)
      && String(card.getAttribute('data-select-remote-cover') || '') === suggestedRemoteId;
    card.classList.toggle('is-active', isActive);
    card.classList.toggle('is-suggested', isSuggested);
    let check = card.querySelector('.cover-lookup-art-check');
    if (isActive && !check) {
      check = document.createElement('span');
      check.className = 'cover-lookup-art-check';
      card.querySelector('.cover-lookup-art-preview')?.appendChild(check);
    }
    if (isActive) check.innerHTML = '&#10003;';
    else check?.remove();
    const actionLabel = card.querySelector('.cover-lookup-art-action-label');
    if (actionLabel) {
      actionLabel.textContent = isActive ? 'Selected' : 'Select';
    }
  });
  modal.querySelectorAll('[data-cover-lookup-saved-remote]').forEach((card) => {
    const isActive = !noCoverChosen && !selectedRemoteId
      && !pendingLocalRef
      && !pendingPastedImageId
      && !String(state.coverLookup.modal.activeLocalSelectionRef || '');
    card.classList.toggle('is-active', isActive);
    let check = card.querySelector('.cover-lookup-art-check');
    if (isActive && !check) {
      check = document.createElement('span');
      check.className = 'cover-lookup-art-check';
      check.innerHTML = '&#10003;';
      card.querySelector('.cover-lookup-art-preview')?.appendChild(check);
    } else if (!isActive && check) {
      check.remove();
    }
    const actionLabel = card.querySelector('.cover-lookup-art-action-label');
    if (actionLabel) {
      actionLabel.textContent = isActive ? 'Selected' : 'Linked remote cover';
    }
  });
  modal.querySelectorAll('[data-select-pasted-cover]').forEach((card) => {
    const imageId = String(card.getAttribute('data-select-pasted-cover') || '');
    const isActive = imageId === pendingPastedImageId;
    card.classList.toggle('is-active', isActive);
    card.classList.toggle('is-suggested', isSuggestedCoverLookupCard('pasted', imageId));
    let check = card.querySelector('.cover-lookup-art-check');
    if (isActive && !check) {
      check = document.createElement('span');
      check.className = 'cover-lookup-art-check';
      check.innerHTML = '&#10003;';
      card.querySelector('.cover-lookup-art-preview')?.appendChild(check);
    }
    if (!isActive && check) check.remove();
    const actionLabel = card.querySelector('.cover-lookup-art-action-label');
    if (actionLabel) actionLabel.textContent = isActive ? 'Selected' : 'Select';
  });
  markCoverLookupArtboxPictures(modal);
  syncCoverLookupSaveButton();
}

// Owner 2026-12-08: a picture the user unselects stops being kept in both artboxes, so each selection change
// judges the cards again (album-additional-artbox.js).
function markCoverLookupArtboxPictures(root) {
  if (typeof markOtherArtboxDuplicatePictures === 'function') markOtherArtboxDuplicatePictures(root);
}

function refreshCoverLookupAlbumArtwork(originalAlbum, updatedAlbums, options = {}) {
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  if (!candidates.length) return;
  const updatedAlbum = getUpdatedAlbumForTrackPaths(candidates, getAlbumTrackPaths(originalAlbum))
    || getUpdatedAlbumForTrackPaths(candidates, getAlbumTrackPaths(state.coverLookup.modal.album))
    || candidates[0];
  if (!updatedAlbum) return;
  // Only an ordered save answers with its confirmed selection; any other cover change ends it.
  if (options.orderedSelection !== true && typeof forgetConfirmedAlbumCoverSelection === 'function') {
    forgetConfirmedAlbumCoverSelection(orderedCoverAlbumId(originalAlbum || updatedAlbum));
  }
  state.ui = state.ui || {};
  state.ui.albumCoverMutationRevision = Number(state.ui.albumCoverMutationRevision || 0) + 1;
  // A prefetched Album Details copy would reopen with the old cover. Dropping it first hands its gallery
  // aliases back to the card objects that the patch below updates.
  if (typeof invalidateHydratedTrackModalAlbumDetails === 'function') {
    invalidateHydratedTrackModalAlbumDetails([originalAlbum, updatedAlbum]);
  }
  const applyRefresh = () => {
    patchVisibleAlbumsByTrackPath(candidates);
    refreshRenderedAlbumCoverOnly(updatedAlbum, { savedPictureShown: options.savedPictureShown === true });
    if (options.updateTrackModal !== false) {
      updateTrackModalIfStillShowingAlbum(originalAlbum || updatedAlbum, [updatedAlbum], {
        coverFields: savedAlbumCoverFields(updatedAlbum),
      });
    }
  };
  if (typeof preserveDocumentScrollPosition === 'function') {
    preserveDocumentScrollPosition(applyRefresh);
  } else {
    applyRefresh();
  }
}

function markTrackModalCoverTransitionPending(album, optimisticSrc = '') {
  if (typeof document === 'undefined') return false;
  const trackModal = document.getElementById('track-modal');
  if (!trackModal || trackModal.hidden) return false;
  const currentAlbum = state.modalReleases?.[state.modalReleaseIndex] || null;
  const expectedPaths = new Set(getAlbumTrackPaths(album));
  const showsExpectedAlbum = Array.from(getAlbumTrackPaths(currentAlbum))
    .some((trackPath) => expectedPaths.has(trackPath));
  if (!showsExpectedAlbum) return false;
  const visual = document.querySelector('#track-modal-cover .track-modal-cover-visual');
  const image = visual?.querySelector?.('img');
  if (!visual || !image) return false;
  // UI-2 (owner, 11-10): Album Details shows the chosen picture at once, like the gallery, instead of an empty
  // box until the save finishes; the lookup already loaded this preview.
  if (optimisticSrc) {
    // The image names the picture it now shows, not the replaced cover (FTC-COVERS-063).
    image.setAttribute?.('data-production-cover-src', optimisticSrc);
    image.src = optimisticSrc;
    // The poor-art alert was the replaced cover's; the saved album's render adds it back if the new one is poor
    // (FTC-COVERS-032).
    trackModal.querySelectorAll?.('.album-details-art-quality-alert').forEach((alert) => alert.remove());
    return true;
  }
  visual.classList?.add('is-loading');
  visual.setAttribute?.('aria-busy', 'true');
  return true;
}

function findCoverLookupAlbumReplacement(album, candidates) {
  const trackSignature = buildTrackPathSignature(album);
  if (trackSignature) {
    return candidates.find((candidate) => buildTrackPathSignature(candidate) === trackSignature) || null;
  }
  const identityFields = ['album_id', 'id', 'key', 'album_ref', 'request_key', 'identity_key'];
  return candidates.find((candidate) => {
    const sharedFields = identityFields.filter((field) => (
      String(album?.[field] ?? '').trim() && String(candidate?.[field] ?? '').trim()
    ));
    return sharedFields.length > 0 && sharedFields.every((field) => (
      String(candidate[field]).trim() === String(album[field]).trim()
    ));
  }) || null;
}

// A saved album comes back with its tags alone, its year as display_year too: the corrected names shown here stay.
function withShownCoverLookupNames(album, replacement) {
  const shown = ['display_title', 'display_artist', 'display_year', 'artist_corrected'].filter((field) => album[field]);
  if (!shown.length) return replacement;
  return { ...replacement, ...Object.fromEntries(shown.map((field) => [field, album[field]])) };
}

function syncCoverLookupAlbumReferences(updatedAlbums) {
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  if (!candidates.length) return;
  const modalAlbum = state.coverLookup.modal.album;
  if (modalAlbum) {
    const found = findCoverLookupAlbumReplacement(modalAlbum, candidates);
    if (found) {
      const replacement = withShownCoverLookupNames(modalAlbum, found);
      // Such an album comes without the ids its cover selection is saved under; its covers may have changed.
      for (const field of ['selected_covers_album_id', 'selected_covers_library_id']) replacement[field] ??= modalAlbum[field];
      // UI-5 (owner): a chosen split release keeps its identity through task updates.
      state.coverLookup.modal.album = modalAlbum.identity_resolution === 'album_split_choice'
        ? { ...replacement, identity_resolution: 'album_split_choice' } : replacement;
    }
  }
  const taskIds = [];
  state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => {
    const taskAlbum = task && typeof task === 'object' ? task.album_payload : null;
    if (!taskAlbum) return task;
    const found = findCoverLookupAlbumReplacement(taskAlbum, candidates);
    if (!found) return task;
    const replacement = withShownCoverLookupNames(taskAlbum, found);
    const signature = (typeof getAlbumPathSignature === 'function' ? getAlbumPathSignature(replacement) : '')
      || `${replacement?.key || ''}::${replacement?.name || ''}::${replacement?.album_artist || ''}`;
    const optimisticCover = state.coverLookup.optimisticAlbumCovers?.[signature]?.src;
    const coverUrl = typeof buildAlbumDisplayCoverUrl === 'function'
      ? String(buildAlbumDisplayCoverUrl(replacement) || '').trim() : '';
    taskIds.push(String(task.id || ''));
    return {
      ...task,
      album_payload: replacement,
      current_cover_preview_url: coverUrl,
      current_user_cover_preview_url: optimisticCover || replacement.cover_selection_origin === 'user'
        ? coverUrl : '',
    };
  });
  persistCoverLookupNotificationTasks(state.coverLookup.tasks || []);
  if (taskIds.length) renderCoverLookupDrawer({ taskIds, preserveInteraction: false });
}

function clearOptimisticAlbumCovers(updatedAlbums) {
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  candidates.forEach((album) => {
    const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
    if (signature && state.coverLookup.optimisticAlbumCovers[signature]) {
      delete state.coverLookup.optimisticAlbumCovers[signature];
    }
  });
}

function applyOptimisticLocalCoverSelection(album, sourceRef, listedCovers = state.coverLookup.modal.localCovers) {
  if (!album) return;
  const normalizedSourceRef = String(sourceRef || '').trim();
  if (!normalizedSourceRef) return;
  const selectedCandidate = (listedCovers || []).find((candidate) => (
    String(candidate?.candidate_cover_ref || '').trim() === normalizedSourceRef
  ));
  const signature = getAlbumPathSignature(album)
    || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
  if (!signature) return;
  // The chosen card's own address (its content hash when known, as buildCoverLookupCard names it), so the
  // already-open Album Details shows the picture the card already decoded instead of fetching it again. A
  // non-square image is chosen from the other-art section, which the cover listing does not hold.
  const shownCard = selectedCandidate || (state.coverLookup.modal.otherArt || []).find((candidate) => (
    String(candidate?.candidate_cover_ref || '').trim() === normalizedSourceRef
  ));
  const src = buildCoverUrl(normalizedSourceRef, {
    size: 480,
    revision: localCardImageRevision(shownCard),
    preferRevision: true,
  });
  // A listed card keeps the picture address it already showed (its file does not change), so the reopened
  // lookup paints its loaded image at once; only a card the listing never had borrows the cover's address.
  cacheOptimisticLocalCoverGallery(album, selectedCandidate
    ? { ...selectedCandidate, candidate_cover_ref: normalizedSourceRef }
    : { candidate_cover_ref: normalizedSourceRef, preview_url: src });
  state.coverLookup.optimisticAlbumCovers[signature] = { src, coverRef: normalizedSourceRef };
  if (shownCard && typeof galleryCoverPreviewCache !== 'undefined') galleryCoverPreviewCache.showDecodedAddress(src);
  return src;
}

function preloadCoverLookupAlbumImage(album) {
  const coverRef = String(album?.cover_ref || '').trim();
  if (!coverRef || typeof Image !== 'function') return Promise.resolve(false);
  const source = buildCoverUrl(coverRef, {
    size: 480,
    revision: String(album?.cover_revision || '').trim(),
  });
  if (!source) return Promise.resolve(false);
  return new Promise((resolve) => {
    const image = new Image();
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      image.onload = null;
      image.onerror = null;
      resolve(result);
    };
    image.onerror = () => finish(false);
    image.onload = () => {
      const decodeResult = typeof image.decode === 'function'
        ? image.decode()
        : Promise.resolve();
      Promise.resolve(decodeResult).then(
        () => finish(true),
        () => finish(false),
      );
    };
    image.src = source;
  });
}

function preloadCoverLookupAlbumImageWithTimeout(album) {
  const preload = Promise.resolve().then(() => preloadCoverLookupAlbumImage(album));
  if (typeof setTimeout !== 'function') return preload.catch(() => false);
  return new Promise((resolve) => {
    let settled = false;
    let timeoutId = null;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      if (timeoutId !== null && typeof clearTimeout === 'function') clearTimeout(timeoutId);
      resolve(result);
    };
    timeoutId = setTimeout(() => finish(null), COVER_LOOKUP_ALBUM_IMAGE_PRELOAD_TIMEOUT_MS);
    preload.then(finish, () => finish(false));
  });
}

function buildOptimisticCoverUpdatedAlbum(album, coverRef) {
  if (!album) return null;
  const nextCoverRef = String(coverRef || '').trim();
  if (!nextCoverRef) return null;
  return {
    ...album,
    cover_ref: nextCoverRef,
    cover_preview_url: null,
    cover_revision: null,
    remote_cover_url: null,
    remote_cover_thumbnail_url: null,
    remote_cover_source: null,
    remote_cover_source_label: null,
    remote_cover_album_url: null,
    remote_cover_width: null,
    remote_cover_height: null,
    tracks: (Array.isArray(album.tracks) ? album.tracks : []).map((track) => ({
      ...track,
      cover_ref: nextCoverRef,
      cover_preview_url: null,
      cover_revision: null,
      remote_cover_url: null,
      remote_cover_thumbnail_url: null,
      remote_cover_source: null,
      remote_cover_source_label: null,
      remote_cover_album_url: null,
      remote_cover_width: null,
      remote_cover_height: null,
    })),
  };
}

function buildOptimisticCoverDeleteUpdatedAlbum(album, removedCoverRef, fallbackCoverRef = '') {
  if (!album) return null;
  const normalizedRemovedPath = String(removedCoverRef || '').trim();
  if (!normalizedRemovedPath) return null;
  const normalizedFallbackPath = String(fallbackCoverRef || '').trim();
  const currentCoverRef = String(album?.cover_ref || '').trim();
  if (currentCoverRef && currentCoverRef !== normalizedRemovedPath) {
    return null;
  }
  const nextCoverRef = normalizedFallbackPath || null;
  return {
    ...album,
    cover_ref: nextCoverRef,
    cover_preview_url: null,
    cover_revision: null,
    remote_cover_url: null,
    remote_cover_thumbnail_url: null,
    remote_cover_source: null,
    remote_cover_source_label: null,
    remote_cover_album_url: null,
    remote_cover_width: null,
    remote_cover_height: null,
    tracks: (Array.isArray(album.tracks) ? album.tracks : []).map((track) => ({
      ...track,
      cover_ref: nextCoverRef,
      cover_preview_url: null,
      cover_revision: null,
      remote_cover_url: null,
      remote_cover_thumbnail_url: null,
      remote_cover_source: null,
      remote_cover_source_label: null,
      remote_cover_album_url: null,
      remote_cover_width: null,
      remote_cover_height: null,
    })),
  };
}

function applyOptimisticRemoteCoverSelection(album, selectedMatch, coverRef) {
  const imageUrl = String(selectedMatch?.url || selectedMatch?.thumbnail_url || '').trim();
  const previewImageUrl = String(selectedMatch?.thumbnail_url || imageUrl || '').trim();
  const previewKey = String(selectedMatch?.id || selectedMatch?.url || '').trim();
  const nextCoverRef = String(coverRef || '').trim();
  const updatedAlbum = {
    ...album,
    cover_ref: null,
    cover_preview_url: null,
    cover_revision: null,
    remote_cover_url: imageUrl || null,
    remote_cover_thumbnail_url: String(selectedMatch?.thumbnail_url || imageUrl || '').trim() || null,
    remote_cover_source: String(selectedMatch?.source || '').trim() || null,
    remote_cover_source_label: String(selectedMatch?.source_label || '').trim() || null,
    remote_cover_album_url: String(selectedMatch?.album_url || '').trim() || null,
    remote_cover_width: Number(selectedMatch?.width || 0) || null,
    remote_cover_height: Number(selectedMatch?.height || 0) || null,
    tracks: (Array.isArray(album?.tracks) ? album.tracks : []).map((track) => ({
      ...track,
      cover_ref: null,
      cover_preview_url: null,
      cover_revision: null,
      remote_cover_url: imageUrl || null,
      remote_cover_thumbnail_url: String(selectedMatch?.thumbnail_url || imageUrl || '').trim() || null,
      remote_cover_source: String(selectedMatch?.source || '').trim() || null,
      remote_cover_source_label: String(selectedMatch?.source_label || '').trim() || null,
      remote_cover_album_url: String(selectedMatch?.album_url || '').trim() || null,
      remote_cover_width: Number(selectedMatch?.width || 0) || null,
      remote_cover_height: Number(selectedMatch?.height || 0) || null,
    })),
  };
  if (!imageUrl) return;
  const signature = getAlbumPathSignature(updatedAlbum) || `${updatedAlbum?.key || ''}::${updatedAlbum?.name || ''}::${updatedAlbum?.album_artist || ''}`;
  state.coverLookup.optimisticAlbumCovers[signature] = {
    src: buildRemoteCoverLookupDisplayUrl(selectedMatch, previewImageUrl, previewKey, { preview: true }),
    coverRef: nextCoverRef,
  };
  syncCoverLookupAlbumReferences([updatedAlbum]);
  refreshCoverLookupAlbumArtwork(album, [updatedAlbum]);
  return updatedAlbum;
}

function applyOptimisticPastedCoverSelection(album, pastedItem) {
  if (!album || !pastedItem) return;
  const imageUrl = coverLookupPastedImageUrl(pastedItem);
  if (!imageUrl) return;
  const updatedAlbum = {
    ...album,
    cover_ref: String(album?.cover_ref || '').trim() || null,
    cover_preview_url: null,
    cover_revision: null,
    remote_cover_url: String(album?.remote_cover_url || '').trim() || null,
    remote_cover_thumbnail_url: String(album?.remote_cover_thumbnail_url || '').trim() || null,
    remote_cover_source: String(album?.remote_cover_source || '').trim() || null,
    remote_cover_source_label: String(album?.remote_cover_source_label || '').trim() || null,
    remote_cover_album_url: String(album?.remote_cover_album_url || '').trim() || null,
    remote_cover_width: Number(album?.remote_cover_width || 0) || null,
    remote_cover_height: Number(album?.remote_cover_height || 0) || null,
    tracks: (Array.isArray(album?.tracks) ? album.tracks : []).map((track) => ({
      ...track,
      cover_ref: String(track?.cover_ref || album?.cover_ref || '').trim() || null,
      cover_preview_url: null,
      cover_revision: null,
      remote_cover_url: String(track?.remote_cover_url || album?.remote_cover_url || '').trim() || null,
      remote_cover_thumbnail_url: String(track?.remote_cover_thumbnail_url || album?.remote_cover_thumbnail_url || '').trim() || null,
      remote_cover_source: String(track?.remote_cover_source || album?.remote_cover_source || '').trim() || null,
      remote_cover_source_label: String(track?.remote_cover_source_label || album?.remote_cover_source_label || '').trim() || null,
      remote_cover_album_url: String(track?.remote_cover_album_url || album?.remote_cover_album_url || '').trim() || null,
      remote_cover_width: Number(track?.remote_cover_width || album?.remote_cover_width || 0) || null,
      remote_cover_height: Number(track?.remote_cover_height || album?.remote_cover_height || 0) || null,
    })),
  };
  const signature = getAlbumPathSignature(updatedAlbum) || `${updatedAlbum?.key || ''}::${updatedAlbum?.name || ''}::${updatedAlbum?.album_artist || ''}`;
  state.coverLookup.optimisticAlbumCovers[signature] = {
    src: imageUrl,
    coverRef: '',
  };
  markAlbumCoverRefsFresh([updatedAlbum]);
  syncCoverLookupAlbumReferences([updatedAlbum]);
  refreshCoverLookupAlbumArtwork(album, [updatedAlbum]);
  return updatedAlbum;
}

function stopCoverLookupElapsedTimer() {
  const timerId = Number(state.coverLookup.elapsedTimer || 0);
  if (!timerId) return;
  if (typeof window !== 'undefined' && typeof window.clearInterval === 'function') {
    window.clearInterval(timerId);
  }
  state.coverLookup.elapsedTimer = 0;
}

function getCoverLookupTaskElapsedLabel(task, nowMs) {
  if (typeof formatCoverLookupTaskElapsedLabel !== 'function') return '';
  return formatCoverLookupTaskElapsedLabel(task, nowMs);
}

// Tasks are replaced, never edited in place, so one id index per task list serves every
// poll and elapsed tick against it.
const coverLookupTaskIndexes = new WeakMap();
function getCoverLookupTaskById(taskId) {
  const tasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
  let index = coverLookupTaskIndexes.get(tasks);
  if (!index) {
    index = new Map();
    for (const task of tasks) {
      const id = String(task?.id || '').trim();
      if (id && !index.has(id)) index.set(id, task);
    }
    coverLookupTaskIndexes.set(tasks, index);
  }
  return index.get(String(taskId || '').trim()) || null;
}

function updateCoverLookupTaskElapsedLabels() {
  const body = document.getElementById('cover-lookup-drawer-body');
  if (!body || typeof body.querySelectorAll !== 'function') return;
  const nowMs = Date.now();
  body.querySelectorAll('[data-cover-lookup-task-elapsed]').forEach((element) => {
    const taskId = String(element.getAttribute('data-cover-lookup-task-elapsed') || '').trim();
    const elapsedLabel = getCoverLookupTaskElapsedLabel(getCoverLookupTaskById(taskId), nowMs);
    element.textContent = elapsedLabel;
    element.hidden = !elapsedLabel;
  });
}

function normalizeCoverLookupCandidateUrl(value) {
  let normalized = String(value || '').trim();
  if (!normalized) return '';
  const fragmentIndex = normalized.indexOf('#');
  if (fragmentIndex >= 0) {
    normalized = normalized.slice(0, fragmentIndex);
  }
  if (/^http:\/\/coverartarchive\.org(?=[:/]|$)/i.test(normalized)) {
    normalized = `https://${normalized.slice('http://'.length)}`;
  }
  return normalized;
}

function isSelectableRemoteCoverCandidate(candidate) {
  const artKind = String(candidate?.art_kind || 'cover');
  return artKind === 'cover' || artKind === 'other';
}

function sanitizeCoverLookupPossibleMatches(value) {
  if (!Array.isArray(value)) return [];
  const seenIds = new Set();
  const seenUrls = new Set();
  return value
    .filter((item) => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
      if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allowsCoverCandidate(item)) return false;
      const candidateIdKey = String(item.id || '').trim().toLowerCase();
      const normalizedUrlKey = normalizeCoverLookupCandidateUrl(item.url).toLowerCase();
      if (!candidateIdKey && !normalizedUrlKey) return false;
      if (candidateIdKey && seenIds.has(candidateIdKey)) return false;
      if (normalizedUrlKey && seenUrls.has(normalizedUrlKey)) return false;
      if (candidateIdKey) seenIds.add(candidateIdKey);
      if (normalizedUrlKey) seenUrls.add(normalizedUrlKey);
      return true;
    })
    .map((item) => {
      const candidateId = String(item.id || '').trim();
      const normalizedUrl = normalizeCoverLookupCandidateUrl(item.url);
      if (candidateId === String(item.id || '') && normalizedUrl === String(item.url || '')) {
        return item;
      }
      return {
        ...item,
        ...(candidateId ? { id: candidateId } : {}),
        ...(normalizedUrl ? { url: normalizedUrl } : {}),
      };
    });
}

function buildCoverLookupCandidateSnapshot(task) {
  return sanitizeCoverLookupPossibleMatches(task?.possible_matches)
    .map((candidate) => String(candidate.id || '').trim() || normalizeCoverLookupCandidateUrl(candidate.url));
}

function syncCoverLookupElapsedTimer() {
  const hasActiveTasks = (Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [])
    .some((task) => isActiveCoverLookupSearchTask(task));
  if (!state.coverLookup.drawerOpen || !hasActiveTasks) {
    stopCoverLookupElapsedTimer();
    return;
  }
  if (state.coverLookup.elapsedTimer) return;
  if (typeof window === 'undefined' || typeof window.setInterval !== 'function') return;
  state.coverLookup.elapsedTimer = window.setInterval(() => {
    updateCoverLookupTaskElapsedLabels();
  }, 1000);
}

function hasActiveCoverLookupDrawerTextSelection(body) {
  if (!body || typeof body.contains !== 'function') return false;
  if (typeof window === 'undefined' || typeof window.getSelection !== 'function') return false;
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount < 1) return false;
  return Boolean(
    selection.anchorNode
    && selection.focusNode
    && body.contains(selection.anchorNode)
    && body.contains(selection.focusNode)
  );
}

function hasActiveCoverLookupDrawerAction(body) {
  if (!body || typeof body.contains !== 'function') return false;
  // Polling must not replace the anchor while a press is still a collapsed selection.
  if (body.querySelector?.('.cover-lookup-task-open:active')) return true;
  const activeElement = typeof document !== 'undefined' ? document.activeElement : null;
  const focusedAction = activeElement && body.contains(activeElement) && activeElement.closest?.('.cover-lookup-task-actions')
    ? activeElement
    : null;
  const hoveredAction = body.querySelector?.('.cover-lookup-task-actions :hover');
  return [focusedAction, hoveredAction].some((action) => {
    if (!action) return false;
    const cancelButton = action.closest?.('[data-cancel-cover-lookup-task]');
    if (!cancelButton) return true;
    const taskId = cancelButton.getAttribute('data-cancel-cover-lookup-task');
    const task = (state.coverLookup.tasks || []).find((candidate) => String(candidate?.id || '') === taskId);
    return ['pending', 'running'].includes(String(task?.status || ''));
  });
}

function findCoverLookupTaskOpenForSelectionNode(node) {
  const element = typeof node?.closest === 'function' ? node : node?.parentElement;
  return element?.closest?.('.cover-lookup-task-open') || null;
}

function handleCoverLookupTaskOpenCopy(event) {
  if (typeof window === 'undefined' || typeof window.getSelection !== 'function') return false;
  if (typeof event?.clipboardData?.setData !== 'function') return false;
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount < 1) return false;
  const anchorTaskOpen = findCoverLookupTaskOpenForSelectionNode(selection.anchorNode);
  const focusTaskOpen = findCoverLookupTaskOpenForSelectionNode(selection.focusNode);
  if (!anchorTaskOpen || anchorTaskOpen !== focusTaskOpen) return false;
  event.preventDefault();
  event.clipboardData.setData('text/plain', selection.toString());
  return true;
}

function buildCoverLookupDrawerTerminalSignatures(tasks) {
  return Object.fromEntries((Array.isArray(tasks) ? tasks : []).map((task) => {
    const taskId = String(task?.id || '').trim();
    const status = String(task?.status || '').trim();
    const terminalSignature = isCompletedCoverLookupTask(task)
      ? `${status}|${String(task?.result_kind || '').trim()}|${String(task?.finished_at || '').trim()}`
      : '';
    return [taskId, terminalSignature];
  }).filter(([taskId]) => taskId));
}

function hasPendingCoverLookupDrawerTerminalPublication(tasks) {
  const renderedSignatures = state.coverLookup.drawerRenderedTerminalSignatures;
  if (!renderedSignatures || typeof renderedSignatures !== 'object') return false;
  return (Array.isArray(tasks) ? tasks : []).some((task) => {
    if (!isCompletedCoverLookupTask(task)) return false;
    const taskId = String(task?.id || '').trim();
    if (!taskId) return false;
    const currentSignature = buildCoverLookupDrawerTerminalSignatures([task])[taskId];
    return renderedSignatures[taskId] !== currentSignature;
  });
}

const COVER_LOOKUP_TASK_RENDER_LIMIT = 60;
const COVER_LOOKUP_TASK_OVERSCAN = 10;
const COVER_LOOKUP_TASK_ROW_HEIGHT = 96;

// A scroll anchor is a rendered card, so the rendered window is searched first.
function findCoverLookupRenderedTaskIndex(tasks, taskId) {
  const matches = task => String(task?.id || '').trim() === taskId;
  const start = Math.min(tasks.length, Math.max(0, Number(state.coverLookup.taskRenderWindowStart || 0)));
  const end = Math.min(tasks.length, start + COVER_LOOKUP_TASK_RENDER_LIMIT);
  for (let index = start; index < end; index += 1) if (matches(tasks[index])) return index;
  return tasks.findIndex(matches);
}

function getCoverLookupTaskRenderWindow(tasks, body, scrollAnchor = null) {
  const rowHeight = COVER_LOOKUP_TASK_ROW_HEIGHT;
  const maximumStart = Math.max(0, tasks.length - COVER_LOOKUP_TASK_RENDER_LIMIT);
  const scrollTop = body.innerHTML
    ? Number(body.scrollTop || 0)
    : Number(state.coverLookup.drawerScrollTop || 0);
  const anchorIndex = scrollAnchor?.taskId ? findCoverLookupRenderedTaskIndex(tasks, scrollAnchor.taskId) : -1;
  const visibleStart = anchorIndex >= 0
    ? anchorIndex
    : Math.floor(Math.max(0, scrollTop) / rowHeight);
  const start = Math.min(maximumStart, Math.max(0, visibleStart - COVER_LOOKUP_TASK_OVERSCAN));
  const end = Math.min(tasks.length, start + COVER_LOOKUP_TASK_RENDER_LIMIT);
  return { start, end, rowHeight };
}

function captureCoverLookupDrawerScrollAnchor(body) {
  const bodyRect = body?.getBoundingClientRect?.();
  if (!bodyRect) return null;
  const task = Array.from(body.querySelectorAll?.('[data-open-cover-lookup-task]') || [])
    .find((element) => {
      const rect = element.getBoundingClientRect?.();
      return rect
        && Number(rect.bottom || 0) > Number(bodyRect.top || 0)
        && Number(rect.top || 0) < Number(bodyRect.bottom || 0);
    });
  const taskId = String(task?.getAttribute?.('data-open-cover-lookup-task') || '').trim();
  const taskRect = task?.getBoundingClientRect?.();
  return taskId && taskRect ? { taskId, offset: Number(taskRect.top || 0) - Number(bodyRect.top || 0) } : null;
}

function findCoverLookupDrawerTaskOpener(body, taskId) {
  return Array.from(body.querySelectorAll?.('[data-open-cover-lookup-task]') || [])
    .find((element) => String(element.getAttribute?.('data-open-cover-lookup-task') || '') === taskId);
}

function captureCoverLookupDrawerFocusedTaskId(body) {
  const active = typeof document !== 'undefined' ? document.activeElement : null;
  if (!active || !body?.contains?.(active)) return '';
  return String(active.getAttribute?.('data-open-cover-lookup-task') || '');
}

// Rendering detaches or rebuilds the focused opener, which drops focus to the page. Give it back to that
// task only: never over another element's focus, never to another task, and without scrolling to it.
function restoreCoverLookupDrawerTaskFocus(body, taskId) {
  if (!taskId || (document.activeElement && document.activeElement !== document.body)) return;
  findCoverLookupDrawerTaskOpener(body, taskId)?.focus?.({ preventScroll: true });
}

function restoreCoverLookupDrawerScrollAnchor(body, anchor) {
  if (!body || !anchor?.taskId) return false;
  const task = findCoverLookupDrawerTaskOpener(body, anchor.taskId);
  const bodyRect = body.getBoundingClientRect?.();
  const taskRect = task?.getBoundingClientRect?.();
  if (!bodyRect || !taskRect) return false;
  body.scrollTop = Math.max(0, Number(body.scrollTop || 0)
    + Number(taskRect.top || 0) - Number(bodyRect.top || 0) - Number(anchor.offset || 0));
  return true;
}

function syncCoverLookupElementAttributes(retained, incoming) {
  retained?.getAttributeNames?.().forEach((name) => {
    if (!incoming?.hasAttribute?.(name)) retained.removeAttribute?.(name);
  });
  incoming?.getAttributeNames?.().forEach((name) => {
    retained?.setAttribute?.(name, incoming.getAttribute?.(name) || '');
  });
}

function retainCoverLookupTaskImageUntilReplacementDecodes(retainedImage, incomingImage) {
  if (!retainedImage || !incomingImage) return;
  const retainedSrc = String(retainedImage.getAttribute?.('src') || '');
  const desiredSrc = String(incomingImage.getAttribute?.('src') || '');
  const retainedFailed = retainedImage.complete === true && Number(retainedImage.naturalWidth || 0) <= 0;
  if (!retainedSrc || retainedFailed) return;
  if (retainedSrc === desiredSrc) {
    delete retainedImage.__coverLookupReplacementSrc;
    incomingImage.replaceWith?.(retainedImage);
    return;
  }
  if (!desiredSrc || retainedImage.complete !== true || Number(retainedImage.naturalWidth || 0) <= 0) return;

  retainedImage.__coverLookupReplacementSrc = desiredSrc;
  incomingImage.loading = 'eager';
  incomingImage.replaceWith?.(retainedImage);
  let decodeStarted = false;
  const promoteReplacement = () => {
    if (
      decodeStarted
      || retainedImage.__coverLookupReplacementSrc !== desiredSrc
      || incomingImage.complete !== true
      || Number(incomingImage.naturalWidth || 0) <= 0
    ) return;
    decodeStarted = true;
    if (typeof incomingImage.decode !== 'function') {
      delete retainedImage.__coverLookupReplacementSrc;
      retainedImage.replaceWith?.(incomingImage);
      return;
    }
    Promise.resolve(incomingImage.decode()).then(() => {
      if (
        retainedImage.__coverLookupReplacementSrc !== desiredSrc
        || incomingImage.complete !== true
        || Number(incomingImage.naturalWidth || 0) <= 0
      ) return;
      delete retainedImage.__coverLookupReplacementSrc;
      retainedImage.replaceWith?.(incomingImage);
    }).catch(() => {
      if (retainedImage.__coverLookupReplacementSrc === desiredSrc) {
        delete retainedImage.__coverLookupReplacementSrc;
      }
    });
  };
  incomingImage.addEventListener?.('load', promoteReplacement, { once: true });
  incomingImage.addEventListener?.('error', () => {
    if (retainedImage.__coverLookupReplacementSrc === desiredSrc) {
      delete retainedImage.__coverLookupReplacementSrc;
    }
  }, { once: true });
  if (incomingImage.complete === true) promoteReplacement();
}

// A targeted update leaves a card rendered from the same markup alone, and gives a changed card its new content
// around the same Open button node, so a press or a pointer on that button outlives the update (FTC-COVERS-037).
function updateCoverLookupTaskCardInPlace(retainedCard, incomingCard) {
  if (!retainedCard || !incomingCard) return;
  const markup = String(incomingCard.outerHTML || '');
  if (markup && retainedCard.__coverLookupRenderedMarkup === markup) return;
  const retainedImage = retainedCard.querySelector?.('img.cover-lookup-task-cover');
  // A copy: the incoming card stays whole in the rendered window, whose membership the drawer reads next.
  const incomingCopy = incomingCard.cloneNode(true);
  // Both cards were found by their Open button.
  const retainedOpener = retainedCard.querySelector('[data-open-cover-lookup-task]');
  const incomingOpener = incomingCopy.querySelector('[data-open-cover-lookup-task]');
  syncCoverLookupElementAttributes(retainedCard, incomingCopy);
  syncCoverLookupElementAttributes(retainedOpener, incomingOpener);
  retainedOpener.innerHTML = incomingOpener.innerHTML;
  incomingOpener.replaceWith(retainedOpener);
  retainedCard.replaceChildren(...incomingCopy.childNodes);
  retainedCard.__coverLookupRenderedMarkup = markup;
  const incomingImage = retainedCard.querySelector?.('img.cover-lookup-task-cover');
  retainCoverLookupTaskImageUntilReplacementDecodes(retainedImage, incomingImage);
}

function syncCoverLookupDrawerSpacers(body, detached) {
  const currentSpacers = Array.from(body.querySelectorAll?.('.cover-lookup-task-spacer') || []);
  const incomingSpacers = Array.from(detached.querySelectorAll?.('.cover-lookup-task-spacer') || []);
  currentSpacers.forEach((spacer, index) => {
    const incoming = incomingSpacers[index];
    if (!incoming) return;
    syncCoverLookupElementAttributes(spacer, incoming);
  });
}

function syncCoverLookupDrawerWindowMembership(body, detached) {
  const mountedNodes = Array.from(body.querySelectorAll?.('[data-open-cover-lookup-task]') || []);
  const incomingNodes = Array.from(detached.querySelectorAll?.('[data-open-cover-lookup-task]') || []);
  const taskId = (node) => String(node.getAttribute?.('data-open-cover-lookup-task') || '');
  const mountedCards = new Map(mountedNodes.map((node) => [taskId(node), node.closest?.('.cover-lookup-task-card')]));
  const incomingEntries = incomingNodes.map((node) => [taskId(node), node.closest?.('.cover-lookup-task-card')]);
  const incomingIds = new Set(incomingEntries.map(([id]) => id));
  mountedCards.forEach((card, id) => {
    if (!incomingIds.has(id)) {
      card?.remove?.();
      mountedCards.delete(id);
    }
  });
  const spacers = Array.from(body.querySelectorAll?.('.cover-lookup-task-spacer') || []);
  const bottomSpacer = spacers.at(-1) || null;
  incomingEntries.forEach(([id, card], index) => {
    if (!id || !card || mountedCards.has(id)) return;
    const nextMountedCard = incomingEntries.slice(index + 1)
      .map(([nextId]) => mountedCards.get(nextId))
      .find(Boolean);
    body.insertBefore?.(card, nextMountedCard || bottomSpacer);
    mountedCards.set(id, card);
  });
}

// A task card the keyboard is on keeps focus through a re-render: replacing the card's markup, or
// detaching it while the list is rebuilt, would leave focus on the page itself.
function captureCoverLookupDrawerFocus(body) {
  const active = typeof document !== 'undefined' ? document.activeElement : null;
  if (!active || active === body || !body?.contains?.(active)) return null;
  const opener = active.closest?.('.cover-lookup-task-card')?.querySelector?.('[data-open-cover-lookup-task]');
  const taskId = String(opener?.getAttribute?.('data-open-cover-lookup-task') || '');
  if (!taskId) return null;
  const control = active.getAttributeNames?.().find((name) => name.startsWith('data-')) || '';
  return { element: active, taskId, control };
}

function restoreCoverLookupDrawerFocus(body, focus) {
  const active = document.activeElement;
  // Only focus the render took: anywhere the user moved it since is theirs.
  if (!focus || active === focus.element || (active && active !== document.body)) return;
  const card = Array.from(body.querySelectorAll?.('[data-open-cover-lookup-task]') || [])
    .find((element) => element.getAttribute?.('data-open-cover-lookup-task') === focus.taskId)
    ?.closest?.('.cover-lookup-task-card');
  const target = body.contains?.(focus.element)
    ? focus.element
    : (focus.control ? card?.querySelector?.(`[${focus.control}]`) : null);
  target?.focus?.({ preventScroll: true });
}

function replaceCoverLookupDrawerMarkup(body, markup, taskIds = []) {
  const focus = captureCoverLookupDrawerFocus(body);
  rebuildCoverLookupDrawerMarkup(body, markup, taskIds);
  restoreCoverLookupDrawerFocus(body, focus);
}

function rebuildCoverLookupDrawerMarkup(body, markup, taskIds = []) {
  const targetedTaskIds = new Set((Array.isArray(taskIds) ? taskIds : [])
    .map((taskId) => String(taskId || '').trim())
    .filter(Boolean));
  if (targetedTaskIds.size && typeof document.createElement === 'function') {
    const detached = document.createElement('div');
    detached.innerHTML = markup;
    const indexTasks = (root) => new Map(Array.from(root.querySelectorAll?.('[data-open-cover-lookup-task]') || [])
      .map((element) => [String(element.getAttribute?.('data-open-cover-lookup-task') || ''), element]));
    const currentTasks = indexTasks(body);
    const incomingTasks = indexTasks(detached);
    targetedTaskIds.forEach((taskId) => {
      const current = currentTasks.get(taskId)?.closest?.('.cover-lookup-task-card');
      const incoming = incomingTasks.get(taskId)?.closest?.('.cover-lookup-task-card');
      if (current && incoming) {
        updateCoverLookupTaskCardInPlace(current, incoming);
      } else if (current && !incoming) {
        current.remove?.();
      }
    });
    syncCoverLookupDrawerWindowMembership(body, detached);
    syncCoverLookupDrawerSpacers(body, detached);
    return;
  }
  const retainedTasks = new Map();
  const retainedImages = new Map();
  body.querySelectorAll?.('[data-open-cover-lookup-task]').forEach((taskElement) => {
    const taskId = String(taskElement.getAttribute?.('data-open-cover-lookup-task') || '');
    const taskMarkup = String(taskElement.outerHTML || '');
    if (taskId && taskMarkup) retainedTasks.set(taskId, { element: taskElement, markup: taskMarkup });
    const image = taskElement.querySelector?.('img.cover-lookup-task-cover');
    const src = String(image?.getAttribute?.('src') || '');
    const failed = image?.complete === true && Number(image?.naturalWidth || 0) <= 0;
    if (taskId && src && !failed) retainedImages.set(taskId, { image, src });
  });
  body.innerHTML = markup;
  body.querySelectorAll?.('[data-open-cover-lookup-task]').forEach((taskElement) => {
    const taskId = String(taskElement.getAttribute?.('data-open-cover-lookup-task') || '');
    // What the card was rendered from, before a retained button moves in: a later targeted update compares with it.
    const card = taskElement.closest?.('.cover-lookup-task-card');
    if (card) card.__coverLookupRenderedMarkup = String(card.outerHTML || '');
    const retainedTask = retainedTasks.get(taskId);
    if (retainedTask?.markup === String(taskElement.outerHTML || '')) {
      taskElement.replaceWith(retainedTask.element);
      return;
    }
    if (retainedTask?.element) {
      const incomingElement = taskElement;
      const retainedElement = retainedTask.element;
      syncCoverLookupElementAttributes(retainedElement, incomingElement);
      retainedElement.innerHTML = incomingElement.innerHTML;
      incomingElement.replaceWith(retainedElement);
      taskElement = retainedElement;
    }
    const retained = retainedImages.get(taskId);
    const image = taskElement.querySelector?.('img.cover-lookup-task-cover');
    if (!retained || !image) return;
    retainCoverLookupTaskImageUntilReplacementDecodes(retained.image, image);
  });
}

let renderedMusicBrainzCardMarkup = '';

function renderCoverLookupDrawer({
  preserveInteraction = true,
  taskIds = [],
  preserveClosedScroll = false,
} = {}) {
  const drawer = document.getElementById('cover-lookup-drawer');
  const body = document.getElementById('cover-lookup-drawer-body');
  const badge = document.getElementById('cover-lookup-drawer-badge');
  const button = document.getElementById('cover-lookup-drawer-button');
  const clearButton = document.getElementById('cover-lookup-drawer-clear');
  const summary = document.getElementById('cover-lookup-drawer-summary');
  if (!drawer || !body || !button || !badge) return;
  const tasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
  const musicBrainzBatches = typeof getMusicBrainzLookupBatches === 'function' ? getMusicBrainzLookupBatches() : [];
  // Edits Queue Write to files runs share the MusicBrainz cards' place.
  const musicBrainzWrites = typeof getMusicBrainzWriteRuns === 'function' ? getMusicBrainzWriteRuns() : [];
  // So does the matcher's notification for changes waiting for approval, first.
  const matcherNotices = typeof getMusicBrainzMatcherNotices === 'function' ? getMusicBrainzMatcherNotices() : [];
  const wrongCoversCard = typeof getWrongCoversNotificationHtml === 'function' ? getWrongCoversNotificationHtml() : '';
  const listNoticeCount = matcherNotices.length + (wrongCoversCard ? 1 : 0);
  if (state.coverLookup.drawerOpen && typeof activateTriggerSurface === 'function' && !drawer.classList.contains('is-open')) {
    activateTriggerSurface(drawer, () => {
      state.coverLookup.drawerOpen = false;
      renderCoverLookupDrawer();
      stopCoverLookupPollingIfIdle();
    }, { anchor: button });
  } else if (!state.coverLookup.drawerOpen && typeof clearTriggerAnchor === 'function') {
    clearTriggerAnchor(drawer);
  }
  if (!state.coverLookup.drawerOpen && body.innerHTML) {
    state.coverLookup.drawerScrollTop = preserveClosedScroll
      ? Math.max(0, Number(body.scrollTop || 0))
      : 0;
  }
  drawer.hidden = !state.coverLookup.drawerOpen;
  drawer.classList.toggle('is-open', state.coverLookup.drawerOpen);
  const loadedActiveCount = tasks.filter((task) => isActiveCoverLookupSearchTask(task)).length;
  const loadedTerminalCount = tasks.filter((task) => (
    isCompletedCoverLookupTask(task) || isCoverLookupSavePending(task)
  )).length;
  const loadedActionedCount = tasks.filter((task) => isActionedCoverLookupNotification(task)).length;
  const counts = state.coverLookup.notificationCounts;
  const hasAuthoritativeCounts = Number.isFinite(Number(counts?.total_count));
  const musicBrainzActiveCount = musicBrainzBatches.filter((batch) => !batch.finished_at).length
    + musicBrainzWrites.filter((run) => run.running).length;
  const activeCount = (hasAuthoritativeCounts
    ? Math.max(Number(counts.active_count || 0), loadedActiveCount)
    : loadedActiveCount) + musicBrainzActiveCount;
  const terminalCount = (hasAuthoritativeCounts
    ? Math.max(Number(counts.finished_count || 0), loadedTerminalCount)
    : loadedTerminalCount) + musicBrainzBatches.length + musicBrainzWrites.length + listNoticeCount
    - musicBrainzActiveCount;
  // A preview move that needs the server owner counts as one more notification (owner, 11-10); so does an AI key.
  const attentionCount = (typeof getPreviewMoveAttentionCount === 'function' ? getPreviewMoveAttentionCount() : 0)
    + (typeof getAiNoticeCount === 'function' ? getAiNoticeCount() : 0);
  const badgeCount = (hasAuthoritativeCounts
    ? Math.max(Number(counts.total_count || 0), tasks.length)
    : tasks.length) + attentionCount + musicBrainzBatches.length + musicBrainzWrites.length + listNoticeCount;
  const musicBrainzCards = document.getElementById('musicbrainz-lookup-cards');
  const aiNoticeCards = typeof getAiNoticeCardsHtml === 'function' ? getAiNoticeCardsHtml() : '';
  if (summary) {
    summary.textContent = [
      attentionCount ? 'Needs your attention' : '',
      activeCount ? `${activeCount} active` : '',
      terminalCount ? `${terminalCount} finished` : '',
    ].filter(Boolean).join(' · ') || 'No activity';
  }
  badge.hidden = badgeCount <= 0;
  badge.textContent = String(badgeCount || '');
  if (badgeCount > 0) loadCoverLookupDrawerHoverIcon(button);
  button.classList.toggle('has-active-lookups', badgeCount > 0);
  if (clearButton) {
    const clearInProgress = state.coverLookup.clearingCompleted === true;
    clearButton.hidden = false;
    clearButton.disabled = loadedActionedCount <= 0 || clearInProgress;
    clearButton.setAttribute?.('aria-disabled', String(clearButton.disabled));
    clearButton.setAttribute?.('aria-busy', String(clearInProgress));
    body.classList?.toggle('is-clearing', clearInProgress);
    body.setAttribute?.('aria-busy', String(clearInProgress));
    body.inert = clearInProgress;
  }
  if (musicBrainzCards) {
    musicBrainzCards.hidden = !state.coverLookup.drawerOpen
      || !(musicBrainzBatches.length + musicBrainzWrites.length + listNoticeCount || aiNoticeCards);
    // Repainted only when a card changed, so a pressed or focused card survives cover polling.
    const markup = musicBrainzCards.hidden ? '' : aiNoticeCards + wrongCoversCard
      + matcherNotices.map(buildMusicBrainzMatcherNoticeCardHtml).join('')
      + musicBrainzWrites.map(buildMusicBrainzWriteCardHtml).join('')
      + musicBrainzBatches.map(buildMusicBrainzLookupCardHtml).join('');
    if (renderedMusicBrainzCardMarkup !== markup) {
      musicBrainzCards.innerHTML = markup;
      renderedMusicBrainzCardMarkup = markup;
    }
  }
  if (!state.coverLookup.drawerOpen) {
    body.innerHTML = '';
    state.coverLookup.taskRenderWindowStart = 0;
    syncCoverLookupElapsedTimer();
    return;
  }

  const preserveTextSelection = preserveInteraction
    && hasActiveCoverLookupDrawerTextSelection(body);
  const preservePressedAction = preserveInteraction && Boolean(
    body.querySelector?.('.cover-lookup-task-open:active')
    || body.querySelector?.('.cover-lookup-task-actions :active')
  );
  const preserveActiveAction = preserveInteraction
    && hasActiveCoverLookupDrawerAction(body)
    && (
      preservePressedAction
      || !hasPendingCoverLookupDrawerTerminalPublication(tasks)
    );
  const preserveSelectedNotificationText = preserveTextSelection || preserveActiveAction;
  if (!tasks.length) {
    if (!preserveSelectedNotificationText) {
      body.innerHTML = state.coverLookup.tasksLoadFailed
        ? '<div class="cover-lookup-drawer-empty">Could not load notifications. Try again.</div>'
        : !state.coverLookup.tasksHydrated
          ? `<div class="cover-lookup-task-card is-loading" role="status" aria-live="polite" aria-label="Loading notifications">
              <span class="cover-lookup-task-cover is-placeholder" aria-hidden="true"></span>
              <span class="cover-lookup-task-copy" aria-hidden="true">
                <span class="cover-lookup-task-loading-line is-title"></span>
                <span class="cover-lookup-task-loading-line"></span>
              </span>
            </div>`
          : musicBrainzBatches.length || listNoticeCount || aiNoticeCards
            ? ''
            : '<div class="cover-lookup-drawer-empty">You\'re not looking for anything at the moment. Search for specific album art to see notifications.</div>';
      state.coverLookup.drawerRenderedTerminalSignatures = {};
    }
    syncCoverLookupElapsedTimer();
    return;
  }
  if (preserveSelectedNotificationText) {
    state.coverLookup.taskRenderWindowStart = getCoverLookupTaskRenderWindow(
      tasks, body, taskIds.length ? null : captureCoverLookupDrawerScrollAnchor(body),
    ).start;
  } else {
    renderCoverLookupDrawerTaskWindow(body, tasks, taskIds);
    state.coverLookup.drawerRenderedTerminalSignatures = buildCoverLookupDrawerTerminalSignatures(tasks);
  }
  syncCoverLookupElapsedTimer();
}

function isWrongCoverNotification(task) {
  return String(task?.result_kind || '') === 'wrong-cover';
}

// Renders only the visible task window and its spacers.
// An album without art shows the shared Album Artbox's missing state, as its Gallery card does (owner).
function buildCoverLookupTaskCoverPlaceholder() {
  return buildAlbumArtboxHtml({ state: 'missing', compact: true, className: 'cover-lookup-task-cover' });
}

function handleCoverLookupTaskCoverError(image) {
  const fallback = String(image?.getAttribute?.('data-cover-fallback-src') || '');
  if (fallback) {
    image.removeAttribute('data-cover-fallback-src');
    image.setAttribute('data-gallery-cover-src', fallback);
    if (typeof loadGalleryCoverPreviewImage === 'function') void loadGalleryCoverPreviewImage(image, fallback);
    else image.src = fallback;
    return;
  }
  image?.insertAdjacentHTML?.('beforebegin', buildCoverLookupTaskCoverPlaceholder());
  image?.remove?.();
}

function renderCoverLookupDrawerTaskWindow(body, tasks, taskIds = [], capturedAnchor) {
  const restoreScrollTop = body.innerHTML
    ? Number(body.scrollTop || 0)
    : Number(state.coverLookup.drawerScrollTop || 0);
  let scrollAnchor = capturedAnchor;
  if (taskIds.length) scrollAnchor = null;
  else if (scrollAnchor === undefined) scrollAnchor = captureCoverLookupDrawerScrollAnchor(body);
  const renderWindow = getCoverLookupTaskRenderWindow(tasks, body, scrollAnchor);
  state.coverLookup.taskRenderWindowStart = renderWindow.start;
  const visibleTasks = tasks.slice(renderWindow.start, renderWindow.end);
  const taskMarkup = visibleTasks.map((task) => {
    const savePending = isCoverLookupSavePending(task);
    const progress = savePending ? 100 : Math.max(0, Math.min(100, Number(task?.progress || 0)));
    const status = String(task?.status || '');
    const isCompleted = isCompletedCoverLookupTask(task);
    const isNoResult = status === 'completed' && String(task?.result_kind || '') === 'no-results';
    const artChosen = isActionedCoverLookupNotification(task) && !awaitsCoverLookupSaveAcceptance(task);
    // The cover check's word on a cover the user chose: the card shows that cover until the user has chosen art.
    const looksWrong = isWrongCoverNotification(task) && !artChosen;
    const foundCount = Number.isFinite(Number(task?.possible_match_count))
      ? Math.max(0, Number(task.possible_match_count))
      : Array.isArray(task?.possible_matches)
        ? task.possible_matches.filter(isSelectableRemoteCoverCandidate).length
        : 0;
    const statusLabel = savePending
      ? 'Downloading'
      : artChosen
      ? 'Art chosen'
      : status === 'failed'
      ? (String(task?.result_kind || '') === 'interrupted' ? 'Lookup interrupted' : 'Lookup failed')
      : status === 'canceled'
      ? 'Canceled'
      : isNoResult
      ? 'No covers found'
      : looksWrong
      ? 'Another cover is suggested'
      : status === 'completed'
        ? `${foundCount ? `${foundCount} ` : ''}covers found`
      : status === 'pending'
          ? 'Queued'
          : 'Searching';
    const taskStateClass = artChosen
      ? 'is-completed'
      : status === 'failed'
      ? 'is-failed'
      : ['pending', 'running'].includes(status)
        ? 'is-running'
        : 'is-completed';
    const elapsedStateClass = artChosen
      ? 'is-completed'
      : status === 'failed'
      ? 'is-failed'
      : isCompleted
        ? 'is-completed'
        : 'is-active';
    const elapsedLabel = getCoverLookupTaskElapsedLabel(
      savePending ? { ...task, status: 'completed' } : task,
      Date.now(),
    );
    const albumTitle = String(task?.album_payload?.display_title || task?.album || '').trim() || 'Unknown album';
    const albumByline = [task?.album_payload?.display_artist || task?.artist || '', task?.album_payload?.display_year || task?.year || '']
      .filter(Boolean).join(' · ');
    const openLabel = `Open Cover Look Up: ${albumTitle}${albumByline ? ` — ${albumByline}` : ''}`;
    const albumPayload = task?.album_payload || {};
    const payloadUserCoverUrl = String(albumPayload?.cover_selection_origin || '').trim().toLowerCase() === 'user'
      && typeof buildAlbumDisplayCoverUrl === 'function'
      ? String(buildAlbumDisplayCoverUrl(albumPayload) || '').trim()
      : '';
    const currentUserCoverUrl = String(task?.current_user_cover_preview_url || '').trim()
      || payloadUserCoverUrl;
    const currentCoverUrl = currentUserCoverUrl || String(task?.current_cover_preview_url || '').trim();
    // A summary names only the candidate it shows; a full task lists them all.
    const candidates = Array.isArray(task?.possible_matches) && task.possible_matches.length
      ? task.possible_matches
      : [task?.best_candidate].filter(Boolean);
    const suggestion = !savePending && !looksWrong && getCoverLookupSuggestion(candidates, task?.best_candidate_id, {
      awaitsDecision: !currentCoverUrl || !isActionedCoverLookupNotification(task),
      currentCoverEdge: coverLookupShortEdge(task?.current_cover_width, task?.current_cover_height),
    });
    const suggestionUrl = suggestion ? buildRemoteCoverLookupImageUrl(
      suggestion.thumbnail_url || suggestion.preview_url || suggestion.url,
      suggestion.id,
      { preview: true },
    ) : '';
    const coverUrl = suggestionUrl || currentCoverUrl;
    // A suggestion whose provider image cannot be fetched shows the album's own cover instead, and a picture
    // that cannot load at all shows the empty artbox, never a blank square (owner, 2026-12-05).
    const fallbackUrl = suggestionUrl && currentCoverUrl !== suggestionUrl ? currentCoverUrl : '';
    const coverMarkup = coverUrl
      ? `<img class="cover-lookup-task-cover" data-gallery-cover-src="${escapeHtml(coverUrl)}" data-production-cover-src="${escapeHtml(coverUrl)}"${fallbackUrl ? ` data-cover-fallback-src="${escapeHtml(fallbackUrl)}"` : ''} alt="" decoding="async" onload="handleAlbumDisplayCoverImageLoad(this)" onerror="handleCoverLookupTaskCoverError(this)">`
      : buildCoverLookupTaskCoverPlaceholder();
    return buildNotificationTaskCardHtml({
      kind: looksWrong ? 'wrong_cover' : 'cover',
      stateClass: taskStateClass,
      openAttributes: `data-open-cover-lookup-task="${escapeHtml(task.id || '')}"`,
      openLabel,
      coverHtml: coverMarkup,
      subject: albumTitle,
      byline: albumByline,
      statusLabel,
      elapsedHtml: `<span class="cover-lookup-task-elapsed ${elapsedStateClass}" data-cover-lookup-task-elapsed="${escapeHtml(task.id || '')}" ${elapsedLabel ? '' : 'hidden'}>${escapeHtml(elapsedLabel)}</span>`,
      progress,
      actionsHtml: `
        ${status === 'failed' && task?.album_payload
          ? ButtonComponent.renderActionButton({
            icon: 'refresh',
            ariaLabel: 'Retry lookup',
            title: 'Retry lookup',
            className: 'cover-lookup-task-retry',
            attributes: { 'data-retry-cover-lookup-task': task.id || '' },
          })
          : ''}
        ${isActiveCoverLookupSearchTask(task)
          ? ButtonComponent.renderActionButton({
            icon: 'close',
            semantic: 'destructive',
            ariaLabel: 'Stop lookup',
            title: 'Stop lookup',
            className: 'cover-lookup-task-cancel',
            attributes: { 'data-cancel-cover-lookup-task': task.id || '' },
          })
          : isCompleted
            ? ButtonComponent.renderActionButton({
              icon: 'delete',
              semantic: 'destructive',
              ariaLabel: 'Delete notification',
              title: 'Delete notification',
              className: 'cover-lookup-task-clear',
              attributes: { 'data-clear-cover-lookup-task': task.id || '' },
            })
            : ''}
      `,
    });
  }).join('');
  const topSpacerHeight = renderWindow.start * renderWindow.rowHeight;
  const bottomSpacerHeight = (tasks.length - renderWindow.end) * renderWindow.rowHeight;
  const focusedTaskId = captureCoverLookupDrawerFocusedTaskId(body);
  replaceCoverLookupDrawerMarkup(body, `
    <div class="cover-lookup-task-spacer" aria-hidden="true" style="height:${topSpacerHeight}px"></div>
    ${taskMarkup}
    <div class="cover-lookup-task-spacer" aria-hidden="true" style="height:${bottomSpacerHeight}px"></div>
  `, taskIds);
  body.querySelectorAll?.('img[data-gallery-cover-src]').forEach((image) => {
    const source = image.getAttribute('data-gallery-cover-src');
    if (source && typeof loadGalleryCoverPreviewImage === 'function') {
      void loadGalleryCoverPreviewImage(image, source);
    }
  });
  if (!restoreCoverLookupDrawerScrollAnchor(body, scrollAnchor)) {
    body.scrollTop = Math.max(0, restoreScrollTop);
  }
  restoreCoverLookupDrawerTaskFocus(body, focusedTaskId);
  return visibleTasks;
}

// Scrolling moves only the task window; the counts, timers, and the other
// tasks' terminal signatures cannot change, so they are not recomputed.
function renderCoverLookupDrawerScrollWindow(capturedAnchor) {
  const body = document.getElementById('cover-lookup-drawer-body');
  const tasks = state.coverLookup.tasks;
  if (!body || !state.coverLookup.drawerOpen || !Array.isArray(tasks) || !tasks.length) {
    renderCoverLookupDrawer({ preserveInteraction: false });
    return;
  }
  const visibleTasks = renderCoverLookupDrawerTaskWindow(body, tasks, [], capturedAnchor);
  state.coverLookup.drawerRenderedTerminalSignatures = Object.assign(
    state.coverLookup.drawerRenderedTerminalSignatures || {},
    buildCoverLookupDrawerTerminalSignatures(visibleTasks),
  );
}

// One notification card for every kind: its kind is its title, and the
// second line names what it is about (the album) before the rest of its byline.
const NOTIFICATION_CARD_TITLES = {
  cover: 'Cover lookups', musicbrainz: 'MusicBrainz lookup', musicbrainz_write: 'Write to files',
  matcher_tags: 'Matcher found inconsistent tags', wrong_cover: 'This cover looks wrong',
  wrong_covers: 'Covers that look wrong',
};

function buildNotificationTaskCardHtml({
  kind, count = 0, stateClass, openAttributes, openLabel, coverHtml, subject = '', byline = '', statusLabel, elapsedHtml,
  actionsHtml, progress,
}) {
  const title = NOTIFICATION_CARD_TITLES[kind] + (count ? `: ${count}` : '');
  const secondLine = [subject, byline].filter(Boolean).join(' · ');
  // No indentation inside the markup: the drawer repaints up to 60 cards per frame.
  return `<div class="cover-lookup-task-card ${stateClass}">`
    + `<div class="cover-lookup-task-open" role="button" tabindex="0" aria-label="${escapeHtml(openLabel)}" ${openAttributes}>`
    + `${coverHtml}<span class="cover-lookup-task-copy">`
    + `<span class="cover-lookup-task-title">${escapeHtml(title)}</span>`
    + `<span class="cover-lookup-task-byline">${escapeHtml(secondLine)}</span>`
    + `<span class="cover-lookup-task-meta"><span class="cover-lookup-task-status-label ${stateClass}">${escapeHtml(statusLabel)}</span>${elapsedHtml}</span>`
    + '</span></div>'
    + `<div class="cover-lookup-task-actions">${actionsHtml}</div>`
    + `<div class="cover-lookup-task-progress" aria-hidden="true"><span style="width:${progress}%"></span></div>`
    + '</div>';
}

async function clearCompletedCoverLookupTasks() {
  if (state.coverLookup.clearingCompleted === true) return;
  const previousTasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks.slice() : [];
  const terminalTaskIds = previousTasks
    .filter((task) => isActionedCoverLookupNotification(task))
    .map((task) => String(task?.id || '').trim())
    .filter(Boolean);
  if (!terminalTaskIds.length) {
    return;
  }
  state.coverLookup.clearingCompleted = true;
  renderCoverLookupDrawer({ preserveInteraction: false, taskIds: terminalTaskIds });
  stopCoverLookupPollingIfIdle();
  try {
    const response = await fetch('/utilities/cover-lookup/tasks/clear-completed', {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to clear completed cover lookups');
    }
    state.coverLookup.tasks = mergeCoverLookupTasksWithNotifications(Array.isArray(data.tasks) ? data.tasks : []);
    await loadCoverLookupNotificationCounts({ toast: false, taskIds: terminalTaskIds });
    renderCoverLookupDrawer({ taskIds: terminalTaskIds });
    stopCoverLookupPollingIfIdle();
  } catch (error) {
    state.coverLookup.tasks = previousTasks;
    console.error('[AlbumHaven][CoverLookup] Failed to clear completed tasks.', error);
    renderCoverLookupDrawer({ preserveInteraction: false, taskIds: terminalTaskIds });
    stopCoverLookupPollingIfIdle();
    showToast(error.message || 'Failed to clear completed cover lookups.', 'error', 2800);
  } finally {
    state.coverLookup.clearingCompleted = false;
    renderCoverLookupDrawer({ preserveInteraction: false, taskIds: terminalTaskIds });
  }
}

async function clearCoverLookupTaskNotification(taskId) {
  const normalizedTaskId = String(taskId || '').trim();
  if (!normalizedTaskId) return;
  const previousTasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks.slice() : [];
  const nextTasks = previousTasks.filter((task) => String(task?.id || '').trim() !== normalizedTaskId);
  if (nextTasks.length === previousTasks.length) return;
  state.coverLookup.tasks = nextTasks;
  if (String(state.coverLookup.modal.taskId || '') === normalizedTaskId) {
    state.coverLookup.modal.taskId = '';
  }
  renderCoverLookupDrawer({ preserveInteraction: false, taskIds: [normalizedTaskId] });
  stopCoverLookupPollingIfIdle();
  try {
    const response = await fetch(`/utilities/cover-lookup/task/${encodeURIComponent(normalizedTaskId)}/clear`, {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to clear notification');
    }
    state.coverLookup.tasks = mergeCoverLookupTasksWithNotifications(Array.isArray(data.tasks) ? data.tasks : []);
    await loadCoverLookupNotificationCounts({ toast: false, taskIds: [normalizedTaskId] });
    renderCoverLookupDrawer({ taskIds: [normalizedTaskId] });
    stopCoverLookupPollingIfIdle();
  } catch (error) {
    state.coverLookup.tasks = previousTasks;
    console.error('[AlbumHaven][CoverLookup] Failed to clear notification.', error);
    renderCoverLookupDrawer({ preserveInteraction: false });
    stopCoverLookupPollingIfIdle();
    showToast(error.message || 'Failed to clear notification.', 'error', 2800);
  }
}

function releaseDeferredCoverLookupPreviews(root) {
  const images = root?.querySelectorAll?.('[data-cover-lookup-deferred-src]') || [];
  images.forEach((image) => {
    const src = String(image.getAttribute('data-cover-lookup-deferred-src') || '').trim();
    if (!src) return;
    image.src = src;
    image.removeAttribute('data-cover-lookup-deferred-src');
  });
}

function scheduleDeferredCoverLookupPreviews(root) {
  let released = false;
  const release = () => {
    if (released) return;
    released = true;
    const requestFrame = typeof window.requestAnimationFrame === 'function'
      ? callback => window.requestAnimationFrame(callback)
      : typeof window.setTimeout === 'function'
      ? callback => window.setTimeout(callback, 0)
      : callback => callback();
    requestFrame(() => requestFrame(() => releaseDeferredCoverLookupPreviews(root)));
  };
  const priorityImage = root?.querySelector?.('.cover-lookup-art-preview-image[fetchpriority="high"]');
  if (!priorityImage || priorityImage.complete) {
    release();
    return;
  }
  priorityImage.addEventListener('load', release, { once: true });
  priorityImage.addEventListener('error', release, { once: true });
  window.setTimeout?.(release, 500);
}

// Cards are identified by opaque references, which compare exactly (never case-folded like paths).
function coverLookupLocalPathMatches(left, right) {
  return String(left || '') === String(right || '');
}

// Owner (2026-11-15): selecting or deleting a card never reloads the others. A card's image address follows
// its file's content hash, not whether it is the selected cover, so a selection change keeps every image.
function localCardImageRevision(item) {
  return item?.sha256 || item?.cover_revision || undefined;
}

// The art card's delete control, shared by local art and staged pasted images.
function buildCoverLookupArtDeleteButton(actionAttribute, label) {
  return `<button class="cover-lookup-art-delete" type="button" ${actionAttribute} aria-label="${label}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg></button>`;
}

const COVER_CHECK_BADGES = {
  right: { label: 'Checked', variant: 'info' },
  wrong: { label: 'Wrong cover', variant: 'warning' },
  not_sure: { label: 'Not sure', variant: 'neutral' },
};

// What the background check said about a found cover, and why. It never stops the user from choosing it.
function buildCoverLookupCheckHtml(check) {
  const badge = COVER_CHECK_BADGES[check?.verdict];
  const reason = String(check?.reason || '').trim();
  if (!badge || !reason) return '';
  return `<span class="cover-lookup-art-check-result">${buildStatusBadgeHtml({ ...badge, size: 'compact' })}<span class="cover-lookup-art-check-reason" data-hover-label>${escapeHtml(reason)}</span></span>`;
}

const COVER_NOT_FOUND_STATES = ['not_found', 'released_without_cover'];

// What the cover check knows about the album's cover, at the top of Cover Look Up; '' while there is nothing to tell.
// shown.candidates: how many found covers the open window lists.
// The cover an id proves is the album's own, put in for an album that had none (cover_judgment_processor.py).
const COVER_CHECK_PUT_IN_REASON = "Put in this album's own cover.";

function buildCoverCheckBlockHtml(check, shown = {}) {
  const block = (title, message = '', detailsHtml = '', more = {}) => buildOnPageAlertHtml({
    severity: 'info', role: 'status', title, message, detailsHtml, compact: 'wrapped', ...more,
  });
  // Also for a cover the user chose: it is never replaced, so the other one is suggested here.
  if (check?.looks_wrong) return block('This cover looks wrong', `${check.looks_wrong} The suggested cover is marked below.`);
  if (COVER_NOT_FOUND_STATES.includes(check?.state)) {
    // The search found none it could put in, but one is listed here to choose.
    if (Number(shown.candidates || 0) > 0) return block('Cover found, not yet used', 'A possible cover is listed below.');
    const day = new Date(check.checked_at).toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' });
    const site = /^https:\/\/(?:www\.)?([^/?#]+)/.exec(check.page_url || '')?.[1];
    return block('Found no cover for the album', `Searched on ${day}.`, site
      ? `<a class="ui-text-link" href="${escapeHtml(check.page_url)}" target="_blank" rel="noopener noreferrer">Source: ${escapeHtml(site)}</a>` : '');
  }
  if (check?.state === 'not_sure' && check.other_recording) {
    // The shared service link: it shows the service's badge, and nothing for an address that is no page of it.
    const link = (url, subject, text) => ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', href: url || '', subject, text });
    const { url, own_url: ownUrl } = check.other_recording;
    return block('Cover of another recording', check.reason,
      [link(ownUrl, 'this album', 'This album on MusicBrainz'), link(url, 'the other recording', 'The other recording on MusicBrainz')].filter(Boolean).join(' '));
  }
  if (check?.state === 'not_sure') return block('Not sure about the cover', check.reason);
  if (check?.state === 'not_checked' && check.reason) return block('Cover not checked', check.reason);
  if (check?.state === 'confirmed' && check.reason) {
    // One Undo at a time: covers added beside the album's own are taken back first (buildAddedCoversBlockHtml).
    // Another cover was there before, and Undo brings it back (undoAddedCovers).
    const replaced = Boolean(check.put_in && check.candidate_cover_ref);
    // A cover the app changed by itself is undone within a week (check.undo_until); after that the notice only tells it.
    const title = replaced ? 'Cover replaced' : check.reason === COVER_CHECK_PUT_IN_REASON ? 'Cover found' : 'Cover checked';
    return block(title, check.reason, '', check.put_in && check.can_undo !== false && !Number(check.added_covers || 0)
      ? { actionsPlacement: 'inline', actionsHtml: undoAppCoversButtonHtml(replaced ? 'Brings the old cover back and keeps it as your choice.' : '') } : {});
  }
  if (check?.asked) return block('Cover check waiting', check.can_check
    ? 'This album is next in line. Open Cover Look Up again later to see the result.'
    : 'This album is looked at once cover checks are on again.');
  return '';
}

function undoAppCoversButtonHtml(title = '') {
  return ButtonComponent.renderButton({
    label: 'Undo', variant: 'secondary', size: 'small', attributes: { 'data-undo-added-covers': '1', ...(title ? { title } : {}) },
  });
}

// Covers of the album's other editions that the app added, with the way back to the album's own cover alone.
function buildAddedCoversBlockHtml(check) {
  const covers = Number(check?.added_covers || 0);
  if (!covers || !check.kept_selection_id) return '';
  return buildOnPageAlertHtml({
    severity: 'info', role: 'status', compact: 'wrapped', title: 'This album was released with different covers', actionsPlacement: 'inline',
    message: `${covers === 1 ? 'A cover of another edition was' : `${covers} covers of other editions were`} added.`,
    actionsHtml: undoAppCoversButtonHtml(),
  });
}

// Undo keeps the cover the album had, brings back the one that was replaced as wrong, or leaves none where the app put in
// the first one: saved like any choice, so nothing is put in again. The files stay.
async function undoAddedCovers() {
  const { modal } = state.coverLookup;
  const { coverCheck } = modal;
  const id = coverCheck?.kept_selection_id;
  if (!(id || coverCheck?.put_in) || (!id && coverCheck.can_undo === false) || modal.saving || isCoverLookupMutationBlockingControls()) return;
  const replacedRef = id ? '' : String(coverCheck.candidate_cover_ref || '');
  const kept = id
    ? [orderedCoverSelectionEntry(modal.album?.selected_covers?.find((cover) => cover.selection_id === id) || { selection_id: id })]
    : replacedRef ? [{ key: `local:${replacedRef}`, reference: { kind: 'local', candidate_cover_ref: replacedRef } }] : [];
  const { orderedCoverSelections: before, savedCoverStackSize } = modal;
  // A second try is the same change: the server tells when the first was saved after all.
  coverCheck.undoMutationId ||= crypto.randomUUID();
  modal.orderedCoverSelections = kept;
  modal.noCoverChosen = !kept.length;
  // The cover the app put in is no recorded choice, but there is one to clear.
  if (!kept.length) modal.savedCoverStackSize = 1;
  modal.orderedCoverMutationId = coverCheck.undoMutationId;
  if (!await saveOrderedCoverSelection() && state.coverLookup.modal === modal && modal.orderedCoverSelections === kept) {
    modal.orderedCoverSelections = before;
    modal.noCoverChosen = false;
    modal.savedCoverStackSize = savedCoverStackSize;
    modal.orderedCoverMutationId = '';
    renderCoverLookupModal();
  }
}

// "Check cover": the user doubts this album's cover, or wants one that was not found searched for again.
async function requestCoverLookupCheck() {
  const { modal } = state.coverLookup;
  const { album, coverCheck: before } = modal;
  if (!album || !before?.can_check || before.asked) return;
  modal.coverCheck = { ...before, state: 'waiting', asked: true };
  renderCoverLookupModal();
  try {
    const response = await fetch('/utilities/cover-lookup/check', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ album }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'The cover check could not be started.');
  } catch (error) {
    if (modal.album !== album) return;
    modal.coverCheck = before;
    modal.statusText = error.message;
    modal.statusTone = 'error';
    renderCoverLookupModal();
  }
}

function buildCoverLookupCard(item, kind = 'local', prioritizeRemotePreview = false) {
  const resolution = item?.resolution || ((item?.width && item?.height) ? `${item.width}x${item.height}` : 'Unknown');
  const isRemoteKind = kind === 'remote' || kind === 'saved-remote';
  const isPastedKind = kind === 'pasted';
  const isOtherRemoteArt = isRemoteKind && String(item?.art_kind || 'cover') !== 'cover';
  const isSelectableOtherRemoteArt = isOtherRemoteArt && isSelectableRemoteCoverCandidate(item);
  // UI-14 (owner): the other artbox's art is dimmed and cannot be chosen.
  const artboxStore = coverLookupArtboxStore();
  const inOtherArtbox = artboxStore.holdsInOtherArtbox(item, kind);
  const previewFallbackImageUrl = '/static/images/remote-preview-unavailable-card.webp';
  // The provider badge opens a popover with the provider's terms and a link to the release.
  const sourceBadge = isRemoteKind ? buildCoverSourceBadgeHtml({
    source: item?.source,
    placement: 'inline',
    albumUrl: item?.album_url,
    imageUrl: item?.url,
    artist: item?.artist || state.coverLookup.modal.album?.display_artist || state.coverLookup.modal.album?.album_artist,
    album: item?.album || state.coverLookup.modal.album?.display_title || state.coverLookup.modal.album?.name,
  }) : '';
  const remoteSourceLabel = getRemoteCoverSourceLabel(item?.source, item?.source_label);
  const selectionKey = kind === 'local'
    ? `local:${String(item?.candidate_cover_ref || '')}`
    : kind === 'pasted'
      ? `pasted:${String(item?.id || '')}`
      : String(item?.id || '').trim()
        ? `remote:${String(item.id)}`
        : `remote-url:${normalizeCoverLookupCandidateUrl(item?.url)}`;
  const orderedSelections = Array.isArray(state.coverLookup.modal.orderedCoverSelections)
    ? state.coverLookup.modal.orderedCoverSelections : [];
  // An artbox's numbers and three-cover limit count only its own selection.
  const numberedSelection = usesNumberedCoverLookupSelection();
  const orderedSelectionIndex = numberedSelection
    ? orderedSelections.findIndex((entry) => entry?.key === selectionKey) : -1;
  const orderedLimitReached = numberedSelection && orderedSelections.length >= 3;
  const imageUrl = kind === 'remote'
    ? buildRemoteCoverLookupDisplayUrl(item, item?.thumbnail_url || item?.url || '', item?.id || item?.url || '', { preview: true })
    : kind === 'saved-remote'
      ? buildRemoteCoverLookupDisplayUrl(item, item?.thumbnail_url || item?.url || '', `saved:${item?.id || item?.url || ''}`, { preview: true })
      : kind === 'pasted'
        ? String(item?.object_url || coverLookupPastedImageUrl(item)).trim()
      : String(item?.preview_url || '').trim() || buildCoverUrl(item?.display_cover_ref || item?.candidate_cover_ref || '', {
        size: 480,
        revision: localCardImageRevision(item),
        preferRevision: true,
      });
  const fullImageUrl = kind === 'remote'
    ? buildRemoteCoverLookupDisplayUrl(item, item?.url || item?.thumbnail_url || '', `full:${item?.id || item?.url || ''}`)
    : kind === 'saved-remote'
      ? buildRemoteCoverLookupDisplayUrl(item, item?.url || item?.thumbnail_url || '', `full:saved:${item?.id || item?.url || ''}`)
      : kind === 'pasted'
        ? String(item?.object_url || coverLookupPastedImageUrl(item)).trim()
      : String(item?.preview_url || '').trim() || buildCoverUrl(item?.display_cover_ref || item?.candidate_cover_ref || '', { revision: localCardImageRevision(item), preferRevision: true });
  const legacyIsActive = !inOtherArtbox && (kind === 'local'
    ? (!state.coverLookup.modal.selectedRemoteId && (
      String(state.coverLookup.modal.pendingLocalRef || '')
        ? coverLookupLocalPathMatches(state.coverLookup.modal.pendingLocalRef, item?.candidate_cover_ref)
        : !String(state.coverLookup.modal.pendingPastedImageId || '')
          && coverLookupLocalPathMatches(item?.candidate_cover_ref, getCoverLookupActiveLocalRef())
    ))
    : kind === 'pasted'
      ? (!String(state.coverLookup.modal.selectedRemoteId || '') && !String(state.coverLookup.modal.pendingLocalRef || '') && state.coverLookup.modal.pendingPastedImageId === String(item?.id || ''))
    : kind === 'saved-remote'
      ? (
        !String(state.coverLookup.modal.selectedRemoteId || '')
        && !String(state.coverLookup.modal.pendingLocalRef || '')
        && !String(state.coverLookup.modal.pendingPastedImageId || '')
        && !String(state.coverLookup.modal.activeLocalSelectionRef || '')
        // UI-3 (owner): the selection never moves on its own. Until LOCAL has loaded, nothing reads "Selected";
        // then an active local file wins and the linked remote cover is selected only when none is.
        && state.coverLookup.modal.localInventoryLoaded === true
      )
      : ((!isOtherRemoteArt || isSelectableOtherRemoteArt)
        && state.coverLookup.modal.selectedRemoteId === String(item?.id || '')));
  // Covers of other editions often have the album's own title: the year tells them apart.
  const editionYear = kind === 'remote' && String(item?.id || '').startsWith('edition:') && item.year ? ` (${item.year})` : '';
  // A numbered selection marks its cards; one cover is marked by the single choice.
  const isActive = !inOtherArtbox && (numberedSelection
    ? orderedSelectionIndex >= 0 : legacyIsActive && !isNoCoverLookupChoice());
  const isSuggested = kind === 'local' || kind === 'pasted'
    ? isSuggestedCoverLookupCard(kind, kind === 'local' ? item?.candidate_cover_ref : item?.id)
    : kind === 'remote'
    && Boolean(String(state.coverLookup.modal.suggestedRemoteId || ''))
    && String(item?.id || '') === String(state.coverLookup.modal.suggestedRemoteId || '');
  const itemIdentity = kind === 'local'
    ? String(item?.candidate_cover_ref || '')
    : kind === 'pasted'
      ? String(item?.id || '')
      : String(item?.id || item?.url || '');
  const itemKeyAttr = itemIdentity
    ? `data-cover-lookup-item-key="${escapeHtml(`${kind}:${itemIdentity}`)}"`
    : '';
  const otherRemoteArtAttr = isOtherRemoteArt ? 'data-cover-lookup-other-remote-art="1"' : '';
  const selectAttr = inOtherArtbox || (isOtherRemoteArt && !isSelectableOtherRemoteArt)
    ? ''
    : kind === 'pasted'
    ? `data-select-pasted-cover="${escapeHtml(item.id || '')}"`
    : kind === 'local'
    ? `data-select-local-cover="${escapeHtml(item.candidate_cover_ref || '')}"`
    : kind === 'saved-remote'
      ? 'data-cover-lookup-saved-remote="1"'
      : `data-select-remote-cover="${escapeHtml(item.id || '')}"`;
  const selectionKeyAttr = selectAttr ? `data-cover-selection-key="${escapeHtml(selectionKey)}"` : '';
  const localActiveAttr = kind === 'local' && isActive ? 'data-cover-lookup-local-active="1"' : '';
  const previewAlt = escapeHtml(item.filename || item.album || 'cover art');
  const albumLink = String(item?.album_url || '').trim();
  const previewAttrs = `data-cover-lookup-open-lightbox="1" data-cover-src="${escapeHtml(fullImageUrl)}" data-cover-preview-src="${escapeHtml(imageUrl)}" data-cover-alt="${previewAlt}"`;
  const lightboxDataAttrs = kind === 'saved-remote'
    ? `data-cover-lookup-open-lightbox="1" data-cover-src="${escapeHtml(fullImageUrl)}" data-cover-preview-src="${escapeHtml(imageUrl)}" data-cover-alt="${previewAlt}"`
    : `data-cover-src="${escapeHtml(fullImageUrl)}" data-cover-alt="${previewAlt}"`;
  const previewButtonLabel = 'Open full-size cover art';
  const previewLoadingAttrs = isRemoteKind && !prioritizeRemotePreview
    ? 'loading="lazy" fetchpriority="low"'
    : isRemoteKind
      ? 'loading="eager" fetchpriority="high"'
      : 'loading="eager"';
  const previewSourceAttr = kind === 'remote' && !prioritizeRemotePreview
    ? `data-cover-lookup-deferred-src="${escapeHtml(imageUrl)}"`
    : `src="${escapeHtml(imageUrl)}"`;
  const actionLabel = inOtherArtbox ? artboxStore.otherArtboxLabel : kind === 'saved-remote'
    ? (isActive ? 'Selected' : 'Linked remote cover')
    : (isActive ? (orderedSelectionIndex >= 0 ? `Selected ${orderedSelectionIndex + 1}` : 'Selected') : 'Select');
  // Ordered selection holds at most three covers; the others cannot be added until one is removed.
  const selectionLimited = orderedLimitReached && !isActive && !inOtherArtbox;
  // UI-14 (owner): hovering art held by the other artbox says how to free it, where it can be freed.
  const roleAttr = inOtherArtbox
    ? `role="group" aria-disabled="true"${artboxStore.otherArtboxHint ? ` title="${escapeHtml(artboxStore.otherArtboxHint)}"` : ''}`
    : isOtherRemoteArt && !isSelectableOtherRemoteArt
    ? 'role="group"'
    : `role="button" tabindex="${selectionLimited ? '-1' : '0'}"${selectionLimited ? ' aria-disabled="true"' : ''}`;
  const fallbackPreviewHtml = `
    <span class="cover-lookup-art-preview-fallback">
      <img src="${previewFallbackImageUrl}" alt="Remote preview unavailable" loading="eager" decoding="async">
    </span>
  `;
  return `
    <div class="cover-lookup-art-card-shell">
      <div class="cover-lookup-art-card ${isActive ? 'is-active' : ''} ${isSuggested ? 'is-suggested' : ''} ${selectionLimited ? 'is-selection-limited' : ''} ${inOtherArtbox ? 'is-disabled' : ''} ${isOtherRemoteArt && !isSelectableOtherRemoteArt ? 'is-preview-only' : ''}" ${roleAttr} ${selectAttr} ${selectionKeyAttr} ${otherRemoteArtAttr} ${itemKeyAttr} ${localActiveAttr} ${lightboxDataAttrs}>
        <span class="cover-lookup-art-preview${imageUrl ? ' is-loading' : ''}" aria-busy="${Boolean(imageUrl)}">
          ${fallbackPreviewHtml}
        ${imageUrl ? `<img class="cover-lookup-art-preview-image" ${previewSourceAttr} alt="${previewAlt}" ${previewLoadingAttrs} decoding="async" draggable="false" onload="var preview=this.parentElement; if(preview){ preview.classList.remove('is-loading'); preview.classList.remove('has-load-error'); preview.setAttribute('aria-busy', 'false'); }" onerror="this.style.display='none'; this.removeAttribute('src'); var preview=this.parentElement; if(preview){ preview.classList.remove('is-loading'); preview.classList.add('has-load-error'); preview.setAttribute('aria-busy', 'false'); }">` : ''}
          <button class="cover-lookup-art-preview-button" type="button" ${previewAttrs} aria-label="${previewButtonLabel}">
            <svg viewBox="0 0 24 24" focusable="false" aria-hidden="true">
              <path d="M10.5 4a6.5 6.5 0 1 0 4.07 11.57l4.43 4.43 1.41-1.41-4.43-4.43A6.5 6.5 0 0 0 10.5 4Zm0 2a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9Zm-.75 1.75h1.5v2h2v1.5h-2v2h-1.5v-2h-2v-1.5h2v-2Z" fill="currentColor"></path>
            </svg>
          </button>
          ${isActive ? `<span class="cover-lookup-art-check">${orderedSelectionIndex >= 0 ? orderedSelectionIndex + 1 : '&#10003;'}</span>` : ''}
          ${kind === 'local' ? buildCoverLookupArtDeleteButton(`data-delete-local-cover="${escapeHtml(item.candidate_cover_ref || '')}"`, 'Delete local cover art') : ''}
          ${isPastedKind ? buildCoverLookupArtDeleteButton(`data-remove-pasted-cover="${escapeHtml(item.id || '')}"`, 'Remove staged image') : ''}
        </span>
        <span class="cover-lookup-art-meta">
          <span class="cover-lookup-art-name" data-hover-label>${escapeHtml(item.relative_path || item.filename || item.album || (isPastedKind ? 'Pasted image' : 'Cover art'))}${escapeHtml(editionYear)}</span>
          <span class="cover-lookup-art-resolution">${escapeHtml(resolution)}</span>
          ${isRemoteKind ? `<span class="cover-lookup-art-source-row">${sourceBadge}<span class="cover-lookup-art-source" data-hover-label>${escapeHtml(remoteSourceLabel)}</span></span>` : ''}
          ${isRemoteKind ? buildCoverLookupCheckHtml(item?.check) : ''}
          ${(isRemoteKind || (isOtherRemoteArt && !isSelectableOtherRemoteArt)) && !inOtherArtbox ? '' : `<span class="cover-lookup-art-action-label">${actionLabel}</span>`}
        </span>
      </div>
    </div>
  `;
}

function getCoverLookupCandidateRenderGroup(item) {
  const lookupGroup = String(item?.lookup_group || 'services');
  const source = String(item?.source || '');
  const artKind = String(item?.art_kind || 'cover');
  if (lookupGroup === 'manual_links') {
    if (artKind === 'cover') return { key: 'manual-links', title: 'MANUAL LINKS' };
    if (artKind === 'other') {
      return { key: 'manual-links-other', title: 'MANUAL LINKS - OTHER REMOTE ART' };
    }
    return null;
  }
  if (source === 'discogs') {
    return ['cover', 'other'].includes(artKind)
      ? { key: 'discogs', title: 'Discogs', provider: 'discogs' }
      : null;
  }
  if (lookupGroup === 'cover_art_archive') {
    return ['cover', 'other'].includes(artKind)
      ? {
        key: 'cover-art-archive',
        title: 'Cover Art Archive',
        provider: 'cover_art_archive',
      }
      : null;
  }
  if (artKind === 'other' && !['discogs', 'cover_art_archive'].includes(source)) {
    return { key: 'other-cover-art', title: 'OTHER COVER ART' };
  }
  if (lookupGroup === 'services' && source !== 'discogs' && artKind === 'cover') {
    return { key: 'services', title: 'From services' };
  }
  return null;
}

function buildCoverLookupPossibleMatchesMarkup(possibleMatches) {
  const runs = [];
  possibleMatches.forEach((item) => {
    const group = getCoverLookupCandidateRenderGroup(item);
    if (!group) return;
    const previousRun = runs[runs.length - 1];
    if (previousRun?.group.key === group.key) {
      previousRun.items.push(item);
      return;
    }
    runs.push({ group, items: [item] });
  });
  // The leading card loads first, whichever provider group renders it.
  let prioritizedLeadingPreview = false;
  return runs.map(({ group, items }) => {
    const providerAttr = group.provider
      ? ` data-cover-lookup-provider-group="${group.provider}"`
      : '';
    const cards = items.map((item) => {
      const prioritize = !prioritizedLeadingPreview;
      prioritizedLeadingPreview = true;
      return buildCoverLookupCard(item, 'remote', prioritize);
    }).join('');
    return `<div class="cover-lookup-subsection-title">${group.title}</div><div class="cover-lookup-gallery"${providerAttr}>${cards}</div>`;
  }).join('');
}


function captureCoverLookupModalScrollAnchor(body) {
  if (!body) return null;
  const scrollTop = Number(body.scrollTop || 0);
  if (typeof body.getBoundingClientRect !== 'function' || typeof body.querySelectorAll !== 'function') {
    return { scrollTop, itemKey: '', offsetTop: 0 };
  }
  const viewport = body.getBoundingClientRect();
  const items = Array.from(body.querySelectorAll('[data-cover-lookup-item-key], [data-cover-lookup-scroll-key]'));
  const anchor = items.find((item) => {
    if (typeof item?.getBoundingClientRect !== 'function') return false;
    const rect = item.getBoundingClientRect();
    return rect.bottom > viewport.top && rect.top < viewport.bottom;
  });
  if (!anchor) return { scrollTop, itemKey: '', offsetTop: 0 };
  const itemKey = String(
    anchor.getAttribute('data-cover-lookup-item-key')
      || anchor.getAttribute('data-cover-lookup-scroll-key')
      || '',
  );
  return {
    scrollTop,
    itemKey,
    offsetTop: anchor.getBoundingClientRect().top - viewport.top,
  };
}

function restoreCoverLookupModalScrollAnchor(body, snapshot) {
  if (!body || !snapshot) return;
  body.scrollTop = Number(snapshot.scrollTop || 0);
  const itemKey = String(snapshot.itemKey || '');
  if (!itemKey || typeof body.getBoundingClientRect !== 'function' || typeof body.querySelectorAll !== 'function') return;
  const anchor = Array.from(
    body.querySelectorAll('[data-cover-lookup-item-key], [data-cover-lookup-scroll-key]'),
  ).find((item) => (
    String(item.getAttribute('data-cover-lookup-item-key') || item.getAttribute('data-cover-lookup-scroll-key') || '')
      === itemKey
  ));
  if (!anchor || typeof anchor.getBoundingClientRect !== 'function') return;
  const currentOffsetTop = anchor.getBoundingClientRect().top - body.getBoundingClientRect().top;
  body.scrollTop = Math.max(
    0,
    Number(snapshot.scrollTop || 0) + currentOffsetTop - Number(snapshot.offsetTop || 0),
  );
}

function coverLookupPatchKey(node) {
  if (node.nodeType !== 1) return '';
  const own = node.getAttribute('data-cover-lookup-item-key');
  if (own) return `card:${own}`;
  const shellKey = node.classList.contains('cover-lookup-art-card-shell')
    && node.firstElementChild?.getAttribute('data-cover-lookup-item-key');
  return shellKey ? `shell:${shellKey}` : '';
}

// Keep only a decoded image; deferred, loading, and failed nodes may never recover.
function keepsDecodedCoverLookupPreview(current, next) {
  const previewSource = (image) => image.getAttribute('data-cover-lookup-deferred-src') || image.getAttribute('src') || '';
  return !current.hasAttribute('data-cover-lookup-deferred-src') && current.complete && current.naturalWidth > 0
    && previewSource(current) === previewSource(next);
}

// `shown` holds every keyed card and shell of the whole render, so a card whose gallery moved (a progress block or
// a provider group appearing ahead of it, or its group run splitting) is moved, not rebuilt (FTC-COVERS-017, 036).
function patchCoverLookupChildren(parent, incomingParent, shown) {
  let cursor = parent.firstChild;
  Array.from(incomingParent.childNodes).forEach((next) => {
    const key = coverLookupPatchKey(next);
    const current = key ? shown.get(key) : cursor;
    shown.delete(key);
    const reusable = current && current.nodeName === next.nodeName && coverLookupPatchKey(current) === key
      && !(next.classList?.contains('cover-lookup-art-preview-image') && !keepsDecodedCoverLookupPreview(current, next));
    if (!reusable && !key && next.querySelector?.('[data-cover-lookup-item-key]')) {
      // A new container (such as a provider group's gallery) still takes the shown cards it lists.
      const container = parent.insertBefore(next.cloneNode(false), cursor);
      patchCoverLookupChildren(container, next, shown);
      return;
    }
    if (!reusable) {
      parent.insertBefore(next, cursor);
      return;
    }
    if (current === cursor) cursor = cursor.nextSibling;
    else parent.insertBefore(current, cursor);
    patchCoverLookupNode(current, next, shown);
  });
  while (cursor) {
    const stale = cursor;
    cursor = cursor.nextSibling;
    stale.remove();
  }
}

function patchCoverLookupNode(current, next, shown) {
  if (current.nodeType !== 1) {
    if (current.nodeValue !== next.nodeValue) current.nodeValue = next.nodeValue;
    return;
  }
  if (next.classList.contains('cover-lookup-art-preview-image')) {
    current.parentElement.classList.remove('is-loading');
    current.parentElement.setAttribute('aria-busy', 'false');
    return;
  }
  if (current.hasAttribute('data-cover-lookup-item-key')) {
    const markup = next.outerHTML;
    if (current.__coverLookupCardMarkup === markup) return;
    current.__coverLookupCardMarkup = markup;
  }
  Array.from(current.attributes).forEach(({ name }) => {
    if (!next.hasAttribute(name)) current.removeAttribute(name);
  });
  Array.from(next.attributes).forEach(({ name, value }) => {
    if (current.getAttribute(name) !== value) current.setAttribute(name, value);
  });
  patchCoverLookupChildren(current, next, shown);
}

function replaceCoverLookupModalMarkup(body, markup) {
  // Identical renders must not touch the DOM: rebuilding hovered cards restarts their transitions
  // and swallows the first click on controls such as the zoom button.
  if (body.__coverLookupMarkup === markup && body.firstElementChild
    && body.__coverLookupFirstElement === body.firstElementChild) return;
  if (body.firstChild) {
    // Candidate polls land several times a second while a search runs. Patch the shown nodes by card key so a
    // pressed card stays mounted (Chromium drops a click whose press target was detached) and decoded previews
    // never reload.
    const incoming = document.createElement('template');
    incoming.innerHTML = markup;
    const shown = new Map();
    body.querySelectorAll('[data-cover-lookup-item-key]').forEach((card) => {
      shown.set(coverLookupPatchKey(card), card);
      const shellKey = coverLookupPatchKey(card.parentElement);
      if (shellKey) shown.set(shellKey, card.parentElement);
    });
    patchCoverLookupChildren(body, incoming.content, shown);
  } else {
    body.innerHTML = markup;
  }
  body.querySelectorAll?.('[data-cover-lookup-item-key]').forEach((card) => {
    if (!card.__coverLookupCardMarkup) card.__coverLookupCardMarkup = String(card.outerHTML || '');
  });
  body.__coverLookupMarkup = markup;
  body.__coverLookupFirstElement = body.firstElementChild;
}

function formatCoverLookupImageCount(count) {
  const safeCount = Math.max(0, Number(count || 0) || 0);
  return `${safeCount} ${safeCount === 1 ? 'image' : 'images'}`;
}

// BUGFIX-19 (owner): the album's selected cover is known before the folder listing, so its card shows
// that picture at once while the rest are still placeholders. A notification's album names it by its preview.
function buildCoverLookupSelectedCoverPreviewUrl(album) {
  const coverRef = String(album?.cover_ref || '').trim();
  return coverRef
    ? buildCoverUrl(coverRef, { size: 480, revision: albumCoverUrlRevision(album) })
    : String(album?.cover_preview_url || '').trim();
}

function buildCoverLookupGalleryLoadingCards(section, count, firstPreviewUrl = '') {
  return Array.from({ length: Math.max(0, Number(count || 0) || 0) }, (_, index) => `
    <div class="cover-lookup-art-card-shell is-loading" data-cover-lookup-loading-section="${section}" aria-hidden="true">
      <div class="cover-lookup-art-card">
        <span class="cover-lookup-art-preview">${index === 0 && firstPreviewUrl ? `<img class="cover-lookup-art-preview-image" src="${escapeHtml(firstPreviewUrl)}" alt="" decoding="async">` : ''}</span>
        <span class="cover-lookup-task-loading-line is-title"></span>
        <span class="cover-lookup-task-loading-line"></span>
      </div>
    </div>
  `).join('');
}

function buildCoverLookupGalleryLoadingMarkup(modalState) {
  const album = modalState?.album || {};
  const localCount = buildCoverLookupSelectedCoverPreviewUrl(album)
    && !String(album.remote_cover_url || album.remote_cover_thumbnail_url || '').trim() ? 1 : 0;
  // REMOTE holds only the album's saved remote cover. Candidates, known or not yet, have their placeholders in
  // their own place under POSSIBLE MATCHES (FTC-COVERS-062, COVER-LOOKUP-INSTANT-01).
  const remoteCount = String(album.remote_cover_url || album.remote_cover_thumbnail_url || '').trim() ? 1 : 0;
  const section = (title, key, count) => count > 0 ? `
    <section class="cover-lookup-section">
      <h4 class="cover-lookup-section-title">${title} · ${formatCoverLookupImageCount(count)}</h4>
      <div class="cover-lookup-gallery cover-lookup-gallery-loading">
        ${buildCoverLookupGalleryLoadingCards(
          key,
          count,
          key === 'local' ? buildCoverLookupSelectedCoverPreviewUrl(album) : '',
        )}
      </div>
    </section>
  ` : '';
  // Owner (2026-11-18): an album without a cover opens straight into its empty state, with nothing blinking;
  // the static heading is what that state keeps once the listing answers.
  const localMarkup = section('LOCAL', 'local', localCount) || `
    <section class="cover-lookup-section cover-lookup-gallery-resolving">
      <h4 class="cover-lookup-section-title">LOCAL</h4>
    </section>
  `;
  return `<div role="status" aria-label="Loading cover art">
    ${localMarkup}
    ${section('REMOTE', 'remote', remoteCount)}
  </div>`;
}

// The magnifier that opens a Cover Look Up card full size; album and collection cards share it (owner 2026-11-17).
function buildCoverLookupPreviewButtonHtml(attributes, label) {
  return `<button class="cover-lookup-art-preview-button" type="button" ${attributes} aria-label="${escapeHtml(label)}">
            <svg viewBox="0 0 24 24" focusable="false" aria-hidden="true">
              <path d="M10.5 4a6.5 6.5 0 1 0 4.07 11.57l4.43 4.43 1.41-1.41-4.43-4.43A6.5 6.5 0 0 0 10.5 4Zm0 2a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9Zm-.75 1.75h1.5v2h2v1.5h-2v2h-1.5v-2h-2v-1.5h2v-2Z" fill="currentColor"></path>
            </svg>
          </button>`;
}

function buildCustomCollectionCoverLookupCard(item) {
  if (!String(item?.image_url || '').trim()) return '';
  const label = String(item?.filename || 'Collection artwork');
  return `<div class="cover-lookup-art-card-shell">
    <div class="cover-lookup-art-card is-active" data-cover-lookup-item-key="collection:current">
      <span class="cover-lookup-art-preview">
        <img class="cover-lookup-art-preview-image" src="${escapeHtml(item.image_url)}" alt="${escapeHtml(label)}">
        ${buildCoverLookupPreviewButtonHtml(`data-cover-lookup-open-lightbox="1" data-cover-src="${escapeHtml(item.image_url)}" data-cover-alt="${escapeHtml(label)}"`, 'Open full-size cover art')}
        <span class="cover-lookup-art-check">&#10003;</span>
        <button class="cover-lookup-art-delete" type="button" data-delete-custom-collection-artwork="1" aria-label="Delete collection artwork">&#128465;</button>
      </span>
      <span class="cover-lookup-art-meta"><span class="cover-lookup-art-name">${escapeHtml(label)}</span><span class="cover-lookup-art-action-label">Current cover</span></span>
    </div>
  </div>`;
}

function buildCustomCollectionCoverLookupComposer(modalState) {
  const attachments = Array.isArray(modalState.manualImageAttachments)
    ? modalState.manualImageAttachments : [];
  const disabled = Boolean(modalState.manualBusy);
  const extractDisabled = disabled || (!String(modalState.manualUrlText || '').trim() && !attachments.length);
  return `<div class="cover-lookup-manual-add" data-cover-lookup-scroll-key="manual-add">
    <div class="cover-lookup-manual-row" data-cover-lookup-drop-zone="1">
      <div class="cover-lookup-manual-content">
        <div class="cover-lookup-manual-attachments" ${attachments.length ? '' : 'hidden'}>${attachments.map((item) => `
          <span class="cover-lookup-manual-attachment" data-cover-lookup-pending-attachment="${escapeHtml(item.id || '')}" title="${escapeHtml(item.filename || 'Image')}">
            <img src="${escapeHtml(item.object_url || item.data_url || '')}" alt="">
            <button type="button" data-remove-cover-lookup-pending-attachment="${escapeHtml(item.id || '')}" aria-label="Remove ${escapeHtml(item.filename || 'image')}">×</button>
          </span>`).join('')}</div>
        <textarea class="cover-lookup-manual-input" id="cover-lookup-pasted-urls" rows="1" placeholder="Paste an image or a direct image URL here" ${disabled ? 'disabled' : ''}>${escapeHtml(modalState.manualUrlText || '')}</textarea>
      </div>
      <input type="file" accept="image/*" multiple data-cover-lookup-file-input hidden ${disabled ? 'disabled' : ''}>
      <button class="cover-lookup-manual-open" type="button" data-choose-cover-lookup-files="1" aria-label="Add image" ${disabled ? 'disabled' : ''}><span aria-hidden="true">+</span><span>Add image</span></button>
    </div>
    <div class="cover-lookup-manual-actions">
      ${ButtonComponent.renderButton({ label: 'Extract images', variant: 'secondary', className: 'cover-lookup-manual-submit', disabled: extractDisabled, attributes: { 'data-add-cover-lookup-remote': '1' } })}
      ${modalState.manualStatusText ? `<span class="cover-lookup-manual-status is-${escapeHtml(modalState.manualStatusTone || 'neutral')}" role="${String(modalState.manualStatusTone || '') === 'error' ? 'alert' : 'status'}">${escapeHtml(modalState.manualStatusText)}</span>` : ''}
    </div>
  </div>`;
}

function renderCustomCollectionCoverLookupModal(els, modalState) {
  const name = String(modalState.collectionName || '').trim();
  // Owner 2026-11-17: the name and "Custom collection" ran together; a bold dot separates them.
  if (els.subtitle) els.subtitle.innerHTML = `<span>${escapeHtml(name)}</span><span class="cover-lookup-modal-subtitle-separator" aria-hidden="true"> • </span><span class="cover-lookup-modal-subtitle-meta">Custom collection</span>`;
  if (els.status) els.status.textContent = '';
  // Fewer parts than the album version: the dialog sizes to its content (owner 2026-11-16).
  els.overlay.classList?.toggle?.('is-custom-collection', true);
  const current = buildCustomCollectionCoverLookupCard(modalState.localCovers?.[0]);
  const staged = (Array.isArray(modalState.pastedImages) ? modalState.pastedImages : [])
    .map(item => buildCoverLookupCard(item, 'pasted')).join('');
  const linked = (Array.isArray(modalState.possibleMatches) ? modalState.possibleMatches : [])
    .map(item => buildCoverLookupCard(item, 'remote')).join('');
  replaceCoverLookupModalMarkup(els.body, `<section class="cover-lookup-section">
    <div class="cover-lookup-gallery">${current}${staged}${linked}${!current && !staged && !linked ? '<div class="cover-lookup-empty">Add an image for this collection.</div>' : ''}</div>
    ${buildCustomCollectionCoverLookupComposer(modalState)}
  </section>`);
  if (els.findBetter) {
    els.findBetter.hidden = true;
    els.findBetter.disabled = true;
  }
  if (els.saveRemote) {
    els.saveRemote.hidden = false;
    els.saveRemote.disabled = !String(modalState.pendingPastedImageId || '');
  }
  scheduleDeferredCoverLookupPreviews(els.body);
}

function renderCoverLookupModal() {
  const els = getCoverLookupModalElements();
  if (!els.overlay || !els.body) return;
  const modalState = state.coverLookup.modal;
  if (String(modalState.collectionName || '').trim()) {
    renderCustomCollectionCoverLookupModal(els, modalState);
    return;
  }
  els.overlay.classList?.toggle?.('is-custom-collection', false);
  const manualInputSession = String(coverLookupModalSession);
  const preserveManualInput = els.pastedUrls?.dataset?.coverLookupSession === manualInputSession;
  const restoreManualInputFocus = preserveManualInput && document.activeElement === els.pastedUrls;
  const manualSelectionStart = restoreManualInputFocus ? els.pastedUrls.selectionStart : null;
  const manualSelectionEnd = restoreManualInputFocus ? els.pastedUrls.selectionEnd : null;
  if (preserveManualInput && typeof els.pastedUrls.value === 'string') {
    modalState.manualUrlText = els.pastedUrls.value;
  }
  // The first render of an opening goes to the top, so it measures nothing: it runs inside the opening click,
  // where reading the previous opening's cards forced a page layout (owner, 11-29).
  const openingFirstRender = modalState.initialScrollPending === true && modalState.initialScrollTop == null;
  const scrollAnchor = modalState.loading || openingFirstRender
    ? null
    : captureCoverLookupModalScrollAnchor(els.body);
  const album = modalState.album;
  if (els.subtitle) {
    els.subtitle.innerHTML = buildCoverLookupAlbumSubtitleHtml(album);
  }
  // Every real file shows on every layout, byte-identical copies included.
  const localCovers = Array.isArray(modalState.localCovers) ? modalState.localCovers : [];
  const compact = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const pastedImages = Array.isArray(modalState.pastedImages) ? modalState.pastedImages : [];
  const manualImageAttachments = Array.isArray(modalState.manualImageAttachments)
    ? modalState.manualImageAttachments : [];
  const manualPendingCount = Math.max(0, Number(modalState.manualPendingCount || 0) || 0);
  const manualStatusText = String(modalState.manualStatusText || '');
  const otherArt = Array.isArray(modalState.otherArt) ? modalState.otherArt : [];
  const remoteCover = modalState.remoteCover && typeof modalState.remoteCover === 'object' ? modalState.remoteCover : null;
  const possibleMatches = Array.isArray(modalState.possibleMatches) ? modalState.possibleMatches : [];
  const archiveMatches = possibleMatches.filter((item) => String(item?.lookup_group || '') === 'cover_art_archive');
  const task = (state.coverLookup.tasks || []).find((item) => String(item?.id || '') === String(modalState.taskId || '')) || null;
  const showCaaEmptyNotice = Boolean(task?.caa_empty_notice) && !archiveMatches.length;
  const taskRunning = Boolean(task && ['pending', 'running'].includes(String(task.status || '')));
  if (els.status) {
    if (!taskRunning && !modalState.failureNotice && String(modalState.statusTone || '') !== 'error') {
      els.status.textContent = String(modalState.statusText || '');
    } else {
      els.status.innerHTML = buildCoverLookupModalStatusHtml(taskRunning);
    }
  }
  const searchControlsDisabled = Boolean(taskRunning || modalState.manualBusy);
  const searchControlsDisabledAttr = searchControlsDisabled ? 'disabled' : '';
  const manualInputDisabled = searchControlsDisabled;
  const manualInputDisabledAttr = manualInputDisabled ? 'disabled' : '';
  const manualSearchDisabled = searchControlsDisabled
    || (!String(modalState.manualUrlText || '').trim() && !manualImageAttachments.length);
  const extractImagesButton = ButtonComponent.renderButton({
    label: 'Extract images',
    variant: 'secondary',
    className: 'cover-lookup-manual-submit',
    disabled: manualSearchDisabled,
    attributes: { 'data-add-cover-lookup-remote': '1' },
  });
  const googleSearchUrl = buildCoverLookupImageSearchUrl('google', album);
  const yandexSearchUrl = buildCoverLookupImageSearchUrl('yandex', album);
  const progressMarkup = taskRunning
    ? `
        <div class="cover-lookup-search-progress" role="status" aria-live="polite">
          <div class="cover-lookup-search-progress-copy">Search is in progress. You can use results as they arrive, browse other pages, and will be notified when we are done.</div>
          <div class="cover-lookup-search-progress-bar" aria-hidden="true">
            <span class="cover-lookup-search-progress-fill" style="width:${Math.max(8, Math.min(100, Number(task.progress || 0)))}%"></span>
          </div>
          <div class="cover-lookup-search-progress-label">${escapeHtml(task.progress_label || 'Searching...')}</div>
        </div>`
    : '';
  const possibleMatchesMarkup = possibleMatches.length
    ? `
        ${buildCoverLookupPossibleMatchesMarkup(possibleMatches)}
        ${showCaaEmptyNotice ? `<div class="cover-lookup-subsection-title">Cover Art Archive</div><div class="cover-lookup-empty">We cannot guarantee Cover Art Archive results. Its API is flaky, you can try doing the same search later and might see good matches here</div>` : ''}
      `
    : '';
  // NEW-003: a local-art problem is a compact alert right after the LOCAL heading, expanding to its text on
  // hover or focus; the section itself never moves or changes shape.
  const galleryErrorMarkup = modalState.galleryError
    ? buildSmallAlertHtml({ severity: 'warning', message: modalState.galleryError, focusable: true, className: 'cover-lookup-local-alert' }) : '';
  const localInventoryUnknown = Boolean((modalState.galleryError || modalState.localInventoryPending) && !modalState.localInventoryLoaded);
  // The album's own selected local cover is known before the listing arrives.
  const expectedLocalCount = String(modalState.album?.cover_ref || '').trim() && !remoteCover ? 1 : 0;
  const galleryLoadingMarkup = modalState.loading ? buildCoverLookupGalleryLoadingMarkup(modalState) : '';
  // Until the gallery answers, each candidate the notification counted and the page does not know yet holds one
  // placeholder in POSSIBLE MATCHES, where its card lands: never more placeholders than cards.
  const pendingMatchCount = modalState.loading
    ? Math.max(0, (Number(modalState.expectedRemoteCount || 0) || 0) - possibleMatches.length) : 0;
  const shownMatchCount = possibleMatches.length + pendingMatchCount;
  // The second artbox's art is never checked.
  const coverCheck = coverLookupArtboxStore().showsGalleryCover ? modalState.coverCheck : null;
  const checkCoverButton = coverCheck?.can_check ? ButtonComponent.renderButton({
    label: COVER_NOT_FOUND_STATES.includes(coverCheck.state) ? 'Search again' : 'Check cover', variant: 'secondary', size: 'small', disabled: Boolean(coverCheck.asked), attributes: { 'data-check-cover': '1' },
  }) : '';
  replaceCoverLookupModalMarkup(els.body, `
    ${buildCoverCheckBlockHtml(coverCheck, { candidates: possibleMatches.length })}
    ${buildAddedCoversBlockHtml(coverCheck)}
    ${galleryLoadingMarkup || `
    <section class="cover-lookup-section">
      <div class="cover-lookup-section-heading">
        <h4 class="cover-lookup-section-title">LOCAL${localInventoryUnknown && !localCovers.length ? '' : ` · ${formatCoverLookupImageCount(localCovers.length)}`}</h4>
        ${galleryErrorMarkup}
        ${checkCoverButton}
      </div>
      <div class="cover-lookup-gallery${!localCovers.length && localInventoryUnknown && expectedLocalCount ? ' cover-lookup-gallery-loading' : ''}">${localCovers.length ? localCovers.map((item) => buildCoverLookupCard(item, 'local')).join('') : localInventoryUnknown && expectedLocalCount ? buildCoverLookupGalleryLoadingCards('local', expectedLocalCount, buildCoverLookupSelectedCoverPreviewUrl(modalState.album)) : `<div class="cover-lookup-empty">${localInventoryUnknown ? 'Local cover art is not listed yet.' : 'No local cover art found in this album folder.'}</div>`}</div>
      ${pastedImages.length || manualPendingCount ? `<div class="cover-lookup-subsection-title">PASTED IMAGES</div><div class="cover-lookup-gallery${manualPendingCount ? ' cover-lookup-gallery-loading' : ''}">${pastedImages.map((item) => buildCoverLookupCard(item, 'pasted')).join('')}${buildCoverLookupGalleryLoadingCards('pasted', manualPendingCount)}</div>` : ''}
      ${otherArt.length ? `<div class="cover-lookup-subsection-title">Other art</div><div class="cover-lookup-gallery">${otherArt.map((item) => buildCoverLookupCard(item, 'local')).join('')}</div>` : ''}
    </section>
    ${remoteCover ? `<section class="cover-lookup-section">
      <h4 class="cover-lookup-section-title">REMOTE · ${formatCoverLookupImageCount(1)}</h4>
      <div class="cover-lookup-gallery">${buildCoverLookupCard(remoteCover, 'saved-remote')}</div>
    </section>` : ''}`}
    <section class="cover-lookup-section cover-lookup-results" data-search-started="${Boolean(task || modalState.candidateGeneration || possibleMatches.length)}">
      <div class="cover-lookup-section-heading">
        <h4 class="cover-lookup-section-title">${shownMatchCount || taskRunning || showCaaEmptyNotice ? `POSSIBLE MATCHES · ${formatCoverLookupImageCount(shownMatchCount)}` : 'ADD COVER ART'}</h4>
      </div>
      ${possibleMatchesMarkup}
      ${pendingMatchCount ? `<div class="cover-lookup-gallery cover-lookup-gallery-loading">${buildCoverLookupGalleryLoadingCards('possible-matches', pendingMatchCount)}</div>` : ''}
      ${progressMarkup}
        <div class="cover-lookup-manual-add" data-cover-lookup-scroll-key="manual-add">
        <div class="cover-lookup-manual-divider" aria-hidden="true"></div>
        <div class="cover-lookup-subsection-title">MANUAL SEARCH</div>
        <div class="cover-lookup-search-shortcuts">
          <a class="cover-lookup-search-chip is-google" href="${googleSearchUrl}" target="_blank" rel="noreferrer"><img class="cover-lookup-search-chip-logo" src="/static/images/google.ico" alt=""><span>Google</span><span class="cover-lookup-external-marker" aria-hidden="true">↗</span></a>
          <a class="cover-lookup-search-chip is-yandex" href="${yandexSearchUrl}" target="_blank" rel="noreferrer"><img class="cover-lookup-search-chip-logo" src="/static/images/yandex.ico" alt=""><span>Yandex</span><span class="cover-lookup-external-marker" aria-hidden="true">↗</span></a>
        </div>
        <div class="cover-lookup-manual-row" data-cover-lookup-drop-zone="1">
          <div class="cover-lookup-manual-content">
            <div class="cover-lookup-manual-attachments" ${manualImageAttachments.length ? '' : 'hidden'}>
              ${manualImageAttachments.map((item) => `
                <span class="cover-lookup-manual-attachment" data-cover-lookup-pending-attachment="${escapeHtml(item.id || '')}" title="${escapeHtml(item.filename || 'Image')}">
                  <img src="${escapeHtml(item.object_url || item.data_url || '')}" alt="">
                  ${ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: `Remove ${item.filename || 'image'}`, presentation: 'bare', attributes: { 'data-remove-cover-lookup-pending-attachment': item.id || '' } })}
                </span>
              `).join('')}
            </div>
            <textarea class="cover-lookup-manual-input" id="cover-lookup-pasted-urls" rows="1" placeholder="Paste an image or a direct image or album link" ${manualInputDisabledAttr}>${escapeHtml(modalState.manualUrlText || '')}</textarea>
          </div>
          <input type="file" accept="image/*" multiple data-cover-lookup-file-input hidden ${manualInputDisabledAttr}>
          <button class="cover-lookup-manual-open" type="button" data-choose-cover-lookup-files="1" aria-label="Add image" ${manualInputDisabledAttr}><span aria-hidden="true">+</span><span>Add image</span></button>
        </div>
        <div class="cover-lookup-manual-actions">
          ${extractImagesButton}
          ${manualStatusText ? `<span class="cover-lookup-manual-status is-${escapeHtml(modalState.manualStatusTone || 'neutral')}" role="${String(modalState.manualStatusTone || '') === 'error' ? 'alert' : 'status'}">${escapeHtml(manualStatusText)}</span>` : ''}
        </div>
        </div>
      </section>
    `);
  const renderedManualInput = document.getElementById('cover-lookup-pasted-urls');
  if (preserveManualInput && renderedManualInput && renderedManualInput !== els.pastedUrls) {
    renderedManualInput.replaceWith(els.pastedUrls);
  } else if (renderedManualInput) {
    renderedManualInput.dataset.coverLookupSession = manualInputSession;
  }
  if (restoreManualInputFocus) {
    els.pastedUrls.focus({ preventScroll: true });
    els.pastedUrls.setSelectionRange(manualSelectionStart, manualSelectionEnd);
  }
  // Owner (11-08): on web and mobile the gallery opens at the top, with LOCAL first even when it is empty.
  // Later renders (local inventory or candidates arriving) keep it there until the user scrolls.
  // With a suggested cover it opens on that one instead, all of its card in view. One that arrives later is shown
  // the same way, once in an opening and only while the user has not scrolled.
  const userScrolledSinceOpen = modalState.initialScrollTop != null
    && Math.abs(Number(els.body.scrollTop || 0) - Number(modalState.initialScrollTop)) > 2;
  if (userScrolledSinceOpen) modalState.initialScrollPending = modalState.suggestionScrollPending = false;
  const placesOpening = modalState.initialScrollPending === true && !modalState.loading;
  const suggestedCard = !modalState.loading && (placesOpening || modalState.suggestionScrollPending)
    ? els.body.querySelector('[data-select-remote-cover].is-suggested') : null;
  if (placesOpening) els.body.scrollTop = 0;
  else restoreCoverLookupModalScrollAnchor(els.body, scrollAnchor);
  suggestedCard?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  // The first render without a suggestion knows its place; asking the page for it would force a layout.
  if (suggestedCard || (modalState.suggestionScrollPending && scrollAnchor)) {
    modalState.initialScrollTop = Number(els.body.scrollTop || 0);
  } else if (placesOpening) modalState.initialScrollTop = 0;
  if (suggestedCard) modalState.suggestionScrollPending = false;
  if (placesOpening && !modalState.localInventoryPending) modalState.initialScrollPending = false;
  scheduleDeferredCoverLookupPreviews(els.body);
  markCoverLookupArtboxPictures(els.body);
  if (!modalState.loading) revealMatchedCoverLookupCard(els.body);
  if (els.saveRemote) {
    syncCoverLookupManualControlsUi();
    syncCoverLookupSaveButton();
  }
}

const coverLookupTasksRequestSequences = { replace: 0, refresh: 0, append: 0, active: 0 };

function updateCoverLookupNotificationCounts(data) {
  if (!Number.isFinite(Number(data?.total_count))) return;
  state.coverLookup.notificationCounts = {
    total_count: Math.max(0, Number(data.total_count || 0)),
    active_count: Math.max(0, Number(data.active_count || 0)),
    finished_count: Math.max(0, Number(data.finished_count || 0)),
  };
}

async function loadCoverLookupNotificationCounts(options = {}) {
  try {
    const response = await fetch('/utilities/cover-lookup/tasks/counts', {
      headers: { Accept: 'application/json' },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to load cover lookup notification counts');
    }
    updateCoverLookupNotificationCounts(data);
    if (data.membership_revision) {
      state.coverLookup.tasksMembershipRevision = String(data.membership_revision);
    }
    renderCoverLookupDrawer({
      taskIds: Array.isArray(options.taskIds) ? options.taskIds : [],
    });
  } catch (error) {
    console.warn('[AlbumHaven][CoverLookup] Failed to load notification counts.', error);
    if (options.toast !== false) {
      showToast(error.message || 'Failed to load cover lookup notification counts.', 'error', 2800);
    }
  }
}

function mergeCoverLookupTaskSummaries(
  incomingTasks,
  mode,
  removedTaskIds = [],
  authoritativeHasNextPage = false,
  replaceAuthoritativePage = false,
) {
  const current = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
  const currentById = new Map(current.map((task) => [String(task?.id || ''), task]));
  const incoming = reconcileCoverLookupOptimisticIdentityTasks(
    mergeCoverLookupTasksWithNotifications(incomingTasks),
  ).map((task) => {
    const currentTask = currentById.get(String(task?.id || ''));
    const currentSearchGeneration = String(currentTask?.search_generation || '').trim();
    const incomingSearchGeneration = String(task?.search_generation || '').trim();
    if (currentTask && currentSearchGeneration !== incomingSearchGeneration) {
      const currentCreatedAt = coverLookupCandidateTimestamp(currentTask.created_at);
      const incomingCreatedAt = coverLookupCandidateTimestamp(task.created_at);
      if (!(currentCreatedAt > 0 && incomingCreatedAt > currentCreatedAt)) return currentTask;
      forgetCoverLookupRemoteSave(String(task?.id || ''));
    }
    if (isStalePendingRemoteSaveUpdate(task)) {
      return currentTask || task;
    }
    if (
      String(currentTask?.status || '') === 'running'
      && String(task?.status || '') === 'pending'
      && currentSearchGeneration === incomingSearchGeneration
    ) {
      return currentTask;
    }
    return task;
  });
  if (mode === 'replace') return incoming;
  const incomingIds = new Set(incoming.map((task) => String(task?.id || '')).filter(Boolean));
  const removedIds = new Set(removedTaskIds.map((taskId) => String(taskId || '')).filter(Boolean));
  const mergeSource = mode === 'refresh' && replaceAuthoritativePage
    ? (authoritativeHasNextPage ? current.slice(incoming.length) : [])
    : current;
  const remaining = mergeSource.filter((task) => {
    const taskId = String(task?.id || '');
    return !incomingIds.has(taskId) && !removedIds.has(taskId);
  });
  if (mode === 'active') {
    const currentIds = new Set(current.map((task) => String(task?.id || '')).filter(Boolean));
    const incomingById = new Map(incoming.map((task) => [String(task?.id || ''), task]));
    const newTasks = incoming.filter((task) => !currentIds.has(String(task?.id || '')));
    return [
      ...current.map((task) => {
        const update = incomingById.get(String(task?.id || ''));
        return update ? { ...task, ...update } : task;
      }),
      ...newTasks,
    ];
  }
  return mode === 'append' ? [...remaining, ...incoming] : [...incoming, ...remaining];
}

function getMountedTerminalCoverLookupTaskIds() {
  if (!state.coverLookup.drawerOpen) return [];
  const tasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
  const maximumStart = Math.max(0, tasks.length - COVER_LOOKUP_TASK_RENDER_LIMIT);
  const start = Math.min(
    maximumStart,
    Math.max(0, Number(state.coverLookup.taskRenderWindowStart || 0)),
  );
  return tasks
    .slice(start, start + COVER_LOOKUP_TASK_RENDER_LIMIT)
    .filter((task) => !['pending', 'running'].includes(String(task?.status || '')))
    .map((task) => String(task?.id || '').trim())
    .filter(Boolean);
}

function buildCoverLookupDrawerTaskSnapshot(task) {
  return {
    id: task.id,
    status: task.status,
    progress: task.progress,
    progress_label: task.progress_label,
    message: task.message,
    result_kind: task.result_kind,
    artist: task.artist,
    album: task.album,
    year: task.year,
    notification_action_taken: Boolean(task.notification_action_taken),
    current_user_cover_preview_url: String(task.current_user_cover_preview_url || ''),
    possible_match_count: Number(task.possible_match_count || 0),
    candidate_updated_at: String(task.candidate_updated_at || ''),
    job_kind: String(task.job_kind || ''),
    selected_candidate_id: task.selected_candidate_id,
    possible_match_ids: buildCoverLookupCandidateSnapshot(task),
    updated_albums_count: Array.isArray(task.updated_albums) ? task.updated_albums.length : 0,
  };
}

async function loadCoverLookupTasks(options = {}) {
  const activeOnly = options.activeOnly === true;
  const append = options.append === true;
  const requestMode = activeOnly
    ? 'active'
    : append
      ? 'append'
      : options.mergeFirstPage === true
        ? 'refresh'
        : 'replace';
  const requestSequence = ++coverLookupTasksRequestSequences[requestMode];
  if (!activeOnly && !append) {
    state.coverLookup.tasksLoadFailed = false;
    if (!state.coverLookup.tasksHydrated && !(state.coverLookup.tasks || []).length) {
      renderCoverLookupDrawer({ preserveInteraction: false });
    }
  }
  const tasksBeforeRequest = state.coverLookup.tasks;
  const remoteSavesBeforeRequest = new Set(coverLookupPendingRemoteSaves.values());
  try {
    const params = new URLSearchParams({ limit: '50' });
    if (activeOnly) {
      params.set('active_only', 'true');
      const mountedTerminalTaskIds = getMountedTerminalCoverLookupTaskIds();
      if (mountedTerminalTaskIds.length) {
        params.set('task_ids', mountedTerminalTaskIds.join(','));
      }
    }
    if (append && state.coverLookup.tasksNextCursor) {
      params.set('cursor', state.coverLookup.tasksNextCursor);
    }
    const response = await fetch(`/utilities/cover-lookup/tasks?${params.toString()}`, {
      headers: { Accept: 'application/json' },
    });
    const data = await response.json().catch(() => ({}));
    if (requestSequence !== coverLookupTasksRequestSequences[requestMode]) return;
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to load cover lookups');
    }
    // A poll that repeats the answer already applied to these very tasks and counts changes
    // nothing, so it skips the per-task merge, snapshots and updates over every loaded task.
    // Reconciliation and remote saves wait on the next answer, so they take the full path.
    const appliedActiveAnswer = activeOnly ? {
      answer: JSON.stringify(data),
      tasks: tasksBeforeRequest,
      counts: state.coverLookup.notificationCounts,
      membershipRevision: state.coverLookup.tasksMembershipRevision,
    } : null;
    if (appliedActiveAnswer && state.coverLookup.tasks === tasksBeforeRequest
        && !state.coverLookup.notificationReconciliationPending && !coverLookupPendingRemoteSaves.size
        && Object.entries(appliedActiveAnswer).every(([key, value]) => lastAppliedActiveCoverLookupAnswer?.[key] === value)) {
      stopCoverLookupPollingIfIdle();
      return true;
    }
    const previousActiveTaskIds = activeOnly
      ? new Set(
        (tasksBeforeRequest || [])
          .filter((task) => ['pending', 'running'].includes(String(task?.status || '')))
          .map((task) => String(task?.id || ''))
          .filter(Boolean),
      )
      : new Set();
    const previousNotificationTotal = Number(state.coverLookup.notificationCounts?.total_count);
    const previousMembershipRevision = String(
      state.coverLookup.tasksMembershipRevision || '',
    );
    const responseMembershipRevision = String(data.membership_revision || '');
    updateCoverLookupNotificationCounts(data);
    if (responseMembershipRevision) {
      state.coverLookup.tasksMembershipRevision = responseMembershipRevision;
    }
    const notificationCountDecrease = Number.isFinite(previousNotificationTotal)
      && Number.isFinite(Number(data.total_count))
      ? Math.max(0, previousNotificationTotal - Number(data.total_count))
      : 0;
    if (
      notificationCountDecrease > 0
      && (activeOnly || options.replaceAuthoritativePage === true)
    ) {
      state.coverLookup.notificationReconciliationPending = true;
      state.coverLookup.notificationReconciliationRemovedCount = (
        Number(state.coverLookup.notificationReconciliationRemovedCount || 0)
        + notificationCountDecrease
      );
    }
    let incomingTasks = Array.isArray(data.tasks) ? data.tasks : [];
    let tasksNextCursor = String(data.next_cursor || '') || null;
    const currentTaskIds = new Set(
      (state.coverLookup.tasks || []).map((task) => String(task?.id || '')).filter(Boolean),
    );
    const notificationMembershipReplacement = activeOnly
      && Number.isFinite(previousNotificationTotal)
      && Number(data.total_count) <= previousNotificationTotal
      && incomingTasks.some((task) => !currentTaskIds.has(String(task?.id || '')));
    if (notificationMembershipReplacement) {
      state.coverLookup.notificationReconciliationPending = true;
      state.coverLookup.notificationReconciliationMembershipChanged = true;
    }
    if (
      requestMode !== 'replace'
      && options.replaceAuthoritativePage !== true
      && previousMembershipRevision
      && responseMembershipRevision
      && responseMembershipRevision !== previousMembershipRevision
    ) {
      state.coverLookup.notificationReconciliationPending = true;
      state.coverLookup.notificationReconciliationMembershipChanged = true;
    }
    const notificationReconciliationPending = options.replaceAuthoritativePage !== true
      && state.coverLookup.notificationReconciliationPending === true;
    const authoritativeLoadedCount = Math.min(
      Math.max(0, Number(options.authoritativeLoadedCount || 0)),
      Math.max(0, Number(data.total_count || 0)),
    );
    const removedTaskIds = new Set(
      (options.removedTaskIds || []).map((taskId) => String(taskId || '')).filter(Boolean),
    );
    const removedTaskReappeared = incomingTasks.some(
      (task) => removedTaskIds.has(String(task?.id || '')),
    );
    const reconcileLoadedPages = options.replaceAuthoritativePage === true
      && (
        !removedTaskIds.size
        || removedTaskReappeared
        || Number(state.coverLookup.notificationReconciliationRemovedCount || 0)
          > removedTaskIds.size
        || state.coverLookup.notificationReconciliationMembershipChanged === true
      );
    while (
      requestMode === 'refresh'
      && reconcileLoadedPages
      && tasksNextCursor
      && incomingTasks.length < authoritativeLoadedCount
    ) {
      const pageParams = new URLSearchParams({ limit: '50', cursor: tasksNextCursor });
      const pageResponse = await fetch(`/utilities/cover-lookup/tasks?${pageParams.toString()}`, {
        headers: { Accept: 'application/json' },
      });
      const pageData = await pageResponse.json().catch(() => ({}));
      if (requestSequence !== coverLookupTasksRequestSequences[requestMode]) return;
      if (!pageResponse.ok || !pageData.ok) {
        throw new Error(pageData.error || 'Failed to load cover lookups');
      }
      incomingTasks = [
        ...incomingTasks,
        ...(Array.isArray(pageData.tasks) ? pageData.tasks : []),
      ];
      tasksNextCursor = String(pageData.next_cursor || '') || null;
    }
    const incomingTaskIds = new Set(
      incomingTasks.map((task) => String(task?.id || '')).filter(Boolean),
    );
    const missingActiveTaskIds = activeOnly
      ? new Set(Array.from(previousActiveTaskIds).filter((taskId) => !incomingTaskIds.has(taskId)))
      : new Set();
    const missingActiveTask = missingActiveTaskIds.size > 0;
    const nextTasks = mergeCoverLookupTaskSummaries(
      incomingTasks,
      requestMode,
      options.removedTaskIds,
      Boolean(tasksNextCursor),
      options.replaceAuthoritativePage === true,
    );
    const completesInitialHydration = !activeOnly && !state.coverLookup.tasksHydrated;
    if (!activeOnly) {
      state.coverLookup.tasksHydrated = true;
      state.coverLookup.tasksLoadFailed = false;
    }
    if (requestMode !== 'active') {
      state.coverLookup.tasksNextCursor = tasksNextCursor;
    }
    const previousTasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
    const previousTaskSnapshots = previousTasks.map(buildCoverLookupDrawerTaskSnapshot);
    const nextTaskSnapshots = nextTasks.map(buildCoverLookupDrawerTaskSnapshot);
    const sameTaskOrder = previousTaskSnapshots.length === nextTaskSnapshots.length
      && previousTaskSnapshots.every((task, index) => task.id === nextTaskSnapshots[index]?.id);
    const changedTaskIds = sameTaskOrder
      ? nextTaskSnapshots
        .filter((task, index) => JSON.stringify(task) !== JSON.stringify(previousTaskSnapshots[index]))
        .map((task) => String(task.id || ''))
        .filter(Boolean)
      : [];
    const snapshot = JSON.stringify(nextTaskSnapshots);
    const tasksChanged = snapshot !== state.coverLookup.tasksSnapshot;
    state.coverLookup.tasks = nextTasks;
    if (completesInitialHydration || (tasksChanged && (!sameTaskOrder || changedTaskIds.length))) {
      renderCoverLookupDrawer({ taskIds: changedTaskIds });
    }
    nextTasks.forEach((task) => {
      applyCoverLookupTaskUpdates(task);
    });
    if (!activeOnly && !tasksNextCursor && coverLookupPendingRemoteSaves.size) {
      // A task gone from the complete list can never report its end; stop holding the album for it.
      const listedIds = new Set(nextTasks.map((task) => String(task?.id || '')));
      coverLookupPendingRemoteSaves.forEach((save, id) => {
        if (save.mutation && remoteSavesBeforeRequest.has(save) && !listedIds.has(id)) forgetCoverLookupRemoteSave(id);
      });
    }
    const modalTaskId = String(state.coverLookup.modal.taskId || '');
    // Other notifications changing must not re-render or reload the open lookup.
    const modalTaskSnapshot = (snapshots) => JSON.stringify(snapshots.find((task) => String(task?.id || '') === modalTaskId) || null);
    const modalTaskChanged = Boolean(modalTaskId)
      && modalTaskSnapshot(previousTaskSnapshots) !== modalTaskSnapshot(nextTaskSnapshots);
    if (modalTaskId && tasksChanged && modalTaskChanged) {
      const task = nextTasks.find((item) => String(item?.id || '') === modalTaskId);
      if (task) {
        logCoverLookupTaskDebug('Task poll update.', task);
        const taskStatus = String(task.status || '');
        const candidateSource = getCoverLookupCandidateSource(
          task,
          state.coverLookup.modal.candidateSnapshot,
        );
        const terminalTask = ['completed', 'failed', 'canceled'].includes(taskStatus);
        const terminalCandidatesPending = terminalTask
          && Number(task.possible_match_count || 0) > (candidateSource?.candidates.length || 0);
        if (terminalCandidatesPending && options.refreshModalGallery !== false) {
          await refreshCoverLookupGallery(false, { includeLocal: !state.coverLookup.modal.localInventoryLoaded, coalesce: true });
        } else {
          applyCoverLookupTaskModalStatus(task);
          applyCoverLookupCandidateSource(candidateSource);
          const partialCandidatesAdvanced = ['pending', 'running'].includes(taskStatus)
            && (
              Number(task.possible_match_count || 0) > (candidateSource?.candidates.length || 0)
              || coverLookupCandidateTimestamp(task.candidate_updated_at)
                > coverLookupCandidateTimestamp(state.coverLookup.modal.candidateSnapshot?.updated_at)
            );
          if (partialCandidatesAdvanced) {
            await refreshCoverLookupGallery(false, { coalesce: true });
          } else if (terminalTask) {
            if (options.refreshModalGallery !== false) {
              await refreshCoverLookupGallery(false, { coalesce: true });
            } else {
              renderCoverLookupModal();
            }
          } else if (Array.isArray(task.updated_albums) && task.updated_albums.length) {
            if (Number(task.progress || 0) >= 100) {
              await refreshCoverLookupGallery(false, { coalesce: true });
            } else {
              renderCoverLookupModal();
            }
          } else {
            renderCoverLookupModal();
          }
        }
      }
    }
    state.coverLookup.tasksSnapshot = snapshot;
    stopCoverLookupPollingIfIdle();
    if (appliedActiveAnswer && !missingActiveTask && !notificationReconciliationPending) {
      lastAppliedActiveCoverLookupAnswer = {
        answer: appliedActiveAnswer.answer,
        tasks: state.coverLookup.tasks,
        counts: state.coverLookup.notificationCounts,
        membershipRevision: state.coverLookup.tasksMembershipRevision,
      };
    }
    if (missingActiveTask || notificationReconciliationPending) {
      const loadedTaskCount = (state.coverLookup.tasks || []).length;
      const loadedTasksMatchAuthoritativeCount = (
        state.coverLookup.notificationReconciliationMembershipChanged !== true
        && !state.coverLookup.tasksNextCursor
        && loadedTaskCount === Number(data.total_count)
      );
      const reconciled = await loadCoverLookupTasks({
        toast: false,
        mergeFirstPage: Number(data.total_count) > 0,
        removedTaskIds: notificationReconciliationPending
          ? Array.from(missingActiveTaskIds)
          : [],
        replaceAuthoritativePage: notificationReconciliationPending,
        authoritativeLoadedCount: loadedTasksMatchAuthoritativeCount ? 0 : loadedTaskCount,
        refreshModalGallery: options.refreshModalGallery,
      });
      if (notificationReconciliationPending && reconciled) {
        state.coverLookup.notificationReconciliationPending = false;
        state.coverLookup.notificationReconciliationRemovedCount = 0;
        state.coverLookup.notificationReconciliationMembershipChanged = false;
      }
    }
    return true;
  } catch (error) {
    if (requestSequence !== coverLookupTasksRequestSequences[requestMode]) return;
    if (!activeOnly) state.coverLookup.tasksLoadFailed = true;
    console.warn('[AlbumHaven][CoverLookup] Failed to load lookup tasks.', error);
    renderCoverLookupDrawer({ preserveInteraction: false });
    if (options.toast !== false) {
      showToast(error.message || 'Failed to load cover lookups.', 'error', 2800);
    }
    return false;
  }
}

let coverLookupPollingRequest = null;
let coverLookupBackgroundPollTicks = 0;
let coverLookupPollInFlight = false;
let lastAppliedActiveCoverLookupAnswer = null;
let coverLookupHistoryRequest = null;
let coverLookupDrawerScrollRenderTimer = 0;

async function loadNextCoverLookupTaskPage(options = {}) {
  if (!state.coverLookup.tasksNextCursor) return;
  if (coverLookupHistoryRequest) return coverLookupHistoryRequest;
  const request = loadCoverLookupTasks({ ...options, append: true });
  coverLookupHistoryRequest = request;
  try {
    return await request;
  } finally {
    if (coverLookupHistoryRequest === request) coverLookupHistoryRequest = null;
  }
}

function handleCoverLookupDrawerScroll(event) {
  const body = event?.currentTarget || document.getElementById('cover-lookup-drawer-body');
  if (!body || !state.coverLookup.drawerOpen) return Promise.resolve();
  const tasks = Array.isArray(state.coverLookup.tasks) ? state.coverLookup.tasks : [];
  const nextWindow = getCoverLookupTaskRenderWindow(tasks, body);
  if (coverLookupDrawerScrollRenderTimer && typeof window.clearTimeout === 'function') {
    window.clearTimeout(coverLookupDrawerScrollRenderTimer);
    coverLookupDrawerScrollRenderTimer = 0;
  }
  const renderWindowChanged = nextWindow.start !== Number(state.coverLookup.taskRenderWindowStart || 0);
  if (renderWindowChanged && !captureCoverLookupDrawerScrollAnchor(body)?.taskId) {
    // No row is on screen to anchor to; the immediate render must not search for one again.
    renderCoverLookupDrawerScrollWindow(null);
  } else if (renderWindowChanged && typeof window.setTimeout === 'function') {
    coverLookupDrawerScrollRenderTimer = window.setTimeout(() => {
      coverLookupDrawerScrollRenderTimer = 0;
      if (state.coverLookup.drawerOpen) {
        renderCoverLookupDrawerScrollWindow();
      }
    }, 120);
  }
  const remaining = Number(body.scrollHeight || 0)
    - Number(body.scrollTop || 0)
    - Number(body.clientHeight || 0);
  const prefetchThreshold = Math.max(600, Number(body.clientHeight || 0) * 2);
  if (remaining > prefetchThreshold || !state.coverLookup.tasksNextCursor) return Promise.resolve();
  return loadNextCoverLookupTaskPage({ toast: false });
}

async function loadCoverLookupTasksForPolling(options = {}) {
  if (coverLookupPollingRequest) return coverLookupPollingRequest;
  const request = loadCoverLookupTasks({ ...options, activeOnly: true });
  coverLookupPollingRequest = request;
  try {
    return await request;
  } finally {
    if (coverLookupPollingRequest === request) {
      coverLookupPollingRequest = null;
    }
  }
}

// Only a running lookup task earns the fast poll, since the task list is all the poll reads. A stored candidate
// snapshot can still read "running" days after its search ended (sandbox2, 11-28: a /tasks request every
// 100 ms for as long as that album's Cover Look Up stayed open); the stalled-snapshot refresh below handles it.
function hasActiveCoverLookupWork() {
  const active = (status) => ['pending', 'running'].includes(String(status || ''));
  // Constant answers first: this runs every 100 ms, and the loaded list can hold 1,000 tasks.
  return Number(state.coverLookup.notificationCounts?.active_count || 0) > 0
    || (state.coverLookup.tasks || []).some((task) => active(task?.status));
}

// A persisted snapshot can claim "running" after its task ended. Its gallery is refreshed once per distinct
// snapshot, not on every tick, so a stale status cannot drive endless gallery reloads.
function takeStalledCoverLookupSnapshotRefresh(modalOpen) {
  const snapshot = state.coverLookup.modal.candidateSnapshot;
  const modalTask = getCoverLookupTaskById(state.coverLookup.modal.taskId);
  const stalledSnapshotToken = ['pending', 'running'].includes(String(snapshot?.status || ''))
    ? `${state.coverLookup.modal.taskId}|${snapshot?.search_generation || ''}|${snapshot?.revision || ''}|${snapshot?.updated_at || ''}`
    : '';
  if (
    !modalOpen
    || ['pending', 'running'].includes(String(modalTask?.status || ''))
    || !stalledSnapshotToken
    || stalledSnapshotToken === state.coverLookup.modal.refreshedStalledSnapshotToken
  ) return false;
  state.coverLookup.modal.refreshedStalledSnapshotToken = stalledSnapshotToken;
  return true;
}

function ensureCoverLookupPolling() {
  if (state.coverLookup.pollingTimer) return;
  state.coverLookup.pollingTimer = window.setInterval(async () => {
    if (coverLookupPollInFlight) return;
    const modalOpen = !document.getElementById('cover-lookup-modal')?.hidden;
    // Owner (11-16): only running work needs the fast poll; back-to-back polls slowed every open lookup.
    let pollTasks = true;
    const modalGalleryFailed = Boolean(coverLookupGalleryFailedAlbum)
      && coverLookupGalleryFailedAlbum === state.coverLookup.modal.album;
    if (!modalOpen || modalGalleryFailed || !hasActiveCoverLookupWork()) {
      coverLookupBackgroundPollTicks += 1;
      pollTasks = coverLookupBackgroundPollTicks >= 25;
      if (pollTasks) coverLookupBackgroundPollTicks = 0;
    } else {
      coverLookupBackgroundPollTicks = 0;
    }
    // A stalled snapshot's one gallery refresh does not wait for the task poll's cadence.
    const refreshStalledSnapshot = takeStalledCoverLookupSnapshotRefresh(modalOpen);
    if (!pollTasks && !refreshStalledSnapshot) return;
    coverLookupPollInFlight = true;
    try {
      if (pollTasks) await loadCoverLookupTasksForPolling({ toast: false });
      if (refreshStalledSnapshot || takeStalledCoverLookupSnapshotRefresh(modalOpen)) {
        await refreshCoverLookupGallery(false);
      }
    } finally {
      coverLookupPollInFlight = false;
    }
  }, 100);
}

function stopCoverLookupPollingIfIdle() {
  const modalOpen = !document.getElementById('cover-lookup-modal')?.hidden;
  const shouldKeepPolling = Boolean(state.coverLookup.drawerOpen || modalOpen
    || (state.coverLookup.tasks || []).some((task) => ['pending', 'running'].includes(String(task?.status || ''))));
  if (shouldKeepPolling) return;
  if (state.coverLookup.pollingTimer) {
    window.clearInterval(state.coverLookup.pollingTimer);
    state.coverLookup.pollingTimer = 0;
    coverLookupBackgroundPollTicks = 0;
  }
}

function collectManualCoverLookupUrls() {
  const input = document.getElementById('cover-lookup-pasted-urls');
  const rawText = String(input?.value || state.coverLookup.modal.manualUrlText || '').trim();
  state.coverLookup.modal.manualUrlText = rawText;
  return rawText.split(/\s+/).map((item) => item.trim()).filter(Boolean);
}

function coverLookupTaskOwnsAlbum(task, album) {
  const taskAlbum = task?.album_payload;
  if (!taskAlbum || typeof taskAlbum !== 'object') return false;
  const albumTrackSignature = buildTrackPathSignature(album);
  const taskTrackSignature = buildTrackPathSignature(taskAlbum);
  if (albumTrackSignature && taskTrackSignature) return albumTrackSignature === taskTrackSignature;
  const normalize = (value) => String(value || '').trim().toLowerCase();
  const albumArtist = normalize(album?.album_artist || album?.artist);
  const taskArtist = normalize(taskAlbum.album_artist || taskAlbum.artist);
  const albumName = normalize(album?.name || album?.album);
  const taskName = normalize(taskAlbum.name || taskAlbum.album);
  if (!albumArtist || !taskArtist || !albumName || !taskName) return false;
  return albumArtist === taskArtist
    && albumName === taskName
    && normalize(album?.year) === normalize(taskAlbum.year)
    && normalize(album?.edition) === normalize(taskAlbum.edition);
}

function reusableCoverLookupTaskId(album) {
  const isTerminal = (task) => !task?.internal
    && ['completed', 'failed', 'canceled'].includes(String(task?.status || ''));
  const tasks = state.coverLookup.tasks || [];
  const modalTaskId = String(state.coverLookup.modal.taskId || '').trim();
  const modalTask = tasks.find((task) => String(task?.id || '') === modalTaskId);
  if (isTerminal(modalTask) && (
    coverLookupTaskOwnsAlbum(modalTask, album)
    || (!modalTask?.album_payload && state.coverLookup.modal.album === album)
  )) return modalTaskId;
  const matchingTask = tasks.find((task) => (
    isTerminal(task) && coverLookupTaskOwnsAlbum(task, album)
  ));
  return String(matchingTask?.id || '').trim();
}

function applyCoverLookupTaskUpdates(task, options = {}) {
  const taskId = String(task?.id || '');
  const mutation = coverLookupPendingRemoteSaves.get(taskId)?.mutation;
  if (!mutation || !['completed', 'failed', 'canceled'].includes(String(task?.status || ''))
      || isStalePendingRemoteSaveUpdate(task)) {
    applyCoverLookupTaskCoverUpdates(task, options);
    return;
  }
  const showLater = rewindLaterCoverLookupMutations(mutation);
  applyCoverLookupTaskCoverUpdates(task, options);
  showLater(String(task.status) === 'completed' ? task.updated_albums?.[0] : mutation.before?.album);
  releaseCoverLookupMutation(mutation);
}

function applyCoverLookupTaskCoverUpdates(task, options = {}) {
  const taskId = String(task?.id || '');
  const pendingRemoteSave = coverLookupPendingRemoteSaves.get(taskId);
  const taskStatus = String(task?.status || '');
  if (isStalePendingRemoteSaveUpdate(task)) return;
  if (pendingRemoteSave && ['failed', 'canceled'].includes(taskStatus)) {
    coverLookupPendingRemoteSaves.delete(taskId);
    dropPendingRemoteCoverCard(pendingRemoteSave.previousAlbum, taskId);
    restoreCoverLookupGalleryAfterRemoteSaveFailure(
      pendingRemoteSave.previousAlbum,
      pendingRemoteSave,
      taskId,
    );
    if (
      pendingRemoteSave.optimisticCover
      && state.coverLookup.optimisticAlbumCovers[pendingRemoteSave.signature] === pendingRemoteSave.optimisticCover
    ) {
      if (pendingRemoteSave.previousOptimisticCover) {
        state.coverLookup.optimisticAlbumCovers[pendingRemoteSave.signature] = (
          pendingRemoteSave.previousOptimisticCover
        );
      } else {
        delete state.coverLookup.optimisticAlbumCovers[pendingRemoteSave.signature];
      }
      syncCoverLookupAlbumReferences([pendingRemoteSave.previousAlbum]);
      refreshCoverLookupAlbumArtwork(pendingRemoteSave.previousAlbum, [pendingRemoteSave.previousAlbum]);
    }
    if (taskStatus === 'failed') {
      showToast(task.message || task.progress_label || 'Failed save selected cover art.', 'error', 5000);
    }
    return;
  }
  if (pendingRemoteSave && taskStatus === 'completed') {
    coverLookupPendingRemoteSaves.delete(taskId);
    // The server writes cover.jpg, or an album file that already holds this picture: the album's cover now.
    window.AlbumHavenAppCopy?.forgetCovers([
      pendingRemoteSave.savedCoverRef, task.matched_cover_ref, readCoverUrlReference(task.current_cover_preview_url),
    ]);
    if (task.matched_cover_ref) {
      dropPendingRemoteCoverCard(pendingRemoteSave.previousAlbum, taskId);
      selectMatchedExistingCoverLookupCard(pendingRemoteSave.previousAlbum, pendingRemoteSave.previousGallery, task.matched_cover_ref);
    } else if (getCoverLookupModalElements().overlay?.hidden === false
        && (state.coverLookup.modal.localCovers || []).some((cover) => cover?.pending_remote_save_task_id === taskId)) {
      // A lookup reopened before the worker wrote cover.jpg listed the folder as it was; read the saved one.
      void refreshCoverLookupGallery(false, { coalesce: true });
    }
  }
  if (!task || !Array.isArray(task.updated_albums) || !task.updated_albums.length) return;
  const signature = JSON.stringify({
    status: String(task.status || ''),
    progress: Number(task.progress || 0),
    updatedCount: task.updated_albums.length,
    finishedAt: String(task.finished_at || ''),
  });
  const previousSignature = state.coverLookup.appliedTaskUpdateSignatures[taskId] || '';
  if (!options.force && signature === previousSignature) return;
  state.coverLookup.appliedTaskUpdateSignatures[taskId] = signature;
  clearOptimisticAlbumCovers(task.updated_albums);
  markAlbumCoverRefsFresh(task.updated_albums);
  syncCoverLookupAlbumReferences(task.updated_albums);
  refreshCoverLookupAlbumArtwork(task.album_payload || state.coverLookup.modal.album || null, task.updated_albums);
}

let coverLookupGalleryRequest = 0;
let coverLookupGalleryRetryTimer = null;
let coverLookupModalSession = 0;
const coverLookupGalleryCache = new Map();
const coverLookupLocalInventoryMutations = new Map();

function buildCoverLookupGalleryCacheKey(album) {
  const requestKey = typeof getAlbumRequestKey === 'function' ? getAlbumRequestKey(album) : '';
  return String(requestKey || buildTrackPathSignature(album)).trim();
}

function sortCoverLookupLocalCovers(covers) {
  const sortKey = (cover) => {
    const coverRef = String(cover?.candidate_cover_ref || '');
    const width = Number(cover?.width || 0);
    const height = Number(cover?.height || 0);
    const isSquareish = typeof cover?.is_squareish === 'boolean'
      ? cover.is_squareish
      : width > 0 && height > 0 && Math.abs(width - height) / Math.max(width, height) <= 0.18;
    const explicitArea = cover?.area == null ? NaN : Number(cover.area);
    const explicitDepth = cover?.depth == null ? NaN : Number(cover.depth);
    return [
      isSquareish ? 0 : 1,
      -(Number.isFinite(explicitArea) ? explicitArea : width * height),
      Number.isFinite(explicitDepth) ? explicitDepth : 1,
      String(
        cover?.sort_relative_path
        || String(cover?.relative_path || cover?.filename || coverRef).toLowerCase(),
      ),
    ];
  };
  return Array.isArray(covers) ? covers.slice().sort((left, right) => {
    const leftKey = sortKey(left);
    const rightKey = sortKey(right);
    for (let index = 0; index < leftKey.length; index += 1) {
      if (leftKey[index] < rightKey[index]) return -1;
      if (leftKey[index] > rightKey[index]) return 1;
    }
    return 0;
  }) : [];
}

// One card per picture: the cover and its selected source are LOCAL however they are shaped, and any other
// non-square picture is OTHER ART (as the server lists them). A page's own pending save changes the selection
// before the folder listing does, so every gallery it shows or caches moves cards both ways by that rule: an
// OTHER ART card that became the selection into LOCAL, a non-square LOCAL card that stopped being it back to
// OTHER ART (owner 2026-12-07: no first paint in LOCAL), and never lists a picture twice.
function splitCoverLookupLocalArt(gallery) {
  if (!Array.isArray(gallery?.local_covers) || !Array.isArray(gallery.other_art)) return gallery;
  const selected = String(gallery.selected_source_cover_ref || '');
  const localRefs = new Set(gallery.local_covers.map(cover => String(cover?.candidate_cover_ref || '')));
  const listedInLocal = cover => localRefs.has(String(cover?.candidate_cover_ref || ''));
  const isSelection = cover => Boolean(cover?.is_active)
    || (Boolean(selected) && coverLookupLocalPathMatches(cover?.candidate_cover_ref, selected));
  const leaving = gallery.local_covers.filter(cover => cover?.is_squareish === false && !isSelection(cover));
  const moving = gallery.other_art.filter(cover => !listedInLocal(cover) && isSelection(cover));
  const otherArt = gallery.other_art.filter(cover => !listedInLocal(cover) && !isSelection(cover));
  if (!leaving.length && otherArt.length === gallery.other_art.length) return gallery;
  return {
    ...gallery,
    local_covers: [...moving, ...gallery.local_covers.filter(cover => !leaving.includes(cover))],
    other_art: [...otherArt, ...leaving],
  };
}

function cacheCoverLookupGalleryPayload(album, gallery) {
  const key = buildCoverLookupGalleryCacheKey(album);
  if (!key || !gallery || typeof gallery !== 'object') return;
  gallery = splitCoverLookupLocalArt(gallery);
  gallery = Array.isArray(gallery.local_covers)
    ? { ...gallery, local_covers: sortCoverLookupLocalCovers(gallery.local_covers) }
    : gallery;
  coverLookupGalleryCache.delete(key);
  coverLookupGalleryCache.set(key, JSON.parse(JSON.stringify(gallery)));
  if (coverLookupGalleryCache.size > 50) {
    coverLookupGalleryCache.delete(coverLookupGalleryCache.keys().next().value);
  }
}

function cachedCoverLookupGalleryPayload(album) {
  const cached = coverLookupGalleryCache.get(buildCoverLookupGalleryCacheKey(album));
  return cached ? JSON.parse(JSON.stringify(cached)) : null;
}

function reconcileCoverLookupLocalInventory(album, gallery, confirmLocalInventory) {
  const key = buildCoverLookupGalleryCacheKey(album);
  const mutation = coverLookupLocalInventoryMutations.get(key);
  if (!Array.isArray(gallery?.local_covers)) return gallery;
  if (gallery.local_inventory_complete === false) {
    const cached = cachedCoverLookupGalleryPayload(album);
    if (Array.isArray(cached?.local_covers)) {
      const incomingLocal = gallery.local_covers;
      const incomingOther = Array.isArray(gallery.other_art) ? gallery.other_art : [];
      const incoming = [...incomingLocal, ...incomingOther];
      const matchesIncoming = path => incoming.some(
        cover => coverLookupLocalPathMatches(cover?.candidate_cover_ref, path),
      );
      const mergeKnownMetadata = (cover, known) => {
        const previous = known.find(
          item => coverLookupLocalPathMatches(item?.candidate_cover_ref, cover?.candidate_cover_ref),
        );
        if (!previous) return cover;
        return {
          ...previous,
          ...cover,
          width: Number(cover?.width || 0) || previous.width,
          height: Number(cover?.height || 0) || previous.height,
          area: Number(cover?.area || 0) || previous.area,
          resolution: ['', 'Unknown'].includes(String(cover?.resolution || '').trim())
            ? previous.resolution || cover?.resolution
            : cover.resolution,
          relative_path: cover?.relative_path || previous.relative_path,
          sort_relative_path: cover?.sort_relative_path || previous.sort_relative_path,
          is_squareish: typeof cover?.is_squareish === 'boolean'
            ? cover.is_squareish : previous.is_squareish,
        };
      };
      gallery = {
        ...gallery,
        local_covers: [
          ...cached.local_covers.filter(cover => !matchesIncoming(cover?.candidate_cover_ref)),
          ...incomingLocal.map(cover => mergeKnownMetadata(cover, cached.local_covers)),
        ],
        other_art: [
          ...(Array.isArray(cached.other_art) ? cached.other_art : [])
            .filter(cover => !matchesIncoming(cover?.candidate_cover_ref)),
          ...incomingOther.map(cover => mergeKnownMetadata(cover, cached.other_art || [])),
        ],
      };
    }
    confirmLocalInventory = false;
  }
  if (!mutation) {
    return { ...gallery, local_covers: sortCoverLookupLocalCovers(gallery.local_covers) };
  }
  let localCovers = gallery.local_covers.slice();
  let otherArt = Array.isArray(gallery.other_art) ? gallery.other_art.slice() : [];
  const hasIncomingPath = path => localCovers.some((cover) => coverLookupLocalPathMatches(cover?.candidate_cover_ref, path));
  mutation.deletedPaths.forEach((path) => {
    if (hasIncomingPath(path) || otherArt.some((cover) => coverLookupLocalPathMatches(cover?.candidate_cover_ref, path))) {
      localCovers = localCovers.filter((cover) => !coverLookupLocalPathMatches(cover?.candidate_cover_ref, path));
      otherArt = otherArt.filter((cover) => !coverLookupLocalPathMatches(cover?.candidate_cover_ref, path));
    }
    // A listing can answer before the folder index catches up and still name the file once more: forget the
    // deletion only once no delete of that path awaits its answer.
    else if (confirmLocalInventory && !getCoverLookupAlbumMutations(album).some(
      (pending) => pending.deletedRef && coverLookupLocalPathMatches(pending.deletedRef, path),
    )) mutation.deletedPaths.delete(path);
  });
  const selectedPath = String(gallery.selected_source_cover_ref || gallery.active_cover_ref || '');
  // A save in flight, or a reply that still describes the replaced file, never confirms the new card.
  const confirms = (cover, path) => confirmLocalInventory && hasIncomingPath(path) && !cover?.pending_save
    && !coverLookupPendingRemoteSaves.get(cover?.pending_remote_save_task_id)?.mutation
    && (!cover?.cover_revision || localCovers.some((incoming) => {
      if (!coverLookupLocalPathMatches(incoming?.candidate_cover_ref, path)) return false;
      const revisions = [incoming?.sha256, incoming?.cover_revision].filter(Boolean);
      return !revisions.length || revisions.includes(cover.cover_revision);
    }));
  mutation.addedCovers.forEach((cover, path) => {
    if (confirms(cover, path)) {
      localCovers = localCovers.map((incoming) => {
        if (!coverLookupLocalPathMatches(incoming?.candidate_cover_ref, path)) return incoming;
        const width = Number(incoming?.width || 0) || Number(cover?.width || 0) || null;
        const height = Number(incoming?.height || 0) || Number(cover?.height || 0) || null;
        const incomingResolution = String(incoming?.resolution || '').trim();
        return {
          ...cover,
          ...incoming,
          // Confirmed: show the server-served revision, not the optimistic data URL or borrowed picture.
          preview_url: String(incoming?.preview_url || '').trim(),
          display_cover_ref: undefined,
          width,
          height,
          resolution: incomingResolution && incomingResolution !== 'Unknown'
            ? incomingResolution
            : String(cover?.resolution || '').trim() || (width && height ? `${width}x${height}` : 'Unknown'),
        };
      });
      mutation.addedCovers.delete(path);
      return;
    }
    localCovers = [cover, ...localCovers.filter((item) => !coverLookupLocalPathMatches(item?.candidate_cover_ref, path))];
  });
  // The listing confirms the selection only once no unconfirmed card of this page's own sits at that path: a
  // save in flight over cover.jpg is not confirmed by a listing that still names the replaced cover.jpg.
  if (confirmLocalInventory && mutation.selectedPath
      && hasIncomingPath(mutation.selectedPath)
      && coverLookupLocalPathMatches(selectedPath, mutation.selectedPath)
      && ![...mutation.addedCovers.keys()].some((path) => coverLookupLocalPathMatches(path, mutation.selectedPath))) {
    mutation.selectedPath = '';
  }
  const optimisticSelectedPath = mutation.selectedPath;
  const selectedInventoryPath = optimisticSelectedPath || selectedPath;
  if (selectedInventoryPath || mutation.addedCovers.size) {
    localCovers = localCovers.map((cover) => ({
      ...cover,
      is_active: coverLookupLocalPathMatches(cover?.candidate_cover_ref, selectedInventoryPath),
    }));
  }
  if (!mutation.addedCovers.size && !mutation.deletedPaths.size && !mutation.selectedPath) {
    coverLookupLocalInventoryMutations.delete(key);
  }
  return {
    ...gallery,
    local_covers: sortCoverLookupLocalCovers(localCovers),
    other_art: otherArt,
    ...(optimisticSelectedPath ? {
      active_cover_ref: optimisticSelectedPath,
      selected_source_cover_ref: optimisticSelectedPath,
      remote_cover: null,
    } : {}),
  };
}

function cacheOptimisticLocalCoverGallery(album, selectedCover) {
  const path = String(selectedCover?.candidate_cover_ref || '').trim();
  if (!path) return;
  const previousGallery = cachedCoverLookupGalleryPayload(album);
  const previousCovers = Array.isArray(previousGallery?.local_covers)
    ? previousGallery.local_covers : [];
  const existing = previousCovers.find((cover) => coverLookupLocalPathMatches(cover?.candidate_cover_ref, path));
  const width = Number(selectedCover?.width || 0) || null;
  const height = Number(selectedCover?.height || 0) || null;
  const key = buildCoverLookupGalleryCacheKey(album);
  const mutation = coverLookupLocalInventoryMutations.get(key)
    || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
  mutation.selectedPath = path;
  // A save in flight also replaces a listed card (a pasted image saved over cover.jpg) until the server lists
  // the saved file: a reopen before it lands shows the new picture, selected (FTC-COVERS-028).
  if (!existing || selectedCover?.pending_save) {
    const { sha256: _listedSha, cover_revision: _listedRevision, ...listed } = existing || {};
    mutation.addedCovers.set(path, {
      ...listed,
      ...selectedCover,
      path,
      is_active: true,
      ...(selectedCover?.resolution || (width && height)
        ? { resolution: selectedCover?.resolution || `${width}x${height}` }
        : {}),
    });
    mutation.deletedPaths.delete(path);
  }
  coverLookupLocalInventoryMutations.set(key, mutation);
  cacheCoverLookupGalleryPayload(album, {
    ...(previousGallery || { ok: true, other_art: [] }),
    remote_cover: null,
    local_inventory_available: true,
    selected_source_cover_ref: path,
    active_cover_ref: path,
    local_covers: existing
      ? previousCovers.map((cover) => (coverLookupLocalPathMatches(cover?.candidate_cover_ref, path)
        ? {
          ...cover,
          ...selectedCover,
          path,
          is_active: true,
          ...(selectedCover?.resolution || (width && height)
            ? { resolution: selectedCover?.resolution || `${width}x${height}` }
            : {}),
        }
        : { ...cover, is_active: false }))
      : [{
        ...selectedCover,
        path,
        is_active: true,
        ...(selectedCover?.resolution || (width && height)
          ? { resolution: selectedCover?.resolution || `${width}x${height}` }
          : {}),
      }, ...previousCovers.map((cover) => ({ ...cover, is_active: false }))],
  });
}

// The server names the album folder's cover.jpg (cover_jpg_ref) and the backup a save would make of it
// (cover_backup_ref) by reference, so a temporary card has the final file's identity before the save lands.
function coverLookupAlbumCoverJpgRef(gallery) {
  return String(gallery?.cover_jpg_ref || '').trim();
}

// Only a gallery that says what a save does to cover.jpg (cover_backup_name, null for none) can be predicted.
function knowsCoverBackup(gallery) {
  return Boolean(gallery) && Object.prototype.hasOwnProperty.call(gallery, 'cover_backup_name');
}

// The backup the server announced for the current cover.jpg (cover_backup_name), as a card identity.
function predictedCoverBackup(gallery) {
  const name = String(gallery?.cover_backup_name || '').trim();
  const reference = name ? String(gallery?.cover_backup_ref || '').trim() : '';
  return reference
    ? { candidate_cover_ref: reference, filename: name, relative_path: name, sort_relative_path: name.toLowerCase() }
    : null;
}

// A save that replaces cover.jpg keeps its previous bytes as cover-existing-N.jpg.
// Rename the cached card so reopening shows the final inventory without a late insertion. Until the save writes
// that backup (`pending`), its card shows the replaced picture as the cover.jpg card showed it (its preview, else
// cover.jpg at that picture's revision: display_cover_ref), until the listing confirms the backup file.
function cacheReplacedLocalCoverBackup(album, replacedPath, backup, { pending = false } = {}) {
  const backupPath = String(backup?.candidate_cover_ref || '').trim();
  const gallery = cachedCoverLookupGalleryPayload(album);
  if (!gallery || !replacedPath) return;
  const isReplaced = cover => coverLookupLocalPathMatches(cover?.candidate_cover_ref, replacedPath);
  const replaced = [...(gallery.local_covers || []), ...(gallery.other_art || [])].find(isReplaced);
  if (!replaced) return;
  if (!backupPath) {
    cacheCoverLookupGalleryPayload(album, {
      ...gallery,
      local_covers: (gallery.local_covers || []).filter(cover => !isReplaced(cover)),
      other_art: (gallery.other_art || []).filter(cover => !isReplaced(cover)),
    });
    return;
  }
  const { preview_url: _preview, cover_revision: _revision, duplicate_of_cover_ref: _duplicate, ...known } = replaced;
  const card = { ...known, ...backup, candidate_cover_ref: backupPath, is_active: false };
  if (pending && String(replaced.preview_url || '').trim()) card.preview_url = replaced.preview_url;
  else if (pending) card.display_cover_ref = replacedPath;
  const isOtherArt = card.is_squareish === false;
  const localCovers = (gallery.local_covers || []).filter(cover => !isReplaced(cover));
  const otherArt = (gallery.other_art || []).filter(cover => !isReplaced(cover));
  cacheCoverLookupGalleryPayload(album, {
    ...gallery,
    local_covers: isOtherArt ? localCovers : [...localCovers, card],
    other_art: isOtherArt ? [...otherArt, card] : otherArt,
  });
  if (isOtherArt) return;
  const key = buildCoverLookupGalleryCacheKey(album);
  const mutation = coverLookupLocalInventoryMutations.get(key)
    || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
  mutation.addedCovers.set(backupPath, card);
  coverLookupLocalInventoryMutations.set(key, mutation);
}

function cacheOptimisticRemoteCoverGallery(album, selectedMatch, coverRef, taskId, waitsForWorker) {
  const normalizedPath = String(coverRef || '').trim();
  const marker = String(taskId || '').trim();
  if (!normalizedPath || !marker) return null;
  const previousGallery = cachedCoverLookupGalleryPayload(album);
  // The download replaces cover.jpg, whose picture stays as the backup the gallery announced: that card is renamed
  // in place, and a selection still waiting for its listing is superseded, so nothing moves when the listing lands.
  const mutation = coverLookupLocalInventoryMutations.get(buildCoverLookupGalleryCacheKey(album));
  if (mutation) mutation.selectedPath = '';
  if (knowsCoverBackup(previousGallery)
      && coverLookupLocalPathMatches(coverLookupAlbumCoverJpgRef(previousGallery), normalizedPath)) {
    cacheReplacedLocalCoverBackup(album, normalizedPath, predictedCoverBackup(previousGallery), { pending: true });
  }
  const currentGallery = cachedCoverLookupGalleryPayload(album) || previousGallery;
  const localCovers = Array.isArray(currentGallery?.local_covers)
    ? currentGallery.local_covers : [];
  // The optimistic remote save writes the album folder's cover.jpg; a reference names no file.
  const filename = 'cover.jpg';
  const optimisticCover = {
    candidate_cover_ref: normalizedPath,
    filename,
    is_active: true,
    // Through the app's remote-image proxy, as the remote card showed it: the page never requests a provider's host.
    preview_url: buildRemoteCoverLookupDisplayUrl(
      selectedMatch,
      selectedMatch?.thumbnail_url || selectedMatch?.url || '',
      String(selectedMatch?.id || selectedMatch?.url || '').trim(),
      { preview: true },
    ),
    resolution: String(selectedMatch?.resolution || '').trim(),
    width: Number(selectedMatch?.width || 0) || null,
    height: Number(selectedMatch?.height || 0) || null,
    pending_remote_save_task_id: marker,
  };
  cacheCoverLookupGalleryPayload(album, {
    ...(currentGallery || { ok: true, other_art: [] }),
    local_inventory_available: true,
    local_inventory_complete: currentGallery?.local_inventory_complete === true,
    active_cover_ref: normalizedPath,
    selected_source_cover_ref: normalizedPath,
    remote_cover: null,
    local_covers: [
      optimisticCover,
      ...localCovers
        .filter((cover) => String(cover?.candidate_cover_ref || '') !== normalizedPath)
        .map((cover) => ({ ...cover, is_active: false })),
    ],
    other_art: (Array.isArray(currentGallery?.other_art) ? currentGallery.other_art : [])
      .map((cover) => ({ ...cover, is_active: false })),
  });
  if (waitsForWorker) {
    // Until the worker writes cover.jpg, a reopen is answered with the listing from before the save: this card
    // stays selected over it, as a local save's does (FTC-COVERS-019).
    const key = buildCoverLookupGalleryCacheKey(album);
    // Read again: the backup rename above may have created this album's mutation.
    const pending = coverLookupLocalInventoryMutations.get(key)
      || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
    pending.selectedPath = normalizedPath;
    pending.addedCovers.set(normalizedPath, optimisticCover);
    pending.deletedPaths.delete(normalizedPath);
    coverLookupLocalInventoryMutations.set(key, pending);
  }
  return previousGallery;
}

// A remote save that wrote no cover.jpg, or whose end cannot be observed: listings show the folder as it is.
function dropPendingRemoteCoverCard(album, taskId) {
  const mutation = coverLookupLocalInventoryMutations.get(buildCoverLookupGalleryCacheKey(album));
  mutation?.addedCovers.forEach((cover, path) => {
    if (cover?.pending_remote_save_task_id !== taskId) return;
    mutation.addedCovers.delete(path);
    if (coverLookupLocalPathMatches(mutation.selectedPath, path)) mutation.selectedPath = '';
  });
}

// A linked-only remote save writes no file: the next opening shows that cover as the selected REMOTE card at once,
// with no LOCAL file selected, instead of the gallery from before the save.
function cacheOptimisticLinkedRemoteCoverGallery(album, remoteCover) {
  const previousGallery = cachedCoverLookupGalleryPayload(album);
  if (!previousGallery || !remoteCover || typeof remoteCover !== 'object') return null;
  const unselected = (covers) => (Array.isArray(covers) ? covers : []).map((cover) => ({ ...cover, is_active: false }));
  cacheCoverLookupGalleryPayload(album, {
    ...previousGallery,
    active_cover_ref: '',
    selected_source_cover_ref: '',
    remote_cover: remoteCover,
    local_covers: unselected(previousGallery.local_covers),
    other_art: unselected(previousGallery.other_art),
  });
  return previousGallery;
}

// Owner 2026-12-06: a saved download or paste that is art the album already has writes no new file. That album
// file is the cover: the gallery from before the save comes back with only it selected, and the lookup scrolls to
// it and highlights it.
const coverLookupMatchedCoverHighlights = new Map();

// The cards a save announced (its backup) never came to be: only files listed before it stay as pending cards.
function forgetAnnouncedCoverLookupCards(album, previousGallery) {
  const mutation = coverLookupLocalInventoryMutations.get(buildCoverLookupGalleryCacheKey(album));
  if (!mutation) return;
  const listedBefore = [...(previousGallery?.local_covers || []), ...(previousGallery?.other_art || [])];
  [...mutation.addedCovers.keys()].forEach((path) => {
    if (!listedBefore.some((cover) => coverLookupLocalPathMatches(cover?.candidate_cover_ref, path))) mutation.addedCovers.delete(path);
  });
}

function selectMatchedExistingCoverLookupCard(album, previousGallery, matchedRef) {
  const ref = String(matchedRef || '').trim();
  if (!album || !ref) return;
  const key = buildCoverLookupGalleryCacheKey(album);
  forgetAnnouncedCoverLookupCards(album, previousGallery);
  const mutation = coverLookupLocalInventoryMutations.get(key);
  if (mutation) mutation.selectedPath = '';
  const base = previousGallery || cachedCoverLookupGalleryPayload(album);
  if (base) {
    const mark = (cover) => ({ ...cover, is_active: coverLookupLocalPathMatches(cover?.candidate_cover_ref, ref) });
    cacheCoverLookupGalleryPayload(album, {
      ...base,
      active_cover_ref: ref,
      selected_source_cover_ref: ref,
      remote_cover: null,
      local_covers: (base.local_covers || []).map(mark),
      other_art: (base.other_art || []).map(mark),
    });
  }
  coverLookupMatchedCoverHighlights.set(key, ref);
  if (state.coverLookup.modal.album && buildCoverLookupGalleryCacheKey(state.coverLookup.modal.album) === key) {
    const gallery = cachedCoverLookupGalleryPayload(album);
    if (gallery) applyCoverLookupGalleryPayload(gallery, { confirmLocalInventory: false });
    renderCoverLookupModal();
  }
}

// After a render, the matched card (if this album has one waiting) scrolls into view and is highlighted once.
function revealMatchedCoverLookupCard(body) {
  const album = state.coverLookup.modal.album;
  const key = album ? buildCoverLookupGalleryCacheKey(album) : '';
  const ref = key ? coverLookupMatchedCoverHighlights.get(key) : '';
  if (!ref || typeof body?.querySelectorAll !== 'function') return;
  const card = Array.from(body.querySelectorAll('[data-select-local-cover]'))
    .find((element) => coverLookupLocalPathMatches(element.getAttribute('data-select-local-cover'), ref));
  if (!card) return;
  coverLookupMatchedCoverHighlights.delete(key);
  card.classList.add('is-matched-existing');
  card.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  setTimeout(() => card.classList.remove('is-matched-existing'), 2400);
}

function restoreCoverLookupGalleryAfterRemoteSaveFailure(album, pendingRemoteSave, taskId) {
  const currentGallery = cachedCoverLookupGalleryPayload(album);
  const currentSelectionPath = String(
    currentGallery?.selected_source_cover_ref || currentGallery?.active_cover_ref || '',
  );
  const ownsCurrentGallery = currentGallery?.local_covers?.some((cover) => (
    String(cover?.candidate_cover_ref || '') === currentSelectionPath
    && String(cover?.pending_remote_save_task_id || '') === String(taskId || '')
  ));
  if (!ownsCurrentGallery) return;
  forgetAnnouncedCoverLookupCards(album, pendingRemoteSave.previousGallery);
  if (pendingRemoteSave.previousGallery) {
    cacheCoverLookupGalleryPayload(album, pendingRemoteSave.previousGallery);
  } else {
    invalidateCoverLookupGalleryCache(album);
  }
  if (buildCoverLookupGalleryCacheKey(state.coverLookup.modal.album)
      !== buildCoverLookupGalleryCacheKey(album)) return;
  if (pendingRemoteSave.previousGallery) {
    applyCoverLookupGalleryPayload(pendingRemoteSave.previousGallery);
  } else {
    state.coverLookup.modal.localCovers = (state.coverLookup.modal.localCovers || []).filter((cover) => (
      String(cover?.pending_remote_save_task_id || '') !== String(taskId || '')
    ));
    state.coverLookup.modal.activeLocalSelectionRef = String(album?.cover_ref || '');
  }
}

function invalidateCoverLookupGalleryCache(album) {
  coverLookupGalleryCache.delete(buildCoverLookupGalleryCacheKey(album));
}
// An album's cover saves and deletes, oldest first, whatever modal session made them. Each is shown at once
// and sent after the one before it; a save still waiting gives way to a newer save.
const coverLookupAlbumMutations = new Map();
const coverLookupPendingRemoteSaves = new Map();
const coverLookupSeenRequests = new WeakMap();

function isStalePendingRemoteSaveUpdate(task) {
  const pendingGeneration = String(
    coverLookupPendingRemoteSaves.get(String(task?.id || ''))?.saveGeneration || '',
  );
  return Boolean(
    pendingGeneration
    && ['completed', 'failed', 'canceled'].includes(String(task?.status || ''))
    && String(task?.save_generation || '') !== pendingGeneration
  );
}

function forgetCoverLookupRemoteSave(taskId) {
  const save = coverLookupPendingRemoteSaves.get(taskId);
  if (!save) return;
  coverLookupPendingRemoteSaves.delete(taskId);
  dropPendingRemoteCoverCard(save.previousAlbum, taskId);
  if (save.mutation) releaseCoverLookupMutation(save.mutation);
}

function coverLookupMutationAliases(album) {
  const albumId = Number(album?.album_id);
  return [
    Number.isSafeInteger(albumId) && albumId > 0 ? `album-id:${albumId}` : '',
    buildCoverLookupGalleryCacheKey(album),
  ].filter(Boolean);
}

// One album reaches the lookup as different objects: a reopened lookup's album can lack the album_id the saving
// lookup's album carried, while both name the same gallery. A pending queue answers to every name its mutations'
// albums gave it, so a delete still waits for the save it follows (FTC-COVERS-028).
function buildCoverLookupMutationKey(album) {
  const aliases = coverLookupMutationAliases(album);
  for (const [key, mutations] of coverLookupAlbumMutations) {
    if (mutations.some((pending) => pending.aliases.some((alias) => aliases.includes(alias)))) return key;
  }
  return aliases[0] || '';
}

function getCoverLookupAlbumMutations(album) {
  return (coverLookupAlbumMutations.size && coverLookupAlbumMutations.get(buildCoverLookupMutationKey(album))) || [];
}

function isCoverLookupMutationPending(album = state.coverLookup.modal.album) {
  return getCoverLookupAlbumMutations(album).length > 0;
}

// BUGFIX-27 (owner): a reopened lookup is fully usable; only a mutation of this very opening holds its controls.
function isCoverLookupMutationBlockingControls(album = state.coverLookup.modal.album) {
  // Sessions only grow and mutations are appended, so the last one is this opening's if any is.
  return getCoverLookupAlbumMutations(album).at(-1)?.session === coverLookupModalSession;
}

function getCoverLookupSelectedSaveChoice() {
  const modal = state.coverLookup.modal;
  if (modal.selectedRemoteId) {
    const candidate = (modal.possibleMatches || []).find((item) => String(item?.id || '') === String(modal.selectedRemoteId));
    return `remote:${candidate?.url || modal.selectedRemoteId}`;
  }
  if (modal.pendingPastedImageId) {
    const image = (modal.pastedImages || []).find((item) => String(item?.id || '') === String(modal.pendingPastedImageId));
    return `pasted:${image?.data_url || image?.stored_id || ''}`;
  }
  return `local:${modal.pendingLocalRef || ''}`;
}

function repeatsPendingCoverLookupSave(album, choice) {
  return getCoverLookupAlbumMutations(album).at(-1)?.choice === choice;
}

function getCoverLookupOptimisticSignature(album) {
  return (typeof getAlbumPathSignature === 'function' ? getAlbumPathSignature(album) : '')
    || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
}

// Shows a mutation over `baseAlbum`, remembering exactly what it covered.
function showCoverLookupMutation(mutation, baseAlbum, replayed = false) {
  const inventory = coverLookupLocalInventoryMutations.get(buildCoverLookupGalleryCacheKey(mutation.album));
  mutation.before = {
    album: deepCloneJson(baseAlbum),
    gallery: cachedCoverLookupGalleryPayload(mutation.album),
    inventory: inventory ? {
      addedCovers: new Map(inventory.addedCovers),
      deletedPaths: new Set(inventory.deletedPaths),
      selectedPath: inventory.selectedPath,
    } : null,
    optimisticCover: state.coverLookup.optimisticAlbumCovers?.[getCoverLookupOptimisticSignature(baseAlbum)],
  };
  mutation.shownAlbum = baseAlbum;
  if (mutation.isSave) withholdCoverLookupArtChosen(mutation);
  mutation.shownAlbum = mutation.present(mutation.before, replayed) || baseAlbum;
}

function hideCoverLookupMutation({ album, before }) {
  if (!before) return;
  const key = buildCoverLookupGalleryCacheKey(album);
  if (before.inventory) coverLookupLocalInventoryMutations.set(key, before.inventory);
  else coverLookupLocalInventoryMutations.delete(key);
  if (before.gallery) cacheCoverLookupGalleryPayload(album, before.gallery);
  else invalidateCoverLookupGalleryCache(album);
  const optimisticCovers = state.coverLookup.optimisticAlbumCovers;
  if (optimisticCovers) {
    const signature = getCoverLookupOptimisticSignature(before.album);
    if (before.optimisticCover) optimisticCovers[signature] = before.optimisticCover;
    else delete optimisticCovers[signature];
  }
  markAlbumCoverRefsFresh([before.album]);
  syncCoverLookupAlbumReferences([before.album]);
  refreshCoverLookupAlbumArtwork(album, [before.album]);
}

function getLaterCoverLookupMutations(mutation) {
  const mutations = coverLookupAlbumMutations.get(mutation.key) || [];
  const index = mutations.indexOf(mutation);
  return index < 0 ? [] : mutations.slice(index + 1);
}

// An older mutation's answer, success or rollback, applies beneath the newer ones: take those off, let it
// apply, then call the returned function to show them again on its result. All in one turn, so never painted.
function rewindLaterCoverLookupMutations(mutation) {
  const later = getLaterCoverLookupMutations(mutation);
  for (let index = later.length - 1; index >= 0; index -= 1) hideCoverLookupMutation(later[index]);
  return (settledAlbum) => {
    if (settledAlbum) mutation.shownAlbum = settledAlbum;
    let base = mutation.shownAlbum || mutation.album;
    later.forEach((next) => {
      showCoverLookupMutation(next, base, true);
      base = next.shownAlbum;
    });
  };
}

// Returns null when, without the saves it replaces, the choice is the one already on its way.
function beginCoverLookupMutation(mutation) {
  const key = buildCoverLookupMutationKey(mutation.album);
  const mutations = coverLookupAlbumMutations.get(key) || [];
  // A reopen can be handed an album from before the pending mutations; build on what they show.
  let baseAlbum = mutations.at(-1)?.shownAlbum || mutation.album;
  if (mutation.isSave) {
    while (mutations.at(-1)?.isSave && !mutations.at(-1).sent) {
      const replaced = mutations.pop();
      replaced.superseded = true;
      allowCoverLookupArtChosen(replaced);
      hideCoverLookupMutation(replaced);
      baseAlbum = replaced.before?.album || baseAlbum;
      replaced.release();
    }
    if (mutations.at(-1)?.choice === mutation.choice) return null;
  }
  const previous = mutations.at(-1) || null;
  const begun = {
    ...mutation, key, aliases: coverLookupMutationAliases(mutation.album), baseAlbum, previous, sent: !previous, superseded: false,
  };
  begun.done = new Promise((resolve) => { begun.release = resolve; });
  mutations.push(begun);
  coverLookupAlbumMutations.set(key, mutations);
  return begun;
}

async function waitForCoverLookupMutationTurn(mutation) {
  await mutation.previous.done;
  mutation.previous = null;
  if (mutation.superseded) return false;
  mutation.sent = true;
  return true;
}

function releaseCoverLookupMutation(mutation) {
  const mutations = coverLookupAlbumMutations.get(mutation.key) || [];
  const index = mutations.indexOf(mutation);
  if (index >= 0) mutations.splice(index, 1);
  if (!mutations.length) coverLookupAlbumMutations.delete(mutation.key);
  mutation.release();
  if (!mutation.isSave || mutation.superseded) return;
  allowCoverLookupArtChosen(mutation);
  // An acceptance or refusal changes what each of the album's cards may say.
  if (mutation.cardIds?.size) renderCoverLookupDrawer({ taskIds: [...mutation.cardIds], preserveInteraction: false });
}

async function finishCoverLookupMutation(mutation) {
  // Asked while the queue still answers to every name of the album.
  const showsAlbum = buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutation.key;
  releaseCoverLookupMutation(mutation);
  if (mutation.superseded || !showsAlbum) return;
  const { session } = mutation;
  state.coverLookup.modal.saving = false;
  syncCoverLookupSaveButton();
  const overlay = getCoverLookupModalElements().overlay;
  if (session !== coverLookupModalSession && overlay && !overlay.hidden) {
    await refreshCoverLookupGallery(false);
  }
}

// BUGFIX-05 (owner): a running search's progress polls join the gallery read in flight and ask for
// one more after it, instead of discarding it; otherwise an open from a Queued or Searching card
// waits until a read outlives the poll interval.
let coverLookupGalleryFlight = null;
// The lookup album whose last gallery read failed. Owner (2026-12-11): a running search kept polling
// every 100 ms behind a 409 it could not show; that lookup polls at the background cadence until a read succeeds.
let coverLookupGalleryFailedAlbum = null;

async function refreshCoverLookupGallery(showLoading = true, { includeLocal = true, coalesce = false } = {}) {
  const album = state.coverLookup.modal.album;
  if (!album) return;
  if (coalesce && coverLookupGalleryFlight?.album === album) {
    coverLookupGalleryFlight.queued = true;
    return;
  }
  if (typeof clearTimeout === 'function') clearTimeout(coverLookupGalleryRetryTimer);
  const flight = { album, queued: false };
  coverLookupGalleryFlight = flight;
  const request = ++coverLookupGalleryRequest;
  const isCurrent = () => request === coverLookupGalleryRequest;
  // Background refreshes keep the current gallery and any shown error until the response settles,
  // so an unchanged failure stays steady instead of flashing on every refresh.
  if (showLoading) {
    if (!state.coverLookup.modal.localInventoryLoaded) state.coverLookup.modal.loading = true;
    state.coverLookup.modal.galleryError = '';
    renderCoverLookupModal();
  }
  try {
    const response = await fetch('/utilities/cover-lookup/gallery', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album, task_id: state.coverLookup.modal.taskId || '', ...(!includeLocal ? { include_local: false } : {}) }),
    });
    const data = await response.json().catch(() => ({}));
    const isSplit = !response.ok && data.resolution_kind === 'album_split'
      && Array.isArray(data.current_releases) && data.current_releases.length > 1;
    // UI-5 (owner): a split is a fact about this lookup, not this request. While a search runs, each progress
    // poll starts a newer request, so a split answer must not be dropped as stale or the chooser waits for
    // the search to end.
    if (isSplit && state.coverLookup.modal.album === album) {
      // Owner (UI-5): an optimistic merge wins; the server still sees the split until the tags are written.
      // One retry at a time (the gallery's one retry timer, which the next read and closing the lookup cancel);
      // it joins a read in flight.
      if (hasPendingCoverLookupMerge(album)) {
        if (typeof setTimeout === 'function') {
          clearTimeout(coverLookupGalleryRetryTimer);
          coverLookupGalleryRetryTimer = setTimeout(() => {
            if (state.coverLookup.modal.album === album) void refreshCoverLookupGallery(false, { coalesce: true });
          }, 2000);
        }
        return;
      }
      handleCoverLookupSplitResponse(data.current_releases);
      return;
    }
    if (!isCurrent()) return;
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to load cover art gallery');
    }
    console.log('[AlbumHaven][CoverLookup] Gallery response.', data);
    coverLookupGalleryFailedAlbum = null;
    state.coverLookup.modal.galleryError = '';
    applyCoverLookupGalleryPayload(data);
    state.coverLookup.modal.loading = false;
    renderCoverLookupModal();
    if (state.coverLookup.modal.localInventoryPending && typeof setTimeout === 'function') {
      coverLookupGalleryRetryTimer = setTimeout(() => {
        if (isCurrent()) void refreshCoverLookupGallery(false);
      }, 1000);
    } else {
      scheduleCoverLookupListingCheck();
    }
    void markCoverLookupAutomaticImprovementSeen(state.coverLookup.modal.candidateSnapshot);
  } catch (error) {
    if (!isCurrent()) return;
    const previousError = state.coverLookup.modal.galleryError;
    coverLookupGalleryFailedAlbum = album;
    state.coverLookup.modal.loading = false;
    state.coverLookup.modal.galleryError = error.message || 'Could not load cover art. Reopen to retry.';
    console.error('[AlbumHaven][CoverLookup] Failed to load gallery.', error);
    renderCoverLookupModal();
    if (previousError !== state.coverLookup.modal.galleryError) {
      showToast(error.message || 'Failed to load cover art gallery.', 'error', 2800);
    }
  } finally {
    if (coverLookupGalleryFlight === flight) {
      coverLookupGalleryFlight = null;
      if (flight.queued && isCurrent() && state.coverLookup.modal.album === album) {
        void refreshCoverLookupGallery(false, { coalesce: true });
      }
    }
  }
}

// Q72 (owner): once its folder is listed, the open lookup asks every 3 seconds whether that listing changed, and
// reads the gallery again only when it did. Each check follows the end of the one before.
const COVER_LOOKUP_LISTING_CHECK_MS = 3000;
let coverLookupListingCheckTimer = 0;
let coverLookupListingCheckRunning = false;

function isCoverLookupListingWatched() {
  const { album, localListingVersion } = state.coverLookup.modal;
  return Boolean(album && localListingVersion) && getCoverLookupModalElements().overlay?.hidden === false
    && document.visibilityState !== 'hidden';
}

function scheduleCoverLookupListingCheck() {
  if (typeof setTimeout !== 'function') return;
  clearTimeout(coverLookupListingCheckTimer);
  if (isCoverLookupListingWatched()) {
    coverLookupListingCheckTimer = setTimeout(checkCoverLookupListing, COVER_LOOKUP_LISTING_CHECK_MS);
  }
}

async function checkCoverLookupListing() {
  if (coverLookupListingCheckRunning || !isCoverLookupListingWatched()) return;
  const { modal } = state.coverLookup;
  const { album } = modal;
  const isSaving = () => modal.saving || isCoverLookupMutationPending(album);
  if (isSaving()) {
    scheduleCoverLookupListingCheck();
    return;
  }
  coverLookupListingCheckRunning = true;
  try {
    const response = await fetch('/utilities/cover-lookup/gallery/listing-version', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album: { tracks: (album.tracks || []).map((track) => ({ path: track.path })) } }),
    });
    const { version } = response.ok ? await response.json() : {};
    // Each version is read for once: a gallery that answers from another listing never starts a loop of reads.
    if (version && version !== modal.localListingVersion && version !== modal.readListingVersion
        && modal.album === album && isCoverLookupListingWatched() && !isSaving()) {
      await refreshCoverLookupGallery(false, { coalesce: true });
      if (modal.album === album && !modal.galleryError) modal.readListingVersion = version;
    }
  } catch (_error) {
    // The next check asks again.
  } finally {
    coverLookupListingCheckRunning = false;
    scheduleCoverLookupListingCheck();
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener?.('visibilitychange', () => {
    clearTimeout(coverLookupListingCheckTimer);
    void checkCoverLookupListing();
  });
}

const coverLookupSplitReleasesByTask = new Map();
// UI-5 (owner): once the user chooses a split release for a notification, that choice is final.
const coverLookupSplitChoiceByTask = new Map();
const coverLookupOptimisticIdentityByTrackSignature = new Map();

function buildCoverLookupTrackSetSignature(paths) {
  return Array.from(paths || []).sort().join('\n');
}

function reconcileCoverLookupOptimisticIdentityTasks(tasks) {
  const incomingTasks = Array.isArray(tasks) ? tasks : [];
  if (!coverLookupOptimisticIdentityByTrackSignature.size) return incomingTasks;
  return incomingTasks.map((task) => {
    const taskId = String(task?.id || '');
    const signature = buildCoverLookupTrackSetSignature(getAlbumTrackPaths(task?.album_payload));
    const transition = coverLookupOptimisticIdentityByTrackSignature.get(signature)
      || Array.from(coverLookupOptimisticIdentityByTrackSignature.values()).find((candidate) => (
        candidate?.originalAlbum
        && (
          coverLookupTaskShowsAlbum(task, candidate.originalAlbum)
          || findCoverLookupAlbumReplacement(task?.album_payload, candidate.priorReleases || [])
        )
      ));
    if (!taskId || !transition) return task;
    if (transition.releases) {
      coverLookupSplitReleasesByTask.set(taskId, transition.releases);
      return task;
    }
    if (!transition.replacement) return task;
    coverLookupSplitReleasesByTask.delete(taskId);
    coverLookupSplitChoiceByTask.delete(taskId);
    const optimisticTask = {
      ...task,
      artist: String(transition.replacement.album_artist || task.artist || ''),
      album: String(transition.replacement.name || task.album || ''),
      year: transition.replacement.year ?? task.year,
      album_payload: transition.replacement,
    };
    const previousRequestKey = typeof getAlbumRequestKey === 'function'
      ? String(getAlbumRequestKey(task?.album_payload) || '') : '';
    const replacementRequestKey = typeof getAlbumRequestKey === 'function'
      ? String(getAlbumRequestKey(transition.replacement) || '') : '';
    if (
      Array.isArray(transition.replacedTasks)
      && !transition.replacedTasks.some((entry) => entry.taskId === taskId)
      && (!previousRequestKey || !replacementRequestKey || previousRequestKey !== replacementRequestKey)
    ) {
      transition.replacedTasks.push({ taskId, previousTask: task, optimisticTask });
    }
    return optimisticTask;
  });
}

// One release, however its key was spelled: the page builds keys with and without "::year::N".
function sameCoverLookupAlbumIdentity(left, right) {
  const norm = (value) => String(value ?? '').trim().toLowerCase();
  const key = (album) => norm(album?.album_ref || album?.key);
  if (key(left) && key(left) === key(right)) return true;
  return Boolean(norm(left?.name))
    && norm(left?.name) === norm(right?.name)
    && norm(left?.album_artist) === norm(right?.album_artist)
    && (!left?.year || !right?.year || String(left.year) === String(right.year));
}

// UI-5 (owner): the server lists tasks without track paths and may spell the key without the year,
// so a task without paths is the album when its id, or else its name, artist and year, match.
function coverLookupTaskShowsAlbum(task, album, albumPaths = getAlbumTrackPaths(album)) {
  const taskPaths = getAlbumTrackPaths(task?.album_payload);
  if (taskPaths.size) {
    return taskPaths.size === albumPaths.size && Array.from(taskPaths).every((path) => albumPaths.has(path));
  }
  const taskAlbumId = Number(task?.album_payload?.album_id);
  const albumId = Number(album?.album_id);
  if (taskAlbumId > 0 && albumId > 0) return taskAlbumId === albumId;
  return sameCoverLookupAlbumIdentity(task?.album_payload, album);
}

function hasPendingCoverLookupMerge(album) {
  return Array.from(coverLookupOptimisticIdentityByTrackSignature.values()).some((transition) => (
    transition?.replacement && sameCoverLookupAlbumIdentity(transition.replacement, album)
  ));
}

function recordCoverLookupOptimisticSplit(originalAlbum, updatedAlbums) {
  const originalPaths = getAlbumTrackPaths(originalAlbum);
  if (!originalPaths.size) return null;
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  const releasesByPaths = new Map();
  candidates.forEach((album) => {
    const paths = getAlbumTrackPaths(album);
    if (
      paths.size > 0
      && paths.size < originalPaths.size
      && Array.from(paths).every((path) => originalPaths.has(path))
    ) {
      releasesByPaths.set(Array.from(paths).sort().join('\n'), {
        ...album,
        track_count: Number(album?.track_count || 0) || paths.size,
      });
    }
  });
  const releases = Array.from(releasesByPaths.values());
  const coveredPaths = new Set(releases.flatMap((album) => Array.from(getAlbumTrackPaths(album))));
  const isSplit = originalPaths.size >= 2
    && releases.length >= 2
    && coveredPaths.size === originalPaths.size;
  let identitySignature = buildCoverLookupTrackSetSignature(originalPaths);
  let previousIdentity = coverLookupOptimisticIdentityByTrackSignature.get(identitySignature);
  let mergedReplacement = null;
  let updatedSplitReleases = null;
  if (!isSplit) {
    const priorTransition = Array.from(coverLookupOptimisticIdentityByTrackSignature.entries())
      .find(([, transition]) => {
        if (!transition?.releases || !transition.paths) return false;
        const matchingReleaseIndex = transition.releases.findIndex((release) => {
          const releasePaths = getAlbumTrackPaths(release);
          return releasePaths.size === originalPaths.size
            && Array.from(originalPaths).every((path) => releasePaths.has(path));
        });
        if (matchingReleaseIndex < 0) return false;
        mergedReplacement = candidates.find((album) => {
          const paths = getAlbumTrackPaths(album);
          return Array.from(transition.paths).every((path) => paths.has(path));
        }) || null;
        if (mergedReplacement) return true;
        const renamedRelease = candidates.find((album) => {
          const paths = getAlbumTrackPaths(album);
          return Array.from(originalPaths).every((path) => paths.has(path));
        });
        if (!renamedRelease) return false;
        // Owner (UI-5): renaming a split release to its sibling's identity merges them back, even when the
        // edited album only knew the moved tracks (compact gallery card), so no split chooser remains.
        // BUGFIX-05 (2026-12-11): or when the merged album lacks a track the library dropped since the split
        // (a missing file a partial save left behind).
        const sibling = transition.releases.find((release, index) => (
          index !== matchingReleaseIndex && sameCoverLookupAlbumIdentity(release, renamedRelease)
        ));
        if (sibling) {
          const tracksByPath = new Map(
            [...(sibling.tracks || []), ...(renamedRelease.tracks || [])].map((track) => [track?.path, track]),
          );
          mergedReplacement = {
            ...sibling,
            tracks: Array.from(tracksByPath.values()),
            track_paths: Array.from(transition.paths),
            track_count: transition.paths.size,
          };
          return true;
        }
        if (getAlbumTrackPaths(renamedRelease).size !== originalPaths.size) return false;
        updatedSplitReleases = transition.releases.map((release, index) => (
          index === matchingReleaseIndex ? renamedRelease : release
        ));
        return true;
      });
    if (priorTransition) {
      [identitySignature, previousIdentity] = priorTransition;
    }
  }
  if (mergedReplacement) {
    mergedReplacement = { ...mergedReplacement };
    delete mergedReplacement.identity_resolution;
    delete mergedReplacement._identity_split_choices;
  }
  const nextIdentity = isSplit
    ? { originalAlbum, releases, paths: new Set(originalPaths) }
    : mergedReplacement ? {
      originalAlbum: previousIdentity.originalAlbum || originalAlbum,
      replacement: mergedReplacement,
      paths: previousIdentity.paths,
      priorReleases: previousIdentity.releases || previousIdentity.priorReleases || [],
    } : updatedSplitReleases ? {
      ...previousIdentity,
      releases: updatedSplitReleases,
    } : null;
  if (nextIdentity) coverLookupOptimisticIdentityByTrackSignature.set(identitySignature, nextIdentity);
  const taskIds = [];
  const replacedTasks = [];
  const removedSplits = [];
  const removedChoices = [];
  if (nextIdentity) nextIdentity.replacedTasks = replacedTasks;
  const nextTasks = (state.coverLookup.tasks || []).map((task) => {
    const taskPaths = getAlbumTrackPaths(task?.album_payload);
    const taskId = String(task?.id || '');
    if (isSplit && task?.id && coverLookupTaskShowsAlbum(task, originalAlbum, originalPaths)) {
      coverLookupSplitReleasesByTask.set(taskId, releases);
      taskIds.push(taskId);
      return task;
    }
    let knownSplit = coverLookupSplitReleasesByTask.get(taskId);
    if (updatedSplitReleases && knownSplit === previousIdentity?.releases) {
      knownSplit = updatedSplitReleases;
      coverLookupSplitReleasesByTask.set(taskId, knownSplit);
      const chosen = coverLookupSplitChoiceByTask.get(taskId);
      if (chosen) {
        coverLookupSplitChoiceByTask.set(
          taskId,
          findCoverLookupAlbumReplacement(chosen, knownSplit) || chosen,
        );
      }
      taskIds.push(taskId);
      return task;
    }
    const knownSplitPaths = new Set(
      (knownSplit || []).flatMap((album) => Array.from(getAlbumTrackPaths(album))),
    );
    const replacement = (mergedReplacement ? [mergedReplacement, ...candidates] : candidates).find((album) => {
      const paths = getAlbumTrackPaths(album);
      const coversOriginal = Array.from(originalPaths).every((path) => paths.has(path));
      const coversTask = taskPaths.size > 0
        && Array.from(taskPaths).every((path) => paths.has(path));
      const coversKnownSplit = knownSplitPaths.size > 0
        && Array.from(knownSplitPaths).every((path) => paths.has(path));
      return coversOriginal && (coversTask || coversKnownSplit);
    });
    if (!taskId || !replacement) return task;
    if (knownSplit) {
      removedSplits.push([taskId, knownSplit]);
      coverLookupSplitReleasesByTask.delete(taskId);
    }
    if (coverLookupSplitChoiceByTask.has(taskId)) {
      removedChoices.push([taskId, coverLookupSplitChoiceByTask.get(taskId)]);
      coverLookupSplitChoiceByTask.delete(taskId);
    }
    const optimisticTask = {
      ...task,
      artist: String(replacement.album_artist || task.artist || ''),
      album: String(replacement.name || task.album || ''),
      year: replacement.year ?? task.year,
      album_payload: replacement,
    };
    replacedTasks.push({ taskId, previousTask: task, optimisticTask });
    taskIds.push(taskId);
    return optimisticTask;
  });
  if (!taskIds.length && !nextIdentity) return null;
  if (replacedTasks.length) {
    state.coverLookup.tasks = nextTasks;
    if (typeof persistCoverLookupNotificationTasks === 'function') {
      persistCoverLookupNotificationTasks(state.coverLookup.tasks || []);
    }
    if (typeof renderCoverLookupDrawer === 'function') {
      renderCoverLookupDrawer({ taskIds, preserveInteraction: false });
    }
  }
  return {
    taskIds,
    releases,
    replacedTasks,
    removedSplits,
    removedChoices,
    identitySignature,
    previousIdentity,
    nextIdentity,
  };
}

function clearCoverLookupOptimisticSplit(recordedSplit) {
  if (
    recordedSplit?.nextIdentity
    && coverLookupOptimisticIdentityByTrackSignature.get(recordedSplit.identitySignature)
      === recordedSplit.nextIdentity
  ) {
    if (recordedSplit.previousIdentity) {
      coverLookupOptimisticIdentityByTrackSignature.set(
        recordedSplit.identitySignature,
        recordedSplit.previousIdentity,
      );
    } else {
      coverLookupOptimisticIdentityByTrackSignature.delete(recordedSplit.identitySignature);
    }
  }
  if (recordedSplit?.nextIdentity?.releases) {
    coverLookupSplitReleasesByTask.forEach((releases, taskId) => {
      if (releases !== recordedSplit.nextIdentity.releases) return;
      if (recordedSplit.previousIdentity?.releases) {
        coverLookupSplitReleasesByTask.set(taskId, recordedSplit.previousIdentity.releases);
        const chosen = coverLookupSplitChoiceByTask.get(taskId);
        if (chosen) {
          const restoredChoice = findCoverLookupAlbumReplacement(
            chosen,
            recordedSplit.previousIdentity.releases,
          ) || chosen;
          coverLookupSplitChoiceByTask.set(taskId, {
            ...restoredChoice,
            identity_resolution: 'album_split_choice',
          });
        }
      } else {
        coverLookupSplitReleasesByTask.delete(taskId);
        coverLookupSplitChoiceByTask.delete(taskId);
      }
    });
  }
  (recordedSplit?.taskIds || []).forEach((taskId) => {
    if (coverLookupSplitReleasesByTask.get(taskId) === recordedSplit.releases) {
      coverLookupSplitReleasesByTask.delete(taskId);
    }
  });
  let restoredTask = false;
  (recordedSplit?.replacedTasks || []).forEach(({ taskId, previousTask, optimisticTask }) => {
    state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => {
      if (String(task?.id || '') !== taskId) return task;
      const stillShowsOptimisticAlbum = task === optimisticTask
        || findCoverLookupAlbumReplacement(
          task?.album_payload,
          [optimisticTask.album_payload],
        ) === optimisticTask.album_payload;
      if (!stillShowsOptimisticAlbum) return task;
      restoredTask = true;
      return {
        ...task,
        artist: previousTask.artist,
        album: previousTask.album,
        year: previousTask.year,
        album_payload: previousTask.album_payload,
      };
    });
  });
  if (recordedSplit?.previousIdentity?.releases) {
    (recordedSplit?.replacedTasks || []).forEach(({ taskId }) => {
      if (!coverLookupSplitReleasesByTask.has(taskId)) {
        coverLookupSplitReleasesByTask.set(taskId, recordedSplit.previousIdentity.releases);
      }
    });
  }
  (recordedSplit?.removedSplits || []).forEach(([taskId, releases]) => {
    if (!coverLookupSplitReleasesByTask.has(taskId)) {
      coverLookupSplitReleasesByTask.set(taskId, releases);
    }
  });
  (recordedSplit?.removedChoices || []).forEach(([taskId, choice]) => {
    if (!coverLookupSplitChoiceByTask.has(taskId)) {
      coverLookupSplitChoiceByTask.set(taskId, choice);
    }
  });
  if (restoredTask) {
    if (typeof persistCoverLookupNotificationTasks === 'function') {
      persistCoverLookupNotificationTasks(state.coverLookup.tasks || []);
    }
    if (typeof renderCoverLookupDrawer === 'function') {
      renderCoverLookupDrawer({
        taskIds: recordedSplit.taskIds || [],
        preserveInteraction: false,
      });
    }
  }
}

function handleCoverLookupSplitResponse(releases) {
  const taskId = String(state.coverLookup.modal.taskId || '');
  const album = state.coverLookup.modal.album;
  const overlay = getCoverLookupModalElements().overlay;
  const mobileSheet = Boolean(overlay && isCoverLookupMobileSheet(overlay));
  coverLookupGalleryRequest += 1;
  if (taskId) coverLookupSplitReleasesByTask.set(taskId, releases);
  const chosen = coverLookupSplitChoiceByTask.get(taskId);
  if (chosen && album?.identity_resolution !== 'album_split_choice') {
    // The open album lost its chosen identity (a task update replaced it): restore it and reload, never re-ask.
    state.coverLookup.modal.album = { ...album, ...chosen };
    void refreshCoverLookupGallery(false);
    return;
  }
  if (chosen) {
    state.coverLookup.modal.galleryError = 'This release changed again. Reopen the notification to choose it.';
    coverLookupSplitChoiceByTask.delete(taskId);
    renderCoverLookupModal();
    return;
  }
  closeCoverLookupModal();
  void presentCoverLookupSplitChoice(releases, { taskId, mobileSheet });
}

function buildCoverLookupSplitReleaseItemsHtml(releases, itemAttribute = 'data-cover-lookup-split-release') {
  return releases.map((release) => {
    const album = (typeof getIndexedAlbum === 'function' && getIndexedAlbum(release.key)) || release;
    const label = String(release.display_title || album.display_title || release.name || album.name || 'Album');
    return window.NavigationTree.renderItem({
      variant: 'wide',
      action: true,
      key: String(release.album_id || release.key || ''),
      label,
      // The artist as the card names it (D2): an applied correction, else the credited name.
      subtitle: [release.display_artist || release.album_artist, release.edition].filter(Boolean).join(' · '),
      year: String(release.display_year || release.year || ''),
      artworkHtml: buildUtilityAlbumArtbox(album, { label: `Artwork for ${label}` }),
      count: `${Number(release.track_count || 0)} ${Number(release.track_count) === 1 ? 'track' : 'tracks'}`,
      attributes: { [itemAttribute]: String(release.album_id || release.key || '') },
    });
  }).join('');
}

// A notification whose album was split asks which current release it belongs to in a compact
// dialog, then opens Cover Look Up for that release only.
async function presentCoverLookupSplitChoice(releases, { taskId = '', mobileSheet = false } = {}) {
  const found = await chooseCurrentAlbumRelease(releases, {
    title: 'Choose the current release',
    message: 'This album was split. Choose the release this notification belongs to.',
    submitLabel: 'Open Cover Look Up',
    ariaLabel: 'Split releases',
    itemAttribute: 'data-cover-lookup-split-release',
  });
  if (!found) return false;
  const release = { ...found, identity_resolution: 'album_split_choice' };
  if (taskId) coverLookupSplitChoiceByTask.set(taskId, release);
  await openCoverLookupModal(release, { taskId, mobileSheet });
  return true;
}

// The current albums an album became, listed as the gallery lists them (artist, then year, then album name)
// in the shared dialog; resolves to the chosen one, or null when the dialog is closed. `message` and
// `ariaLabel` are the caller's fixed text, inserted as markup.
async function chooseCurrentAlbumRelease(releases, {
  title, message, submitLabel, ariaLabel, itemAttribute = 'data-album-release-choice',
} = {}) {
  if (typeof groupAlbumsForCurrentView === 'function') {
    releases = groupAlbumsForCurrentView(releases).flatMap((group) => group.albums);
  }
  let chosenId = '';
  const chosen = await showAppFormDialog({
    title,
    contentHtml: `<p class="confirm-modal-text">${message}</p><nav class="navigation-tree navigation-tree--choice" aria-label="${ariaLabel}">${buildCoverLookupSplitReleaseItemsHtml(releases, itemAttribute)}</nav>`,
    submitLabel,
    submitEnabled: false,
    onMount: (content, dialog) => {
      content.addEventListener('click', (event) => {
        const item = event.target.closest(`[${itemAttribute}]`);
        if (!item) return;
        event.preventDefault();
        chosenId = item.getAttribute(itemAttribute) || '';
        content.querySelectorAll(`[${itemAttribute}]`)
          .forEach((node) => window.NavigationTree.setItemSelected(node, node === item));
        dialog?.setSubmitEnabled(Boolean(chosenId));
      });
    },
    onSubmit: () => chosenId,
  });
  return releases.find((candidate) => (
    String(candidate?.album_id || candidate?.key || '') === String(chosen || '')
  )) || null;
}

// As for the navigation drawer: a keyboard open moves focus to the panel's first enabled
// control, and closing it while focus is inside (or on its trigger) returns it to the trigger.
// Resolves once an opened drawer has loaded its first page; null when this closed the drawer.
function toggleCoverLookupDrawer({ fromKeyboard = false } = {}) {
  if (state.coverLookup.drawerOpen) {
    closeCoverLookupDrawer();
    return null;
  }
  state.coverLookup.drawerOpen = true;
  ensureCoverLookupPolling();
  const firstPage = loadCoverLookupTasks({ toast: false, mergeFirstPage: true });
  renderCoverLookupDrawer();
  if (!fromKeyboard) return firstPage;
  Array.from(document.querySelectorAll('#cover-lookup-drawer :is(button, [href], input, select, textarea, [tabindex])'))
    .find(control => !control.disabled && control.tabIndex >= 0 && !control.closest('[hidden], [inert]'))
    ?.focus({ preventScroll: true });
  return firstPage;
}

function closeCoverLookupDrawer() {
  if (!state.coverLookup.drawerOpen) return false;
  const drawer = document.getElementById('cover-lookup-drawer');
  const trigger = document.getElementById('cover-lookup-drawer-button');
  const active = document.activeElement;
  const restoreFocus = Boolean(active && (drawer?.contains(active) || active === trigger));
  state.coverLookup.drawerOpen = false;
  renderCoverLookupDrawer();
  stopCoverLookupPollingIfIdle();
  if (restoreFocus) trigger?.focus({ preventScroll: true });
  return true;
}

function handleCoverLookupDrawerKeyDown(event) {
  if (event.key !== 'Escape' || !state.coverLookup.drawerOpen) return false;
  const drawer = document.getElementById('cover-lookup-drawer');
  const trigger = document.getElementById('cover-lookup-drawer-button');
  if (!drawer?.contains(event.target) && event.target !== trigger) return false;
  event.preventDefault();
  closeCoverLookupDrawer();
  return true;
}

function restoreCoverLookupDrawerScroll() {
  if (!state.coverLookup.drawerOpen) return;
  const restore = () => {
    const drawerBody = document.getElementById('cover-lookup-drawer-body');
    if (drawerBody) drawerBody.scrollTop = Math.max(0, Number(state.coverLookup.drawerScrollTop || 0));
  };
  restore();
  window.requestAnimationFrame?.(restore);
}

// Owner (round 13): from the click on a notification card until Cover Look Up is on screen, the card's artbox
// shows the shared spinner. Returns the function that removes it (on open, failure or no opening at all).
function showCoverLookupTaskOpening(opener) {
  const cover = opener?.querySelector?.('.cover-lookup-task-cover');
  if (!cover) return () => {};
  const busy = document.createElement('span');
  busy.className = 'cover-lookup-task-cover-busy';
  busy.innerHTML = '<span class="ui-spinner" role="status" aria-label="Opening Cover Look Up"></span>';
  cover.after(busy);
  opener.setAttribute('aria-busy', 'true');
  return () => {
    busy.remove();
    opener.removeAttribute('aria-busy');
  };
}

async function openCoverLookupModal(album, options = {}) {
  if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allows('library.covers.lookup')) return;
  coverLookupModalSession += 1;
  const els = getCoverLookupModalElements();
  if (!els.overlay || !album) return;
  // Lookup responses are identity previews; never downgrade the caller's hydrated album/cache.
  state.coverLookup.modal.sourceAlbum = album;
  album = { ...album };
  const mobileSheet = Boolean(options.mobileSheet) && (
    typeof usesMobilePageLayout === 'function'
      ? usesMobilePageLayout()
      : Number(window.innerWidth || 0) > 0 && Number(window.innerWidth) <= 900
  );
  const knownSplit = coverLookupSplitReleasesByTask.get(String(options.taskId || ''));
  const chosenSplit = coverLookupSplitChoiceByTask.get(String(options.taskId || ''));
  if (knownSplit && chosenSplit && album.identity_resolution !== 'album_split_choice') album = { ...chosenSplit };
  else if (knownSplit && album.identity_resolution !== 'album_split_choice') {
    await presentCoverLookupSplitChoice(knownSplit, { taskId: String(options.taskId), mobileSheet });
    return;
  }
  if (typeof cancelBottomSheetExit === 'function') cancelBottomSheetExit(els.overlay);
  els.overlay.classList?.toggle?.('is-mobile-sheet', mobileSheet);
  if (!mobileSheet && typeof presentMobileCoverLookupPage === 'function') presentMobileCoverLookupPage(album);
  if (mobileSheet) bindCoverLookupMobileSheetSwipe(els.overlay);
  bindCoverLookupOrderedSelectionHold(els.overlay);
  const requestedTaskId = String(options.taskId || '');
  state.coverLookup.modal.collectionName = '';
  if (els.findBetter) els.findBetter.hidden = false;
  const albumTrackSignature = buildTrackPathSignature(album);
  const matchingTask = (state.coverLookup.tasks || []).find((task) => (
    requestedTaskId
      ? String(task?.id || '') === requestedTaskId
      : albumTrackSignature
        && buildTrackPathSignature(task?.album_payload) === albumTrackSignature
  ));
  const savedCandidateSnapshot = normalizeCoverLookupCandidateSnapshot(album.cover_candidate_snapshot);
  const savedCandidateSource = getCoverLookupCandidateSource(matchingTask, savedCandidateSnapshot);
  const cachedCandidateGeneration = String(savedCandidateSource?.generation || matchingTask?.id || '').trim();
  const cachedCandidates = sanitizeCoverLookupPossibleMatches(savedCandidateSource?.candidates).map((candidate) => ({
    ...candidate,
    _coverLookupGeneration: cachedCandidateGeneration,
  }));
  const cachedGallery = cachedCoverLookupGalleryPayload(album);
  const expectedRemoteCount = Math.max(
    Number(matchingTask?.possible_match_count || 0) || 0,
    cachedCandidates.length,
  );
  state.coverLookup.modal.album = album;
  // Slot 1 means the lookup chooses art for the second artbox, not the album cover.
  state.coverLookup.modal.artboxSlot = Number(options.artboxSlot) || 0;
  state.coverLookup.modal.taskId = String(requestedTaskId || matchingTask?.id || '');
  // A new opening of an interrupted card shows its notice again.
  coverLookupDismissedInterruptionNotices.delete(state.coverLookup.modal.taskId);
  state.coverLookup.modal.remoteCover = null;
  state.coverLookup.modal.coverCheck = null;
  state.coverLookup.modal.localInventoryLoaded = false;
  state.coverLookup.modal.localListingVersion = '';
  state.coverLookup.modal.readListingVersion = '';
  state.coverLookup.modal.localCovers = [];
  revokeCoverLookupPastedImageUrls();
  state.coverLookup.modal.pastedImages = [];
  state.coverLookup.modal.manualImageAttachments = [];
  state.coverLookup.modal.otherArt = [];
  state.coverLookup.modal.pendingLocalRef = '';
  state.coverLookup.modal.fallbackLocalSelectionPending = false;
  state.coverLookup.modal.pendingPastedImageId = '';
  state.coverLookup.modal.selectedRemoteId = '';
  state.coverLookup.modal.orderedCoverSelections = [];
  state.coverLookup.modal.orderedSelectionMode = false;
  state.coverLookup.modal.noCoverChosen = false;
  state.coverLookup.modal.orderedCoversRevision = 0;
  state.coverLookup.modal.currentCoverToken = '';
  state.coverLookup.modal.orderedCoverMutationId = '';
  state.coverLookup.modal.orderedCoverBaseline = '[]';
  state.coverLookup.modal.orderedSelectionLoaded = false;
  state.coverLookup.modal.savedCoverStackSize = 0;
  state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
  state.coverLookup.modal.possibleMatches = cachedCandidates;
  state.coverLookup.modal.candidateSnapshot = null;
  state.coverLookup.modal.candidateGeneration = cachedCandidates.length
    ? cachedCandidateGeneration
    : '';
  state.coverLookup.modal.candidateRevision = cachedCandidates.length
    ? Math.max(0, Number(savedCandidateSource?.revision || matchingTask?.candidate_revision || 0) || 0)
    : 0;
  state.coverLookup.modal.expectedRemoteCount = expectedRemoteCount;
  state.coverLookup.modal.activeLocalSelectionRef = '';
  state.coverLookup.modal.suggestedCardKey = '';
  // The artbox's saved covers open selected: one cover checkmarked, two or three numbered.
  const artboxStore = coverLookupArtboxStore();
  artboxStore.seed(album);
  state.coverLookup.modal.remoteSelectionOverrideGeneration = '';
  state.coverLookup.modal.remoteSelectionOverrideCandidateId = '';
  state.coverLookup.modal.remoteSelectionOverrideUrl = '';
  state.coverLookup.modal.seenCandidateImprovementToken = '';
  state.coverLookup.modal.statusText = '';
  state.coverLookup.modal.statusTone = 'neutral';
  state.coverLookup.modal.failureNotice = '';
  state.coverLookup.modal.manualUrlText = '';
  state.coverLookup.modal.manualBusy = false;
  state.coverLookup.modal.manualPendingCount = 0;
  state.coverLookup.modal.manualStatusText = '';
  state.coverLookup.modal.manualStatusTone = 'neutral';
  state.coverLookup.modal.initialScrollPending = true;
  state.coverLookup.modal.suggestionScrollPending = true;
  state.coverLookup.modal.refreshedStalledSnapshotToken = '';
  state.coverLookup.modal.initialScrollTop = null;
  state.coverLookup.modal.galleryError = '';
  state.coverLookup.modal.loading = !cachedGallery
    || !(cachedGallery.local_covers?.length || cachedGallery.other_art?.length);
  state.coverLookup.modal.saving = false;
  if (cachedGallery) applyCoverLookupGalleryPayload(cachedGallery, { confirmLocalInventory: false });
  // Owner (round 13): a notification opens like Album Details, at once with what is known. Only a card whose
  // tracks now belong to two or more albums (the summary's possible_split) stays invisible until the gallery
  // answers, so a split goes straight to the release chooser without a flash of the lookup; that wait has no
  // timeout, because showing the lookup and then removing it is the flash. A split known here never opens it.
  // A gallery cached before the split (an earlier opening) does not show the album is still one (FTC-COVERS-046).
  const awaitIdentity = Boolean(requestedTaskId)
    && matchingTask?.possible_split === true
    && album.identity_resolution !== 'album_split_choice';
  els.overlay.toggleAttribute?.('data-awaiting-identity', awaitIdentity);
  const openSession = coverLookupModalSession;
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  if (els.saveRemote instanceof HTMLButtonElement) {
    els.saveRemote.hidden = false;
    ButtonComponent.setDisabled(els.saveRemote, true);
  }
  // The gallery request leaves before the first render and the drawer's scroll restore (a forced layout),
  // so its round trip overlaps that work instead of following it.
  const galleryLoaded = refreshCoverLookupGallery(false);
  // The album cover's ordered selection loads alongside: both artboxes judge their cards by the files it names,
  // which the album payload does not (each artbox dims the covers the other one uses).
  const orderedSelectionLoaded = artboxStore.load(album);
  // Kept pasted images are listed once LOCAL is known, so one already among them is not shown twice.
  const pastedSession = coverLookupModalSession;
  if (artboxStore.takesPastedImages) {
    galleryLoaded.finally(() => loadCoverLookupPastedImages(album, pastedSession));
  }
  renderCoverLookupModal();
  if (!awaitIdentity) options.onVisible?.();
  restoreCoverLookupDrawerScroll();
  await Promise.all([galleryLoaded, orderedSelectionLoaded]);
  if (awaitIdentity && openSession === coverLookupModalSession) {
    els.overlay.removeAttribute?.('data-awaiting-identity');
    if (!els.overlay.hidden) options.onVisible?.();
  }
  if (!els.overlay.hidden) {
    restoreCoverLookupDrawerScroll();
    ensureCoverLookupPolling();
  }
}

async function openCustomCollectionCoverLookup(collectionName) {
  const name = String(collectionName || '').trim();
  if (!name || (window.AlbumHavenCapabilities
    && !window.AlbumHavenCapabilities.allows('library.covers.upload'))) return;
  coverLookupModalSession += 1;
  const els = getCoverLookupModalElements();
  if (!els.overlay) return;
  revokeCoverLookupPastedImageUrls();
  const artwork = state.ui?.customCollectionArtworkByName?.[name] || null;
  Object.assign(state.coverLookup.modal, {
    album: null,
    artboxSlot: 0,
    sourceAlbum: null,
    collectionName: name,
    taskId: '',
    localCovers: artwork ? [artwork] : [],
    pastedImages: [],
    manualImageAttachments: [],
    pendingLocalRef: '',
    pendingPastedImageId: '',
    selectedRemoteId: '',
    orderedCoverSelections: [],
    possibleMatches: [],
    manualUrlText: '',
    manualBusy: false,
    manualPendingCount: 0,
    manualStatusText: '',
    manualStatusTone: 'neutral',
    saving: false,
  });
  els.overlay.classList?.toggle?.('is-mobile-sheet', false);
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  renderCoverLookupModal();
}

function closeCoverLookupModal({ immediate = false } = {}) {
  const sheetOverlay = getCoverLookupModalElements().overlay;
  if (!immediate && isCoverLookupMobileSheet(sheetOverlay) && !sheetOverlay.hidden && typeof runBottomSheetExit === 'function'
      && runBottomSheetExit(sheetOverlay, () => closeCoverLookupModal({ immediate: true }))) return;
  if (typeof clearTimeout === 'function') {
    clearTimeout(coverLookupGalleryRetryTimer);
    clearTimeout(coverLookupListingCheckTimer);
  }
  coverLookupGalleryRequest += 1;
  coverLookupModalSession += 1;
  const els = getCoverLookupModalElements();
  if (!els.overlay) return;
  const mobileSheet = isCoverLookupMobileSheet(els.overlay);
  if (!mobileSheet && typeof dismissMobilePage === 'function' && dismissMobilePage('cover-lookup')) return;
  els.overlay.hidden = true;
  els.overlay.classList?.remove?.('is-mobile-sheet');
  els.overlay.style?.removeProperty?.('--cover-lookup-sheet-drag-y');
  state.coverLookup.modal.pendingLocalRef = '';
  state.coverLookup.modal.fallbackLocalSelectionPending = false;
  state.coverLookup.modal.pendingPastedImageId = '';
  state.coverLookup.modal.selectedRemoteId = '';
  state.coverLookup.modal.orderedCoverSelections = [];
  state.coverLookup.modal.orderedSelectionMode = false;
  state.coverLookup.modal.noCoverChosen = false;
  state.coverLookup.modal.orderedCoversRevision = 0;
  state.coverLookup.modal.currentCoverToken = '';
  state.coverLookup.modal.orderedCoverMutationId = '';
  state.coverLookup.modal.orderedCoverBaseline = '[]';
  state.coverLookup.modal.orderedSelectionLoaded = false;
  state.coverLookup.modal.suppressOrderedSelectionClickKey = '';
  state.coverLookup.modal.remoteCover = null;
  state.coverLookup.modal.activeLocalSelectionRef = '';
  revokeCoverLookupPastedImageUrls();
  state.coverLookup.modal.pastedImages = [];
  state.coverLookup.modal.manualImageAttachments = [];
  state.coverLookup.modal.suggestedCardKey = '';
  state.coverLookup.modal.manualBusy = false;
  state.coverLookup.modal.manualPendingCount = 0;
  state.coverLookup.modal.manualStatusText = '';
  state.coverLookup.modal.manualStatusTone = 'neutral';
  state.coverLookup.modal.saving = false;
  state.coverLookup.modal.album = null;
  state.coverLookup.modal.collectionName = '';
  state.coverLookup.modal.artboxSlot = 0;
  state.coverLookup.modal.sourceAlbum = null;
  state.coverLookup.modal.taskId = '';
  state.coverLookup.modal.localCovers = [];
  state.coverLookup.modal.otherArt = [];
  state.coverLookup.modal.possibleMatches = [];
  state.coverLookup.modal.candidateSnapshot = null;
  state.coverLookup.modal.candidateGeneration = '';
  state.coverLookup.modal.candidateRevision = 0;
  state.coverLookup.modal.expectedRemoteCount = 0;
  state.coverLookup.modal.statusText = '';
  state.coverLookup.modal.statusTone = 'neutral';
  state.coverLookup.modal.failureNotice = '';
  state.coverLookup.modal.manualUrlText = '';
  if (els.body) els.body.innerHTML = '';
  if (els.saveRemote instanceof HTMLButtonElement) {
    els.saveRemote.hidden = false;
    ButtonComponent.setDisabled(els.saveRemote, true);
  }
  if (els.findBetter) els.findBetter.hidden = false;
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  if (!trackModalOpen && !utilityModalOpen) {
    document.body.classList.remove('modal-open');
  }
  restoreCoverLookupDrawerScroll();
  stopCoverLookupPollingIfIdle();
}

function openCoverLookupDeleteConfirm(path) {
  const els = getCoverLookupDeleteConfirmElements();
  if (!els.overlay || isCoverLookupMutationBlockingControls()) return;
  // A delete never does nothing (owner 2026-11-21, Lisbon): a cover the server could not name says why.
  if (!path) {
    showToast('This cover cannot be deleted yet. Close Cover Look Up and open it again.', 'error', 4000);
    return;
  }
  state.coverLookup.modal.pendingDeletePath = String(path || '');
  if (els.text) {
    els.text.textContent = path === 'custom-collection'
      ? 'Are you sure you want to delete this collection artwork?'
      : 'Are you sure you want to delete this local cover art?';
  }
  els.overlay.style.zIndex = '4700';
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
}

function closeCoverLookupDeleteConfirm() {
  const els = getCoverLookupDeleteConfirmElements();
  if (!els.overlay) return;
  els.overlay.hidden = true;
  state.coverLookup.modal.pendingDeletePath = '';
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  const coverLookupOpen = !document.getElementById('cover-lookup-modal')?.hidden;
  if (!trackModalOpen && !utilityModalOpen && !coverLookupOpen) {
    document.body.classList.remove('modal-open');
  }
}

async function startCoverLookupForAlbum(album, options = {}) {
  if (!album) return;
  const backgroundOnly = Boolean(options?.backgroundOnly);
  const retryTaskId = String(options?.taskId || '').trim();
  const retryTask = retryTaskId
    ? (state.coverLookup.tasks || []).find((task) => String(task?.id || '') === retryTaskId)
    : null;
  const triggerButton = backgroundOnly ? options?.triggerButton : null;
  const triggerWasDisabled = Boolean(triggerButton?.disabled);
  if (!backgroundOnly) {
    const selectedLocalCard = document.getElementById('cover-lookup-modal-body')
      ?.querySelector?.('[data-select-local-cover][data-cover-lookup-local-active]');
    const selectedLocalRef = String(
      selectedLocalCard?.getAttribute?.('data-select-local-cover') || '',
    );
    if (
      selectedLocalRef
      && !String(state.coverLookup.modal.selectedRemoteId || '')
      && !String(state.coverLookup.modal.pendingPastedImageId || '')
    ) {
      state.coverLookup.modal.activeLocalSelectionRef = selectedLocalRef;
    }
  }
  try {
    if (triggerButton) {
      ButtonComponent.setDisabled(triggerButton, true);
      triggerButton.setAttribute?.('aria-busy', 'true');
    }
    if (backgroundOnly && retryTask) {
      const queuedAt = new Date().toISOString();
      state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => (
        String(task?.id || '') === retryTaskId
          ? {
            ...task,
            status: 'running',
            job_kind: 'candidate_lookup',
            job_contract: {
              ...(task.job_contract || {}),
              job_kind: 'candidate_lookup',
            },
            result_kind: '',
            progress: 0,
            progress_label: 'Searching...',
            message: '',
            created_at: queuedAt,
            started_at: '',
            updated_at: queuedAt,
            finished_at: '',
            notification_completed_at: '',
          }
          : task
      ));
      renderCoverLookupDrawer({ preserveInteraction: false, taskIds: [retryTaskId] });
    }
    if (!backgroundOnly) {
      state.coverLookup.modal.manualBusy = true;
      state.coverLookup.modal.statusText = 'Cover search started.';
      state.coverLookup.modal.statusTone = 'neutral';
      renderCoverLookupModal();
      showToast('Cover search started.', 'info', 2200, { placement: 'top-center', fixedViewport: true });
    }
    const manualUrls = !backgroundOnly ? collectManualCoverLookupUrls() : [];
    const reusableTaskId = backgroundOnly
      ? retryTaskId
      : reusableCoverLookupTaskId(album);
    const response = await fetch('/utilities/cover-lookup/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        album,
        task_id: reusableTaskId,
        manual_urls: manualUrls,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to start cover lookup');
    }
    console.log('[AlbumHaven][CoverLookup] Start lookup response.', data);
    const acceptedTask = data.task && typeof data.task === 'object'
      ? (String(data.task.status || '').toLowerCase() === 'pending'
        ? {
          ...data.task,
          status: 'running',
        job_kind: 'candidate_lookup',
        job_contract: {
          ...(data.task.job_contract || {}),
          job_kind: 'candidate_lookup',
        },
          result_kind: '',
          progress_label: 'Searching...',
          started_at: data.task.started_at || new Date().toISOString(),
        }
        : data.task)
      : null;
    if (acceptedTask?.id) {
      const acceptedTaskId = String(acceptedTask.id);
      const existingTasks = state.coverLookup.tasks || [];
      const alreadyListed = existingTasks.some((task) => String(task?.id || '') === acceptedTaskId);
      // Owner (2026-11-18): a new search's card is in the panel at once, on top as the server lists it;
      // appended last it sat under every other notification until a reload re-sorted the list.
      state.coverLookup.tasks = mergeCoverLookupTasksWithNotifications(alreadyListed
        ? existingTasks.map((task) => String(task?.id || '') === acceptedTaskId ? { ...task, ...acceptedTask } : task)
        : [acceptedTask, ...existingTasks]);
      if (!backgroundOnly) {
        state.coverLookup.modal.taskId = acceptedTaskId;
      }
      renderCoverLookupDrawer({ taskIds: [acceptedTaskId] });
    }
    if (!backgroundOnly) {
      state.coverLookup.modal.statusText = String(acceptedTask?.progress_label || 'Searching...');
      state.coverLookup.modal.statusTone = 'neutral';
      state.coverLookup.modal.manualBusy = false;
      renderCoverLookupModal();
    }
    if (backgroundOnly) {
      await loadCoverLookupTasks({ toast: false, mergeFirstPage: true });
    }
  } catch (error) {
    if (backgroundOnly && retryTask) {
      state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => (
        String(task?.id || '') === retryTaskId ? retryTask : task
      ));
      renderCoverLookupDrawer({ taskIds: [retryTaskId] });
    }
    console.error('[AlbumHaven][CoverLookup] Failed to start lookup.', error);
    showToast(error.message || 'Failed to start cover art lookup.', 'error', 2800);
  } finally {
    if (triggerButton) {
      ButtonComponent.setDisabled(triggerButton, triggerWasDisabled);
      triggerButton.removeAttribute?.('aria-busy');
    }
    if (!backgroundOnly) {
      state.coverLookup.modal.manualBusy = false;
      renderCoverLookupModal();
    }
  }
}

function selectLocalCoverFromLookup(sourceRef, { chooseOnly = false } = {}) {
  if (window.AlbumHavenCapabilities?.clientSurface === 'tv') return;
  const modalState = state.coverLookup.modal;
  const untick = !chooseOnly && isUnrecordedTickedCoverLookupChoice('local', String(sourceRef || ''));
  // A deletion already applied its fallback; any other choice is a new draft that still has to be saved.
  if (String(sourceRef || '') !== String(modalState.pendingLocalRef || '')) modalState.fallbackLocalSelectionPending = false;
  state.coverLookup.modal.pendingLocalRef = String(sourceRef || '');
  state.coverLookup.modal.pendingPastedImageId = '';
  state.coverLookup.modal.selectedRemoteId = '';
  state.coverLookup.modal.remoteSelectionOverrideGeneration = '';
  state.coverLookup.modal.remoteSelectionOverrideCandidateId = '';
  state.coverLookup.modal.remoteSelectionOverrideUrl = '';
  applyCoverLookupSelectionIntent({
    key: `local:${String(sourceRef || '')}`,
    reference: { kind: 'local', candidate_cover_ref: String(sourceRef || '') },
  }, { untick });
}

async function saveLocalCoverFromLookup(sourceRef) {
  const session = coverLookupModalSession;
  const album = state.coverLookup.modal.album;
  const taskId = String(state.coverLookup.modal.taskId || '');
  const choice = `local:${sourceRef}`;
  if (!album || !sourceRef || state.coverLookup.modal.saving || isCoverLookupMutationBlockingControls(album)
      || repeatsPendingCoverLookupSave(album, choice)) return;
  const inventoryKey = buildCoverLookupGalleryCacheKey(album);
  // An Other art picture chosen as the cover keeps its name in the reopened LOCAL section (FTC-COVERS-061).
  const listedCovers = [...(state.coverLookup.modal.localCovers || []), ...(state.coverLookup.modal.otherArt || [])];
  let previousAlbum = null;
  let previousGallery = null;
  let previousInventoryMutationSnapshot = null;
  // The chosen file itself becomes the cover: no file is written or renamed, so every card stays (owner 2026-12-06).
  const present = (before, replayed) => {
    ({ album: previousAlbum, gallery: previousGallery, inventory: previousInventoryMutationSnapshot } = before);
    const optimisticAlbum = buildOptimisticCoverUpdatedAlbum(previousAlbum, sourceRef);
    const optimisticSrc = applyOptimisticLocalCoverSelection(album, sourceRef, listedCovers);
    // The optimistic cover is already visible and a failure rolls back with an
    // error alert, so Save closes at once instead of waiting for promotion.
    if (!replayed) closeCoverLookupModal();
    markTrackModalCoverTransitionPending(album, optimisticSrc);
    if (optimisticAlbum) {
      markAlbumCoverRefsFresh([optimisticAlbum]);
      syncCoverLookupAlbumReferences([optimisticAlbum]);
      refreshCoverLookupAlbumArtwork(album, [optimisticAlbum], { updateTrackModal: false });
    }
    return optimisticAlbum;
  };
  const mutation = beginCoverLookupMutation({ album, taskId, session, choice, isSave: true, present });
  if (!mutation) {
    closeCoverLookupModal();
    return;
  }
  const mutationKey = mutation.key;
  coverLookupGalleryRequest += 1;
  try {
    state.coverLookup.modal.saving = true;
    syncCoverLookupSaveButton();
    showCoverLookupMutation(mutation, mutation.baseAlbum);
    if (mutation.previous && !(await waitForCoverLookupMutationTurn(mutation))) return;
    const response = await fetch('/utilities/cover-lookup/local-select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album, source_cover_ref: sourceRef, task_id: taskId }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to select local cover art');
    }
    window.AlbumHavenAppCopy?.forgetCovers([data.selected_cover_ref]);
    allowCoverLookupArtChosen(mutation);
    const updatedAlbums = Array.isArray(data.updated_albums) && data.updated_albums.length
      ? data.updated_albums
      : [data.updated_album].filter(Boolean);
    const showLater = rewindLaterCoverLookupMutations(mutation);
    if (buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutationKey) coverLookupGalleryRequest += 1;
    markAlbumCoverRefsFresh(updatedAlbums);
    syncCoverLookupAlbumReferences(updatedAlbums);
    refreshCoverLookupAlbumArtwork(album, updatedAlbums);
    if (taskId) {
      markCoverLookupTaskActionTaken(taskId, updatedAlbums[0] || album);
      renderCoverLookupDrawer({ taskIds: [taskId] });
    }
    const hasLater = getLaterCoverLookupMutations(mutation).length > 0;
    // Hidden beneath a newer choice, this cover needs no preload before its optimistic picture is dropped.
    if (hasLater) clearOptimisticAlbumCovers(updatedAlbums);
    showLater(updatedAlbums[0]);
    if (hasLater) return;
    const preloadResult = updatedAlbums[0]
      ? await preloadCoverLookupAlbumImageWithTimeout(updatedAlbums[0])
      : false;
    if (preloadResult !== null && !getLaterCoverLookupMutations(mutation).length) {
      clearOptimisticAlbumCovers(updatedAlbums);
      // The card already shows the chosen file's picture, which the save copied into the album's cover.
      refreshCoverLookupAlbumArtwork(album, updatedAlbums, { savedPictureShown: true });
    }
  } catch (error) {
    const showLater = rewindLaterCoverLookupMutations(mutation);
    if (buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutationKey) coverLookupGalleryRequest += 1;
    const currentInventoryMutation = coverLookupLocalInventoryMutations.get(inventoryKey);
    if (currentInventoryMutation
        && coverLookupLocalPathMatches(currentInventoryMutation.selectedPath, sourceRef)) {
      if (previousInventoryMutationSnapshot) {
        coverLookupLocalInventoryMutations.set(inventoryKey, previousInventoryMutationSnapshot);
      } else {
        coverLookupLocalInventoryMutations.delete(inventoryKey);
      }
    }
    if (previousGallery) cacheCoverLookupGalleryPayload(album, previousGallery);
    else invalidateCoverLookupGalleryCache(album);
    if (previousAlbum) {
      clearOptimisticAlbumCovers([previousAlbum]);
      markAlbumCoverRefsFresh([previousAlbum]);
      syncCoverLookupAlbumReferences([previousAlbum]);
      refreshCoverLookupAlbumArtwork(previousAlbum, [previousAlbum]);
    }
    showLater(previousAlbum);
    console.error('[AlbumHaven][CoverLookup] Failed to select local cover.', error);
    showToast(error.message || 'Failed to select local cover art.', 'error', 2800);
  } finally {
    await finishCoverLookupMutation(mutation);
  }
}

async function deleteLocalCoverFromLookup(sourceRef) {
  const session = coverLookupModalSession;
  const ownsModal = () => coverLookupModalSession === session;
  const album = state.coverLookup.modal.album;
  if (!album || !sourceRef) return;
  const mutationKey = buildCoverLookupMutationKey(album);
  const choice = `delete:${sourceRef}`;
  const pendingMutations = getCoverLookupAlbumMutations(album);
  if (pendingMutations.some((pending) => pending.choice === choice)) {
    closeCoverLookupDeleteConfirm();
    return;
  }
  // A delete during a save is queued behind it (owner 2026-11-15); a second one in the same opening waits its turn.
  if (isCoverLookupMutationBlockingControls(album) && !pendingMutations.some((pending) => pending.isSave)) return;
  const previousLocalCovers = Array.isArray(state.coverLookup.modal.localCovers)
    ? state.coverLookup.modal.localCovers.slice()
    : [];
  const previousPendingLocalPath = String(state.coverLookup.modal.pendingLocalRef || '');
  const previousActiveLocalSelectionPath = String(state.coverLookup.modal.activeLocalSelectionRef || '');
  const previousFallbackLocalSelectionPending = Boolean(state.coverLookup.modal.fallbackLocalSelectionPending);
  let previousAlbum = null;
  const remainingLocalCovers = previousLocalCovers.filter((item) => String(item?.candidate_cover_ref || '') !== String(sourceRef || ''));
  const fallbackLocalCoverPath = String(remainingLocalCovers[0]?.candidate_cover_ref || '').trim();
  const deletedPendingLocalSelection = Boolean(previousPendingLocalPath)
    && coverLookupLocalPathMatches(previousPendingLocalPath, sourceRef);
  const deletedActiveLocalSelection = coverLookupLocalPathMatches(
    previousActiveLocalSelectionPath || album?.cover_ref,
    sourceRef,
  );
  const inventoryKey = buildCoverLookupGalleryCacheKey(album);
  const present = (before) => {
    previousAlbum = before.album;
    invalidateCoverLookupGalleryCache(album);
    // A listing that answers before the folder index catches up still names the file: hide it, and keep the
    // fallback selected, from the first render on.
    const inventoryMutation = coverLookupLocalInventoryMutations.get(inventoryKey)
      || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
    inventoryMutation.addedCovers.delete(String(sourceRef));
    inventoryMutation.deletedPaths.add(String(sourceRef));
    if (deletedActiveLocalSelection) inventoryMutation.selectedPath = fallbackLocalCoverPath;
    coverLookupLocalInventoryMutations.set(inventoryKey, inventoryMutation);
    const optimisticAlbum = buildOptimisticCoverDeleteUpdatedAlbum(previousAlbum, sourceRef, fallbackLocalCoverPath);
    if (optimisticAlbum) {
      markAlbumCoverRefsFresh([optimisticAlbum]);
      syncCoverLookupAlbumReferences([optimisticAlbum]);
      refreshCoverLookupAlbumArtwork(album, [optimisticAlbum]);
    }
    return optimisticAlbum;
  };
  const mutation = beginCoverLookupMutation({ album, session, choice, isSave: false, deletedRef: String(sourceRef), present });
  coverLookupGalleryRequest += 1;
  const currentSelection = () => [
    state.coverLookup.modal.pendingLocalRef,
    state.coverLookup.modal.pendingPastedImageId,
    state.coverLookup.modal.selectedRemoteId,
  ].map((value) => String(value || '')).join('\n');
  let selectionAfterDelete = currentSelection();
  // Whatever was selected while the deletion ran is the newer choice and outlives both of its outcomes.
  const keepsSelection = () => ownsModal() && currentSelection() === selectionAfterDelete;
  try {
    closeCoverLookupDeleteConfirm();
    state.coverLookup.modal.localCovers = remainingLocalCovers;
    if (String(state.coverLookup.modal.pendingLocalRef || '') === String(sourceRef || '')) {
      state.coverLookup.modal.pendingLocalRef = '';
    }
    if (String(state.coverLookup.modal.activeLocalSelectionRef || '') === String(sourceRef || '')) {
      state.coverLookup.modal.activeLocalSelectionRef = '';
    }
    if (
      fallbackLocalCoverPath
      && (deletedPendingLocalSelection
        || (deletedActiveLocalSelection && !previousPendingLocalPath))
    ) {
      state.coverLookup.modal.pendingLocalRef = fallbackLocalCoverPath;
      state.coverLookup.modal.fallbackLocalSelectionPending = true;
    }
    state.coverLookup.modal.pendingPastedImageId = '';
    state.coverLookup.modal.selectedRemoteId = '';
    selectionAfterDelete = currentSelection();
    showCoverLookupMutation(mutation, mutation.baseAlbum);
    renderCoverLookupModal();
    if (mutation.previous && !(await waitForCoverLookupMutationTurn(mutation))) return;
    const response = await fetch('/utilities/cover-lookup/local-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // The server selects the card this lookup already shows selected (owner, 2026-11-24).
      body: JSON.stringify({
        album,
        source_cover_ref: sourceRef,
        ...(deletedActiveLocalSelection && fallbackLocalCoverPath ? { next_cover_ref: fallbackLocalCoverPath } : {}),
      }),
    });
    const data = await response.json().catch(() => ({}));
    // The file is already gone from the disk: the cover leaves the list, as a delete would (owner 2026-11-21).
    if (response.status === 404) {
      if (ownsModal()) await refreshCoverLookupGallery(false);
      showToast('That cover file was already gone; it is removed from the list.', 'info', 2800);
      return;
    }
    if (!response.ok || !data.ok) {
      throw Object.assign(new Error(data.error || 'Failed to delete local cover art'), { status: response.status });
    }
    const updatedAlbums = Array.isArray(data.updated_albums) ? data.updated_albums : [data.updated_album].filter(Boolean);
    // The selection is the card the new cover came from; the album's cover is cover.jpg's copy of it. A listing
    // that lags behind the deletion still names the deleted file.
    const gallerySource = String(data.gallery?.selected_source_cover_ref || '');
    const selectedFallbackPath = String(
      (gallerySource && !coverLookupLocalPathMatches(gallerySource, sourceRef) ? gallerySource : '')
      || updatedAlbums[0]?.cover_ref
      || fallbackLocalCoverPath,
    );
    const showLater = rewindLaterCoverLookupMutations(mutation);
    const inventoryMutation = coverLookupLocalInventoryMutations.get(inventoryKey)
      || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
    inventoryMutation.addedCovers.delete(String(sourceRef));
    inventoryMutation.deletedPaths.add(String(sourceRef));
    if (deletedActiveLocalSelection) {
      inventoryMutation.selectedPath = selectedFallbackPath;
      if (!previousPendingLocalPath && keepsSelection()) {
        state.coverLookup.modal.pendingLocalRef = selectedFallbackPath;
        state.coverLookup.modal.fallbackLocalSelectionPending = Boolean(selectedFallbackPath);
      }
    }
    coverLookupLocalInventoryMutations.set(inventoryKey, inventoryMutation);
    if (buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutationKey) coverLookupGalleryRequest += 1;
    markAlbumCoverRefsFresh(updatedAlbums);
    syncCoverLookupAlbumReferences(updatedAlbums);
    refreshCoverLookupAlbumArtwork(album, updatedAlbums);
    showLater(updatedAlbums[0]);
    if (ownsModal()) {
      if (data.gallery && typeof data.gallery === 'object') {
        applyCoverLookupGalleryPayload(data.gallery);
        renderCoverLookupModal();
      } else {
        await refreshCoverLookupGallery(false);
      }
    }
  } catch (error) {
    const showLater = rewindLaterCoverLookupMutations(mutation);
    if (buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutationKey) coverLookupGalleryRequest += 1;
    // Everything below starts from what the album showed when the delete was sent (`mutation.before`), which a
    // failed save it waited for may have changed since the click.
    const before = mutation.before || {};
    const matchesDeleted = (item) => coverLookupLocalPathMatches(item?.candidate_cover_ref, sourceRef);
    // 404: no such file (a failed paste save never wrote its cover.jpg). The delete stands: the cards and the
    // fallback selection stay, and the deletion is kept so a lagging listing cannot bring the card back.
    const fileIsGone = error?.status === 404;
    const inventory = before.inventory || { addedCovers: new Map(), deletedPaths: new Set(), selectedPath: '' };
    if (fileIsGone) {
      inventory.addedCovers.delete(String(sourceRef));
      inventory.deletedPaths.add(String(sourceRef));
    }
    if (fileIsGone || before.inventory) coverLookupLocalInventoryMutations.set(inventoryKey, inventory);
    else coverLookupLocalInventoryMutations.delete(inventoryKey);
    // Otherwise the file's own card comes back where it stood, never a pending save's card at its path.
    const clickedCard = previousLocalCovers.find(matchesDeleted);
    const knownCards = clickedCard && !clickedCard.pending_save ? previousLocalCovers : before.gallery?.local_covers || [];
    const restoredIndex = fileIsGone ? -1 : knownCards.findIndex(matchesDeleted);
    const restoredCard = knownCards[restoredIndex] || null;
    if (ownsModal() && restoredCard) {
      const localCovers = (state.coverLookup.modal.localCovers || []).filter((item) => !matchesDeleted(item));
      localCovers.splice(restoredIndex, 0, restoredCard);
      state.coverLookup.modal.localCovers = localCovers;
      if (keepsSelection()) {
        state.coverLookup.modal.pendingLocalRef = previousPendingLocalPath;
        state.coverLookup.modal.activeLocalSelectionRef = previousActiveLocalSelectionPath;
        state.coverLookup.modal.fallbackLocalSelectionPending = previousFallbackLocalSelectionPending;
      }
    }
    if (previousAlbum) {
      markAlbumCoverRefsFresh([previousAlbum]);
      syncCoverLookupAlbumReferences([previousAlbum]);
      refreshCoverLookupAlbumArtwork(previousAlbum, [previousAlbum]);
    }
    showLater(previousAlbum);
    if (ownsModal()) renderCoverLookupModal();
    if (!fileIsGone) {
      console.error('[AlbumHaven][CoverLookup] Failed to delete local cover.', error);
      showToast(error.message || 'Failed to delete local cover art.', 'error', 2800);
      // No card is known for the file: the server says what the folder holds.
      if (ownsModal() && !restoredCard) await refreshCoverLookupGallery(false);
    }
  } finally {
    await finishCoverLookupMutation(mutation);
  }
}

function selectRemoteCoverFromLookup(candidateId, { chooseOnly = false } = {}) {
  const selectedCandidate = (state.coverLookup.modal.possibleMatches || []).find((candidate) => (
    String(candidate?.id || '') === String(candidateId || '')
  ));
  if (!isSelectableRemoteCoverCandidate(selectedCandidate)) return;
  if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allowsCoverCandidate(selectedCandidate)) return;
  if (String(state.coverLookup.modal.collectionName || '').trim()) {
    state.coverLookup.modal.pendingLocalRef = '';
    state.coverLookup.modal.pendingPastedImageId = '';
    state.coverLookup.modal.selectedRemoteId = String(candidateId || '');
    state.coverLookup.modal.orderedCoverSelections = [];
    syncCoverLookupSelectionUi();
    return;
  }
  const untick = !chooseOnly && isUnrecordedTickedCoverLookupChoice('remote', String(candidateId || ''));
  state.coverLookup.modal.pendingLocalRef = '';
  state.coverLookup.modal.fallbackLocalSelectionPending = false;
  state.coverLookup.modal.pendingPastedImageId = '';
  state.coverLookup.modal.selectedRemoteId = String(candidateId || '');
  state.coverLookup.modal.activeLocalSelectionRef = '';
  const selectionAlbumSignature = buildTrackPathSignature(state.coverLookup.modal.album);
  const selectedCandidateUrl = normalizeCoverLookupCandidateUrl(
    selectedCandidate?.url,
  ).toLowerCase();
  const selectionOwnerTaskId = String((state.coverLookup.tasks || []).find((task) => (
    buildTrackPathSignature(task?.album_payload) === selectionAlbumSignature
    && Array.isArray(task?.possible_matches)
    && task.possible_matches.some((candidate) => (
      selectedCandidateUrl
        ? normalizeCoverLookupCandidateUrl(candidate?.url).toLowerCase() === selectedCandidateUrl
        : String(candidate?.id || '') === String(candidateId || '')
    ))
  ))?.id || '').trim();
  state.coverLookup.modal.remoteSelectionOverrideGeneration = String(
    selectedCandidate?._coverLookupGeneration
    || selectionOwnerTaskId
    || state.coverLookup.modal.candidateGeneration
    || state.coverLookup.modal.candidateSnapshot?.search_generation
    || state.coverLookup.modal.taskId
    || '',
  );
  state.coverLookup.modal.remoteSelectionOverrideCandidateId = String(candidateId || '');
  state.coverLookup.modal.remoteSelectionOverrideUrl = normalizeCoverLookupCandidateUrl(
    selectedCandidate?.url,
  );
  applyCoverLookupSelectionIntent({
    key: `remote:${String(candidateId || '')}`,
    reference: {
      kind: 'remote',
      candidate_id: String(candidateId || ''),
      candidate_generation: String(
        selectedCandidate?._coverLookupGeneration
        || selectedCandidate?.candidate_generation
        || state.coverLookup.modal.candidateGeneration
        || '',
      ),
    },
  }, { untick });
}

function selectPastedCoverFromLookup(imageId) {
  state.coverLookup.modal.pendingLocalRef = '';
  state.coverLookup.modal.fallbackLocalSelectionPending = false;
  state.coverLookup.modal.selectedRemoteId = '';
  state.coverLookup.modal.pendingPastedImageId = String(imageId || '');
  state.coverLookup.modal.activeLocalSelectionRef = '';
  state.coverLookup.modal.remoteSelectionOverrideGeneration = '';
  state.coverLookup.modal.remoteSelectionOverrideCandidateId = '';
  state.coverLookup.modal.remoteSelectionOverrideUrl = '';
  // A staged pasted image is the one choice, as on main: an earlier single local or online pick no longer is.
  if (!state.coverLookup.modal.orderedSelectionMode) {
    state.coverLookup.modal.orderedCoverSelections = [];
    state.coverLookup.modal.noCoverChosen = false;
  }
  syncCoverLookupSelectionUi();
}

async function saveRemoteCoverFromLookup() {
  const session = coverLookupModalSession;
  const ownsModal = () => coverLookupModalSession === session;
  const album = state.coverLookup.modal.album;
  const candidateId = state.coverLookup.modal.selectedRemoteId;
  const selectionOwnerGeneration = String(
    state.coverLookup.modal.remoteSelectionOverrideGeneration || '',
  ).trim();
  // A search's generation is not its task id. Send the owning task's id so the server saves on that task and
  // stops its remaining provider work instead of opening a second task (FTC-COVERS-013).
  const generationOwnerTask = selectionOwnerGeneration
    ? (state.coverLookup.tasks || []).find((task) => coverLookupCandidateGenerationKey(task?.search_generation || task?.id)
      === coverLookupCandidateGenerationKey(selectionOwnerGeneration))
    : null;
  // A repeated search reuses the album's task under a new generation (FTC-COVERS-031). When the modal's task
  // has moved on to another generation, the choice came from that task's earlier run, so it saves on that task.
  const modalTask = (state.coverLookup.tasks || []).find((task) => String(task?.id || '') === String(state.coverLookup.modal.taskId || ''));
  const reusedModalTask = !generationOwnerTask && selectionOwnerGeneration && String(modalTask?.search_generation || '').trim()
    ? modalTask : null;
  const taskId = String(generationOwnerTask?.id || reusedModalTask?.id || selectionOwnerGeneration || state.coverLookup.modal.taskId || '');
  const snapshotGeneration = selectionOwnerGeneration || String(
    state.coverLookup.modal.candidateSnapshot?.search_generation || '',
  ).trim();
  if (!album || (!taskId && !snapshotGeneration) || !candidateId || state.coverLookup.modal.saving
      || isCoverLookupMutationBlockingControls(album)) return;
  const selectedMatch = (state.coverLookup.modal.possibleMatches || []).find((item) => String(item?.id || '') === String(candidateId || ''));
  if (!isSelectableRemoteCoverCandidate(selectedMatch)) return;
  if (window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allowsCoverCandidate(selectedMatch)) return;
  const choice = `remote:${selectedMatch.url || candidateId}`;
  if (repeatsPendingCoverLookupSave(album, choice)) return;
  let previousAlbum = null;
  let previousOptimisticCovers = {};
  let optimisticAlbum = null;
  let optimisticEntry = null;
  const present = (before, replayed) => {
    previousAlbum = before.album;
    previousOptimisticCovers = { ...(state.coverLookup.optimisticAlbumCovers || {}) };
    // Remote saves continue as a task; Save closes at once on every layout.
    if (!replayed) closeCoverLookupModal();
    optimisticAlbum = applyOptimisticRemoteCoverSelection(previousAlbum, selectedMatch, '');
    optimisticEntry = Object.entries(state.coverLookup.optimisticAlbumCovers || {})
      .find(([signature, cover]) => previousOptimisticCovers[signature] !== cover) || null;
    return optimisticAlbum;
  };
  const mutation = beginCoverLookupMutation({ album, taskId, session, choice, isSave: true, present });
  if (!mutation) {
    closeCoverLookupModal();
    return;
  }
  const mutationKey = mutation.key;
  let waitsForWorker = false;
  state.coverLookup.modal.saving = true;
  syncCoverLookupSaveButton();
  try {
    showCoverLookupMutation(mutation, mutation.baseAlbum);
    if (mutation.previous && !(await waitForCoverLookupMutationTurn(mutation))) return;
    const requestPayload = { album, task_id: taskId, candidate_id: candidateId };
    if (snapshotGeneration) requestPayload.snapshot_generation = snapshotGeneration;
    const response = await fetch('/utilities/cover-lookup/save-remote', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestPayload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to save selected cover art');
    }
    allowCoverLookupArtChosen(mutation);
    const showLater = rewindLaterCoverLookupMutations(mutation);
    const optimisticCoverRef = String(data.optimistic_cover_ref || '').trim();
    if (optimisticEntry?.[1]) optimisticEntry[1].coverRef = optimisticCoverRef;
    const acceptedTaskId = String(data.task?.id || taskId || '').trim();
    let previousGallery = null;
    if (acceptedTaskId && selectedMatch) {
      const acceptedTask = data.task && typeof data.task === 'object' ? data.task : null;
      // Until the worker is done it can still overwrite a save sent after it. An internal task is never
      // listed, so its end cannot be observed and is not waited for.
      waitsForWorker = ['pending', 'running'].includes(String(acceptedTask?.status || '')) && !acceptedTask.internal;
      previousGallery = optimisticCoverRef
        ? cacheOptimisticRemoteCoverGallery(album, selectedMatch, optimisticCoverRef, acceptedTaskId, waitsForWorker)
        : cacheOptimisticLinkedRemoteCoverGallery(album, data.optimistic_remote_cover);
      if (acceptedTask) {
        const optimisticPreviewUrl = String(
          optimisticAlbum && typeof buildAlbumDisplayCoverUrl === 'function'
            ? buildAlbumDisplayCoverUrl(optimisticAlbum)
            : '',
        ).trim();
        state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => (
          String(task?.id || '') === acceptedTaskId
            ? {
              ...task,
              ...acceptedTask,
              current_user_cover_preview_url: optimisticPreviewUrl
                || acceptedTask.current_user_cover_preview_url
                || task.current_user_cover_preview_url
                || '',
            }
            : task
        ));
      }
      coverLookupPendingRemoteSaves.set(acceptedTaskId, {
        mutation: waitsForWorker ? mutation : null,
        previousAlbum,
        signature: optimisticEntry?.[0] || '',
        optimisticCover: optimisticEntry?.[1],
        previousOptimisticCover: optimisticEntry
          ? previousOptimisticCovers[optimisticEntry[0]]
          : undefined,
        previousGallery,
        // The file the worker writes when the album holds no copy of this picture.
        savedCoverRef: optimisticCoverRef,
        saveGeneration: String(data.task?.save_generation || ''),
      });
      markCoverLookupTaskActionTaken(acceptedTaskId, optimisticAlbum || album, { persist: false });
    }
    showLater(optimisticAlbum);
    if (ownsModal()) {
      state.coverLookup.modal.saving = false;
      state.coverLookup.modal.manualBusy = false;
      state.coverLookup.modal.pendingLocalRef = '';
      state.coverLookup.modal.selectedRemoteId = '';
    }
    ensureCoverLookupPolling();
    renderCoverLookupDrawer({
      taskIds: acceptedTaskId ? [...new Set([acceptedTaskId, ...(mutation.cardIds || [])])] : [],
    });
  } catch (error) {
    waitsForWorker = false;
    const showLater = rewindLaterCoverLookupMutations(mutation);
    if (
      optimisticEntry
      && state.coverLookup.optimisticAlbumCovers[optimisticEntry[0]] === optimisticEntry[1]
    ) {
      if (previousOptimisticCovers[optimisticEntry[0]]) {
        state.coverLookup.optimisticAlbumCovers[optimisticEntry[0]] = previousOptimisticCovers[optimisticEntry[0]];
      } else {
        delete state.coverLookup.optimisticAlbumCovers[optimisticEntry[0]];
      }
      syncCoverLookupAlbumReferences([previousAlbum]);
      refreshCoverLookupAlbumArtwork(previousAlbum, [previousAlbum]);
    }
    showLater(previousAlbum);
    if (ownsModal()) {
      state.coverLookup.modal.saving = false;
      syncCoverLookupSaveButton();
    }
    console.error('[AlbumHaven][CoverLookup] Failed to save remote cover.', error);
    showToast(error.message || 'Failed to save selected cover art.', 'error', 2800);
  } finally {
    if (!waitsForWorker) releaseCoverLookupMutation(mutation);
    if (buildCoverLookupMutationKey(state.coverLookup.modal.album) === mutationKey) syncCoverLookupSaveButton();
  }
}

async function addRemoteCoverLinksFromLookup() {
  const album = state.coverLookup.modal.album;
  const input = document.getElementById('cover-lookup-pasted-urls');
  const urls = collectManualCoverLookupUrls();
  const attachmentCount = Array.isArray(state.coverLookup.modal.manualImageAttachments)
    ? state.coverLookup.modal.manualImageAttachments.length : 0;
  const collectionName = String(state.coverLookup.modal.collectionName || '').trim();
  if (collectionName) {
    if (!urls.length && !attachmentCount) return;
    extractCoverLookupPendingAttachments();
    if (!urls.length) {
      renderCoverLookupModal();
      return;
    }
    try {
      state.coverLookup.modal.manualBusy = true;
      renderCoverLookupModal();
      const response = await fetch('/api/custom-collections/artwork/extract', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ collection_name: collectionName, urls }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to extract collection artwork.');
      state.coverLookup.modal.possibleMatches = Array.isArray(data.candidates) ? data.candidates : [];
      state.coverLookup.modal.manualUrlText = '';
      if (input) input.value = '';
      state.coverLookup.modal.manualStatusText = '';
      state.coverLookup.modal.manualStatusTone = 'neutral';
    } catch (error) {
      state.coverLookup.modal.manualStatusText = "Couldn't extract images.";
      state.coverLookup.modal.manualStatusTone = 'error';
    } finally {
      state.coverLookup.modal.manualBusy = false;
      renderCoverLookupModal();
    }
    return;
  }
  if (!album || (!urls.length && !attachmentCount)) return;
  const matchedCardKey = extractCoverLookupPendingAttachments();
  if (!urls.length) {
    state.coverLookup.modal.manualStatusText = '';
    state.coverLookup.modal.manualStatusTone = 'neutral';
    renderCoverLookupModal();
    revealCoverLookupCard(matchedCardKey);
    return;
  }
  try {
    state.coverLookup.modal.manualBusy = true;
    state.coverLookup.modal.manualPendingCount =
      Math.max(0, Number(state.coverLookup.modal.manualPendingCount || 0)) + 1;
    state.coverLookup.modal.manualStatusText = '';
    state.coverLookup.modal.manualStatusTone = 'neutral';
    renderCoverLookupModal();
    revealCoverLookupCard(matchedCardKey);
    const response = await fetch('/utilities/cover-lookup/add-remote', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album, task_id: state.coverLookup.modal.taskId || '', urls }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to add remote cover links');
    }
    if (input) {
      input.value = '';
    }
    state.coverLookup.modal.manualUrlText = '';
    if (data.task?.id) {
      state.coverLookup.modal.taskId = String(data.task.id);
    }
    if (data.gallery && typeof data.gallery === 'object') {
      state.coverLookup.modal.remoteCover = data.gallery.remote_cover && typeof data.gallery.remote_cover === 'object' ? data.gallery.remote_cover : null;
      state.coverLookup.modal.localCovers = sortCoverLookupLocalCovers(data.gallery.local_covers);
      state.coverLookup.modal.otherArt = Array.isArray(data.gallery.other_art) ? data.gallery.other_art : [];
    }
    if (data.task && typeof data.task === 'object') {
      state.coverLookup.modal.possibleMatches = Array.isArray(data.task.possible_matches) ? data.task.possible_matches : [];
      applyCoverLookupTaskModalStatus(data.task);
    }
    await loadCoverLookupTasks({ toast: false });
    state.coverLookup.modal.manualStatusText = '';
    state.coverLookup.modal.manualStatusTone = 'neutral';
  } catch (error) {
    state.coverLookup.modal.manualStatusText = "Couldn't extract images.";
    state.coverLookup.modal.manualStatusTone = 'error';
    console.error('[AlbumHaven][CoverLookup] Failed to add remote links.', error);
  } finally {
    state.coverLookup.modal.manualBusy = false;
    state.coverLookup.modal.manualPendingCount = Math.max(
      0,
      Number(state.coverLookup.modal.manualPendingCount || 0) - 1,
    );
    renderCoverLookupModal();
  }
}

// The server could not forget a pasted image it saved as the cover: ask once more, and say so if it still fails.
function forgetSavedCoverLookupPastedImage(album, pastedItem) {
  const albumId = coverLookupAlbumId(album);
  if (!albumId || !pastedItem.stored_id) return;
  fetch('/utilities/cover-lookup/pasted-images/delete', coverLookupPastedImagesRequest({
    album_id: albumId, image_id: pastedItem.stored_id,
  })).then(readCoverLookupPastedImagesResponse).catch((error) => {
    console.warn('[AlbumHaven][CoverLookup] Failed to forget a pasted image saved as the cover.', error);
    showToast('The saved image is still listed under PASTED IMAGES. Delete it there.', 'error', 4000);
  });
}

async function savePastedCoverFromLookup(imageId) {
  const session = coverLookupModalSession;
  const album = state.coverLookup.modal.album;
  const taskId = String(state.coverLookup.modal.taskId || '');
  const pastedItem = (state.coverLookup.modal.pastedImages || []).find((item) => String(item?.id || '') === String(imageId || ''));
  if (!album || !coverLookupPastedImageUrl(pastedItem) || state.coverLookup.modal.saving
      || isCoverLookupMutationBlockingControls(album)) return;
  const choice = `pasted:${pastedItem.data_url || pastedItem.stored_id}`;
  if (repeatsPendingCoverLookupSave(album, choice)) return;
  const inventoryKey = buildCoverLookupGalleryCacheKey(album);
  let previousAlbum = null;
  let previousGallery = null;
  let previousInventoryMutationSnapshot = null;
  const restorePreviousInventory = () => {
    if (previousInventoryMutationSnapshot) {
      coverLookupLocalInventoryMutations.set(inventoryKey, previousInventoryMutationSnapshot);
    } else {
      coverLookupLocalInventoryMutations.delete(inventoryKey);
    }
    if (previousGallery) cacheCoverLookupGalleryPayload(album, previousGallery);
    else invalidateCoverLookupGalleryCache(album);
  };
  const present = (before, replayed) => {
    ({ album: previousAlbum, gallery: previousGallery, inventory: previousInventoryMutationSnapshot } = before);
    // Owner (2026-11-15): the temporary card already has the final file's path and name.
    const finalCoverPath = coverLookupAlbumCoverJpgRef(previousGallery);
    const optimisticPath = finalCoverPath || `pasted-image:${String(pastedItem.id || '')}`;
    const optimisticFilename = finalCoverPath ? 'cover.jpg' : pastedItem.filename;
    const optimisticAlbum = applyOptimisticPastedCoverSelection(previousAlbum, pastedItem);
    if (finalCoverPath && knowsCoverBackup(previousGallery)) {
      cacheReplacedLocalCoverBackup(album, finalCoverPath, predictedCoverBackup(previousGallery), { pending: true });
    }
    cacheOptimisticLocalCoverGallery(album, {
      candidate_cover_ref: optimisticPath,
      preview_url: coverLookupPastedImageUrl(pastedItem),
      filename: optimisticFilename,
      width: pastedItem.width,
      height: pastedItem.height,
      pending_save: true,
    });
    const optimisticGallery = replayed ? null : cachedCoverLookupGalleryPayload(album);
    if (optimisticGallery) {
      applyCoverLookupGalleryPayload(optimisticGallery, { confirmLocalInventory: false });
      renderCoverLookupModal();
    }
    if (!replayed) {
      state.coverLookup.modal.manualBusy = false;
      state.coverLookup.modal.pendingLocalRef = '';
      state.coverLookup.modal.selectedRemoteId = '';
      state.coverLookup.modal.pendingPastedImageId = '';
      closeCoverLookupModal();
    }
    return optimisticAlbum;
  };
  const mutation = beginCoverLookupMutation({ album, taskId, session, choice, isSave: true, present });
  if (!mutation) {
    closeCoverLookupModal();
    return;
  }
  state.coverLookup.modal.saving = true;
  syncCoverLookupSaveButton();
  const keptImageKey = pastedItem.stored_id ? `${coverLookupAlbumId(album)}:${pastedItem.stored_id}` : '';
  if (keptImageKey) coverLookupKeptImagesBeingSaved.add(keptImageKey);
  try {
    showCoverLookupMutation(mutation, mutation.baseAlbum);
    if (mutation.previous && !(await waitForCoverLookupMutationTurn(mutation))) return;
    const response = await fetch('/utilities/cover-lookup/pasted-image-save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        album,
        task_id: taskId,
        image_id: String(pastedItem.id || ''),
        data_url: String(pastedItem.data_url || ''),
        pasted_image_id: String(pastedItem.stored_id || ''),
        mime_type: String(pastedItem.mime_type || ''),
        filename: String(pastedItem.filename || 'pasted-image'),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to save pasted image.');
    }
    window.AlbumHavenAppCopy?.forgetCovers([data.selected_cover_ref]);
    allowCoverLookupArtChosen(mutation);
    if (data.pasted_image_kept) forgetSavedCoverLookupPastedImage(album, pastedItem);
    const updatedAlbums = Array.isArray(data.updated_albums) ? data.updated_albums : [data.updated_album].filter(Boolean);
    const updatedAlbum = updatedAlbums[0];
    const selectedCoverPath = String(data.selected_cover_ref || updatedAlbum?.cover_ref || '').trim();
    const selectedCoverRevision = String(data.cover_revision || updatedAlbum?.cover_revision || '').trim();
    const laterMutations = getLaterCoverLookupMutations(mutation);
    const showLater = rewindLaterCoverLookupMutations(mutation);
    restorePreviousInventory();
    if (laterMutations.some((later) => later.deletedRef && later.deletedRef === selectedCoverPath)) {
      // Deleted before this save landed: the queued delete owns the outcome.
      cacheReplacedLocalCoverBackup(album, selectedCoverPath, data.replaced_cover_backup);
      showLater(updatedAlbum);
      return;
    }
    if (data.matched_cover_ref) {
      selectMatchedExistingCoverLookupCard(album, previousGallery, data.matched_cover_ref);
    } else if (selectedCoverPath) {
      cacheReplacedLocalCoverBackup(album, selectedCoverPath, data.replaced_cover_backup);
      cacheOptimisticLocalCoverGallery(album, {
        candidate_cover_ref: selectedCoverPath,
        // The kept copy is forgotten by this save: the card shows the saved cover itself.
        preview_url: String(pastedItem.data_url || ''),
        // A pasted image is always saved as the album folder's cover.jpg.
        filename: 'cover.jpg',
        width: pastedItem.width,
        height: pastedItem.height,
        cover_revision: selectedCoverRevision,
      });
    }
    clearOptimisticAlbumCovers(updatedAlbums);
    markAlbumCoverRefsFresh(updatedAlbums);
    syncCoverLookupAlbumReferences(updatedAlbums);
    refreshCoverLookupAlbumArtwork(album, updatedAlbums);
    showLater(updatedAlbum);
    const actionedTaskIds = (data.notification_action_taken_task_ids || []).map((id) => String(id || ''));
    const tasksBeforeMark = state.coverLookup.tasks || [];
    actionedTaskIds.forEach((actionedTaskId) => {
      markCoverLookupTaskActionTaken(actionedTaskId, updatedAlbums[0] || album, { persist: false });
    });
    // Marking also matches by album; only the notifications the server actioned keep the mark.
    state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task, index) => (
      actionedTaskIds.includes(String(task?.id || '')) ? task : tasksBeforeMark[index]
    ));
    renderCoverLookupDrawer({ taskIds: actionedTaskIds });
  } catch (error) {
    const showLater = rewindLaterCoverLookupMutations(mutation);
    restorePreviousInventory();
    if (previousAlbum) {
      clearOptimisticAlbumCovers([previousAlbum]);
      markAlbumCoverRefsFresh([previousAlbum]);
      syncCoverLookupAlbumReferences([previousAlbum]);
      refreshCoverLookupAlbumArtwork(previousAlbum, [previousAlbum]);
    }
    showLater(previousAlbum);
    console.error('[AlbumHaven][CoverLookup] Failed to save pasted image.', error);
    showToast(error.message || 'Failed to save pasted image.', 'error', 2800);
  } finally {
    if (keptImageKey) coverLookupKeptImagesBeingSaved.delete(keptImageKey);
    await finishCoverLookupMutation(mutation);
  }
}

async function saveCustomCollectionCoverFromLookup() {
  const modal = state.coverLookup.modal;
  const name = String(modal.collectionName || '').trim();
  const linked = (modal.possibleMatches || []).find((item) => (
    String(item?.id || '') === String(modal.selectedRemoteId || '')
  ));
  const selected = (modal.pastedImages || []).find((item) => (
    String(item?.id || '') === String(modal.pendingPastedImageId || '')
  ));
  if (!name || (!selected?.data_url && !linked?.url)) return;
  const response = await fetch(linked ? '/api/custom-collections/artwork/remote' : '/api/custom-collections/artwork', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(linked
      ? { collection_name: name, url: linked.url }
      : {
        collection_name: name,
        data_url: selected.data_url,
        filename: String(selected.filename || 'collection-cover.jpg'),
      }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to save collection artwork.');
  state.ui.customCollectionArtworkByName ||= {};
  state.ui.customCollectionArtworkByName[name] = data.artwork || null;
  renderCurrentCustomCollectionArtwork(name);
  closeCoverLookupModal();
}

async function deleteCustomCollectionArtwork() {
  const name = String(state.coverLookup.modal.collectionName || '').trim();
  if (!name) return;
  const response = await fetch('/api/custom-collections/artwork', {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ collection_name: name }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to delete collection artwork.');
  state.ui.customCollectionArtworkByName ||= {};
  state.ui.customCollectionArtworkByName[name] = null;
  state.coverLookup.modal.localCovers = [];
  renderCurrentCustomCollectionArtwork(name);
  renderCoverLookupModal();
}

async function saveCoverFromLookup() {
  if (String(state.coverLookup.modal.collectionName || '').trim()) {
    await saveCustomCollectionCoverFromLookup();
    return;
  }
  if (isCoverLookupMutationBlockingControls()) {
    if (state.coverLookup.modal.fallbackLocalSelectionPending) closeCoverLookupModal();
    return;
  }
  await coverLookupArtboxStore().save();
}

async function saveAlbumCoverFromLookup() {
  const pastedImageId = String(state.coverLookup.modal.pendingPastedImageId || '');
  if (pastedImageId) {
    await savePastedCoverFromLookup(pastedImageId);
    return;
  }
  // One cover saves through main's single-cover save, exactly as on main: Save closes at once, the cover shows
  // everywhere optimistically, and the server finishes in the background (owner, 2026-12-05). That includes the
  // replacement a deletion already applied. Only a numbered stack of two or three covers, a change to a saved
  // stack, or the explicit "no cover" choice saves the ordered selection.
  const modal = state.coverLookup.modal;
  const orderedSelections = Array.isArray(modal.orderedCoverSelections) ? modal.orderedCoverSelections : [];
  const changed = hasChangedOrderedCoverSelection(orderedSelections) || clearsSavedCovers();
  const noCover = changed && !orderedSelections.length;
  if (!modal.orderedSelectionMode && !noCover && Number(modal.savedCoverStackSize || 0) <= 1) {
    if (String(modal.selectedRemoteId || '')) {
      await saveRemoteCoverFromLookup();
    } else if (hasPendingLocalCoverSelection()) {
      await saveLocalCoverFromLookup(modal.pendingLocalRef);
    }
    return;
  }
  if (changed) await saveOrderedCoverSelection();
}
