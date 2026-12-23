// Owner (2026-11-22): a save changes the Artist Tree at the Save click, as it changes the cards, and every
// tree drawn while it is written shows it. A failed save takes it back out.

function optimisticTreeKey(artist) {
  return artist.toLocaleLowerCase();
}

function optimisticAlbumKey(album) {
  return String(album?.key || '').trim().toLocaleLowerCase();
}

// A credit the server may split into several artists ("A feat. B", "A / B"): only the server can count it.
const SPLIT_CREDIT = /[,;]|\s(?:\/|&|\+|x|feat\.?|ft\.?|featuring|with|vs\.?|and)\s/iu;

// The artists the tree counts the album under, as the server's album credits do: its album artist and
// every plain track artist.
function optimisticTreeArtists(album) {
  const artists = new Map();
  const add = (name, { track = false } = {}) => {
    const artist = String(name || '').trim();
    if (!artist || (track && SPLIT_CREDIT.test(artist))) return;
    if (!artists.has(optimisticTreeKey(artist))) artists.set(optimisticTreeKey(artist), artist);
  };
  add(album?.album_artist || album?.artist);
  (Array.isArray(album?.tracks) ? album.tracks : []).forEach((track) => add(track?.artist, { track: true }));
  return artists;
}

function knownAlbum(key) {
  const album = key && typeof getIndexedAlbum === 'function' ? getIndexedAlbum(key) : null;
  return album && typeof album === 'object' ? album : null;
}

// Per artist, the albums crediting it after the save less those before. Before: the edited album and any
// album the save joins. After: the albums the save leaves, and the edited album too when its card stays
// (``kept``). One key is one album.
function artistTreeDeltas(original, updatedAlbums, kept) {
  if (!Array.isArray(updatedAlbums) || !updatedAlbums.length) return [];
  const originalKey = optimisticAlbumKey(original);
  const before = new Map();
  const after = new Map();
  const credit = (albums, key, album) => {
    const artists = albums.get(key) || new Map();
    optimisticTreeArtists(album).forEach((artist, artistKey) => artists.set(artistKey, artist));
    albums.set(key, artists);
  };
  credit(before, originalKey || 'edited album', original);
  // The save's own albums hold every file of the edited album: the card it keeps is one they already list.
  if (kept && !updatedAlbums.some((album) => originalKey && optimisticAlbumKey(album) === originalKey)) {
    credit(after, originalKey || 'edited album', original);
  }
  updatedAlbums.forEach((album, index) => {
    const key = optimisticAlbumKey(album);
    const joined = key && key !== originalKey ? knownAlbum(key) : null;
    if (joined) credit(before, key, joined);
    credit(after, key || `new album ${index}`, album);
  });
  const deltas = new Map();
  const count = (albums, delta) => albums.forEach((artists) => artists.forEach((artist, key) => {
    const entry = deltas.get(key) || { artist, delta: 0 };
    entry.delta += delta;
    deltas.set(key, entry);
  }));
  count(after, 1);
  count(before, -1);
  return Array.from(deltas.entries()).filter(([, { delta }]) => delta);
}

// ``sign`` -1 takes a save's changes back out.
function applyArtistTreeDeltas(sidebar, changes, sign = 1) {
  // No artist gains or loses an album: the tree keeps its list, so nothing redraws.
  if (!Array.isArray(sidebar) || !changes.length) return sidebar;
  const next = sidebar.map((entry) => ({ ...entry }));
  changes.forEach(([key, { artist, delta: change }]) => {
    const delta = change * sign;
    const index = next.findIndex((entry) => optimisticTreeKey(String(entry?.artist || '').trim()) === key);
    if (index >= 0) {
      next[index].count = Math.max(0, Number(next[index].count || 0) + delta);
      if (!next[index].count) next.splice(index, 1);
    } else if (delta > 0) {
      const at = next.findIndex((entry) => String(entry?.artist_display || entry?.artist || '')
        .localeCompare(artist, undefined, { sensitivity: 'base', numeric: true }) > 0);
      next.splice(at < 0 ? next.length : at, 0, { artist, artist_display: artist, count: delta });
    }
  });
  return next;
}

// A root tree held a window at a time (artists_sidebar_start of artist_count, 0374) changes only inside its
// window: a held artist's count, and an artist the save adds where it sorts among the held rows (or past an end
// the window reaches). Any other artist is the next window read's to show, since the page cannot tell whether
// an artist outside its window is new.
function applyArtistTreeDeltasToView(view, changes, sign = 1) {
  const start = view?.artists_sidebar_start;
  const rows = view?.artists_sidebar;
  if (!Number.isSafeInteger(start) || !Array.isArray(rows)) {
    if (view) view.artists_sidebar = applyArtistTreeDeltas(rows, changes, sign);
    return view;
  }
  const count = Number.isSafeInteger(Number(view.artist_count)) ? Number(view.artist_count) : start + rows.length;
  const name = entry => String(entry?.artist_display || entry?.artist || '');
  const compare = (left, right) => left.localeCompare(right, undefined, { sensitivity: 'base', numeric: true });
  const held = new Set(rows.map(entry => optimisticTreeKey(String(entry?.artist || '').trim())));
  const inside = changes.filter(([key, { artist }]) => held.has(key) || (rows.length > 0
    && (start === 0 || compare(artist, name(rows[0])) >= 0)
    && (start + rows.length >= count || compare(artist, name(rows[rows.length - 1])) <= 0)));
  const next = applyArtistTreeDeltas(rows, inside, sign);
  view.artists_sidebar = next;
  view.artist_count = Math.max(0, count + next.length - rows.length);
  return view;
}

// Before the optimistic apply: the edited album keeps its card when its visible card holds a file the
// save doesn't edit (some of its tracks), or has duplicate copies (a card lists one copy, and the save
// edits only the files it lists).
function artistTreeKeepsEditedAlbum(album, updates) {
  const paths = getAlbumTrackPaths(album);
  const card = (typeof findVisibleAlbumByTrackPaths === 'function' ? findVisibleAlbumByTrackPaths(paths) : null)
    || album;
  return Boolean(card?.has_duplicate_files)
    || Array.from(getAlbumTrackPaths(card)).some((path) => !updates?.[path]);
}

// The saves this page is writing: a tree the server sends meanwhile doesn't hold them yet.
const pendingArtistTreeEdits = new Map();
let nextArtistTreeEditId = 0;

function changeArtistTreeLists(changes, sign) {
  applyArtistTreeDeltasToView(state.view || {}, changes, sign);
  if (Array.isArray(state.gallery?.sidebarArtistsOverride) && state.gallery.sidebarArtistsOverride.length) {
    state.gallery.sidebarArtistsOverride = applyArtistTreeDeltas(state.gallery.sidebarArtistsOverride, changes, sign);
  }
}

// At the Save click; the id ends it with settleArtistTreeEdit.
function applyTagEditToArtistTree(original, updatedAlbums, kept) {
  const changes = artistTreeDeltas(original, updatedAlbums, kept);
  if (!changes.length) return 0;
  const id = ++nextArtistTreeEditId;
  pendingArtistTreeEdits.set(id, changes);
  changeArtistTreeLists(changes, 1);
  return id;
}

// A tree the server sends while saves are written shows them, as the cards do.
function withPendingArtistTreeEdits(sidebar) {
  let next = sidebar;
  pendingArtistTreeEdits.forEach((changes) => { next = applyArtistTreeDeltas(next, changes, 1); });
  return next;
}

// The same for a tree window the server sends (its rows, artists_sidebar_start and artist_count).
function applyPendingArtistTreeEditsToView(view) {
  pendingArtistTreeEdits.forEach((changes) => applyArtistTreeDeltasToView(view, changes, 1));
  return view;
}

// When the server holds the save (FTC-TAGS-052), or the save fails. A failed save takes its changes back
// out; a saved one stays until the library's own tree replaces it. A tree already read at or after the
// save's commit (``committedRevision``, its inventory revision) counts it, so the changes come back out.
function settleArtistTreeEdit(id, { failed = false, committedRevision = null } = {}) {
  const changes = pendingArtistTreeEdits.get(id);
  if (!changes) return;
  pendingArtistTreeEdits.delete(id);
  const treeRevision = Number(state.ui?.appliedArtistTreeInventoryMutationRevision);
  const treeHoldsSave = Number.isSafeInteger(committedRevision) && committedRevision > 0
    && Number.isSafeInteger(treeRevision) && treeRevision >= committedRevision;
  if (failed) {
    changeArtistTreeLists(changes, -1);
  } else if (treeHoldsSave) {
    changeArtistTreeLists(changes, -1);
    // Drawn now: the save's next redraw may wait on its canonical refresh.
    if (typeof renderSidebar === 'function') renderSidebar();
  }
}
