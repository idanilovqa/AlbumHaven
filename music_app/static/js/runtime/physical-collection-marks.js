/* Physical collection marks: whether the signed-in user owns an edition of an album.
   A card or the Album Details header draws what this page already knows, or nothing and asks: albums asked
   for within a moment go out as one request, after the gallery is drawn. Ownership is about the shelf, not the
   files, so it is never part of the shared gallery data. */
const PHYSICAL_MARKS_DELAY_MS = 150;
const PHYSICAL_MARKS_MOST_ALBUMS = 100;
// asked: the artist and title each album key was last drawn with, so a drawn album can be asked about again.
const physicalMarks = { known: new Map(), wanted: new Map(), asked: new Map(), timer: null, available: true };

function physicalAlbumMarkKey(album) {
  return String(album?.album_ref || album?.key || '').trim();
}

// True when an edition of this album is known to be owned. An album not asked about yet is queued.
function physicalAlbumIsOwned(key, artist, title) {
  const albumKey = String(key || '').trim();
  if (!albumKey || !physicalMarks.available || !String(title || '').trim()) return false;
  if (!physicalMarks.known.has(albumKey)) {
    const album = { key: albumKey, artist: String(artist || ''), title: String(title || '') };
    physicalMarks.asked.set(albumKey, album);
    physicalMarks.wanted.set(albumKey, album);
    physicalMarks.timer ??= setTimeout(loadPhysicalAlbumMarks, PHYSICAL_MARKS_DELAY_MS);
    return false;
  }
  return physicalMarks.known.get(albumKey) === true;
}

function buildPhysicalBadgeHtml() {
  return '<span class="physical-badge" role="img" aria-label="In your physical collection"></span>';
}

// The badge a gallery card draws inside its cover.
function physicalCollectionBadgeHtml(config = {}) {
  return physicalAlbumIsOwned(config.albumKey, config.artist, config.title) ? buildPhysicalBadgeHtml() : '';
}

async function loadPhysicalAlbumMarks() {
  physicalMarks.timer = null;
  const albums = [...physicalMarks.wanted.values()].slice(0, PHYSICAL_MARKS_MOST_ALBUMS);
  albums.forEach((album) => physicalMarks.wanted.delete(album.key));
  if (!albums.length) return;
  try {
    const response = await fetch('/api/physical-collection/owned-albums', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ albums }),
    });
    // Signed out, or a server without the feature: stop asking for this page's lifetime.
    if (response.status === 401 || response.status === 403 || response.status === 404) { physicalMarks.available = false; return; }
    if (!response.ok) return;
    const owned = new Set((await response.json()).owned_album_keys || []);
    albums.forEach((album) => physicalMarks.known.set(album.key, owned.has(album.key)));
    paintPhysicalAlbumMarks(albums.map((album) => album.key));
  } catch (_error) {
    // Offline: the albums stay unknown and are asked about again when next drawn.
  } finally {
    if (physicalMarks.wanted.size) physicalMarks.timer ??= setTimeout(loadPhysicalAlbumMarks, PHYSICAL_MARKS_DELAY_MS);
  }
}

// Shows what is known on the cards and the open Album Details header that are already drawn.
function paintPhysicalAlbumMarks(keys) {
  for (const key of keys) {
    const owned = physicalMarks.known.get(key) === true;
    document.querySelectorAll(`.album-card .cover[data-album-key="${key.replace(/["\\]/g, '\\$&')}"]`).forEach((cover) => {
      const badge = cover.querySelector(':scope > .physical-badge');
      if (owned && !badge) cover.insertAdjacentHTML('beforeend', buildPhysicalBadgeHtml());
      else if (!owned) badge?.remove();
    });
  }
  document.querySelectorAll('[data-physical-album-action]').forEach((button) => {
    const key = button.getAttribute('data-physical-album-action');
    if (keys.includes(key)) syncPhysicalAlbumAction(button, physicalMarks.known.get(key) === true);
  });
}

function syncPhysicalAlbumAction(button, owned) {
  const label = owned ? 'In your physical collection' : 'Add to physical collection';
  button.classList.toggle('is-owned', owned);
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
}

// The Album Details action: a record with a plus, or a green record with a check when an edition is owned.
// It sits in the header; on a phone, where the header is not shown, among the cover's buttons.
function buildPhysicalAlbumActionHtml(album, options = {}) {
  const key = physicalAlbumMarkKey(album);
  if (!key || !physicalMarks.available) return '';
  const owned = physicalAlbumIsOwned(key, album.album_artist || album.artist, album.name);
  const label = owned ? 'In your physical collection' : 'Add to physical collection';
  return ButtonComponent.renderActionButton({
    presentation: options.phone ? 'outlined' : 'bare', ariaLabel: label, title: label,
    className: `${options.phone ? 'track-modal-cover-tool physical-album-action--phone' : 'album-details-header__action'} physical-album-action${owned ? ' is-owned' : ''}`,
    iconClass: `${options.phone ? '' : 'album-details-header__action-icon '}physical-album-action__icon`,
    attributes: { 'data-physical-album-action': key },
  });
}

// After the user adds or removes a record, every album drawn on this page is asked about again: the record may
// belong to any of them. Albums not drawn now are forgotten and asked about when next drawn.
function refreshPhysicalAlbumMarks() {
  const drawn = new Set();
  document.querySelectorAll('.album-card .cover[data-album-key], [data-physical-album-action]').forEach((element) => {
    drawn.add(element.getAttribute('data-album-key') || element.getAttribute('data-physical-album-action'));
  });
  physicalMarks.known.clear();
  for (const [key, album] of physicalMarks.asked) {
    if (drawn.has(key)) physicalAlbumIsOwned(key, album.artist, album.title);
    else physicalMarks.asked.delete(key);
  }
}
