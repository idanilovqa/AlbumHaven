/* Album Details second artbox (slot 1): up to three ordered user-chosen covers under the album cover (owner
   2026-12-11). Slot 0 stays the album cover. Saved, the artbox holds art: an empty "Add art" box (after Add another
   artbox, or a Save with no cover) exists only until Album Details closes. Both artboxes use the same Cover Look Up; this file is the second artbox's store. */
const ALBUM_ADDITIONAL_ARTBOX_SLOT = 1;
const albumAdditionalArtboxState = { pendingAlbumKey: '' };

function getCurrentAlbumDetailsRelease() {
  return state.modalReleases?.[state.modalReleaseIndex] || null;
}

// The second artbox's saved covers, in order.
function additionalArtboxArtworks(source) {
  return (Array.isArray(source?.additional_artworks) ? source.additional_artworks : [])
    .filter((artwork) => Number(artwork?.slot) === ALBUM_ADDITIONAL_ARTBOX_SLOT)
    .sort((left, right) => (Number(left?.position) || 1) - (Number(right?.position) || 1));
}

// UI-14 (owner): Cover Look Up may hold another copy of the album (gallery card, notification), so the
// Album Details release that carries the saved artworks answers for it.
function getAlbumAdditionalArtworks(album) {
  const direct = additionalArtboxArtworks(album);
  if (direct.length) return direct;
  const stableAlbumId = (source) => {
    const albumId = Number(source?.album_id || source?.id || 0);
    return Number.isSafeInteger(albumId) && albumId > 0 ? albumId : 0;
  };
  const identityAliases = (source) => {
    return [
      source?.key,
      source?.album_ref,
      source?.request_key,
      source?.identity_key,
      typeof getAlbumRequestKey === 'function' ? getAlbumRequestKey(source) : '',
    ].map((value) => String(value || '').trim()).filter(Boolean);
  };
  const releases = state.modalReleases || [];
  const albumId = stableAlbumId(album);
  const stableSource = albumId
    ? releases.find((release) => stableAlbumId(release) === albumId && additionalArtboxArtworks(release).length)
    : null;
  const aliases = new Set(identityAliases(album));
  const source = stableSource || releases.find((release) => (
    additionalArtboxArtworks(release).length && identityAliases(release).some((value) => aliases.has(value))
  ));
  return additionalArtboxArtworks(source);
}

// The cover the second artbox shows first; null when it holds none.
function getAlbumAdditionalArtwork(album) {
  return getAlbumAdditionalArtworks(album)[0] || null;
}

// Cover URL helpers take an album-shaped source; give it its own identity so the album's
// optimistic main-cover state never leaks into the second artbox.
function buildAdditionalArtworkCoverSource(album, artwork) {
  return {
    key: `${album?.key || ''}::artbox-${ALBUM_ADDITIONAL_ARTBOX_SLOT}`,
    name: album?.name || '',
    album_artist: album?.album_artist || '',
    tracks: [],
    cover_ref: artwork?.cover_ref || '',
    remote_cover_url: artwork?.remote_cover_url || '',
    remote_cover_source: 'artbox',
  };
}

// The second artbox's covers as the shared stack's slots, in its saved order (owner 2026-12-11: up to three).
function secondArtboxCoverSlots(album) {
  return getAlbumAdditionalArtworks(album).map((artwork, index) => {
    const preview = buildAlbumDisplayCoverUrl(buildAdditionalArtworkCoverSource(album, artwork));
    return {
      selectionId: `artbox-${ALBUM_ADDITIONAL_ARTBOX_SLOT}-${Number(artwork?.position) || index + 1}`,
      imageUrl: preview,
      previewUrl: preview,
      unavailable: !preview,
    };
  });
}

// The second artbox: the cover it shows at the front, its other covers stacked behind it as the album cover's are.
function buildAlbumAdditionalArtboxHtml(album, activeIndex = 0) {
  const albumName = String(album?.name || 'Album');
  const artworks = getAlbumAdditionalArtworks(album);
  const shownIndex = Math.min(artworks.length - 1, Math.max(0, Number(activeIndex) || 0));
  const artwork = artworks[shownIndex];
  if (artwork) {
    const source = buildAdditionalArtworkCoverSource(album, artwork);
    const label = `Second artbox for ${albumName}`;
    const preview = buildAlbumDisplayCoverUrl(source);
    const full = (typeof buildAlbumLightboxCoverUrl === 'function' && buildAlbumLightboxCoverUrl(source)) || preview;
    // UI-14 (owner): like the first artbox, a click opens the full-size art; Cover Look Up and the quick cover
    // search are the hover tools.
    const toolsHtml = `${ButtonComponent.renderActionButton({
      icon: 'search', ariaLabel: `Cover Art Look Up for the ${label.toLowerCase()}`, title: 'Cover Art Look Up',
      className: 'track-modal-cover-tool is-lookup', attributes: { 'data-open-additional-artbox': '1' },
    })}${ButtonComponent.renderActionButton({
      icon: 'bolt', ariaLabel: `Search covers for the ${label.toLowerCase()}`, title: 'Quick cover search',
      className: 'track-modal-cover-tool is-fast-fetch', attributes: { 'data-additional-artbox-quick-search': '1' },
    })}`;
    const frontHtml = buildAlbumArtboxHtml({
      state: 'ready',
      label,
      coverHtml: `<button class="track-modal-cover-button" type="button" data-open-lightbox="1" data-cover-src="${escapeHtml(full)}" data-cover-preview-src="${escapeHtml(preview)}" data-cover-alt="${escapeHtml(label)}" aria-label="${escapeHtml(`Enlarge ${label}`)}"><img src="${escapeHtml(preview)}" alt="${escapeHtml(label)}" decoding="async"></button>`,
      overlayHtml: toolsHtml,
    });
    const presentationHtml = typeof buildAlbumDetailsCoverStackHtml === 'function'
      ? buildAlbumDetailsCoverStackHtml({
        frontHtml, slots: secondArtboxCoverSlots(album), activeIndex: shownIndex, albumName,
        artbox: ALBUM_ADDITIONAL_ARTBOX_SLOT,
      })
      : frontHtml;
    return `<div class="track-modal-cover-shell track-modal-additional-artbox" data-artbox-slot="${ALBUM_ADDITIONAL_ARTBOX_SLOT}">${presentationHtml}</div>`;
  }
  if (albumAdditionalArtboxState.pendingAlbumKey && albumAdditionalArtboxState.pendingAlbumKey === String(album?.key || '')) {
    return `<div class="track-modal-cover-shell track-modal-additional-artbox" data-artbox-slot="${ALBUM_ADDITIONAL_ARTBOX_SLOT}">${buildAlbumArtboxHtml({
      state: 'add',
      label: `Add art to a second artbox for ${albumName}`,
      addLabel: 'Add art',
      addAttributes: { 'data-open-additional-artbox': '1' },
    })}</div>`;
  }
  return '';
}

const ALBUM_ADDITIONAL_ARTBOX_FRONT_IMAGE = '.track-modal-cover-button img:not(.album-details-cover-stack__stand-in)';

// The decoded picture the second artbox shows at its front, kept for the same album drawn again.
function collectAlbumAdditionalArtboxPicture(coverElement) {
  const image = coverElement?.querySelector?.(`.track-modal-additional-artbox ${ALBUM_ADDITIONAL_ARTBOX_FRONT_IMAGE}`);
  return image?.complete && image.naturalWidth > 0 ? image : null;
}

// Draws the second artbox at the end of the cover column, or in its place when it is already shown. After a step in
// its own stack (shuffled: captureAlbumDetailsCoverStack of the stack before it), it redraws alone: its rear cards
// and the cover brought forward keep their decoded pictures, and the album cover is never touched (owner 2026-12-11).
// Drawn again for the same album (keptPicture: collectAlbumAdditionalArtboxPicture before the redraw), a front that
// shows the same address keeps that picture, as the album cover keeps its own: the details loaded again after this
// tab's own Save put a new image there, which reloaded it (FTC-COVERS-073).
function renderAlbumAdditionalArtbox(coverElement, album, shuffled = null, keptPicture = null) {
  if (!coverElement?.querySelectorAll) return;
  const shownIndex = typeof getTrackModalSelectedCoverIndex === 'function'
    ? getTrackModalSelectedCoverIndex(album, ALBUM_ADDITIONAL_ARTBOX_SLOT) : 0;
  const html = buildAlbumAdditionalArtboxHtml(album, shownIndex);
  const [shown, ...extra] = coverElement.querySelectorAll('.track-modal-additional-artbox');
  extra.forEach((node) => node.remove());
  if (!html) {
    shown?.remove();
    return;
  }
  const holder = document.createElement('div');
  if (shuffled && typeof writeAlbumDetailsCoverMarkup === 'function') {
    writeAlbumDetailsCoverMarkup(holder, html, (rear) => albumDetailsShuffleKeptPicture(shuffled, rear));
  } else {
    holder.innerHTML = html;
  }
  const artbox = holder.firstElementChild;
  const raised = shuffled?.rearImages?.[String(shownIndex)];
  const front = artbox.querySelector('.album-details-cover-stack__front .track-modal-cover-button img');
  if (raised && front) {
    raised.removeAttribute('loading');
    raised.alt = front.alt;
    front.replaceWith(raised);
  }
  const drawnFront = !raised && keptPicture ? artbox.querySelector(ALBUM_ADDITIONAL_ARTBOX_FRONT_IMAGE) : null;
  if (drawnFront && drawnFront.getAttribute('src') === keptPicture.getAttribute('src')) {
    keptPicture.alt = drawnFront.alt;
    drawnFront.replaceWith(keptPicture);
  }
  if (shown) shown.replaceWith(artbox);
  else coverElement.append(artbox);
}

function rerenderCurrentAlbumDetails() {
  const release = getCurrentAlbumDetailsRelease();
  if (release && typeof renderTrackModalRelease === 'function') renderTrackModalRelease(release);
}

function showAlbumArtboxContextMenu(x, y, slot) {
  const album = getCurrentAlbumDetailsRelease();
  if (!album) return false;
  const items = [];
  if (slot === ALBUM_ADDITIONAL_ARTBOX_SLOT) {
    items.push('<button type="button" class="album-card-context-menu-item" data-album-card-action="remove-artbox">Remove artbox</button>');
  } else if (
    albumHasDisplayCover(album)
    && !getAlbumAdditionalArtwork(album)
    && albumAdditionalArtboxState.pendingAlbumKey !== String(album.key || '')
  ) {
    items.push('<button type="button" class="album-card-context-menu-item" data-album-card-action="add-artbox">Add another artbox</button>');
  }
  // The album's own artbox also edits its MusicBrainz ID, as the album's card does (not on a phone).
  const editsIdentity = slot !== ALBUM_ADDITIONAL_ARTBOX_SLOT && typeof canEditAlbumIdentity === 'function'
    && canEditAlbumIdentity(album) && !isMobileClient() && !usesMobilePageLayout();
  if (!items.length && !editsIdentity) return false;
  const menu = ensureAlbumCardContextMenu();
  menu.dataset.albumKey = String(album.key || '');
  menu.dataset.menuKind = 'artbox';
  menu.albumContext = album;
  menu.innerHTML = items.join('');
  const open = () => {
    menu.hidden = false;
    placePointerMenu(menu, x, y);
    if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, hideAlbumCardContextMenu);
  };
  menu.hidden = true;
  if (items.length) open();
  if (editsIdentity) void appendAlbumMenuMusicBrainzInfoItem(menu, album, items.length ? null : open);
  return true;
}

function beginAlbumAdditionalArtbox() {
  const album = getCurrentAlbumDetailsRelease();
  if (!album || !albumHasDisplayCover(album) || getAlbumAdditionalArtwork(album)) return;
  albumAdditionalArtboxState.pendingAlbumKey = String(album.key || '');
  rerenderCurrentAlbumDetails();
}

function clearPendingAlbumAdditionalArtbox() {
  albumAdditionalArtboxState.pendingAlbumKey = '';
}

function openAlbumAdditionalArtboxLookup() {
  const album = getCurrentAlbumDetailsRelease();
  if (album) void openCoverLookupModal(album, { artboxSlot: ALBUM_ADDITIONAL_ARTBOX_SLOT });
}

// Quick cover search for the second artbox: its Cover Look Up opens and runs a fresh search right away.
async function quickSearchAlbumAdditionalArtbox() {
  const album = getCurrentAlbumDetailsRelease();
  if (!album) return;
  await openCoverLookupModal(album, { artboxSlot: ALBUM_ADDITIONAL_ARTBOX_SLOT });
  if (state.coverLookup?.modal?.artboxSlot === ALBUM_ADDITIONAL_ARTBOX_SLOT) startCoverLookupForAlbum(state.coverLookup.modal.album);
}

function applyAlbumAdditionalArtworks(albumKey, artworks) {
  const key = String(albumKey || '');
  const list = Array.isArray(artworks) ? artworks : [];
  let updatedRelease = null;
  for (const release of state.modalReleases || []) {
    if (String(release?.key || '') === key) {
      release.additional_artworks = list;
      updatedRelease ||= release;
    }
  }
  if (updatedRelease && typeof cacheHydratedTrackModalAlbum === 'function') {
    cacheHydratedTrackModalAlbum(key, updatedRelease);
  }
  if (getAlbumAdditionalArtwork({ additional_artworks: list }) && albumAdditionalArtboxState.pendingAlbumKey === key) {
    clearPendingAlbumAdditionalArtbox();
  }
  if (String(getCurrentAlbumDetailsRelease()?.key || '') === key) rerenderCurrentAlbumDetails();
}

async function postAlbumAdditionalArtwork(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'The artbox could not be updated.');
  return data;
}

// Remove artbox takes the box away; emptying it (keepEmptyArtbox: Save with no cover) leaves the empty "Add art" box,
// as the box was right after Add another artbox (owner 2026-12-11: "It should not disappear after save, just be empty
// like in default state"). Both delete the artbox's rows.
async function removeAlbumAdditionalArtbox({ keepEmptyArtbox = false } = {}) {
  const album = getCurrentAlbumDetailsRelease();
  if (!album) return;
  if (!getAlbumAdditionalArtwork(album)) {
    if (!keepEmptyArtbox) clearPendingAlbumAdditionalArtbox();
    rerenderCurrentAlbumDetails();
    return;
  }
  // Owner (11-09): removing the artbox is immediate; the server confirms in the background, and a refusal puts
  // the art back with its error.
  const previous = Array.isArray(album.additional_artworks) ? album.additional_artworks : [];
  if (keepEmptyArtbox) albumAdditionalArtboxState.pendingAlbumKey = String(album.key || '');
  applyAlbumAdditionalArtworks(album.key, previous.filter((artwork) => Number(artwork?.slot) !== ALBUM_ADDITIONAL_ARTBOX_SLOT));
  void postAlbumAdditionalArtwork('/utilities/cover-lookup/additional-artwork/remove', {
    album, slot: ALBUM_ADDITIONAL_ARTBOX_SLOT,
  }).then((data) => applyAlbumAdditionalArtworks(album.key, data.additional_artworks)).catch((error) => {
    applyAlbumAdditionalArtworks(album.key, previous);
    showToast(error.message, 'error', 3200);
  });
}

// Covers reach the client as opaque references: one file has one reference, compared exactly.
function sameCoverRef(left, right) {
  const normalize = (value) => String(value || '').trim();
  return Boolean(normalize(left)) && normalize(left) === normalize(right);
}

// The covers the album cover (the first artbox) uses: its saved ordered selection and its shown cover.
function isCoverLookupItemInSavedFirstArtbox(album, item, kind) {
  const saved = Array.isArray(album?.selected_covers) ? album.selected_covers : [];
  if (kind === 'local') {
    return [album?.cover_ref, ...saved.filter((ref) => ref?.kind === 'local').map((ref) => ref.candidate_cover_ref)]
      .some((ref) => sameCoverRef(ref, item?.candidate_cover_ref));
  }
  if (kind === 'remote') {
    const savedRemote = saved.filter((ref) => ref?.kind === 'remote');
    const urls = [album?.remote_cover_url, album?.remote_cover_thumbnail_url, ...savedRemote.map((ref) => ref.url)]
      .map((value) => String(value || '').trim()).filter(Boolean);
    const candidateId = String(item?.id || '').trim();
    return urls.includes(String(item?.url || '').trim())
      || (Boolean(candidateId) && savedRemote.some((ref) => String(ref.candidate_id || '') === candidateId));
  }
  return false;
}

// Cover Look Up choosing for the second artbox: the covers the first artbox uses are dimmed (owner 2026-12-05), with
// every other copy of their pictures (markOtherArtboxDuplicatePictures); every other image stays selectable, the
// artbox's own linked remote cover included. An image a migration left in both artboxes renders as this artbox's own
// selection (owner 2026-12-05 exception); it is dimmed only once the user unselects it (owner 2026-12-08).
function isCoverLookupItemInFirstArtbox(item, kind) {
  const album = state.coverLookup?.modal?.album || {};
  if (kind === 'saved-remote' || isAlbumSecondArtboxItem(album, item, kind)) return false;
  return isCoverLookupItemInSavedFirstArtbox(album, item, kind);
}

function isAlbumSecondArtboxItem(album, item, kind) {
  return getAlbumAdditionalArtworks(album).some((artwork) => {
    if (kind === 'local') return sameCoverRef(artwork.cover_ref, item?.candidate_cover_ref);
    if (kind !== 'remote') return false;
    const url = String(artwork.remote_url || artwork.remote_cover_url || '').trim();
    return Boolean(url) && [item?.url, item?.thumbnail_url].map((value) => String(value || '').trim()).includes(url);
  });
}

// UI-14 (owner): in the album cover's Cover Look Up, the art in the second artbox is dimmed and cannot be chosen,
// except an image the album cover's saved selection also holds (owner 2026-12-05): it keeps its own number here.
// Until the saved selection names its files (loadOrderedCoverSelectionForAlbum), no card is judged: any could be one.
function isCoverLookupItemInSecondArtbox(item, kind) {
  const modal = state.coverLookup?.modal;
  if (!modal || modal.savedCoverCardsPending === true) return false;
  return isAlbumSecondArtboxItem(modal.album, item, kind)
    && !isCoverLookupItemInSavedFirstArtbox(modal.album, item, kind);
}

// A saved cover of the second artbox as an entry of Cover Look Up's selection, keyed like the card that shows it.
function secondArtboxSelectionEntry(artwork) {
  const coverRef = String(artwork?.cover_ref || '').trim();
  if (artwork?.source_kind === 'local') {
    return coverRef ? { key: `local:${coverRef}`, reference: { kind: 'local', candidate_cover_ref: coverRef } } : null;
  }
  const url = String(artwork?.remote_cover_url || '').trim();
  if (!url) return null;
  const candidate = (state.coverLookup.modal.possibleMatches || []).find((item) => (
    String(item?.id || '').trim() && [item?.url, item?.thumbnail_url].map((value) => String(value || '').trim()).includes(url)
  ));
  return candidate ? {
    key: `remote:${candidate.id}`,
    reference: {
      kind: 'remote',
      candidate_id: String(candidate.id),
      candidate_generation: String(candidate._coverLookupGeneration || candidate.candidate_generation
        || state.coverLookup.modal.candidateGeneration || ''),
    },
  } : { key: `remote-url:${normalizeCoverLookupCandidateUrl(url)}`, reference: { kind: 'remote', url } };
}

// The second artbox's saved covers open selected, as the album cover's do: one checkmarked (a linked remote cover
// as the REMOTE card), two or three numbered.
function seedSecondArtboxCoverSelection(album) {
  const artworks = getAlbumAdditionalArtworks(album);
  const saved = artworks.map(secondArtboxSelectionEntry).filter(Boolean);
  const stack = shownSavedCoverSelections(saved);
  const single = saved.length === 1 ? artworks[0] : null;
  const remoteUrl = single?.source_kind === 'remote' ? String(single.remote_cover_url || '') : '';
  Object.assign(state.coverLookup.modal, {
    savedCoverStackSize: saved.length,
    orderedCoverSelections: stack,
    orderedSelectionMode: stack.length > 1,
    orderedCoverBaseline: orderedCoverSelectionSignature(stack),
    orderedSelectionLoaded: true,
    activeLocalSelectionRef: single?.source_kind === 'local' ? String(single.cover_ref || '') : '',
    remoteCover: remoteUrl ? { url: remoteUrl, thumbnail_url: remoteUrl } : null,
  });
}

// What Save sends for one selected cover: a listed file by its reference, an online cover by its address.
function secondArtboxCoverRequest(reference) {
  if (reference?.kind === 'local') {
    const coverRef = String(reference.candidate_cover_ref || '').trim();
    return coverRef ? { source_kind: 'local', source_cover_ref: coverRef } : null;
  }
  if (reference?.kind !== 'remote') return null;
  const candidate = reference.candidate_id
    ? (state.coverLookup.modal.possibleMatches || []).find((item) => String(item?.id || '') === String(reference.candidate_id))
    : null;
  const url = String(candidate?.url || reference.url || '').trim();
  return url ? { source_kind: 'remote', remote_url: url } : null;
}

// Save for the second artbox: its ordered covers replace the saved ones. No cover empties it, freeing its art, by
// the album cover's own rules (clearsSavedCovers, hasChangedOrderedCoverSelection): the only ticked cover clicked
// again, or every numbered cover unticked (owner 2026-12-11: "no covers selected should be an option").
async function saveSecondArtboxCovers() {
  const modal = state.coverLookup.modal;
  const album = modal.album;
  if (!album || modal.saving) return;
  const selections = Array.isArray(modal.orderedCoverSelections) ? modal.orderedCoverSelections : [];
  if (!hasChangedOrderedCoverSelection(selections) && !clearsSavedCovers()) return;
  if (!selections.length) {
    await removeAlbumAdditionalArtbox({ keepEmptyArtbox: true });
    closeCoverLookupModal();
    return;
  }
  const covers = selections.map((entry) => secondArtboxCoverRequest(entry?.reference)).filter(Boolean);
  if (covers.length !== selections.length) return;
  modal.saving = true;
  syncCoverLookupSaveButton();
  try {
    const data = await postAlbumAdditionalArtwork('/utilities/cover-lookup/additional-artwork', {
      album, slot: ALBUM_ADDITIONAL_ARTBOX_SLOT, covers,
    });
    applyAlbumAdditionalArtworks(album.key, data.additional_artworks);
    closeCoverLookupModal();
  } catch (error) {
    showToast(error.message, 'error', 3200);
  } finally {
    modal.saving = false;
    syncCoverLookupSaveButton();
  }
}

// Owner 2026-12-11: the second artbox's store for the one Cover Look Up: it reads this artbox's saved covers, and
// the album cover's only to dim them; Save writes this artbox's. Every rule of choosing is the component's own.
const ADDITIONAL_ARTBOX_COVER_STORES = Object.freeze({
  [ALBUM_ADDITIONAL_ARTBOX_SLOT]: Object.freeze({
    showsGalleryCover: false,
    takesPastedImages: false,
    otherArtboxLabel: 'In the first artbox',
    otherArtboxHint: '',
    seed: (album) => seedSecondArtboxCoverSelection(album),
    load: (album) => loadOrderedCoverSelectionForAlbum(album, { asSelection: false }),
    activeLocalRef: () => String(state.coverLookup.modal.activeLocalSelectionRef || ''),
    hasManualChoice: () => true,
    appliedAutomatically: () => false,
    holdsInOtherArtbox: (item, kind) => isCoverLookupItemInFirstArtbox(item, kind),
    holdsAsOwnSavedCover: (album, item, kind) => isAlbumSecondArtboxItem(album, item, kind),
    ownSavedCoversKnown: () => true,
    otherArtboxPictures: (modal) => firstArtboxPictures(modal),
    save: () => saveSecondArtboxCovers(),
  }),
});

// UI-14 and owner 2026-12-08: one picture, judged by eye, is never in both artboxes, whatever file, name, size or
// format holds it; a genuinely different picture (a back cover, another title) is never dimmed. Pictures are
// compared by signature, as music_app/services/picture_signature.py defines it: the picture as shown (transparency
// over white) averaged over a 16x16 grid of equal areas, with its shape. Two are the same when their shapes agree
// within 3% and no cell differs by more than 24 of 255 in any colour. A listed file's signature is stored by the
// local cover index; only a picture the index cannot have read (a remote preview, the other artbox's remote art)
// is signed here, from its loaded preview, the same way. Previews are same-origin, so they are readable.
const PICTURE_SIGNATURE_GRID = 16;
const PICTURE_MAX_ASPECT_LOG_DIFFERENCE = 0.03;
const PICTURE_MAX_CELL_DIFFERENCE = 24;
const artboxPictureSignatures = new Map();

function parsePictureSignature(text) {
  const [version, width, height, pixels] = String(text || '').split(':');
  if (version !== 'v1' || !(Number(width) > 0) || !(Number(height) > 0)) return null;
  let decoded;
  try { decoded = atob(pixels); } catch (_error) { return null; }
  if (decoded.length !== PICTURE_SIGNATURE_GRID * PICTURE_SIGNATURE_GRID * 3) return null;
  return { width: Number(width), height: Number(height), pixels: Uint8Array.from(decoded, (char) => char.charCodeAt(0)) };
}

// Halving steps first, so every engine averages instead of skipping pixels; then the exact 8x8 area averages.
function computePictureSignature(image) {
  const width = image.naturalWidth || image.width;
  const height = image.naturalHeight || image.height;
  if (!(width > 0) || !(height > 0)) return null;
  const grid = PICTURE_SIGNATURE_GRID;
  const size = grid * 8;
  const canvasOf = (w, h) => Object.assign(document.createElement('canvas'), { width: w, height: h });
  let source = image;
  let w = width;
  let h = height;
  while (w > size * 2 || h > size * 2) {
    w = Math.max(size, Math.ceil(w / 2));
    h = Math.max(size, Math.ceil(h / 2));
    const step = canvasOf(w, h);
    const stepContext = step.getContext('2d');
    if (!stepContext) return null;
    stepContext.imageSmoothingQuality = 'high';
    stepContext.drawImage(source, 0, 0, w, h);
    source = step;
  }
  const canvas = canvasOf(size, size);
  const context = canvas.getContext('2d', { willReadFrequently: true });
  if (!context) return null;
  context.fillStyle = '#fff';
  context.fillRect(0, 0, size, size);
  context.imageSmoothingQuality = 'high';
  context.drawImage(source, 0, 0, size, size);
  let data;
  try { data = context.getImageData(0, 0, size, size).data; } catch (_error) { return null; }
  const pixels = new Uint8Array(grid * grid * 3);
  for (let cell = 0; cell < grid * grid; cell += 1) {
    const left = (cell % grid) * 8;
    const top = Math.floor(cell / grid) * 8;
    const sums = [0, 0, 0];
    for (let y = top; y < top + 8; y += 1) {
      for (let x = left; x < left + 8; x += 1) {
        const index = (y * size + x) * 4;
        sums[0] += data[index];
        sums[1] += data[index + 1];
        sums[2] += data[index + 2];
      }
    }
    sums.forEach((sum, channel) => { pixels[cell * 3 + channel] = Math.round(sum / 64); });
  }
  return { width, height, pixels };
}

function isSamePicture(left, right) {
  if (!left || !right) return false;
  if (Math.abs(Math.log((left.width / left.height) / (right.width / right.height))) > PICTURE_MAX_ASPECT_LOG_DIFFERENCE) return false;
  return left.pixels.every((value, index) => Math.abs(value - right.pixels[index]) <= PICTURE_MAX_CELL_DIFFERENCE);
}

function signPictureUrl(url) {
  if (!url) return Promise.resolve(null);
  if (!artboxPictureSignatures.has(url)) {
    artboxPictureSignatures.set(url, new Promise((resolve) => {
      const image = new Image();
      image.decoding = 'async';
      image.onload = () => resolve(computePictureSignature(image));
      image.onerror = () => resolve(null);
      image.src = url;
    }));
  }
  return artboxPictureSignatures.get(url);
}

// A preview still loading, or one whose source is set only when it scrolls near, is signed once it loads:
// marking never skips a card for good because its picture was not there yet (owner 2026-12-07).
function signLoadedPreview(image) {
  const url = image.currentSrc || image.src;
  if (url && !artboxPictureSignatures.has(url) && image.complete && image.naturalWidth > 0) {
    artboxPictureSignatures.set(url, Promise.resolve(computePictureSignature(image)));
  }
  return url && artboxPictureSignatures.has(url)
    ? artboxPictureSignatures.get(url)
    : new Promise((resolve) => image.addEventListener('load', () => resolve(signLoadedPreview(image)), { once: true }));
}

// The other artbox's pictures: the stored signatures of its listed files, and the previews it shows, signed here
// (its remote art has no stored signature). The second artbox's lookup dims every copy of a picture the first artbox
// uses, its shown cover and each saved cover (owner 2026-12-07); the album cover's lookup dims the second artbox's.
function listedPictureSignatures(modal, isOther) {
  return (Array.isArray(modal.localCovers) ? modal.localCovers : [])
    .filter((item) => isOther(item)).map((item) => parsePictureSignature(item.picture_signature)).filter(Boolean);
}

function firstArtboxPictures(modal) {
  const saved = typeof resolveAlbumDetailsCoverSlots === 'function'
    ? resolveAlbumDetailsCoverSlots(modal.album).filter((slot) => !slot.unavailable) : [];
  return {
    signatures: listedPictureSignatures(modal, (item) => isCoverLookupItemInSavedFirstArtbox(modal.album, item, 'local')),
    urls: typeof buildAlbumDisplayCoverUrl === 'function'
      ? [buildAlbumDisplayCoverUrl(modal.album), ...saved.map(albumDetailsCoverPreviewUrl)].filter(Boolean) : [],
    label: 'In the first artbox',
  };
}

function secondArtboxPictures(modal) {
  const artworks = getAlbumAdditionalArtworks(modal.album);
  return {
    signatures: artworks.length ? listedPictureSignatures(modal, (item) => isAlbumSecondArtboxItem(modal.album, item, 'local')) : [],
    urls: typeof buildAlbumDisplayCoverUrl === 'function'
      ? artworks.map((artwork) => buildAlbumDisplayCoverUrl(buildAdditionalArtworkCoverSource(modal.album, artwork))) : [],
    label: 'Same picture as the second artbox',
  };
}

function coverLookupItemForCard(card, modal) {
  const key = String(card.getAttribute('data-cover-lookup-item-key') || '');
  const separator = key.indexOf(':');
  const kind = key.slice(0, separator);
  const identity = key.slice(separator + 1);
  if (kind === 'local') {
    return { kind, item: (modal.localCovers || []).find((item) => String(item?.candidate_cover_ref || '') === identity) || { candidate_cover_ref: identity } };
  }
  if (kind === 'remote') {
    return { kind, item: (modal.possibleMatches || []).find((item) => String(item?.id || item?.url || '') === identity) || { id: identity } };
  }
  return { kind, item: null };
}

// Holy Wars (owner 2026-12-05, 2026-12-08): a picture saved in both artboxes before the second artbox existed stays
// each artbox's own selection, proven by that saved choice, while it stays selected. Once the user unselects it,
// it is dimmed like any other copy and cannot be selected there again.
function isKeptSharedArtboxSelection(card, modal) {
  if (!card.classList.contains('is-active')) return false;
  const { kind, item } = coverLookupItemForCard(card, modal);
  if (!item) return false;
  return coverLookupArtboxStore().holdsAsOwnSavedCover(modal.album, item, kind);
}

// A card selected in this lookup before its picture was known to be the other artbox's gives that choice up.
function releaseCoverLookupSelectionOf(card, modal) {
  const key = String(card.getAttribute('data-cover-selection-key') || '');
  const localRef = String(card.getAttribute('data-select-local-cover') || '');
  const remoteId = String(card.getAttribute('data-select-remote-cover') || '');
  const selections = Array.isArray(modal.orderedCoverSelections) ? modal.orderedCoverSelections : [];
  const kept = selections.filter((entry) => String(entry?.key || '') !== key);
  const released = kept.length !== selections.length
    || (localRef && modal.pendingLocalRef === localRef) || (remoteId && modal.selectedRemoteId === remoteId);
  modal.orderedCoverSelections = kept;
  if (localRef && modal.pendingLocalRef === localRef) modal.pendingLocalRef = '';
  if (remoteId && modal.selectedRemoteId === remoteId) modal.selectedRemoteId = '';
  return released;
}

function blockOtherArtboxPicture(card, modal, label) {
  if (!card.isConnected || card.classList.contains('is-disabled') || isKeptSharedArtboxSelection(card, modal)) return;
  const released = card.classList.contains('is-active') && releaseCoverLookupSelectionOf(card, modal);
  card.classList.remove('is-active', 'is-selection-limited');
  card.classList.add('is-disabled');
  card.setAttribute('aria-disabled', 'true');
  card.setAttribute('role', 'group');
  card.removeAttribute('tabindex');
  card.removeAttribute('aria-pressed');
  ['data-select-local-cover', 'data-select-remote-cover', 'data-select-pasted-cover', 'data-cover-selection-key', 'data-cover-lookup-local-active']
    .forEach((name) => card.removeAttribute(name));
  card.querySelector('.cover-lookup-art-check')?.remove();
  const actionLabel = card.querySelector('.cover-lookup-art-action-label');
  if (actionLabel) actionLabel.textContent = label;
  if (released && typeof syncCoverLookupSelectionUi === 'function') syncCoverLookupSelectionUi();
}

// Runs after every render and selection change of Cover Look Up. Stored signatures decide at once; a card without
// one (a remote preview) is decided when its preview loads. Work is bounded by the album's own cards.
function markOtherArtboxDuplicatePictures(body) {
  const modal = state.coverLookup?.modal;
  if (!body?.querySelectorAll || !modal?.album) return;
  // Which cards are this artbox's saved, kept choices must be known before any is judged.
  const store = coverLookupArtboxStore();
  if (!store.ownSavedCoversKnown(modal)) return;
  const other = store.otherArtboxPictures(modal);
  if (!other.signatures.length && !other.urls.length) return;
  const cards = Array.from(body.querySelectorAll('.cover-lookup-art-card:not(.is-disabled)'));
  const storedSignature = (card) => {
    const { kind, item } = coverLookupItemForCard(card, modal);
    return kind === 'local' ? parsePictureSignature(item?.picture_signature) : null;
  };
  const block = (card, signature, otherSignatures) => {
    if (signature && otherSignatures.some((otherSignature) => isSamePicture(signature, otherSignature))) {
      blockOtherArtboxPicture(card, modal, other.label);
    }
  };
  cards.forEach((card) => block(card, storedSignature(card), other.signatures));
  void Promise.all(other.urls.map(signPictureUrl)).then((signed) => {
    const otherSignatures = [...other.signatures, ...signed.filter(Boolean)];
    cards.forEach((card) => {
      const stored = storedSignature(card);
      const preview = card.querySelector('.cover-lookup-art-preview-image');
      if (stored) block(card, stored, otherSignatures);
      else if (preview) void signLoadedPreview(preview).then((signature) => block(card, signature, otherSignatures));
    });
  });
}
