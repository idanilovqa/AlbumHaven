function normalizeAlbumDetailsLayout(value) {
  const layout = String(value || '').trim().toLowerCase();
  return ['classic_bar', 'stacked_bar', 'editorial_canvas'].includes(layout)
    ? layout
    : 'classic_bar';
}

// The MusicBrainz artist an album certainly belongs to replaces a tag that names someone
// else, unless the album's release credits another name (display_artist wins, below).
// Display only: the tag itself changes only through an approved tag edit.
function albumIdentityArtist(album) {
  const tagged = album?.album_artist || album?.artist || '';
  const identity = album?.musicbrainz_artist;
  return identity?.tag_differs && identity.canonical_name ? identity.canonical_name : tagged;
}

// An applied MusicBrainz data correction (S4), else the name the album's release credits
// shows in place of the album artist tag; a split
// same-name artist's album shows its group, "Twin Name (Poland)" (D2 S2).
function albumDisplayArtist(album) {
  return album?.display_artist || album?.musicbrainz_artist?.group_label || albumIdentityArtist(album);
}

// The shown artist's credit, each credited artist with its library gallery: the server
// sends it only while the shown artist is the release's credit.
function albumDetailsArtistCredit(album) {
  return album?.artist_credit_links || null;
}

// The romanized form of the album's original-script artist name (J3), or empty.
function albumDetailsRomanizedArtist(album) {
  return typeof romanizedArtistName === 'function' ? romanizedArtistName(albumDisplayArtist(album)) : '';
}

// J3: hover text on desktop; on phones its own line, shown by mobile-layout.css.
function buildAlbumDetailsRomanizedArtistHtml(romanized) {
  const latin = String(romanized || '').trim();
  return latin ? `<div class="album-details-header__romanized">(${escapeHtml(latin)})</div>` : '';
}

// The first source that has a type: the one the user chose, MusicBrainz's release type ("Live", "EP • Live"), the
// file's own tag, the type the library stored for the album, and only then the plain word. A tag of "ALBUM" is also
// what an untagged album carries, so it counts last; a studio album is an "Album" here, as MusicBrainz names it.
function albumDetailsReleaseType(album) {
  const label = typeof galleryAlbumTypeLabel === 'function' ? galleryAlbumTypeLabel(album) : '';
  const stored = label === 'Studio' ? 'Album' : label;
  const tagged = String(album?.release_type || '').trim();
  return (album?.type_chosen && stored) || album?.musicbrainz_release?.type_label
    || (tagged.toUpperCase() === 'ALBUM' ? '' : tagged) || stored || tagged || 'ALBUM';
}

// The duplicate copy a card stands for (owner 2026-12-07): every card of a duplicated album lists the same copies,
// and the card's own tracks lie in exactly one of them. -1 when its tracks name no single copy (one folder holding
// FLAC and MP3 copies of one album, or a card without its tracks).
function albumOwnDuplicateSourceIndex(album, duplicateSources) {
  const ownPaths = new Set((Array.isArray(album?.tracks) ? album.tracks : [])
    .map((track) => String(track?.path || '')).filter(Boolean));
  if (!ownPaths.size) return -1;
  const owning = duplicateSources.flatMap((source, index) => (
    (source?.tracks || []).some((track) => ownPaths.has(String(track?.path || ''))) ? [index] : []
  ));
  return owning.length === 1 ? owning[0] : -1;
}

// Album Details' duplicate copies (owner 2026-12-07): each copy is one chip holding its "Copy N · FORMAT" tab, a
// small folder icon that opens its folder and the Problematic Files "!" that opens its entry there. Three sibling
// buttons, so neither icon switches the tab. Folders open only from a browser on the computer running Album Haven;
// elsewhere the icon stays, disabled, so every copy still names its folder.
// Each copy's rating is the album rating its files carry (its first rated file), or null when unrated; it matches
// duplicate_copy_ratings in library_browse_postgres.py, which flags "Different ratings" in Problematic Files.
function duplicateCopyRatings(duplicateSources) {
  return (Array.isArray(duplicateSources) ? duplicateSources : []).map((source) => (
    (Array.isArray(source?.tracks) ? source.tracks : [])
      .map((track) => Number(track?.album_rating))
      .find((rating) => Number.isInteger(rating) && rating >= 1 && rating <= 10) ?? null
  ));
}

// The duplicates alert, and beside it a second one when the copies carry different ratings.
function buildDuplicateCopyAlertsHtml(duplicateSources) {
  const ratings = new Set(duplicateCopyRatings(duplicateSources).filter((rating) => rating !== null));
  return buildOnPageAlertHtml({
    severity: 'warning', title: 'Duplicate album files', message: 'Album seems to have duplicate files:',
  }) + (ratings.size > 1 ? buildOnPageAlertHtml({
    severity: 'warning', title: 'Different ratings', message: 'Duplicate copies have different ratings',
  }) : '');
}

function buildDuplicateCopyTabsHtml(duplicateSources, { activeIndex = 0, albumKey = '', canOpenFolders = true } = {}) {
  const ratings = duplicateCopyRatings(duplicateSources);
  return duplicateSources.map((source, index) => {
    const copyName = `Copy ${index + 1}`;
    const folder = String(source.folder_path || source.folder_name || `Location ${index + 1}`);
    const activeClass = index === activeIndex ? ' is-active' : '';
    const folderHtml = ButtonComponent.renderActionButton({
      icon: 'folder',
      size: 'small',
      presentation: 'bare',
      ariaLabel: canOpenFolders ? `Open ${copyName} folder` : `${copyName} folder`,
      className: 'track-modal-duplicate-folder',
      title: canOpenFolders ? folder : `${folder} (folders open only on the computer running Album Haven)`,
      disabled: !canOpenFolders,
      attributes: canOpenFolders ? {
        'data-open-track-modal-duplicate-folder': '1',
        'data-album-key': albumKey,
        'data-duplicate-source-index': String(index),
      } : { 'data-duplicate-source-index': String(index) },
    });
    // Every copy is listed in Problematic Files as Duplicate files; its first file names its entry there.
    const problemHtml = buildTrackProblemLinkHtml({
      trackPath: source.tracks?.[0]?.path,
      title: 'Duplicate files. Open this copy in Problematic Files',
      ariaLabel: `Open ${copyName} in Problematic Files`,
      compact: true,
    });
    const label = `${copyName}${source.copy_format ? ` · ${source.copy_format}` : ''}${ratings[index] !== null ? ` · ${ratings[index]}/10` : ''}`;
    return `<span class="track-modal-duplicate-copy${activeClass}"><button class="track-modal-duplicate-tab${activeClass}" type="button" data-track-duplicate-source-index="${index}" title="${escapeHtml(folder)}">${escapeHtml(label)}</button>${folderHtml}${problemHtml}</span>`;
  }).join('');
}


// Owner 2026-12-07: after a two-cover save Album Details showed both covers, then one, then both again: a copy of
// the album read before the save landed (a gallery view, a release set) carried the older selection. The newest
// selection the server confirmed for an album stands until a copy with a newer saved revision arrives.
const confirmedAlbumCoverSelections = new Map();

function rememberConfirmedAlbumCoverSelection(albumId, revision, slots) {
  const id = Number(albumId || 0);
  const savedRevision = Math.max(0, Number(revision) || 0);
  if (!(id > 0) || (confirmedAlbumCoverSelections.get(id)?.revision ?? -1) > savedRevision) return;
  confirmedAlbumCoverSelections.set(id, { revision: savedRevision, slots: slots.map((slot) => ({ ...slot })) });
}

// A single-cover save replaces the album's selection without an ordered answer: its own copy speaks again.
function forgetConfirmedAlbumCoverSelection(albumId) {
  confirmedAlbumCoverSelections.delete(Number(albumId || 0));
}

function newestAlbumCoverSelection(album) {
  const confirmed = confirmedAlbumCoverSelections.get(Number(album?.selected_covers_album_id || album?.album_id || 0));
  const revision = Number(album?.selected_covers_revision);
  if (!confirmed || (album?.selected_covers_loaded === true && revision >= confirmed.revision)) return album;
  return { selected_covers_loaded: true, selected_covers: confirmed.slots };
}

function resolveAlbumDetailsCoverSlots(source) {
  const album = newestAlbumCoverSelection(source);
  if (album?.selected_covers_loaded !== true || !Array.isArray(album.selected_covers)) return [];
  return album.selected_covers.slice(0, 3).map((slot) => ({
    selectionId: String(slot?.selectionId || slot?.selection_id || ''),
    // A downloaded local cover's provider, for its badge (owner 2026-11-17), and the provider's page for the
    // album that badge links to, when the save recorded one (owner 2026-12-05).
    ...(slot?.kind ? { kind: String(slot.kind) } : {}),
    ...(slot?.source ? { source: String(slot.source) } : {}),
    ...(slot?.album_url ? { albumUrl: String(slot.album_url) } : {}),
    ...(slot?.edition ? { edition: String(slot.edition) } : {}),
    imageUrl: String(slot?.imageUrl || slot?.image_url || ''),
    // The picture Cover Look Up's card already decoded for this file, right after it was saved.
    ...(slot?.previewUrl || slot?.preview_url ? { previewUrl: String(slot.previewUrl || slot.preview_url) } : {}),
    unavailable: slot?.unavailable === true || !String(slot?.imageUrl || slot?.image_url || ''),
  })).filter((slot) => slot.selectionId);
}

// Everything Album Details' cover column draws from an album's covers. A picture address on hand right after a save
// is left out: the same selection keeps the picture it shows whatever its address.
function albumDetailsCoverSignature(album) {
  const slots = resolveAlbumDetailsCoverSlots(album).map(({ previewUrl, ...slot }) => slot);
  const fields = Object.entries(album || {}).filter(([field]) => field === 'poor_art_quality'
    || ['cover_', 'remote_cover_', 'local_cover_'].some((prefix) => field.startsWith(prefix)));
  return JSON.stringify([album?.album_id || album?.id || album?.key || '', slots, fields.sort(([a], [b]) => (a < b ? -1 : 1))]);
}

const drawnAlbumDetailsCovers = new WeakMap();
// The last redraws of Album Details' cover column: when, who asked, and whether its covers had changed. A redraw
// replaces the Cover Look Up button, and a press that met one says only that the button went (FTC-COVERS-019P).
const albumDetailsRedraws = [];
const ALBUM_DETAILS_REDRAWS_KEPT = 12;
if (typeof window !== 'undefined') window.__ALBUM_HAVEN_ALBUM_DETAILS_REDRAWS__ = albumDetailsRedraws;

function rememberDrawnAlbumDetailsCovers(cover, album) {
  if (!cover) return;
  const signature = albumDetailsCoverSignature(album);
  albumDetailsRedraws.push({
    at: typeof performance === 'object' ? Math.round(performance.now()) : 0,
    changed: drawnAlbumDetailsCovers.get(cover) !== signature,
    callers: typeof diagnosticCallers === 'function' ? diagnosticCallers() : '',
  });
  if (albumDetailsRedraws.length > ALBUM_DETAILS_REDRAWS_KEPT) albumDetailsRedraws.shift();
  drawnAlbumDetailsCovers.set(cover, signature);
}

function albumDetailsShowsCovers(cover, album) {
  return Boolean(cover) && drawnAlbumDetailsCovers.get(cover) === albumDetailsCoverSignature(album);
}

// The rear-cover preview Album Details shows; the gallery preloads the same URL (owner 2026-11-16). Right after a
// save it is the picture Cover Look Up's card already decoded for the same file, so the artboxes show it at once
// (owner 2026-12-09: the front showed an empty card, then the new cover drawn in over a white box).
function albumDetailsCoverPreviewUrl(slot) {
  if (slot?.previewUrl) return String(slot.previewUrl);
  const url = String(slot?.imageUrl || '');
  return url ? `${url}${url.includes('?') ? '&' : '?'}size=480` : '';
}

// The full-size address the viewer opens for an album's cover, and the one its art is preloaded at: the selected
// cover shown, else the album's own cover.
function albumFullSizeArtUrl(album, selectedCover = null) {
  return String(selectedCover?.imageUrl || (typeof buildAlbumLightboxCoverUrl === 'function'
    ? buildAlbumLightboxCoverUrl(album) : '') || '').trim();
}

// The cover stack of one artbox in Album Details' cover column: 0 the album cover, 1 the second artbox. Both artboxes
// draw, browse and shuffle their own covers with this one stack (owner 2026-12-11).
function albumDetailsArtboxCoverStack(container, artbox = 0) {
  return container?.querySelector?.(`.album-details-cover-stack[data-album-details-artbox="${Number(artbox) || 0}"]`) || null;
}

function buildAlbumDetailsCoverStackHtml(config = {}) {
  const frontHtml = String(config.frontHtml || '');
  const artbox = Number(config.artbox) || 0;
  const slots = resolveAlbumDetailsCoverSlots({
    selected_covers_loaded: true,
    selected_covers: Array.isArray(config.slots) ? config.slots : [],
  });
  if (slots.length < 2) return frontHtml;
  const canBrowse = slots.filter((slot) => !slot.unavailable).length > 1;
  const activeIndex = Math.min(
    slots.length - 1,
    Math.max(0, Number.isInteger(config.activeIndex) ? config.activeIndex : 0),
  );
  const albumName = String(config.albumName || 'Album');
  const rearHtml = slots
    .map((slot, index) => ({ slot, index }))
    .filter(({ index }) => index !== activeIndex)
    .map(({ slot, index }, rearIndex) => {
    const positionClass = rearIndex === 0 ? 'is-top' : 'is-bottom';
    const label = `Show cover ${index + 1} of ${slots.length} for ${albumName}`;
    if (slot.unavailable) {
      return `<span class="album-details-cover-stack__rear ${positionClass} is-unavailable" data-album-details-cover-index="${index}" role="img" aria-label="${escapeHtml(label)} unavailable"></span>`;
    }
    const previewUrl = albumDetailsCoverPreviewUrl(slot);
    // A picture already decoded on the page paints with the card, never waiting as a lazy image.
    const loading = slot.previewUrl ? '' : ' loading="lazy"';
    return `<button class="album-details-cover-stack__rear ${positionClass}" type="button" data-album-details-cover-index="${index}" data-album-details-cover-selection="${escapeHtml(slot.selectionId)}" aria-label="${escapeHtml(label)}"><img src="${escapeHtml(previewUrl)}" alt=""${loading} decoding="async"></button>`;
  }).join('');
  const previous = canBrowse ? ButtonComponent.renderActionButton({
    icon: 'previous',
    ariaLabel: 'Show previous selected cover',
    className: 'album-details-cover-nav album-details-cover-nav--previous',
    shape: 'round',
    presentation: 'bare',
    attributes: { 'data-album-details-cover-step': '-1' },
  }) : '';
  const next = canBrowse ? ButtonComponent.renderActionButton({
    icon: 'next',
    ariaLabel: 'Show next selected cover',
    className: 'album-details-cover-nav album-details-cover-nav--next',
    shape: 'round',
    presentation: 'bare',
    attributes: { 'data-album-details-cover-step': '1' },
  }) : '';
  return `<div class="album-details-cover-stack" data-album-details-cover-count="${slots.length}" data-album-details-cover-active-index="${activeIndex}" data-album-details-artbox="${artbox}"><div class="album-details-cover-stack__rear-layer">${rearHtml}</div><div class="album-details-cover-stack__front">${frontHtml}</div><div class="album-details-cover-stack__navigation">${previous}${next}</div></div>`;
}

function bindAlbumDetailsCoverStackPointer(stack) {
  if (!stack?.addEventListener || stack.dataset?.pointerTrackingBound === '1') return;
  if (!stack.dataset) stack.dataset = {};
  stack.dataset.pointerTrackingBound = '1';
  const clear = () => {
    stack.style.removeProperty('--album-cover-pointer-x');
    stack.style.removeProperty('--album-cover-pointer-y');
    stack.style.removeProperty('--album-cover-pointer-rotation');
  };
  stack.addEventListener('pointermove', (event) => {
    // The shuffle measured the settled stack; the covers keep that pose until it ends.
    if (stack.classList?.contains('is-shuffling')) return;
    const bounds = stack.getBoundingClientRect();
    const x = Math.max(-1, Math.min(1, ((event.clientX - bounds.left) / bounds.width) * 2 - 1));
    const y = Math.max(-1, Math.min(1, ((event.clientY - bounds.top) / bounds.height) * 2 - 1));
    stack.style.setProperty('--album-cover-pointer-x', `${(x * 2).toFixed(3)}px`);
    stack.style.setProperty('--album-cover-pointer-y', `${(y * 2).toFixed(3)}px`);
    stack.style.setProperty('--album-cover-pointer-rotation', `${(x * 0.6).toFixed(3)}deg`);
  });
  // Owner 2026-11-16: quick clicks on the arrows or rear covers are double clicks that selected the table's "#"
  // header, and a mouse-focused arrow flashed a ring when it lost focus. A mouse press neither starts a text
  // selection nor moves focus; the click still browses, and keyboard focus is unchanged.
  stack.addEventListener('mousedown', (event) => {
    if (event.button === 0 && event.target?.closest?.('[data-album-details-cover-step], [data-album-details-cover-index]')) {
      event.preventDefault();
    }
  });
  stack.addEventListener('pointerup', clear);
  stack.addEventListener('pointerleave', clear);
  stack.addEventListener('pointercancel', clear);
}

function albumDetailsCoverRearPose(stack, index) {
  const rear = stack?.querySelector?.(`.album-details-cover-stack__rear[data-album-details-cover-index="${index}"]`);
  return rear?.classList?.contains('is-bottom') ? 'is-bottom' : (rear ? 'is-top' : '');
}

// A cover's pose about its own centre: translate(x, y) rotate(rotate) scale(scaleX, scaleY). Every shuffle keyframe
// uses this one form, so the browser interpolates each part on its own and covers that share a path stay together.
function albumDetailsCoverPoseCss(pose) {
  return `translate(${pose.x}px, ${pose.y}px) rotate(${pose.rotate}deg) scale(${pose.scaleX}, ${pose.scaleY})`;
}

function albumDetailsCoverBorderBoxExtra(style, sides) {
  if (style.boxSizing === 'border-box') return 0;
  return sides.reduce((sum, side) => sum
    + (parseFloat(style[`padding${side}`]) || 0) + (parseFloat(style[`border${side}Width`]) || 0), 0);
}

// Where a laid-out cover settles: its untransformed box (centre and border-box size, in viewport pixels) and the
// pose its stylesheet gives it. The settled stack is the single source of every shuffle start and end frame. A cover
// that ends on itself has no final transform keyframe: the browser ends it on its own stylesheet value, exactly.
function measureAlbumDetailsCover(element) {
  const style = getComputedStyle(element);
  const values = style.transform && style.transform !== 'none'
    ? style.transform.slice(style.transform.indexOf('(') + 1, -1).split(',').map(Number)
    : [1, 0, 0, 1, 0, 0];
  // A matrix3d keeps its 2D part at 0, 1, 4, 5 (a, b, c, d) and 12, 13 (e, f).
  const [a, b, c, d, e, f] = values.length === 16 ? [0, 1, 4, 5, 12, 13].map((i) => values[i]) : values;
  const scaleX = Math.hypot(a, b);
  const bounds = element.getBoundingClientRect();
  return {
    // Covers turn about their centre, so the drawn centre is the box centre moved by the translation (e, f).
    centerX: bounds.left + bounds.width / 2 - e,
    centerY: bounds.top + bounds.height / 2 - f,
    width: parseFloat(style.width) + albumDetailsCoverBorderBoxExtra(style, ['Left', 'Right']),
    height: parseFloat(style.height) + albumDetailsCoverBorderBoxExtra(style, ['Top', 'Bottom']),
    pose: { x: e, y: f, rotate: Math.atan2(b, a) * 180 / Math.PI, scaleX, scaleY: (a * d - b * c) / scaleX },
  };
}

// The pose that draws `subject`'s box exactly where `target`'s box is drawn in `pose` (target's own by default).
function albumDetailsCoverPoseOver(subject, target, pose = target.pose) {
  return {
    x: target.centerX - subject.centerX + pose.x,
    y: target.centerY - subject.centerY + pose.y,
    rotate: pose.rotate,
    scaleX: pose.scaleX * (target.width / subject.width),
    scaleY: pose.scaleY * (target.height / subject.height),
  };
}

// The front cover's decoded picture, drawn once as the image shows it (its object-fit, the album art fit setting):
// a canvas never loads.
function drawAlbumDetailsCoverPicture(image, width, height) {
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(width));
  canvas.height = Math.max(1, Math.round(height));
  canvas.setAttribute('aria-hidden', 'true');
  const fit = getComputedStyle(image).objectFit;
  let drawn = { x: 0, y: 0, width: canvas.width, height: canvas.height };
  if (fit === 'contain' || fit === 'cover' || fit === 'scale-down') {
    const fitted = (fit === 'cover' ? Math.max : Math.min)(canvas.width / image.naturalWidth, canvas.height / image.naturalHeight);
    const ratio = fit === 'scale-down' ? Math.min(1, fitted) : fitted;
    const scaled = { width: image.naturalWidth * ratio, height: image.naturalHeight * ratio };
    drawn = { ...scaled, x: (canvas.width - scaled.width) / 2, y: (canvas.height - scaled.height) / 2 };
  }
  canvas.getContext('2d')?.drawImage(image, drawn.x, drawn.y, drawn.width, drawn.height);
  return canvas;
}

// A copy of the front cover for the leaving cover the shuffle moves, showing the front's decoded picture. A copy of
// its image loaded the picture again (cover responses are not kept for new images) and showed the leaving cover blank
// as the shuffle began (owner 2026-12-09: "I see a blink on the front cover, as it reloads"). The image is out of the
// front while it is copied, so the copy never requests it.
function copyAlbumDetailsCoverFront(front, decodedImage) {
  if (typeof HTMLImageElement === 'undefined' || !(decodedImage instanceof HTMLImageElement)) return front.cloneNode(true);
  const box = decodedImage.getBoundingClientRect();
  const scale = globalThis.devicePixelRatio || 1;
  const marker = document.createElement('span');
  marker.setAttribute('data-album-details-cover-picture', '');
  decodedImage.replaceWith(marker);
  const copy = front.cloneNode(true);
  marker.replaceWith(decodedImage);
  copy.querySelector('[data-album-details-cover-picture]')?.replaceWith(drawAlbumDetailsCoverPicture(decodedImage, box.width * scale, box.height * scale));
  return copy;
}

// A copy of a copied front cover: a cloned canvas is blank until drawn again.
function copyAlbumDetailsCoverGhost(ghost) {
  const copy = ghost.cloneNode(true);
  const pictures = ghost.querySelectorAll?.('canvas') || [];
  copy.querySelectorAll?.('canvas').forEach((canvas, index) => {
    if (pictures[index]) canvas.getContext('2d')?.drawImage(pictures[index], 0, 0);
  });
  return copy;
}

// What the stack looks like before a cover switch re-renders it: the shuffle animates from here.
function captureAlbumDetailsCoverStack(stack) {
  const front = stack?.querySelector?.('.album-details-cover-stack__front');
  if (!front) return null;
  const poses = {};
  const rearImages = {};
  stack.querySelectorAll('.album-details-cover-stack__rear').forEach((rear) => {
    const index = rear.getAttribute('data-album-details-cover-index');
    poses[index] = albumDetailsCoverRearPose(stack, index);
    // The decoded rear picture stands in for the rising cover until its own image arrives (owner 2026-11-17:
    // "the cover that appears from underneath is absent").
    const image = rear.querySelector('img');
    if (image?.complete && image.naturalWidth > 0) rearImages[index] = image;
  });
  const frontImage = front.querySelector('.track-modal-cover-visual img:not(.album-details-cover-stack__stand-in)');
  const decodedFront = frontImage?.complete && frontImage.naturalWidth > 0 ? frontImage : null;
  return {
    front: copyAlbumDetailsCoverFront(front, decodedFront),
    frontImage: decodedFront,
    activeIndex: Number(stack.getAttribute('data-album-details-cover-active-index')),
    poses,
    rearImages,
  };
}

// The decoded picture a rear card keeps after a cover switch: the front's for the cover that left it, else its own.
function albumDetailsShuffleKeptPicture(previous, rear) {
  const index = rear.getAttribute('data-album-details-cover-index');
  return (String(previous?.activeIndex) === index ? previous.frontImage : previous?.rearImages?.[index]) || null;
}

// After a cover switch, each rear card keeps the decoded picture element its cover showed before: the cover that left
// the front keeps the front's, and the cover that moves from one rear place to the other keeps its own. New images
// loaded the pictures again (the one that left the front even fetched it, at the rear preview's address), and a card
// showed its empty panel until its image arrived, a blink as the shuffle settled (owner 2026-12-09: "I see a blink on
// the front cover, as it reloads"). The cover brought forward already keeps its rear picture.
function keepAlbumDetailsCoverStackPictures(previous, stack) {
  stack?.querySelectorAll?.('.album-details-cover-stack__rear').forEach((rear) => {
    const image = albumDetailsShuffleKeptPicture(previous, rear);
    const rearImage = rear.querySelector('img');
    if (!image || !rearImage || image === rearImage) return;
    // A rear card's picture is decorative (the card is the labelled control) and owns no load handling.
    ['onload', 'onerror', 'loading'].forEach((attribute) => image.removeAttribute(attribute));
    image.alt = '';
    rearImage.replaceWith(image);
  });
}

// The decoded picture each rear card shows and the selected cover it shows, by cover index.
function collectAlbumDetailsRearPictures(stack) {
  const pictures = {};
  stack?.querySelectorAll?.('.album-details-cover-stack__rear').forEach((rear) => {
    const image = rear.querySelector('img');
    if (!image?.complete || !(image.naturalWidth > 0)) return;
    pictures[rear.getAttribute('data-album-details-cover-index')] = {
      image, selectionId: rear.getAttribute('data-album-details-cover-selection'),
    };
  });
  return pictures;
}

// The decoded picture a redrawn rear card keeps at once: the one it showed, while it shows the same selected cover.
function albumDetailsRedrawKeptPicture(pictures, rear) {
  const picture = pictures?.[rear.getAttribute('data-album-details-cover-index')];
  return picture && picture.selectionId === rear.getAttribute('data-album-details-cover-selection') ? picture.image : null;
}

// The markup each button block over the album cover was built from: the page moves the block (the phone's inline layouts)
// and edits its buttons (a busy fetch), so the block itself no longer says what it was built as.
const albumDetailsCoverActionsBuilt = new WeakMap();

const albumDetailsButtonLabels = (block) => [...block.querySelectorAll('button')]
  .map((button) => button.getAttribute('aria-label')).join('\n');

// The button block shown for this cover column: over the album cover, or beside it in the phone's inline layouts.
function shownAlbumDetailsCoverActions(container) {
  return container.querySelector('.track-modal-cover-shell:not(.track-modal-additional-artbox) .album-artbox__overlay')
    || container.closest('.mobile-album-overview')?.querySelector(':scope > .mobile-album-actions') || null;
}

// Puts what stands beside [drawn] beside [kept], in place of what stood there. [kept] never leaves the page, not even
// within this call: that alone drops a press, hover and focus.
function writeAroundAlbumDetailsElement(kept, drawn) {
  [...kept.parentNode.childNodes].forEach((node) => { if (node !== kept) node.remove(); });
  const siblings = [...drawn.parentNode.childNodes];
  const at = siblings.indexOf(drawn);
  kept.before(...siblings.slice(0, at));
  kept.after(...siblings.slice(at + 1));
}

// Puts [content] in the cover column around the buttons already shown, when it was built with the same buttons
// (FTC-COVERS-019P: replaced under the pointer, they faded out and in, and a press on one was lost).
// False, with nothing changed, when the buttons differ or the page holds them in another shape.
function writeAroundAlbumDetailsCoverActions(container, content) {
  const next = content.querySelector('.album-artbox__overlay');
  const shown = next ? shownAlbumDetailsCoverActions(container) : null;
  // Seeing a new automatic cover relabels its button in place, so the labels shown count as well as those built.
  if (!shown || albumDetailsCoverActionsBuilt.get(shown) !== next.outerHTML
    || albumDetailsButtonLabels(shown) !== albumDetailsButtonLabels(next)) return false;
  if (!container.contains(shown)) {
    next.remove();
    container.replaceChildren(content);
    return true;
  }
  const levels = [];
  let kept = shown;
  let drawn = next;
  while (kept !== container && drawn !== content) {
    if (kept.tagName !== drawn.tagName || kept.classList.contains('is-shuffling')) return false;
    levels.push([kept, drawn]);
    kept = kept.parentNode;
    drawn = drawn.parentNode;
  }
  if (kept !== container || drawn !== content) return false;
  levels.forEach(([element, replacement]) => {
    writeAroundAlbumDetailsElement(element, replacement);
    if (element === shown) return;
    [...element.attributes].forEach(({ name }) => {
      // The stack's pointer tracking stays bound to the element, with the tilt it set.
      if (!replacement.hasAttribute(name) && !['data-pointer-tracking-bound', 'style'].includes(name)) element.removeAttribute(name);
    });
    [...replacement.attributes].forEach(({ name, value }) => element.setAttribute(name, value));
  });
  return true;
}

function rememberAlbumDetailsCoverActions(container) {
  const actions = container?.querySelector?.('.album-artbox__overlay');
  if (actions && !albumDetailsCoverActionsBuilt.has(actions)) albumDetailsCoverActionsBuilt.set(actions, actions.outerHTML);
}

// Writes the cover column's markup, around the buttons it already shows when they are the same. A rear card that keeps a
// decoded picture (keptPicture returns it) never loads its new image: the markup is parsed inert, and those images lose
// their address before they join the page, where the kept pictures then take their places. Parsed on the page, they
// fetched the pictures again whenever the browser no longer held them, such as a front cover loaded through the
// gallery's cover cache.
function writeAlbumDetailsCoverMarkup(container, html, keptPicture = null) {
  const template = typeof container?.replaceChildren === 'function' ? document.createElement('template') : null;
  if (!template?.content) {
    container.innerHTML = html;
    return;
  }
  template.innerHTML = html;
  template.content.querySelectorAll('.album-details-cover-stack__rear').forEach((rear) => {
    const image = rear.querySelector('img');
    if (!image || !keptPicture?.(rear)) return;
    image.removeAttribute('srcset');
    image.removeAttribute('src');
  });
  if (!writeAroundAlbumDetailsCoverActions(container, template.content)) container.replaceChildren(template.content);
  rememberAlbumDetailsCoverActions(container);
}

const albumDetailsRearPictureSwaps = new WeakMap();
// The pictures rear cards load off the page before they take them, until each settles.
const albumDetailsRearPicturesLoading = new Set();

// Pictures Album Details loads off the page: a preload treats them as on the page, since the card shows them next.
function albumDetailsCoverPicturesLoadingOffPage() {
  return [...albumDetailsRearPicturesLoading];
}

// A stack drawn again for the same album (its details loaded again after a save or a library change) never blanks a
// rear card: each keeps the decoded picture it showed. The same selected cover keeps it whatever its new address (a
// save's Cover Look Up picture, the loaded details' preview), so nothing loads again; another cover takes its place
// only once its picture has decoded off the page. New lazy images showed the empty card until they arrived
// (owner 2026-12-09).
function keepAlbumDetailsRearPictures(pictures, stack) {
  stack?.querySelectorAll?.('.album-details-cover-stack__rear').forEach((rear) => {
    const { image: kept, selectionId } = pictures?.[rear.getAttribute('data-album-details-cover-index')] || {};
    const next = rear.querySelector('img');
    if (!kept || !next || kept === next) return;
    next.replaceWith(kept);
    albumDetailsRearPictureSwaps.delete(kept);
    if (selectionId === rear.getAttribute('data-album-details-cover-selection') || typeof next.decode !== 'function') return;
    // A detached lazy image never loads.
    next.removeAttribute('loading');
    albumDetailsRearPictureSwaps.set(kept, next);
    albumDetailsRearPicturesLoading.add(next);
    // A picture that cannot decode still takes the card, which then shows it as unavailable as before.
    const swap = () => {
      albumDetailsRearPicturesLoading.delete(next);
      if (albumDetailsRearPictureSwaps.get(kept) !== next || !kept.isConnected) return;
      albumDetailsRearPictureSwaps.delete(kept);
      kept.replaceWith(next);
    };
    next.decode().then(swap, swap);
  });
}

// Owner pick 2026-11-17 (mock B, "Card shuffle"): the front cover slides out to the side, tucks behind the
// stack, and the next cover rises forward into its place. `direction` is 1 (next) or -1 (previous).
// Start and end frames come from the re-rendered (settled) stack, and the leaving cover finishes as the real rear
// card, so the end of the shuffle changes no pixel (owner 2026-12-05: "the cover that moves behind does not arrive
// at proper place ... it looks like all covers jump slightly").
function animateAlbumDetailsCoverShuffle(previous, stack, direction) {
  if (!previous || !stack?.animate || typeof window === 'undefined') return false;
  if (window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return false;
  const activeIndex = Number(stack.getAttribute('data-album-details-cover-active-index'));
  const front = stack.querySelector('.album-details-cover-stack__front');
  if (!front || activeIndex === previous.activeIndex) return false;
  const dir = direction < 0 ? -1 : 1;
  // 1100ms: 900ms felt too fast (2026-11-17), 1400ms too slow (2026-11-18). The opening moves at once
  // instead of easing in from a standstill (owner 2026-11-21: "a little bit faster in the initial period").
  const timing = { duration: 1100, easing: 'cubic-bezier(.3,.2,.25,1)', fill: 'backwards' };
  // is-shuffled stays on: removing it would replay the stack's entrance settle, a 2px jump of every cover.
  stack.classList.add('is-shuffling', 'is-shuffled');
  // The leaving cover is drawn twice on one path: a copy over the stack and the track table, and one under them.
  // The over copy fades while the cover tucks in, so the stack and the table cover it gradually instead of in one
  // frame (owner 2026-12-07: "when front cover disappears to be behind it like it blinks").
  const ghost = previous.front;
  const ghostOver = copyAlbumDetailsCoverGhost(ghost);
  ghostOver.classList.add('is-over');
  const ghostFrontBox = front.getBoundingClientRect();
  [ghost, ghostOver].forEach((copy) => {
    copy.classList.add('album-details-cover-stack__ghost');
    copy.setAttribute('aria-hidden', 'true');
    copy.inert = true;
    stack.append(copy);
    // Its containing block is the Album Details body (track-modal-and-lightbox.css), not the cover column, which
    // scrolls when a second artbox is shown and clipped the swing over the track table. It starts on the front
    // cover's box, wherever that block sits.
    copy.style.width = `${ghostFrontBox.width}px`;
    const placed = copy.getBoundingClientRect();
    copy.style.left = `${ghostFrontBox.left - placed.left}px`;
    copy.style.top = `${ghostFrontBox.top - placed.top}px`;
  });
  const rears = [...stack.querySelectorAll('.album-details-cover-stack__rear')];
  const settled = new Map([front, ghost, ...rears].map((element) => [element, measureAlbumDetailsCover(element)]));
  const rearInPose = (pose) => rears.find((rear) => rear.classList.contains(pose));
  const tuckedRear = stack.querySelector(`.album-details-cover-stack__rear[data-album-details-cover-index="${previous.activeIndex}"]`);
  // The old front cover leaves to the side over the track table, then tucks in behind the stack (the under copy is
  // also behind the table), ending on the rear card it becomes. That card follows the same path unseen and shows
  // over it only near the end, once the path no longer reaches past the cover column: the rear layer paints above
  // the table.
  const ghostBox = settled.get(ghost);
  const away = (x, y, rotate, scale) => ({
    x: dir * x * ghostBox.width, y: y * ghostBox.height, rotate: dir * rotate, scaleX: scale, scaleY: scale,
  });
  // The over copy hands the cover to the under copy across the tuck (tuckStart to the next frame), where the one
  // copy used to jump paint layers.
  const tuckStart = 0.42;
  const leavingPath = [
    { pose: albumDetailsCoverPoseOver(ghostBox, settled.get(front)), filter: 'none', offset: 0 },
    { pose: away(0.7, -0.04, 9, 0.96), filter: 'brightness(.95)', offset: tuckStart },
    { pose: away(0.38, 0.02, 5, 0.94), filter: 'brightness(.8)', offset: 0.55 },
    {
      pose: tuckedRear ? albumDetailsCoverPoseOver(ghostBox, settled.get(tuckedRear)) : away(0, 0, 0, 1),
      filter: 'none',
      offset: 1,
    },
  ];
  const handoff = [{ offset: 0.92, card: 0, ghost: 1 }, { offset: 0.96, card: 1, ghost: 1 }];
  const byOffset = (a, b) => a.offset - b.offset;
  const leavingFrames = (opacityAt) => leavingPath.map(({ pose, ...frame }) => ({
    ...frame, transform: albumDetailsCoverPoseCss(pose), opacity: opacityAt(frame.offset),
  }));
  const leaving = ghost.animate([
    ...leavingFrames((offset) => (offset < 1 ? 1 : 0)),
    ...handoff.map(({ offset, ghost: opacity }) => ({ offset, opacity })),
  ].sort(byOffset), { ...timing, fill: 'forwards' });
  ghostOver.animate(leavingFrames((offset) => (offset <= tuckStart ? 1 : 0)), { ...timing, fill: 'forwards' });
  if (tuckedRear) {
    // Unseen at first, the card must not take clicks meant for the track table it passes over.
    tuckedRear.style.pointerEvents = 'none';
    const rearBox = settled.get(tuckedRear);
    tuckedRear.animate([
      ...leavingPath.map(({ pose, ...frame }) => ({
        ...frame,
        ...(frame.offset === 1 ? {} : { transform: albumDetailsCoverPoseCss(albumDetailsCoverPoseOver(rearBox, ghostBox, pose)) }),
        opacity: frame.offset < 1 ? 0 : 1,
      })),
      ...handoff.map(({ offset, card: opacity }) => ({ offset, opacity })),
    ].sort(byOffset), timing);
  }
  const risingImage = front.querySelector('.track-modal-cover-visual img');
  const standIn = previous.rearImages?.[String(activeIndex)];
  if (standIn && risingImage && !(risingImage.complete && risingImage.naturalWidth > 0)) {
    standIn.classList.add('album-details-cover-stack__stand-in');
    standIn.setAttribute('aria-hidden', 'true');
    risingImage.parentElement?.append(standIn);
    const settle = () => standIn.remove();
    risingImage.addEventListener('load', settle, { once: true });
    risingImage.addEventListener('error', settle, { once: true });
  }
  // The next cover rises forward from the rear position it held to the front's settled place.
  const frontBox = settled.get(front);
  const risingFrom = rearInPose(previous.poses[String(activeIndex)]);
  front.animate([
    { transform: albumDetailsCoverPoseCss(risingFrom ? albumDetailsCoverPoseOver(frontBox, settled.get(risingFrom)) : frontBox.pose) },
    { transform: albumDetailsCoverPoseCss({ x: -3, y: -3, rotate: -0.6, scaleX: 0.985, scaleY: 0.985 }), offset: 0.45 },
    {},
  ], timing);
  // The third cover moves from its old rear position to its new one.
  rears.forEach((rear) => {
    if (rear === tuckedRear) return;
    const from = rearInPose(previous.poses[rear.getAttribute('data-album-details-cover-index')]);
    if (!from || from === rear) return;
    const box = settled.get(rear);
    rear.animate([
      { transform: albumDetailsCoverPoseCss(albumDetailsCoverPoseOver(box, settled.get(from))) },
      {},
    ], timing);
  });
  leaving.finished.catch(() => {}).finally(() => {
    ghost.remove();
    ghostOver.remove();
    tuckedRear?.style.removeProperty('pointer-events');
    stack.classList.remove('is-shuffling');
  });
  return true;
}

// The phone's album title and its edition: apart, so each layout can shorten or wrap one before the other.
function albumTitleWithEditionHtml(title, edition) {
  return `<span class="album-details-header__name">${escapeHtml(title)}</span> <span class="album-details-header__edition">(${escapeHtml(edition)})</span>`;
}

// A header title too long for its lines ends after a whole word, with "…" a space apart. The words left out stay in
// the title's text (for the HoverLabel, a copy and a screen reader), drawn without size. Every word's box is read
// before the one write.
const albumDetailsFullTitles = new WeakMap();

// The title as it was written, before its fit.
function restoreAlbumDetailsTitle(title) {
  if (!title?.querySelector?.('.album-details-header__rest')) return;
  title.innerHTML = albumDetailsFullTitles.get(title);
  title.removeAttribute('data-text-shortened');
}

function fitAlbumDetailsTitle(title) {
  if (!title?.isConnected) return;
  restoreAlbumDetailsTitle(title);
  if (title.scrollWidth <= title.clientWidth + 1 && title.scrollHeight <= title.clientHeight + 1) return;
  const box = title.getBoundingClientRect();
  const size = parseFloat(getComputedStyle(title).fontSize) || 16;
  const right = box.right - size * 1.4;
  const texts = document.createTreeWalker(title, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let end = null;
  for (let node = texts.nextNode(); node; node = texts.nextNode()) {
    for (const word of node.data.matchAll(/[^\s•]+/g)) {
      range.setStart(node, word.index);
      range.setEnd(node, word.index + word[0].length);
      const place = range.getBoundingClientRect();
      if (place.bottom <= box.bottom + 1 && place.right <= right) end = { node, offset: word.index + word[0].length };
    }
  }
  if (!end) return; // One word wider than the line: the style's own "…" cuts it.
  albumDetailsFullTitles.set(title, title.innerHTML);
  range.setStart(end.node, end.offset);
  range.setEnd(title, title.childNodes.length);
  const rest = document.createElement('span');
  rest.className = 'album-details-header__rest';
  rest.style.setProperty('--album-details-title-size', `${size}px`);
  rest.append(range.extractContents());
  title.append(rest);
  title.setAttribute('data-text-shortened', '');
}

// Fits the header's title now and whenever its row gets another width.
let albumDetailsTitleObserver = null;
function watchAlbumDetailsTitle(header) {
  albumDetailsTitleObserver?.disconnect();
  albumDetailsTitleObserver = null;
  const title = header?.querySelector?.('.album-details-header__primary');
  if (!title) return;
  fitAlbumDetailsTitle(title);
  if (typeof ResizeObserver !== 'function') return;
  let width = header.clientWidth;
  albumDetailsTitleObserver = new ResizeObserver(() => {
    if (header.clientWidth === width) return;
    width = header.clientWidth;
    fitAlbumDetailsTitle(title);
  });
  albumDetailsTitleObserver.observe(header);
}

function buildAlbumDetailsHeaderHtml(config = {}) {
  const layout = normalizeAlbumDetailsLayout(config.layout);
  const variant = config.variant === 'copy' ? 'copy' : 'album';
  const titleId = escapeHtml(config.titleId || 'track-modal-title');
  const subtitleId = escapeHtml(config.subtitleId || 'track-modal-subtitle');
  const actionHtml = String(config.actionsHtml || '');
  const leadingHtml = String(config.leadingHtml || '');
  if (variant === 'copy') {
    const title = config.titleEdition ? albumTitleWithEditionHtml(config.title, config.titleEdition) : escapeHtml(config.title || '');
    const subtitle = escapeHtml(config.subtitle || '');
    const eyebrowText = String(config.eyebrow || '');
    // The phone identity's artist is its credit, each credited artist a link.
    const eyebrow = config.artistCredit && config.artist && eyebrowText.startsWith(config.artist)
      ? `${buildArtistCreditHtml(config.artist, config.artistCredit)}${escapeHtml(eyebrowText.slice(config.artist.length))}`
      : escapeHtml(eyebrowText);
    return `<header class="album-details-header" data-album-details-layout="classic_bar" data-album-details-variant="copy"><div class="album-details-header__identity"><div class="album-details-header__copy">${eyebrow ? `<div class="album-details-header__eyebrow">${eyebrow}</div>${buildAlbumDetailsRomanizedArtistHtml(config.eyebrowRomanized)}` : ''}<div class="album-details-header__primary-row">${leadingHtml}<h3 class="album-details-header__primary" id="${titleId}">${title}</h3></div><div class="album-details-header__secondary" id="${subtitleId}">${subtitle}</div></div></div>${actionHtml ? `<div class="album-details-header__actions">${actionHtml}</div>` : ''}</header>`;
  }
  const artistRomanized = String(config.artistRomanized || '').trim();
  // A split group's qualifier is dimmed after the name: "Twin Name (Poland)".
  const artistParts = typeof artistDisplayParts === 'function' ? artistDisplayParts(config.artist || '') : { name: config.artist || '', qualifier: '' };
  const artistName = artistRomanized && config.artist
    ? `<span title="${escapeHtml(artistRomanized)}">${escapeHtml(artistParts.name)}</span>`
    : escapeHtml(artistParts.name);
  const credited = Array.isArray(config.artistCredit) && config.artistCredit.length > 1;
  // "Artist [a.k.a. Other name]": another name the artist released this album under, dimmed after the artist.
  const artistAlternatives = (Array.isArray(config.artistAlternatives) ? config.artistAlternatives : [])
    .map((name) => String(name || '').trim()).filter(Boolean);
  const artistAka = artistAlternatives.length
    ? ` <span class="album-details-header__aka">[a.k.a. ${escapeHtml(artistAlternatives.join(', '))}]</span>` : '';
  const artist = `${credited ? buildArtistCreditHtml(config.artist, config.artistCredit) : (artistParts.qualifier
    ? `${artistName} <span class="album-details-header__aka">${escapeHtml(artistParts.qualifier)}</span>`
    : artistName)}${artistAka}`;
  // "Title (a.k.a. Other title)", dimmed, after the title and before the year.
  const alternatives = Array.isArray(config.alternativeTitles) ? config.alternativeTitles.filter(Boolean) : [];
  const album = `${escapeHtml(config.album || 'Album')}${alternatives.length
    ? ` <span class="album-details-header__aka">(a.k.a. ${escapeHtml(alternatives.join(', '))})</span>` : ''}`;
  const year = escapeHtml(config.year || '');
  const releaseType = escapeHtml(config.releaseType || 'ALBUM');
  const tags = Array.isArray(config.tags) ? config.tags.filter(Boolean) : [];
  const tagParts = tags.map((tag) => {
    const label = String(tag).trim();
    const missingClass = label.toLowerCase() === 'missing' ? ' album-details-header__tag--missing' : '';
    return `<span class="album-details-header__tag${missingClass}">${escapeHtml(label)}</span>`;
  });
  const sourceMarkersHtml = String(config.sourceMarkersHtml || '');
  // The album's genres (the gallery card's values) end the line, after all that names the album: every one that fits, then "…".
  const genreHtml = buildMetadataPillListHtml(config.genres, { className: 'album-details-header__genres', size: 'label' });
  const tagHtml = sourceMarkersHtml + tagParts.join('') + genreHtml;
  const compactIdentity = [artist, album, year].filter(Boolean).join(' <span aria-hidden="true">•</span> ');
  const stackedPrimary = [artist, album].filter(Boolean).join(' <span aria-hidden="true">•</span> ');
  const secondaryValues = layout === 'editorial_canvas'
    ? [{ value: artist }, { value: year }, { value: releaseType, releaseType: true }]
    : [{ value: year }, { value: releaseType, releaseType: true }];
  const secondaryParts = secondaryValues
    .filter((part) => part.value)
    .map((part) => `<span${part.releaseType ? ' class="album-details-header__release-type"' : ''}>${part.value}</span>`);
  const secondaryHtml = secondaryParts.join('') + tagHtml;
  const primary = layout === 'classic_bar' ? compactIdentity : (layout === 'editorial_canvas' ? album : stackedPrimary);
  return `<header class="album-details-header" data-album-details-layout="${layout}"><div class="album-details-header__identity"><div class="album-details-header__primary-row"><h3 class="album-details-header__primary" id="${titleId}" data-hover-label>${primary}</h3></div>${buildAlbumDetailsRomanizedArtistHtml(artistRomanized)}${layout === 'classic_bar' ? `<div class="album-details-header__tags">${releaseType ? `<span class="album-details-header__release-type">${releaseType}</span>` : ''}${tagHtml}</div>` : `<div class="album-details-header__secondary" id="${subtitleId}">${secondaryHtml}</div>`}</div>${actionHtml ? `<div class="album-details-header__actions">${actionHtml}</div>` : ''}${layout === 'classic_bar' ? `<div class="track-modal-subtitle" id="${subtitleId}"></div>` : ''}</header>`;
}

// The markup each header button block was built from: the page then writes the album's key on its buttons.
const albumDetailsHeaderActionsBuilt = new WeakMap();

// Writes the Album Details header. Buttons built the same stay on the page while the text around them changes: a save
// changes the title or the year, and a click on Close met a button that had just been replaced.
function writeAlbumDetailsHeader(container, html) {
  const template = typeof container.replaceChildren === 'function' ? document.createElement('template') : null;
  if (!template?.content) {
    container.innerHTML = html;
    return;
  }
  template.innerHTML = html;
  const drawn = template.content.querySelector('.album-details-header__actions');
  const built = drawn.outerHTML;
  const shown = container.querySelector('.album-details-header__actions');
  if (shown && albumDetailsHeaderActionsBuilt.get(shown) === built) {
    shown.parentNode.dataset.albumDetailsLayout = drawn.parentNode.dataset.albumDetailsLayout;
    writeAroundAlbumDetailsElement(shown, drawn);
    return;
  }
  albumDetailsHeaderActionsBuilt.set(drawn, built);
  container.replaceChildren(template.content);
}

// UI-ARTQ: the poor-art warning sits on the album art's top-right corner (desktop) or the album page
// body's top-right corner (mobile), never in the header. Collapsed it is the icon; hover or focus
// expands it leftward to its full text. The Album page setting hides it (data-album-art-quality-alert).
function renderAlbumArtQualityAlert(coverElement, album) {
  const page = coverElement?.closest?.('#track-modal');
  page?.querySelectorAll?.('.album-details-art-quality-alert').forEach((node) => node.remove());
  // Owner (11-17): an album opened from Problematic Files carries its reasons, not the Album Details flag.
  const poorArt = album?.poor_art_quality === true
    || (Array.isArray(album?.problem_reasons) && album.problem_reasons.includes('Poor art quality'));
  if (!poorArt || !coverElement) return;
  const mobile = Boolean(page?.classList?.contains('is-mobile-page'))
    && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const host = mobile ? coverElement.closest('.track-modal-body') : coverElement.querySelector('.track-modal-cover-shell');
  host?.insertAdjacentHTML('beforeend', buildSmallAlertHtml({
    severity: 'warning',
    message: 'Poor art quality',
    className: 'album-details-art-quality-alert',
    focusable: true,
  }));
}

// One release page's link (the service's icon and name), as under the album art and in a tracklist heading that
// names a release: the shared external service link, which accepts only the service's own page and turns the
// Discogs record white on dark themes. A page of any other site (provider "web") goes by the name and icon the
// server gives it (services/music_sites.py), with a drawn icon where it has none: only an HTTPS page renders. With
// variant 'icon' a site's badge is its icon alone, as a service's is, and `subject` is what its page is about. Quiet, it
// steps back behind the text it is the source of, and shows its whole name.
function buildAlbumServiceLinkHtml(link, { quiet = false } = {}) {
  const service = String(link?.provider || '');
  if (service === 'web') {
    let url = null;
    try { url = new URL(String(link?.url || '')); } catch { url = null; }
    if (!url || url.protocol !== 'https:' || url.username || url.password || !/\./.test(url.hostname)) return '';
    const name = escapeHtml(String(link.name || '').trim() || url.hostname.replace(/^www\./, ''));
    const icon = /^\/static\/images\/icons\/[\w.-]+$/.test(link.icon || '')
      ? `<img class="album-details-service-link__icon" src="${link.icon}" alt="" width="16" height="16">`
      : ButtonComponent.renderIconSvg('website', { className: 'album-details-service-link__icon' });
    if (link.variant === 'icon') {
      return `<a class="ui-external-link ui-external-link--icon-only album-details-service-link--web" href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer" aria-label="${
        escapeHtml(link.subject ? `Open ${link.subject} on` : 'Open on')} ${name}" title="${name}">${icon}</a>`;
    }
    return `<a class="album-details-service-link album-details-service-link--web${quiet ? ' album-details-service-link--quiet' : ''}" href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer" title="${name}">${icon}<span class="album-details-service-link__label">${name}</span></a>`;
  }
  if (!['discogs', 'musicbrainz'].includes(service) || typeof ButtonComponent === 'undefined') return '';
  return ButtonComponent.renderExternalServiceLink({ service, href: String(link?.url || ''), subject: 'this release' });
}

// Known release pages under the album art.
function buildAlbumServiceLinksHtml(links = []) {
  const items = (Array.isArray(links) ? links : []).map(buildAlbumServiceLinkHtml).filter(Boolean);
  return items.length ? `<div class="album-details-service-links" aria-label="Release pages">${items.join('')}</div>` : '';
}

function buildAlbumDetailsHeaderActionsHtml(config = {}) {
  const missing = Boolean(config.missing);
  const capabilities = typeof window === 'undefined' ? null : window.AlbumHavenCapabilities;
  const canOpenFolder = !capabilities || capabilities.allows('library.files.open_location');
  const editLabel = missing ? 'Edit album tags unavailable while album is missing' : 'Edit album tags';
  const folderLabel = missing ? 'Open album folder unavailable while album is missing' : 'Open album in File Explorer';
  const editAttributes = { id: 'track-modal-edit-tags' };
  const folderAttributes = { id: 'track-modal-folder' };
  if (!missing) {
    editAttributes['data-open-track-modal-editor'] = '1';
    if (canOpenFolder) folderAttributes['data-open-track-modal-folder'] = '1';
  }
  return [
    ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: editLabel,
      title: editLabel,
      disabled: missing,
      className: 'track-modal-edit-tags album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit',
      attributes: editAttributes,
    }),
    canOpenFolder ? ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: folderLabel,
      title: folderLabel,
      disabled: missing,
      className: 'track-modal-folder album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--folder',
      attributes: folderAttributes,
    }) : '',
    ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: 'Close tracklist',
      className: 'track-modal-close album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--close',
      attributes: { id: 'track-modal-close', 'data-close-track-modal': '1' },
    }),
  ].join('');
}

function buildLooseTracksHeaderActionsHtml(config = {}) {
  const capabilities = typeof window !== 'undefined' ? window.AlbumHavenCapabilities : null;
  const canEditTags = typeof capabilities?.allows !== 'function'
    || capabilities.allows('library.files.edit_tags');
  const editLabel = canEditTags ? 'Edit tags' : 'Edit tags unavailable for your account';
  const editAttributes = { id: 'non-album-modal-edit-tags' };
  if (canEditTags) editAttributes['data-open-non-album-tag-editor'] = '1';
  const selectionStatus = `<span class="album-details-header__selection-status" data-non-album-selection-status hidden><span class="album-details-header__selection-count" data-non-album-selection-count role="status" aria-live="polite"></span>${ButtonComponent.renderActionButton({
    ariaLabel: 'Clear track selection',
    title: 'Clear track selection',
    presentation: 'bare',
    className: 'album-details-header__selection-clear',
    iconClass: 'album-details-header__action-icon album-details-header__action-icon--close',
    attributes: { 'data-clear-non-album-track-selection': '1' },
  })}</span>`;
  return [
    selectionStatus,
    ButtonComponent.renderActionButton({
      ariaLabel: editLabel,
      title: editLabel,
      disabled: !canEditTags,
      presentation: 'bare',
      className: 'track-modal-edit-tags album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit',
      attributes: editAttributes,
    }),
    config.showClose === false ? '' : ButtonComponent.renderActionButton({
      ariaLabel: 'Close loose tracks',
      presentation: 'bare',
      className: 'album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--close',
      attributes: { id: 'non-album-modal-close', 'data-close-non-album-modal': '1' },
    }),
  ].join('');
}

function buildLooseTracksPageHeaderHtml(config = {}) {
  return buildGalleryBarContentsHtml({
    pageHeading: true,
    leadingHtml: config.leadingHtml,
    title: config.title || 'Loose Tracks',
    titleId: 'non-album-modal-title',
    summary: config.subtitle,
    summaryId: 'non-album-modal-subtitle',
    actionsHtml: config.actionsHtml,
  });
}

const MISSING_ALBUM_REASON_TEXT = {
  deleted: 'The files of this album were deleted from disk.',
  unreachable: 'The drive or network share holding this album cannot be reached. It returns on its own once the drive is reachable again.',
};

function buildMissingAlbumDetailsHtml(config = {}) {
  // Album Details offers it; Problematic Files asks only whether to remove or keep the album.
  const rescanButton = config.canRemove && config.canRescan !== false
    ? ButtonComponent.renderButton({
      label: 'Re-scan',
      size: 'small',
      disabled: config.rescanRunning === true,
      attributes: {
        'data-rescan-missing-album': '1',
        'data-album-key': config.albumKey || '',
        ...(config.rescanRunning === true ? { 'aria-busy': 'true' } : {}),
      },
    })
    : '';
  const removeButton = config.canRemove
    ? ButtonComponent.renderButton({ label: 'Remove from library', variant: 'primary', size: 'small', className: 'on-page-alert__remove', attributes: { 'data-remove-missing-album': '1', 'data-album-key': config.albumKey || '' } })
    : '';
  // A kept album is the user's: it is never removed automatically, and Problematic Files no longer lists it.
  const keepButton = ButtonComponent.renderButton({
    label: config.canRemove ? 'Keep' : 'Keep as missing',
    size: 'small',
    attributes: config.canRemove
      ? { 'data-keep-missing-album': '1', 'data-album-key': config.albumKey || '' }
      : { 'data-close-track-modal': '1' },
  });
  const reason = MISSING_ALBUM_REASON_TEXT[config.reason] || 'This album cannot be found under the current libraries.';
  // A Re-scan's answer replaces the stored reason until the alert is closed.
  const rescanMessage = String(config.rescanMessage || '').trim();
  const message = rescanMessage || (config.canRemove
    ? `${reason} Its library entry is still saved.`
    : `${reason} Ask an owner or administrator to remove it.`);
  return buildOnPageAlertHtml({
    severity: 'error',
    title: 'Album details unavailable',
    message,
    className: rescanMessage ? 'missing-album-rescan-result' : '',
    // Remove from library is the right-most action (owner, 2026-11-25).
    actionsHtml: `${rescanButton}${keepButton}${removeButton}`,
  });
}

// The MusicBrainz series the album is part of: a Series line for real series and a Featured
// In line for the lists, awards and collections that name the album.
// Each shows only when it has an entry; every name is a link to that series' gallery.
// Web and phone: the label on its own line, each series under it, indented, never comma-separated (X5, 4A).
// Each name is the shared text link: plain text, underlined only on hover.
function buildAlbumDetailsSeriesHtml(album, { inline = false } = {}) {
  const series = Array.isArray(album?.musicbrainz_series) ? album.musicbrainz_series.filter((item) => item?.mbid) : [];
  return [['series', 'Series'], ['featured_in', 'Featured In']].map(([kind, label]) => {
    const links = series.filter((item) => (item.kind === 'featured_in' ? 'featured_in' : 'series') === kind)
      .map((item) => `<button type="button" class="ui-text-link album-details-series__link" title="Show all albums in this series" data-open-series="${escapeHtml(item.mbid)}">${escapeHtml(item.name || '')}</button>`);
    if (!links.length) return '';
    return inline
      ? `<div class="album-details-series album-details-series--inline" data-album-details-series="${kind}"><span class="album-details-series__label">${label}:</span> <span class="album-details-series__names">${links.join('')}</span></div>`
      : `<div class="album-details-series" data-album-details-series="${kind}"><div class="section-split-label">${label}</div>${links.join('')}</div>`;
  }).join('');
}

// An album the matcher found to be the bonus disc of another local album's edition: one line naming that album,
// as a link that opens it, and the disc. It goes once the Edits Queue item adds the disc to that album.
function buildAlbumDetailsBonusDiscHtml(album, { inline = false } = {}) {
  const bonus = album?.musicbrainz_release?.bonus_disc_of;
  const title = String(bonus?.title || '').trim();
  const position = Number(bonus?.disc_position);
  if (!title || !Number.isInteger(position) || position < 1) return '';
  const discTitle = String(bonus.disc_title || '').trim();
  const link = `<button type="button" class="ui-text-link album-details-series__link" title="Open this album" data-open-album-key="${escapeHtml(bonus.album_key || '')}" data-open-album-title="${escapeHtml(title)}">${escapeHtml(title)}</button>`;
  const text = `${link}${escapeHtml(`, CD ${position}${discTitle ? ` • ${discTitle}` : ''}`)}`;
  return inline
    ? `<div class="album-details-series album-details-series--inline" data-album-details-bonus-disc><span class="album-details-series__label">Bonus disc of</span> <span class="album-details-series__names">${text}</span></div>`
    : `<div class="album-details-series" data-album-details-bonus-disc><div class="section-split-label">Bonus disc of</div><span class="album-details-series__names">${text}</span></div>`;
}

// Web: under the cover. Phone: below the track table; the header never grows.
function syncAlbumDetailsSeries(album, { cover, list, mobile } = {}) {
  document.querySelectorAll('#track-modal [data-album-details-series], #track-modal [data-album-details-bonus-disc]')
    .forEach((block) => block.remove());
  const html = buildAlbumDetailsBonusDiscHtml(album, { inline: !mobile }) + buildAlbumDetailsSeriesHtml(album, { inline: !mobile });
  if (!html) return;
  if (mobile) list?.insertAdjacentHTML('afterend', html);
  else cover?.insertAdjacentHTML('beforeend', html);
}

// What is known of the album besides its tracks (services/album_details_facts.py), in this order.
const ALBUM_DETAILS_FACTS = Object.freeze([['lineup', 'Lineup'], ['guests', 'Guests'], ['credits', 'Credits'],
  ['release', 'Release'], ['did_you_know', 'Did you know']]);
const ALBUM_DETAILS_FACT_LINES = 8;

// Told facts, each a row of its own. Those of one page stand together, where its first one stood, and name it once, after
// the last: beside it on the web, below it on a phone.
function buildAlbumDetailsTriviaHtml(items, { beside = false } = {}) {
  const pages = new Map();
  items.forEach((item, index) => {
    const page = item.url || index;
    pages.set(page, [...(pages.get(page) || []), item]);
  });
  return `<div class="album-details-facts__trivia${beside ? ' album-details-facts__trivia--beside' : ''}">${[...pages.values()].map((told) => {
    const source = buildAlbumServiceLinkHtml(told[0], { quiet: true });
    return `<div class="album-details-facts__told">${told.map((item) => `<p class="album-details-facts__trivia-text">${escapeHtml(item.text)}</p>`).join('')}${source && `<span class="album-details-facts__source">${source}</span>`}</div>`;
  }).join('')}</div>`;
}

// Each section, on the web as on a phone, is its heading over label and value pairs in the Series lines' shape, in two columns that run down the whole section:
// a person and what they play, the name of a line ("Produced by") and its names, one per line; a thin line parts the
// pairs, never the names of one pair. A longer list shows its rest behind "more" and folds it again with "less".
// Trivia closes the block as a section of its own, closed, under the tables' super-header (buildAlbumDetailsTriviaHtml).
function buildAlbumDetailsFactsHtml(album, { inline = false } = {}) {
  const text = (value) => `<span class="album-details-series__link">${escapeHtml(value)}</span>`;
  const toggle = (label) => ButtonComponent.renderButton({ label, className: 'ui-text-link ui-text-link--accent album-details-facts__toggle',
    attributes: { 'data-album-details-facts-toggle': label } });
  // `parts`: one html piece per entry of the list.
  const listed = (parts) => (parts.length <= ALBUM_DETAILS_FACT_LINES ? parts.join('')
    : `${parts.slice(0, ALBUM_DETAILS_FACT_LINES).join('')}${toggle('more')}<span class="album-details-facts__rest" data-album-details-facts-rest hidden>${parts.slice(ALBUM_DETAILS_FACT_LINES).join('')}${toggle('less')}</span>`);
  const pair = (left, right, person) => `<span class="album-details-series__label album-details-facts__left${person ? ' album-details-facts__left--person' : ''}">${escapeHtml(left)}</span><span class="album-details-series__names album-details-facts__right">${right}</span>`;
  const entry = (item) => {
    if (Array.isArray(item.names)) return pair(item.label, listed(item.names.map(text)));
    if (item.roles !== undefined) return pair(item.name, text([item.roles, item.on && (item.roles ? `(${item.on})` : item.on)].filter(Boolean).join(' ')), true);
    return `<span class="album-details-series__link album-details-facts__wide">${escapeHtml(item.text)}</span>`;
  };
  return ALBUM_DETAILS_FACTS.map(([key, name]) => {
    const items = album?.facts?.[key] || [];
    if (!items.length) return '';
    if (key === 'did_you_know') {
      return buildAlbumTrackCollapsibleSectionHtml({ headingHtml: buildAlbumTrackSectionHeadingHtml(name), open: false,
        bodyHtml: buildAlbumDetailsTriviaHtml(items, { beside: inline }),
        attributes: ` data-heading-edge="flush" data-album-details-fact="${key}"` });
    }
    return `<div class="album-details-series" data-album-details-fact="${key}"><span class="section-split-label">${name}</span><span class="album-details-series__names album-details-facts__pairs">${listed(items.map(entry))}</span></div>`;
  }).join('');
}

// "more" shows the rest of its list in place and goes; "less", at the end of the shown rest, folds it again.
function toggleAlbumDetailsFactsList(event) {
  const pressed = event.target.closest?.('[data-album-details-facts-toggle]');
  if (!pressed) return;
  const more = pressed.dataset.albumDetailsFactsToggle === 'more';
  const rest = more ? pressed.nextElementSibling : pressed.parentElement;
  const opener = more ? pressed : rest.previousElementSibling;
  rest.hidden = !more;
  opener.hidden = more;
  (more ? rest.querySelector(':scope > [data-album-details-facts-toggle="less"]') : opener)?.focus({ preventScroll: true });
}

// Below the tracks, and last there: in the track list on the web, which scrolls by itself, after it on a phone. A
// re-render with the same facts puts the same block back, so a fold or a section the user opened stays open.
let albumDetailsFacts = { shown: '', block: null };
function syncAlbumDetailsFacts(album, { list, mobile } = {}) {
  const html = buildAlbumDetailsFactsHtml(album, { inline: !mobile });
  const shown = html && JSON.stringify([album.key, mobile, html]);
  if (shown !== albumDetailsFacts.shown) {
    albumDetailsFacts.block?.remove();
    albumDetailsFacts = { shown, block: html ? document.createElement('div') : null };
    if (html) {
      albumDetailsFacts.block.className = `album-details-facts${mobile ? '' : ' album-details-facts--columns'}`;
      albumDetailsFacts.block.innerHTML = html;
      syncAlbumTrackTableSections(albumDetailsFacts.block);
      albumDetailsFacts.block.addEventListener('click', toggleAlbumDetailsFactsList);
    }
  }
  const { block } = albumDetailsFacts;
  const place = mobile ? list?.parentElement : list;
  if (block && place && place.lastElementChild !== block) place.append(block);
}

// Phone: the album's genres under the cover, in Centered cover under the album's text there (every one that fits,
// then "…"); the page header carries none.
function buildAlbumDetailsGenresHtml(album) {
  const list = buildMetadataPillListHtml(album?.musicbrainz_genres, { size: 'label' });
  return list ? `<div class="album-details-genres" data-album-details-genres>${list}</div>` : '';
}

// A re-render with the same genres keeps the block, so a "…" list the user opened stays open.
function syncAlbumDetailsGenres(album, { host, mobile } = {}) {
  const html = mobile ? buildAlbumDetailsGenresHtml(album) : '';
  const blocks = [...document.querySelectorAll('#track-modal [data-album-details-genres]')];
  const values = (block) => block.querySelector('[data-metadata-pill-list]')?.dataset.metadataPillValues;
  const kept = blocks.find((block) => html && block.parentElement === host
    && values(block) === JSON.stringify(genreLabelNames(album?.musicbrainz_genres)));
  blocks.filter((block) => block !== kept).forEach((block) => block.remove());
  if (html && !kept) host?.insertAdjacentHTML('beforeend', html);
}

// A Re-scan that found the album says so where the missing alert stood.
function buildMissingAlbumRescanFoundHtml(message) {
  return buildOnPageAlertHtml({ severity: 'success', message, role: 'status', className: 'missing-album-rescan-result' });
}

/* Inline album metadata and the pinned Gallery Bar never own visible identity
   simultaneously. A taller wrapped identity must finish scrolling out too. */
function resolveMobileAlbumHeaderState({ albumPage, hasInlineIdentity, hasCover,
  viewportTop, coverBottom, identityBottom } = {}) {
  const bodyOwnsIdentity = Boolean(albumPage && hasInlineIdentity
    && (!Number.isFinite(identityBottom) || identityBottom > viewportTop + 1
      || (hasCover && Number.isFinite(coverBottom) && coverBottom > viewportTop + 1)));
  return {
    bodyOwnsIdentity,
    showCover: Boolean(albumPage && hasCover && !bodyOwnsIdentity
      && Number.isFinite(coverBottom) && coverBottom <= viewportTop + 1),
  };
}

/* Both approved small layouts reuse the live artwork, actions and track table.
   Relocate the existing action nodes, rather than duplicating their state/handlers. */
function syncMobileAlbumComposition(album) {
  const overlay = document.getElementById('track-modal');
  const cover = document.getElementById('track-modal-cover');
  const body = cover?.closest('.track-modal-body');
  if (!overlay || !cover || !body || !album) return;
  const mobile = overlay.classList.contains('is-mobile-page') && usesMobilePageLayout();
  const layout = normalizeAlbumDetailsLayout(document.documentElement.getAttribute('data-album-details-layout'));
  const inline = mobile && layout !== 'classic_bar';
  overlay.dataset.mobileAlbumLayout = mobile ? layout : '';
  let overview = body.querySelector('.mobile-album-overview');
  let identity = body.querySelector('.mobile-album-identity');
  let rail = overview?.querySelector(':scope > .mobile-album-overview__rail');
  const freshSourceMarkers = overlay.querySelector('.album-details-header .album-details-cover-source-markers');
  const retainedSourceMarkers = overview?.querySelector('.album-details-cover-source-markers')
    || cover.querySelector('.track-modal-cover-shell > .album-details-cover-source-markers');
  if (freshSourceMarkers && retainedSourceMarkers && freshSourceMarkers !== retainedSourceMarkers) {
    retainedSourceMarkers.remove();
  }
  const sourceMarkers = freshSourceMarkers || retainedSourceMarkers;
  if (inline && !overview) {
    overview = document.createElement('div');
    overview.className = 'mobile-album-overview';
    cover.before(overview);
    overview.appendChild(cover);
  }
  if (inline && !rail) {
    rail = document.createElement('div');
    rail.className = 'mobile-album-overview__rail';
    overview.prepend(rail);
  }
  if (inline && !identity) {
    identity = document.createElement('div');
    identity.className = 'mobile-album-identity';
  }
  // Classic/desktop keeps the copy outside its retired overview; reattach on return.
  if (inline && identity.parentElement !== overview) overview.appendChild(identity);
  if (sourceMarkers) {
    // INT-040 (owner, 11-08 evening): web shows the sources on the art (on hover) in every layout; on a phone
    // Compact and Large cover pin them inside the art's bottom-left corner (Compact's never expand), and
    // Centered cover keeps them beside the art, under Back.
    const artHost = cover.querySelector('.track-modal-cover-shell');
    const host = mobile && layout === 'editorial_canvas' ? rail : artHost;
    if (host) host.appendChild(sourceMarkers);
    sourceMarkers.toggleAttribute('data-badges-fixed', mobile && layout === 'stacked_bar');
  }
  if (identity) {
    identity.hidden = !inline;
    if (inline) {
      const centered = layout === 'editorial_canvas';
      const artist = albumDisplayArtist(album);
      identity.innerHTML = buildAlbumDetailsHeaderHtml({
        variant: 'copy', titleId: 'mobile-album-identity-title', subtitleId: 'mobile-album-identity-summary',
        artist, artistCredit: albumDetailsArtistCredit(album),
        title: album.display_title || album.display_name || album.name || 'Album',
        titleEdition: albumTitleEdition(album),
        eyebrow: centered ? [artist, albumShownYear(album)].filter(Boolean).join(' • ') : artist,
        eyebrowRomanized: albumDetailsRomanizedArtist(album),
        subtitle: centered ? '' : albumShownYear(album),
      });
      // B has exactly two visible lines. Keep the shared header builder unchanged.
      identity.querySelector('.album-details-header__secondary').hidden = centered;
    }
  }
  const freshActions = cover.querySelector('.album-artbox__overlay');
  const previousActions = overview?.querySelector('.mobile-album-actions');
  if (inline) {
    // A cover refresh that built other buttons creates a new overlay; retire the old, relocated one.
    if (freshActions && previousActions && freshActions !== previousActions) previousActions.remove();
    const actions = freshActions || previousActions;
    if (String(album.inventory_status || '').toLowerCase() === 'missing') actions?.remove();
    else if (actions) {
      actions.classList.add('mobile-album-actions');
      // Appended again, buttons already in their place would lose a press, hover and focus.
      if (actions.parentElement !== overview) overview.appendChild(actions);
    }
  } else if (overview) {
    const actions = freshActions || previousActions;
    if (freshActions && previousActions && freshActions !== previousActions) previousActions.remove();
    if (actions) {
      actions.classList.remove('mobile-album-actions');
      cover.querySelector('.album-artbox')?.appendChild(actions);
    }
    // The one Back control returns to its shared bar when leaving the inline layout.
    const back = overview.querySelector('#mobile-back-button');
    if (back) document.getElementById('mobile-page-header')?.prepend(back);
    overview.before(cover);
    if (identity) overview.before(identity);
    overview.remove();
  }
  // Here rather than at render time: album details render before the phone page is presented,
  // and this also runs after presentation and on every breakpoint change (approved 1B / 4A).
  const list = document.getElementById('track-modal-list');
  syncAlbumDetailsSeries(album, { cover, list, mobile });
  syncAlbumDetailsFacts(album, { list, mobile });
  syncAlbumDetailsGenres(album, { host: inline && layout === 'editorial_canvas' ? overview : cover, mobile });
  if (typeof fitMetadataPillLists === 'function') fitMetadataPillLists(overlay);
  if (mobile) {
    const descriptor = mobilePageState.pages.find(page => page.kind === 'album');
    if (descriptor) Object.assign(descriptor, mobilePageDescriptor('album', album));
    syncMobilePageShell();
  }
}
