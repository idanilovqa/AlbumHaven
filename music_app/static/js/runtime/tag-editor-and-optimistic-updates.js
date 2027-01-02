let tagEditorCleanupGeneration = 0;

function cueEditorTrackIdentity(track) {
  return typeof getTagEditorTrackIdentity === 'function'
    ? getTagEditorTrackIdentity(track)
    : String(track?.path || track?.cue_segment_ref || track?.cueSegmentRef || '');
}

async function loadCueEditorState(tagEditor = state.tagEditor) {
  const cueTrack = (tagEditor?.tracks || []).find(track => (
    track?.cue_segment_ref || track?.cueSegmentRef
  ));
  const identity = cueEditorTrackIdentity(cueTrack);
  if (!identity || typeof fetch !== 'function') return null;
  const response = await fetch(`/utilities/cue-editor?cue_segment_ref=${encodeURIComponent(identity)}`, {
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  });
  const payload = await response.json();
  if (!response.ok || payload?.ok !== true || !Array.isArray(payload.tracks)) {
    throw new Error(payload?.error || 'Unable to load CUE structure.');
  }
  if (state.tagEditor !== tagEditor) return null;
  const priorTracks = new Map((tagEditor.tracks || []).map(track => [cueEditorTrackIdentity(track), track]));
  tagEditor.tracks = payload.tracks.map(track => ({
    ...(priorTracks.get(cueEditorTrackIdentity(track)) || {}),
    ...track,
  }));
  tagEditor.cueLoaded = true;
  tagEditor.cueBaseRevision = String(payload.base_revision_sha256 || '');
  tagEditor.canEditCueStructure = payload.can_edit_structure === true;
  tagEditor.canRestoreCueSource = payload.can_restore_source === true;
  tagEditor.cueWritesSource = payload.writes_source === true;
  tagEditor.cueError = '';
  tagEditor.cueTyping = null;
  if (typeof renderTagEditor === 'function') renderTagEditor();
  return payload;
}

async function submitCueCorrection(kind, correction) {
  const response = await fetch('/utilities/cue-corrections', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ action: 'apply', kind, ...correction }),
  });
  const payload = await response.json();
  if (!response.ok || payload?.ok !== true) {
    throw new Error(payload?.error || 'Unable to apply CUE correction.');
  }
  return payload;
}

function submitCueStructureCorrection(correction) {
  return submitCueCorrection('boundary', correction);
}

function submitCueMetadataCorrection(correction) {
  return submitCueCorrection('metadata', correction);
}

async function restoreCueCorrection(kind, cueSegmentRef) {
  const response = await fetch('/utilities/cue-corrections', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({
      action: 'restore',
      kind,
      cue_segment_ref: cueSegmentRef,
    }),
  });
  const payload = await response.json();
  if (!response.ok || payload?.ok !== true) {
    throw new Error(payload?.error || 'Unable to restore CUE correction.');
  }
  return payload;
}

function setTagEditorView(view) {
  if (!state.tagEditor) return;
  state.tagEditor.activeView = view === 'cue' && state.tagEditor.cueLoaded ? 'cue' : 'tags';
  renderTagEditor();
}

// Owner 2026-11-17: the timecode fields must stay editable. Every keystroke used to re-render the field from
// the saved structure, so a half-typed value snapped back and raised "Invalid CUE timecode." at once. The typed
// text is kept as the field's value; it is reported invalid only once committed (change: blur or Enter). A valid
// commit shows the time normalized as mm:ss:ff. A time changed back to the saved one leaves no draft (Apply disables).
function updateCueStructureDraft(field, value, { commit = false } = {}) {
  const tagEditor = state.tagEditor;
  const tracks = tagEditor?.tracks || [];
  // A commit belongs to the track the time was typed for. Clicking another track selects it on pointerdown,
  // before the field's blur commits, so the focused track has already moved on (owner 2026-11-18: the typed
  // END landed on the last track as "CUE boundary is not editable." and the field snapped back).
  const typedFor = commit && tagEditor?.cueTyping?.field === field ? tagEditor.cueTyping.identity : '';
  const identity = typedFor || (typeof getTagEditorFocusedPath === 'function'
    ? getTagEditorFocusedPath()
    : cueEditorTrackIdentity(tracks[0]));
  tagEditor.cueTyping = { identity, field, value: String(value ?? '') };
  try {
    tagEditor.cueDraft = buildCueBoundaryCorrection(tracks, identity, field, value);
    tagEditor.cueError = '';
    if (commit) tagEditor.cueTyping = null;
  } catch (error) {
    tagEditor.cueDraft = null;
    if (commit) tagEditor.cueError = error.message;
  }
  renderTagEditor({ preserveTrackList: true });
  return tagEditor.cueDraft;
}

async function applyCueStructureDraft() {
  const tagEditor = state.tagEditor;
  if (!tagEditor?.cueDraft) return false;
  // The server moves the neighbouring starts itself, by the rule that previewed them.
  const { moves: _moves, ...correction } = tagEditor.cueDraft;
  await submitCueStructureCorrection(correction);
  tagEditor.cueDraft = null;
  tagEditor.cueTyping = null;
  await loadCueEditorState(tagEditor);
  applyCueDurationsToOpenAlbums(tagEditor.tracks);
  return true;
}

// Owner 2026-11-18: a value the owner changes shows everywhere it appears at once. A moved CUE boundary changes two
// track lengths (the edited track's and the one before it); Album Details shows them without waiting for a reload.
function cueTrackDurationsBySegment(cueTracks) {
  const tracks = Array.isArray(cueTracks) ? cueTracks : [];
  const durations = new Map();
  tracks.forEach((track, index) => {
    const start = Number(track?.cue_structure?.start_frame);
    const nextStart = Number(tracks[index + 1]?.cue_structure?.start_frame);
    const end = Number.isFinite(nextStart) ? nextStart : Number(track?.cue_structure?.end_frame);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;
    durations.set(cueEditorTrackIdentity(track), Math.round(((end - start) / 75) * 1000) / 1000);
  });
  return durations;
}

function applyCueDurationsToOpenAlbums(cueTracks) {
  const durations = cueTrackDurationsBySegment(cueTracks);
  if (!durations.size) return false;
  let changed = false;
  (Array.isArray(state.modalReleases) ? state.modalReleases : []).forEach((album) => {
    (Array.isArray(album?.tracks) ? album.tracks : []).forEach((track) => {
      const seconds = durations.get(String(track?.cue_segment_ref || track?.cueSegmentRef || track?.path || ''));
      if (seconds === undefined || Number(track.duration_seconds) === seconds) return;
      track.duration_seconds = seconds;
      changed = true;
    });
  });
  const openAlbum = typeof getCurrentTrackModalAlbum === 'function' ? getCurrentTrackModalAlbum() : null;
  if (changed && openAlbum && !document.getElementById('track-modal')?.hidden) renderTrackModalRelease(openAlbum);
  return changed;
}

// The fields a CUE sheet holds once for all its tracks (cue_corrections.py `_SHEET_FIELDS`): set on one track, they
// are the album's, which the server publishes as an Edit Tags save of the image it plays.
const CUE_SHEET_FIELDS = ['album', 'album_artist', 'year', 'genre'];

// Owner, Sandbox1 2026-12-07: "Any tag change should be immediately seen in the app, regardless of the format".
// A CUE album's new name, artist, year or genre shows on its card, in the artist tree and in Album Details at once,
// through the same optimistic update a file album's save makes.
function applyCueSheetEditsToGallery(tagEditor, updates) {
  const album = tagEditor?.album;
  const sheet = Object.assign({}, ...Object.values(updates).map(fields => Object.fromEntries(
    [...CUE_SHEET_FIELDS, 'album_rating'].filter(field => Object.prototype.hasOwnProperty.call(fields, field))
      .map(field => [field, fields[field]]),
  )));
  if (!album || !Object.keys(sheet).length) return false;
  // The save helpers know a track by its path; a CUE track is known by its CUE reference instead.
  const referenced = new Set();
  const source = { ...album, tracks: (album.tracks || []).map((track) => {
    if (track?.path) return track;
    referenced.add(cueEditorTrackIdentity(track));
    return { ...track, path: cueEditorTrackIdentity(track) };
  }) };
  const albumUpdates = Object.fromEntries(source.tracks.map(track => [track.path, { ...sheet }]));
  const tagEditMutationClaim = claimTagEditViewMutation(album, Object.keys(albumUpdates), albumUpdates);
  const optimistic = buildOptimisticUpdatedAlbumsFromEdits(source, albumUpdates).map(updated => ({
    ...updated,
    tracks: (updated.tracks || []).map((track) => {
      if (!referenced.has(track?.path)) return track;
      const { path: _reference, ...cueTrack } = track;
      return cueTrack;
    }),
  }));
  if (!optimistic.length) return false;
  const artistTreeKeepsAlbum = typeof artistTreeKeepsEditedAlbum === 'function'
    && artistTreeKeepsEditedAlbum(album, albumUpdates);
  if (typeof applyTagEditToArtistTree === 'function') applyTagEditToArtistTree(album, optimistic, artistTreeKeepsAlbum);
  // The source album names its tracks by reference too: by its own null paths every track would look untouched
  // by the edit, and the view would keep the whole old album beside the renamed one.
  const reconciled = applyUpdatedAlbumsToCurrentView(optimistic, {
    skipRender: true, originalAlbum: source, tagEdits: albumUpdates,
  });
  updateOpenTrackModalAfterTagEdit(source, reconciled, { tagEditMutationClaim });
  renderView({ preserveScroll: true, preserveAbsoluteScroll: true, preserveMountedGalleryChildren: true });
  tagEditor.album = optimistic[0];
  delete tagEditor.musicbrainzRelease; // Read again from the saved album.
  return true;
}

async function applyCueMetadataDrafts() {
  const tagEditor = state.tagEditor;
  if (!tagEditor) return false;
  const updates = buildChangedTagEditorUpdates(
    tagEditor.album,
    tagEditor.tracks || [],
    tagEditor.values || {},
  );
  // The Album Rating is the album's and the listener's own: sent once, beside the sheet's fields.
  const ratings = Object.values(updates).filter(fields => Object.hasOwn(fields, 'album_rating'));
  const rating = ratings.at(-1)?.album_rating;
  const sheetUpdates = Object.entries(updates)
    .map(([identity, { album_rating: _rating, ...fields }]) => [identity, fields]);
  const changed = sheetUpdates.filter(([, fields]) => Object.keys(fields).length);
  const corrections = (changed.length ? changed : sheetUpdates.slice(0, 1)).map(([identity, fields], index) => {
    const track = tagEditor.tracks.find(item => cueEditorTrackIdentity(item) === identity);
    return {
      cue_segment_ref: identity,
      base_revision_sha256: track?.cue_structure?.base_revision_sha256
        || tagEditor.cueBaseRevision,
      fields,
      ...(ratings.length && index === 0 ? { album_rating: rating } : {}),
    };
  });
  if (!corrections.length) return false;
  for (const [index, correction] of corrections.entries()) {
    await submitCueMetadataCorrection({
      ...correction,
      write_source: index === corrections.length - 1,
    });
  }
  applyCueSheetEditsToGallery(tagEditor, updates);
  await loadCueEditorState(tagEditor);
  tagEditor.values = Object.fromEntries(tagEditor.tracks.map(track => [
    cueEditorTrackIdentity(track),
    getTrackTagInitialValues(track, tagEditor.album),
  ]));
  renderTagEditor();
  return true;
}

const albumTrackCollator = new Intl.Collator(undefined, {
  numeric: true,
  sensitivity: 'base',
});

function getPositiveAlbumTrackSortNumber(value) {
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : null;
}

function compareAlbumTrackSortNumbers(left, right) {
  if (left === right) return 0;
  if (left === null) return 1;
  if (right === null) return -1;
  return left - right;
}

function compareAlbumTrackExactText(left, right) {
  const leftText = String(left || '');
  const rightText = String(right || '');
  if (leftText === rightText) return 0;
  return leftText < rightText ? -1 : 1;
}
function getAlbumTrackFilename(track) {
  // A track is named by an opaque reference; the server sends its file name alongside.
  return String(track?.file_name || track?.title || '');
}

function getAlbumTrackDisplayNumber(track, index) {
  const taggedTrackNumber = getPositiveAlbumTrackSortNumber(track?.track_number);
  if (taggedTrackNumber !== null) return taggedTrackNumber;

  const filenameMatch = getAlbumTrackFilename(track).match(/^\s*(\d+)(?=\D|$)/);
  const filenameTrackNumber = getPositiveAlbumTrackSortNumber(filenameMatch?.[1]);
  if (filenameTrackNumber !== null) return filenameTrackNumber;

  // Owner (11-17): no number rather than the row position, which duplicated real numbers after a split.
  return '';
}

// A disc marker in the file's folder name: "CD1", "cd2 (bonus)", "Disc 2", "Adam & Eve CD2".
const ALBUM_TRACK_DISC_FOLDER_PATTERN = /(?:^|[^a-z])(?:cd|disc|disk)\s*[-_.]?\s*(\d{1,2})(?!\d)/i;

// The album folder a track lives in, as the server names it (`folder_id`: a "CD 2" style subfolder
// belongs to its parent). A track path is an opaque reference and names no folder.
function getAlbumTrackPhysicalFolder(track) {
  return String(track?.folder_id || '');
}

// The name of the folder holding a track, from its real location: only an actor who may read paths
// gets `display_path`, so for anyone else it is ''.
function getAlbumTrackFolderName(track) {
  const parts = String(track?.display_path || '').split(/[\\/]/);
  return parts.length > 1 ? parts[parts.length - 2] : '';
}

// The tagged disc number, or the disc marker in the file's folder when the tag is empty.
function getAlbumTrackDiscNumber(track) {
  const tagged = getPositiveAlbumTrackSortNumber(track?.disc_number);
  if (tagged !== null) return tagged;
  return getPositiveAlbumTrackSortNumber(getAlbumTrackFolderName(track).match(ALBUM_TRACK_DISC_FOLDER_PATTERN)?.[1]);
}

function compareAlbumTracks(left, right) {
  const discCompare = compareAlbumTrackSortNumbers(
    getAlbumTrackDiscNumber(left),
    getAlbumTrackDiscNumber(right),
  );
  if (discCompare) return discCompare;

  const trackCompare = compareAlbumTrackSortNumbers(
    getPositiveAlbumTrackSortNumber(left?.track_number),
    getPositiveAlbumTrackSortNumber(right?.track_number),
  );
  if (trackCompare) return trackCompare;

  const filenameCompare = albumTrackCollator.compare(
    getAlbumTrackFilename(left),
    getAlbumTrackFilename(right),
  );
  if (filenameCompare) return filenameCompare;

  const pathCompare = compareAlbumTrackExactText(left?.path, right?.path);
  if (pathCompare) return pathCompare;

  return compareAlbumTrackExactText(
    left?.key || left?.track_ref,
    right?.key || right?.track_ref,
  );
}

function orderAlbumTracks(tracks) {
  return (Array.isArray(tracks) ? tracks : []).slice().sort(compareAlbumTracks);
}

function getOrderedSelectedTrackIndexes(tracks, selectedPaths) {
  const orderedTracks = orderAlbumTracks(tracks);
  const selectedPathSet = new Set(
    (Array.isArray(selectedPaths) ? selectedPaths : [])
      .map((path) => String(path || ''))
      .filter(Boolean),
  );
  const indexes = orderedTracks
    .map((track, index) => (
      selectedPathSet.has(String(track?.path || '')) ? index : -1
    ))
    .filter((index) => index >= 0);
  return { indexes, orderedTracks, selectedPathSet };
}

function buildSelectedTrackNumberValues(tracks, selectedPaths, startAt) {
  const { indexes, orderedTracks, selectedPathSet } = getOrderedSelectedTrackIndexes(
    tracks,
    selectedPaths,
  );
  const start = Number(startAt);
  const contiguous = indexes.length >= 2
    && indexes.length === selectedPathSet.size
    && indexes.every((index, offset) => index === indexes[0] + offset);
  if (!contiguous || !Number.isInteger(start) || start < 1) return {};

  const numberedTrackCountByDisc = new Map();
  return indexes.reduce((values, index) => {
    const track = orderedTracks[index];
    const path = String(track?.path || '');
    const discKey = getPositiveAlbumTrackSortNumber(track?.disc_number);
    const discOffset = numberedTrackCountByDisc.get(discKey) || 0;
    if (path) values[path] = String(start + discOffset);
    numberedTrackCountByDisc.set(discKey, discOffset + 1);
    return values;
  }, {});
}

function deriveTagEditorAutoNumberStart(tracks, selectedPaths) {
  const { indexes, orderedTracks } = getOrderedSelectedTrackIndexes(tracks, selectedPaths);
  const firstIndex = indexes[0];
  const firstTrack = Number.isInteger(firstIndex) ? orderedTracks[firstIndex] : null;
  if (!firstTrack) return '1';
  const filenameMatch = getAlbumTrackFilename(firstTrack).match(/^\s*(\d+)(?=\D|$)/);
  const filenameNumber = getPositiveAlbumTrackSortNumber(filenameMatch?.[1]);
  if (filenameNumber !== null) return String(filenameNumber);
  return String(Number.isInteger(firstIndex) && firstIndex >= 0 ? firstIndex + 1 : 1);
}

function restoreTagEditorAutoNumberValues() {
  const snapshots = state.tagEditor.autoNumberTrackNumberSnapshots || {};
  Object.entries(snapshots).forEach(([path, snapshot]) => {
    const values = { ...(state.tagEditor.values[path] || {}) };
    if (snapshot?.hasValue) {
      values.track_number = snapshot.value;
    } else {
      delete values.track_number;
    }
    state.tagEditor.values[path] = values;
  });
  state.tagEditor.autoNumberActive = false;
  state.tagEditor.autoNumberAppliedSelectionSignature = '';
  state.tagEditor.autoNumberTrackNumberSnapshots = {};
  return Object.keys(snapshots).length > 0;
}

function syncTagEditorAutoNumberControls() {
  if (
    typeof document === 'undefined'
    || typeof document.getElementById !== 'function'
    || typeof getSelectedTagEditorPaths !== 'function'
  ) return;
  const controls = document.getElementById('tag-editor-auto-number-controls');
  const startInput = document.getElementById('tag-editor-auto-number-start');
  const button = document.getElementById('tag-editor-auto-number');
  if (!controls || !startInput || !button) return;
  const tracks = Array.isArray(state.tagEditor.tracks) ? state.tagEditor.tracks : [];
  const selectedPaths = getSelectedTagEditorPaths(tracks);
  const { indexes, orderedTracks, selectedPathSet } = getOrderedSelectedTrackIndexes(
    tracks,
    selectedPaths,
  );
  const eligible = indexes.length >= 2
    && indexes.length === selectedPathSet.size
    && indexes.every((index, offset) => index === indexes[0] + offset);
  const selectionSignature = indexes
    .map((index) => String(orderedTracks[index]?.path || ''))
    .join('\n');
  const appliedSelectionMatches = Boolean(state.tagEditor.autoNumberActive)
    && selectionSignature === String(
      state.tagEditor.autoNumberAppliedSelectionSignature || '',
    );
  controls.hidden = !eligible;
  button.disabled = !eligible;
  button.setAttribute('aria-pressed', appliedSelectionMatches ? 'true' : 'false');
  if (!eligible) {
    state.tagEditor.autoNumberSelectionSignature = '';
    return;
  }
  const selectionChanged = selectionSignature !== String(
    state.tagEditor.autoNumberSelectionSignature || '',
  );
  const rememberedStart = Number(state.tagEditor.autoNumberStartValue);
  const currentStart = Number(startInput.value);
  const preservedStart = Number.isInteger(rememberedStart) && rememberedStart > 0
    ? rememberedStart
    : currentStart;
  const nextStart = !selectionChanged && Number.isInteger(preservedStart) && preservedStart > 0
    ? String(preservedStart)
    : deriveTagEditorAutoNumberStart(tracks, selectedPaths);
  state.tagEditor.autoNumberSelectionSignature = selectionSignature;
  state.tagEditor.autoNumberStartValue = nextStart;
  startInput.value = nextStart;
}

function tagEditsExplicitlyChangeAlbumArtist(tagEdits) {
  return Boolean(
    tagEdits
    && typeof tagEdits === 'object'
    && !Array.isArray(tagEdits)
    && Object.values(tagEdits).some((edits) => (
      edits
      && typeof edits === 'object'
      && Object.prototype.hasOwnProperty.call(edits, 'album_artist')
    )),
  );
}

const MOUNTED_GALLERY_REPLACEMENT_TAG_FIELDS = new Set([
  'album',
  'album_artist',
  'year',
  'edition',
  'exception_type',
]);

function tagEditsRequireMountedGalleryChildReplacement(tagEdits) {
  return Boolean(
    tagEdits
    && typeof tagEdits === 'object'
    && !Array.isArray(tagEdits)
    && Object.values(tagEdits).some((edits) => (
      edits
      && typeof edits === 'object'
      && Object.keys(edits).some((field) => (
        MOUNTED_GALLERY_REPLACEMENT_TAG_FIELDS.has(field)
      ))
    )),
  );
}

function settleTagEditorSessionMutationClaim(tagEditor = state.tagEditor) {
  const claim = tagEditor?.sessionMutationClaim;
  if (!claim) return;
  tagEditor.sessionMutationClaim = null;
  settleTagEditViewMutation(claim);
}

function scheduleTagEditorRenderAfterPaint(tagEditor, els) {
  const render = () => {
    if (state.tagEditor !== tagEditor || !els.overlay || els.overlay.hidden) return;
    renderTagEditor();
    syncTagEditorAutoNumberControls();
    if (els.list) els.list.hidden = false;
    if (els.form) els.form.hidden = false;
    els.overlay.removeAttribute?.('aria-busy');
  };
  if (typeof scheduleBrowserAnimationFrame !== 'function') {
    render();
    return;
  }
  scheduleBrowserAnimationFrame(() => scheduleBrowserAnimationFrame(render));
}

// Files that left the album since it was opened are skipped and left
// untouched; the save says so in amber, with the files it did write.
function buildMovedFilesAlertMessage(savedCount, movedFiles) {
  const count = Math.max(0, Number(savedCount) || 0);
  return `Saved ${count} ${count === 1 ? 'file' : 'files'}. These files are no longer in this album and were not changed: `
    + `${[...movedFiles].sort().join(', ')}. Reopen the album to edit them.`;
}

function buildTagEditCompletionAlert(tagEditAlert, data) {
  const warnings = (Array.isArray(data?.warnings) ? data.warnings : [])
    .map((warning) => String(warning || '').trim())
    .filter(Boolean);
  const moved = String(tagEditAlert?.movedMessage || '').trim();
  const hasWarning = Boolean(moved) || warnings.length > 0;
  return {
    message: [moved || String(tagEditAlert?.completionMessage || '').trim(), ...warnings].filter(Boolean).join(' '),
    severity: hasWarning ? 'warning' : 'success',
    title: hasWarning ? 'Tags saved with warning' : 'Tags updated',
  };
}

// Another writer may change the album an open editor shows: a CUE sheet written for its one file makes that file
// the sheet's songs. The editor's tracks then name what the album no longer holds, so it says so, offers Reload,
// and keeps Apply off until then.
const TAG_EDITOR_ALBUM_CHANGED_MESSAGE = 'This album changed while it was open. Reload to see its songs.';

function tagEditorTrackIdentities(tracks) {
  return tracks.map(getTagEditorTrackIdentity).sort().join('\n');
}

// After a library change: one read of the open editor's album, compared by its tracks' identities. A change that
// comes while that read is under way is checked once it ends.
async function checkOpenTagEditorAlbumAfterLibraryChange() {
  const tagEditor = state.tagEditor;
  const els = getTagEditorElements();
  if (!tagEditor?.album || !els.overlay || els.overlay.hidden || tagEditor.changedAlbum) return;
  if (tagEditor.changeCheck) { tagEditor.changeCheck = 'again'; return; }
  const albumKey = String(getAlbumRequestKey(tagEditor.album) || '').trim();
  if (!albumKey) return;
  tagEditor.changeCheck = 'once';
  let current = null;
  try {
    current = await loadTrackModalAlbumDetails(albumKey, {
      albumId: tagEditor.album.album_id || tagEditor.album.id,
      canonicalRefresh: true,
    });
  } catch (error) {
    current = null;  // An album that cannot be read proves no change; the next library change asks again.
  }
  const again = tagEditor.changeCheck === 'again';
  tagEditor.changeCheck = '';
  if (state.tagEditor !== tagEditor || els.overlay.hidden) return;
  const shown = current ? orderAlbumTracks(getTagEditorTracks(current, tagEditor.tracksMode)) : null;
  if (shown && tagEditorTrackIdentities(shown) !== tagEditorTrackIdentities(tagEditor.tracks)) {
    tagEditor.changedAlbum = current;
    if (typeof renderTagEditor === 'function') renderTagEditor({ preserveTrackList: true });
  } else if (again) {
    await checkOpenTagEditorAlbumAfterLibraryChange();
  }
}

function reloadChangedTagEditorAlbum() {
  const tagEditor = state.tagEditor;
  if (!tagEditor?.changedAlbum) return;
  openTagEditor(tagEditor.changedAlbum, { tracksMode: tagEditor.tracksMode, originCardKey: tagEditor.originCardKey });
}

function openTagEditor(album, options = {}) {
  const els = getTagEditorElements();
  if (!els.overlay || !album) return;
  bindOverlayPointerOrigin(els.overlay);
  // The gallery card Edit Tags was opened from keeps its hover frame until the editor closes.
  const markOriginCard = (cardKey) => {
    if (typeof setAlbumCardSurface === 'function') setAlbumCardSurface('tag-editor', cardKey);
  };
  markOriginCard(options.originCardKey);
  const openGeneration = ++tagEditorCleanupGeneration;
  if (typeof albumRequiresHydration === 'function' && albumRequiresHydration(album)) {
    return loadTrackModalAlbumDetails(getAlbumRequestKey(album)).then((hydratedAlbum) => {
      if (openGeneration !== tagEditorCleanupGeneration) return;
      if (!hydratedAlbum?.allowed_actions?.['library.files.edit_tags']) { markOriginCard(); return; }
      return openTagEditor(hydratedAlbum, options);
    }).catch(() => {
      if (openGeneration === tagEditorCleanupGeneration) {
        markOriginCard();
        showRepairAlert('Unable to load album tracks for editing.', 'error');
      }
    });
  }
  const tracksMode = options.tracksMode || 'problematic';
  const tracks = orderAlbumTracks(getTagEditorTracks(album, tracksMode));
  if (!tracks.length) {
    markOriginCard();
    showRepairAlert(tracksMode === 'all' ? 'No tracks to edit.' : 'No problematic tracks to edit.', 'error');
    return;
  }
  const values = {};
  tracks.forEach((track) => {
    const path = getTagEditorTrackIdentity(track);
    values[path] = getTrackTagInitialValues(track, album);
  });
  settleTagEditorSessionMutationClaim();
  const tagEditor = {
    album,
    tracks,
    tracksMode,
    originCardKey: options.originCardKey,
    selectedPaths: [getTagEditorTrackIdentity(tracks[0])].filter(Boolean),
    anchorPath: getTagEditorTrackIdentity(tracks[0]),
    dragSelecting: false,
    dragAnchorPath: '',
    dragBasePaths: null,
    dragMoved: false,
    dragHoverPath: '',
    reorder: null,
    values,
    sessionMutationClaim: claimTagEditViewMutation(album),
    autoNumberStartValue: '',
    autoNumberSelectionSignature: '',
    autoNumberActive: false,
    autoNumberAppliedSelectionSignature: '',
    autoNumberTrackNumberSnapshots: {},
  };
  state.tagEditor = tagEditor;
  if (tracks.some(track => track?.cue_segment_ref || track?.cueSegmentRef)) {
    loadCueEditorState(tagEditor).catch((error) => {
      if (state.tagEditor !== tagEditor) return;
      tagEditor.cueError = error.message;
      if (typeof renderTagEditor === 'function') renderTagEditor();
    });
  }
  if (typeof refreshTagEditorFolderCompleteness === 'function') void refreshTagEditorFolderCompleteness(tagEditor);
  if (els.list) els.list.hidden = true;
  if (els.form) els.form.hidden = true;
  // The shell paints before the render: it already names this album, never the one shown last (owner, 2026-12-11).
  if (els.subtitle) els.subtitle.textContent = tagEditorSubtitleText(album, tracks.length, tagEditor.selectedPaths.length);
  if (els.applyButton) els.applyButton.disabled = true;
  els.overlay.setAttribute?.('aria-busy', 'true');
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  scheduleTagEditorRenderAfterPaint(tagEditor, els);
}

function autoNumberSelectedTagEditorTracks() {
  const tracks = Array.isArray(state.tagEditor.tracks) ? state.tagEditor.tracks : [];
  const selectedPaths = getSelectedTagEditorPaths(tracks);
  const { indexes, orderedTracks } = getOrderedSelectedTrackIndexes(tracks, selectedPaths);
  const selectionSignature = indexes
    .map((index) => String(orderedTracks[index]?.path || ''))
    .join('\n');
  const appliedSelectionMatches = Boolean(state.tagEditor.autoNumberActive)
    && selectionSignature === String(
      state.tagEditor.autoNumberAppliedSelectionSignature || '',
    );
  if (appliedSelectionMatches) {
    restoreTagEditorAutoNumberValues();
    renderTagEditor({ preserveTrackList: true });
    syncTagEditorAutoNumberControls();
    return;
  }
  const els = typeof getTagEditorElements === 'function' ? getTagEditorElements() : {};
  const startInput = els.autoNumberStart || (
    typeof document !== 'undefined' && typeof document.getElementById === 'function'
      ? document.getElementById('tag-editor-auto-number-start')
      : null
  );
  const trackNumbersByPath = buildSelectedTrackNumberValues(
    tracks,
    selectedPaths,
    startInput?.value,
  );
  const numberedPaths = Object.keys(trackNumbersByPath);
  if (numberedPaths.length < 2) return;

  const trackNumberSnapshots = {};
  numberedPaths.forEach((path) => {
    const currentValues = state.tagEditor.values[path] || {};
    trackNumberSnapshots[path] = {
      hasValue: Object.prototype.hasOwnProperty.call(currentValues, 'track_number'),
      value: currentValues.track_number,
    };
    state.tagEditor.values[path] = {
      ...currentValues,
      track_number: trackNumbersByPath[path],
    };
  });
  state.tagEditor.autoNumberActive = true;
  state.tagEditor.autoNumberAppliedSelectionSignature = selectionSignature;
  state.tagEditor.autoNumberTrackNumberSnapshots = trackNumberSnapshots;
  renderTagEditor({ preserveTrackList: true });
  syncTagEditorAutoNumberControls();
}

function closeTagEditorFromBackdrop() {
  const changedUpdates = buildChangedTagEditorUpdates(
    state.tagEditor.album,
    state.tagEditor.tracks || [],
    state.tagEditor.values || {},
  );
  if (!Object.keys(changedUpdates).length) closeTagEditor();
}

function deferClosedTagEditorCleanup(elements, cleanupGeneration) {
  const cleanup = () => {
    if (!elements.overlay.hidden || cleanupGeneration !== tagEditorCleanupGeneration) return;
    if (typeof clearTagEditorReorderCue === 'function') clearTagEditorReorderCue();
    elements.list?.replaceChildren?.();
  };
  const afterPaint = () => {
    if (typeof requestIdleCallback === 'function') {
      requestIdleCallback(cleanup, { timeout: 100 });
      return;
    }
    cleanup();
  };
  if (typeof requestAnimationFrame !== 'function') {
    afterPaint();
    return;
  }
  requestAnimationFrame(() => requestAnimationFrame(afterPaint));
}

function closeTagEditor() {
  const els = getTagEditorElements();
  if (!els.overlay) return;
  settleTagEditorSessionMutationClaim();
  if (typeof setAlbumCardSurface === 'function') setAlbumCardSurface('tag-editor');
  els.overlay.hidden = true;
  const cleanupGeneration = ++tagEditorCleanupGeneration;
  deferClosedTagEditorCleanup(els, cleanupGeneration);
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  const confirmOpen = !document.getElementById('tag-edit-confirm-modal')?.hidden;
  if (!trackModalOpen && !utilityModalOpen && !confirmOpen) {
    document.body.classList.remove('modal-open');
  }
}

// The editor's own checks before any confirm: a custom Collection needs its name.
function tagEditorReadyToSave() {
  if (state.tagEditor?.changedAlbum) return false;  // The editor says so itself, with Reload.
  if (typeof syncTagEditorCollectionFields === 'function' && !syncTagEditorCollectionFields()) {
    showRepairAlert('Custom Collection name is required.', 'error');
    return false;
  }
  return true;
}

function openTagEditConfirmModal() {
  const els = getTagEditConfirmElements();
  if (!els.overlay) return;
  if (!tagEditorReadyToSave()) return;
  const album = state.tagEditor.album;
  const updates = buildChangedTagEditorUpdates(
    album,
    state.tagEditor.tracks || [],
    state.tagEditor.values || {},
  );
  if (els.nonAlbumWarning) {
    els.nonAlbumWarning.hidden = !nonAlbumRarityWarningFingerprint(album, updates);
  }
  if (typeof syncTagEditConfirmMusicBrainz === 'function') syncTagEditConfirmMusicBrainz(updates);
  const galleryScroll = document.getElementById('albums-scroll');
  state.tagEditor.originGalleryScrollPosition = galleryScroll
    && Number.isFinite(Number(galleryScroll.scrollTop))
    && Number.isFinite(Number(galleryScroll.scrollLeft))
    ? {
      scrollLeft: Number(galleryScroll.scrollLeft),
      scrollTop: Number(galleryScroll.scrollTop),
    }
    : null;
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  if (typeof saveFoldDecisions !== 'undefined') saveFoldDecisions.prepare(updates);
}

function closeTagEditConfirmModal() {
  const els = getTagEditConfirmElements();
  if (!els.overlay) return;
  els.overlay.hidden = true;
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  const tagEditorOpen = !document.getElementById('tag-editor-modal')?.hidden;
  if (!trackModalOpen && !utilityModalOpen && !tagEditorOpen) {
    document.body.classList.remove('modal-open');
  }
}

function readTagEditOriginViewStateRevision() {
  return Number(state.ui?.viewStateRevision || 0);
}

function readProblematicMutationOriginKey() {
  const utilityModal = typeof document !== 'undefined'
    && typeof document.getElementById === 'function'
    ? document.getElementById('utility-modal')
    : null;
  if (
    !utilityModal
    || utilityModal.hidden
    || state.utility?.activeTab !== 'problematic-files'
  ) return '';
  return String(state.utility?.selectedProblematicKey || '').trim();
}

function tagEditOriginStillOwnsView(originatingViewStateRevision) {
  return readTagEditOriginViewStateRevision() === Number(originatingViewStateRevision || 0);
}

async function confirmRepairSelectedAlbum() {
  if (state.utility.pendingRepairAction === 'saved-loop-delete') {
    const id = state.utility.pendingSavedLoopDeleteId;
    if (!id || state.utility.savedLoopDeleteBusy || state.utility.allowedActions?.['library.loops.delete'] !== true) return;
    state.utility.savedLoopDeleteBusy = true;
    const confirm = getRepairConfirmElements();
    if (confirm.accept) confirm.accept.disabled = true;
    try {
      if (await deleteSavedLoop(id, { confirmed: true }) === true) closeRepairConfirmModal();
    } finally {
      state.utility.savedLoopDeleteBusy = false;
      if (confirm.accept) confirm.accept.disabled = false;
    }
    return;
  }
  if (state.utility.pendingRepairAction === 'suggestions') return confirmProblemSuggestions();
  if (state.utility.pendingRepairAction === 'revert-rule') {
    const pending = state.utility.pendingRuleRevert;
    if (!pending || state.utility.ruleRevertBusy) return;
    state.utility.ruleRevertBusy = true;
    const confirm = getRepairConfirmElements();
    if (confirm.accept) confirm.accept.disabled = true;
    try {
      const succeeded = pending.kind === 'version-exception'
        ? await revertVersionException(pending.key)
        : await queueProblemExclusionRevert(pending.item);
      if (succeeded === true) { closeRepairConfirmModal(); state.utility.pendingRuleRevert = null; }
    } finally {
      state.utility.ruleRevertBusy = false;
      if (confirm.accept) confirm.accept.disabled = false;
    }
    return;
  }
  const album = (state.utility.problematicFiles || []).find((item) => item.key === state.utility.pendingRepairKey) || getSelectedProblematicAlbum();
  if (!album) {
    showToast('No album selected for repair.', 'error', 3200);
    closeRepairConfirmModal();
    return;
  }
  const action = state.utility.pendingRepairAction || 'repair';
  const selectedRows = action === 'repair' ? getSelectedRepairRowKeys() : [];
  const ignoredRows = action === 'detected' ? getIgnoredRepairRowKeys() : [];
  const separateRows = action === 'separate-release' ? getSelectedSeparateReleaseKeys() : [];
  if (action === 'detected') {
    if (!ignoredRows.length) {
      showToast('No suggested actions are selected.', 'error', 3200);
      closeRepairConfirmModal();
      return;
    }
    const exclusionItems = ignoredRows.map((rowKey) => {
      if (typeof buildProblemExclusionItemFromAlbum === 'function') {
        return buildProblemExclusionItemFromAlbum(album, rowKey);
      }
      const row = (Array.isArray(album.album_problem_rows) ? album.album_problem_rows : [])
        .find((candidate) => String(candidate?.row_key || '') === String(rowKey || ''));
      return row ? {
        ...row,
        row_key: String(rowKey || ''),
        scope: 'album',
        album_key: String(album.key || ''),
        artist: String(album.album_artist || album.raw_album_artist || ''),
        album: String(album.name || album.raw_name || ''),
        year: String(album.year || ''),
        problem_reason: String(row.reason || ''),
      } : null;
    }).filter(Boolean);
    if (exclusionItems.length !== ignoredRows.length) {
      showToast('Unable to identify the selected problem exclusion.', 'error', 3200);
      closeRepairConfirmModal();
      return;
    }
    await queueProblemExclusionCreate({ album, items: exclusionItems });
    return;
  }
  const selectedPaths = new Set(selectedRows.map((value) => String(value).split('::')[0]).filter(Boolean));
  const actionPaths = new Set(selectedRows.map((value) => String(value).split('::')[0]).filter(Boolean));
  if (!selectedRows.length && !separateRows.length) {
    showToast('No suggested actions are selected.', 'error', 3200);
    closeRepairConfirmModal();
    return;
  }
  const progressCount = action === 'repair'
    ? selectedPaths.size
    : Math.max(actionPaths.size, separateRows.length ? (Array.isArray(album.tracks) ? album.tracks.length : 1) : 0);
  const originatingViewStateRevision = readTagEditOriginViewStateRevision();
  showRepairProgressOverlay(progressCount);
  try {
    const response = await fetch('/utilities/repair-album', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed: true, album, selected_rows: selectedRows, ignored_rows: [], separate_release_keys: separateRows }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to repair local tags');
    }
    closeRepairConfirmModal();
    const updatedAlbums = Array.isArray(data.updated_albums)
      ? data.updated_albums
      : [data.updated_album].filter(Boolean);
    if (tagEditOriginStillOwnsView(originatingViewStateRevision)) {
      const reconciledUpdatedAlbums = applyUpdatedAlbumsToCurrentView(
        updatedAlbums,
        { originalAlbum: album, preserveScroll: true },
      );
      updateOpenTrackModalAfterTagEdit(album, reconciledUpdatedAlbums);
    }
    const requestedFileCount = selectedPaths.size;
    const repairedCount = Number(data.changed_count || 0);
    const fileWord = requestedFileCount === 1 ? 'file' : 'files';
    const message = requestedFileCount
      ? `Applied selected repairs to ${repairedCount} of ${requestedFileCount} ${fileWord}.`
      : 'Updated ignored suggestions.';
    console.log('[AlbumHaven][Utilities] Tags repair completed.', { message, response: data });
    hideRepairProgressOverlay();
    showRepairAlert('Tag changes queued. Finalizing library view...', 'success', null);
    if (data.save_task_id) {
      watchSaveTask(data.save_task_id, {
        originalAlbum: album,
        originatingViewStateRevision,
        problematicMutationOriginKey: String(
          state.utility?.selectedProblematicKey || '',
        ).trim(),
      });
    } else if (Object.prototype.hasOwnProperty.call(data, 'updated_problematic_album')) {
      applyRepairResultToProblematicFiles(album, data.updated_problematic_album || null);
    }
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to repair local tags.', error);
    showRepairAlert(error.message || 'Failed to repair local tags.', 'error');
  } finally {
    hideRepairProgressOverlay();
  }
}

function buildTagEditUpdateFingerprint(updates) {
  return JSON.stringify(
    Object.keys(updates || {}).sort().map((path) => [
      path,
      Object.keys(updates[path] || {}).sort().map((field) => [
        field,
        String(updates[path]?.[field] ?? '').trim(),
      ]),
    ]),
  );
}

function nonAlbumRarityWarningFingerprint(album, updates) {
  const tracks = [
    ...(Array.isArray(state.tagEditor.tracks) ? state.tagEditor.tracks : []),
    ...(Array.isArray(album?.tracks) ? album.tracks : []),
  ];
  const albumByPath = new Map(
    tracks
      .map((track) => [
        String(track?.path || ''),
        String(track?.album || '').trim(),
      ])
      .filter(([path]) => path),
  );
  const requiresWarning = Object.entries(updates || {}).some(([path, edits]) => {
    const effectiveAlbum = Object.prototype.hasOwnProperty.call(edits || {}, 'album')
      ? String(edits?.album || '').trim()
      : String(albumByPath.get(String(path || '')) || '').trim();
    return (
      /\bnon[\s-]*album\s+rarity\b/i.test(String(edits?.exception_type || '').trim())
      && Boolean(effectiveAlbum)
    );
  });
  return requiresWarning ? buildTagEditUpdateFingerprint(updates) : '';
}

const TAG_EDIT_SAVE_TASK_WATCH_SETTLEMENT_MS = 300;
let pendingProblematicOptimisticEditGeneration = 0;

function buildInverseTagEditorUpdates(album, tracks, updates) {
  const originalTracksByPath = new Map([
    ...(Array.isArray(album?.tracks) ? album.tracks : []),
    ...(Array.isArray(tracks) ? tracks : []),
  ].map((track) => [String(track?.path || ''), track]));
  return Object.fromEntries(Object.entries(updates || {}).map(([path, edits]) => {
    const originalTrack = originalTracksByPath.get(String(path || '')) || {};
    const originalValues = getTrackTagInitialValues(originalTrack, album);
    const inverseEdits = Object.fromEntries(Object.keys(edits || {}).map((field) => [
      field,
      originalValues[field],
    ]));
    return [path, inverseEdits];
  }));
}

function registerPendingProblematicOptimisticEdit(originalAlbum, optimisticAlbums, tagEdits) {
  pendingProblematicOptimisticEditGeneration += 1;
  const utility = state.utility || (state.utility = {});
  const registry = utility.pendingProblematicSaveTasks
    || (utility.pendingProblematicSaveTasks = {});
  const key = `optimistic-tag-edit-${pendingProblematicOptimisticEditGeneration}`;
  let resolveTask;
  let resolveAccepted;
  const promise = new Promise((resolve) => {
    resolveTask = resolve;
  });
  const acceptedPromise = new Promise((resolve) => {
    resolveAccepted = resolve;
  });
  const entry = {
    promise,
    acceptedPromise,
    optimisticAlbums: Array.isArray(optimisticAlbums) ? optimisticAlbums : [],
    trackPaths: Array.from(new Set(
      Object.keys(tagEdits || {}).map((path) => String(path || '')).filter(Boolean),
    )),
  };
  registry[key] = entry;
  let accepted = false;
  let settled = false;
  return {
    entry,
    key,
    accept() {
      if (accepted) return;
      accepted = true;
      resolveAccepted();
    },
    settle() {
      if (settled) return;
      settled = true;
      if (!accepted) {
        accepted = true;
        resolveAccepted();
      }
      if (registry[key] === entry) delete registry[key];
      resolveTask();
    },
  };
}

function scheduleTagEditSaveTaskWatch(taskId, options) {
  const normalizedTaskId = String(taskId || '').trim();
  const utility = state.utility || (state.utility = {});
  const registry = utility.pendingProblematicSaveTasks
    || (utility.pendingProblematicSaveTasks = {});
  const pendingProblematicEntry = options?.pendingProblematicEntry || null;
  const trackPaths = Array.from(new Set([
    ...(Array.isArray(options?.originalAlbum?.tracks)
      ? options.originalAlbum.tracks.map((track) => String(track?.path || ''))
      : []),
    ...Object.keys(options?.tagEdits || {}).map((path) => String(path || '')),
  ].filter(Boolean)));
  let resolveTrackedTask;
  const trackedTask = pendingProblematicEntry?.entry?.promise || new Promise((resolve) => {
    resolveTrackedTask = resolve;
  });
  if (normalizedTaskId && !pendingProblematicEntry) {
    registry[normalizedTaskId] = {
      promise: trackedTask,
      trackPaths,
      optimisticAlbums: Array.isArray(options?.optimisticAlbums)
        ? options.optimisticAlbums
        : [],
    };
  }
  const startWatch = () => {
    let watchResult;
    try {
      watchResult = watchSaveTask(taskId, options);
    } catch (error) {
      watchResult = Promise.reject(error);
    }
    Promise.resolve(watchResult)
      .catch((error) => {
        console.error('[AlbumHaven][SaveTask] Unexpected save-task watcher failure.', error);
      })
      .finally(() => {
        if (!pendingProblematicEntry && registry[normalizedTaskId]?.promise === trackedTask) {
          delete registry[normalizedTaskId];
        }
        if (pendingProblematicEntry) {
          pendingProblematicEntry.settle();
        } else {
          resolveTrackedTask();
        }
      });
  };
  if (typeof scheduleBrowserAnimationFrame !== 'function') {
    startWatch();
    return;
  }
  scheduleBrowserAnimationFrame(() => {
    scheduleBrowserAnimationFrame(() => {
      if (typeof scheduleBrowserTimeout === 'function') {
        scheduleBrowserTimeout(
          startWatch,
          TAG_EDIT_SAVE_TASK_WATCH_SETTLEMENT_MS,
        );
      } else {
        startWatch();
      }
    });
  });
}

function buildTagEditAlertCopy(album, editedTrackCount) {
  const trackCount = Math.max(1, Number(editedTrackCount) || 0);
  const trackLabel = trackCount === 1 ? 'track' : 'tracks';
  const albumName = String(album?.display_title || album?.name || '').trim() || 'this album';
  return {
    savingMessage: `Updating ${trackCount} ${trackLabel} in “${albumName}”.`,
    completionMessage: `Saved changes to ${trackCount} ${trackLabel} in “${albumName}”.`,
  };
}

// EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): a save that could not write some files names those tracks
// (by title, else file name; never a path). Log History, behind View details, says why.
const UNSAVED_TRACKS_NAMED = 5;
function nameTracksInAlert(tracks) {
  const names = tracks.map((track) => `“${String(track?.title || '').trim() || String(track?.file_name || '').trim()}”`);
  const more = names.length - UNSAVED_TRACKS_NAMED;
  return more > 0 ? `${names.slice(0, UNSAVED_TRACKS_NAMED).join(', ')} and ${more} more` : names.join(', ');
}

function buildUnsavedTracksAlertMessage(album, editedTrackCount, unsavedTracks) {
  const albumName = String(album?.display_title || album?.name || '').trim() || 'this album';
  return `Saved changes to ${editedTrackCount - unsavedTracks.length} of ${editedTrackCount} tracks in “${albumName}”. Not saved: ${nameTracksInAlert(unsavedTracks)}.`;
}

// Files whose write broke off: nothing says yet whether they still play.
function buildUnfinishedTracksAlertMessage(tracks) {
  return tracks.length === 1
    ? `Tags were not saved. The app could not finish writing 1 file: ${nameTracksInAlert(tracks)}. Check that it still plays.`
    : `Tags were not saved. The app could not finish writing ${tracks.length} files: ${nameTracksInAlert(tracks)}. Check that they still play.`;
}

// musicbrainzChoice: the E5 answer, 'continue' or 'unlink', when the confirm asked (rows 7-8).
async function confirmManualTagEdit(musicbrainzChoice = '') {
  const tagEditorDraft = state.tagEditor;
  const album = tagEditorDraft.album;
  const updates = buildChangedTagEditorUpdates(album, state.tagEditor.tracks || [], state.tagEditor.values || {});
  const editedPaths = Object.keys(updates).filter(Boolean);
  if (!album || !editedPaths.length) {
    showRepairAlert('No tag edits to apply.', 'error');
    closeTagEditConfirmModal();
    return;
  }
  const tagEditAlert = buildTagEditAlertCopy(album, editedPaths.length);

  const problematicMutationOriginKey = readProblematicMutationOriginKey();
  const inverseUpdates = buildInverseTagEditorUpdates(
    album,
    state.tagEditor.tracks || [],
    updates,
  );
  closeTagEditConfirmModal();
  if (typeof claimLocalViewStateNavigation === 'function') {
    // A view still loading when the save starts is never shown: the page stays the one on screen.
    claimLocalViewStateNavigation({ restoreInterruptedNavigation: true });
  }
  const originatingViewStateRevision = readTagEditOriginViewStateRevision();
  const originatingViewRequestUrl = typeof buildApiUrl === 'function'
    ? String(buildApiUrl(state.view) || '').trim()
    : '';
  const tagEditMutationClaim = claimTagEditViewMutation(album, editedPaths, updates);
  settleTagEditorSessionMutationClaim();
  const optimisticUpdatedAlbums = buildOptimisticUpdatedAlbumsFromEdits(album, updates);
  const pendingProblematicEntry = registerPendingProblematicOptimisticEdit(
    album,
    optimisticUpdatedAlbums,
    updates,
  );
  const provisionalProblematicMutation = (
    problematicMutationOriginKey
    && typeof claimProblematicSaveTaskMutation === 'function'
  )
    ? claimProblematicSaveTaskMutation(
      pendingProblematicEntry.key,
      album,
      problematicMutationOriginKey,
    )
    : null;
  const absoluteScrollPosition = state.tagEditor.originGalleryScrollPosition
    && Number.isFinite(Number(state.tagEditor.originGalleryScrollPosition.scrollTop))
    && Number.isFinite(Number(state.tagEditor.originGalleryScrollPosition.scrollLeft))
    ? {
      scrollLeft: Number(state.tagEditor.originGalleryScrollPosition.scrollLeft),
      scrollTop: Number(state.tagEditor.originGalleryScrollPosition.scrollTop),
    }
    : null;
  const absoluteScrollOwnerGeneration = (
    typeof virtualGrid !== 'undefined'
    && typeof virtualGrid?.getUserScrollIntentGeneration === 'function'
  )
    ? virtualGrid.getUserScrollIntentGeneration()
    : null;
  const renderOptions = {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    preserveMountedGalleryChildren: true,
    ...(absoluteScrollPosition ? { absoluteScrollPosition } : {}),
  };
  closeTagEditor();
  const artistTreeKeepsAlbum = typeof artistTreeKeepsEditedAlbum === 'function'
    && artistTreeKeepsEditedAlbum(album, updates);
  // Before the cards: the album index still holds the albums as they were, so an album the save joins is
  // one the library already had, not the save's own new album.
  const artistTreeEdit = typeof applyTagEditToArtistTree === 'function'
    ? applyTagEditToArtistTree(album, optimisticUpdatedAlbums, artistTreeKeepsAlbum)
    : 0;
  // The artist whose page this save leaves with nothing: the save's end opens the artist its albums went to.
  let emptiedArtistDestination = '';
  const onSelectedArtistEmptied = (destination) => { emptiedArtistDestination = destination; };
  const reconciledOptimisticAlbums = applyUpdatedAlbumsToCurrentView(
    optimisticUpdatedAlbums,
    {
      skipRender: true,
      originalAlbum: album,
      tagEdits: updates,
      onSelectedArtistEmptied,
    },
  );
  // Before the first render, so no frame shows both cards of a fold that is already decided.
  const saveFolds = typeof saveFoldDecisions !== 'undefined'
    ? saveFoldDecisions.start({
      album,
      updates,
      stillOwns: () => tagEditOriginStillOwnsView(originatingViewStateRevision)
        && tagEditViewMutationStillOwnsResources(tagEditMutationClaim),
      render: () => renderView(renderOptions),
    })
    : null;
  saveFolds?.keep();
  let coverLookupOptimisticSplit = typeof recordCoverLookupOptimisticSplit === 'function'
    ? recordCoverLookupOptimisticSplit(album, optimisticUpdatedAlbums)
    : null;
  if (typeof applyTagEditsToNonAlbumView === 'function') {
    applyTagEditsToNonAlbumView(album, updates);
  }
  updateOpenTrackModalAfterTagEdit(album, reconciledOptimisticAlbums, {
    tagEditMutationClaim,
  });
  let failedLogHistoryEntryId = '';
  let failedSaveTaskError = '';
  let failedSaveStage = '';
  let failedFileCount = 0;
  let failedSaveKeptNewTags = false;
  let failedUnfinishedTracks = [];
  let failedRefusalText = '';
  // A save that joins albums rated differently asks which rating to keep; Cancel saves nothing.
  let ratingChoiceCancelled = false;
  // No server verdict (connection lost, server restarted): the save may have landed.
  let saveOutcomeUnknown = false;
  // Owner (2026-11-17): the save's own id lets the server recognise it if it is sent again.
  const clientRequestId = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID() : '';
  const requestPayload = {
    confirmed: true,
    album,
    updates,
    ...(clientRequestId ? { client_request_id: clientRequestId } : {}),
    ...(problematicMutationOriginKey ? { problematic_files_origin: true } : {}),
    ...(musicbrainzChoice ? { musicbrainz_choice: musicbrainzChoice } : {}),
  };
  if (typeof rememberLocallyEditedAlbum === 'function') {
    [album, ...reconciledOptimisticAlbums].forEach(rememberLocallyEditedAlbum);
  }
  // The save is sent before the optimistic Gallery is drawn, so the server starts on it at once. A choice of
  // rating goes with the save from then on, so a save resent from the Edit Queue keeps it.
  const responsePromise = sendWithRatingChoice((extra) => {
    if (extra.rating_choice) requestPayload.rating_choice = extra.rating_choice;
    return fetch('/utilities/edit-tags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestPayload),
    });
  }, { album, multiple: true }).catch((error) => {
    saveOutcomeUnknown = true;
    throw error;
  });
  renderView(renderOptions);
  showRepairAlert(
    tagEditAlert.savingMessage,
    'info',
    2000,
    { title: 'Saving tags', dismissible: false },
  );
  saveFolds?.follow();
  try {
    const answered = await responsePromise;
    if (!answered) {
      ratingChoiceCancelled = true;
      throw new Error('The rating to keep was not chosen, so the tags were not saved.');
    }
    const { response, payload: data } = answered;
    if (!response.ok || !data.ok) {
      saveFolds?.fail();
      saveOutcomeUnknown = typeof data.ok !== 'boolean';
      failedSaveStage = String(data.failure_stage || '').trim();
      failedFileCount = Number.isInteger(data.failed_file_count) ? data.failed_file_count : 0;
      if (
        data.save_task_id
        && String(data.save_task_status || '').trim().toLowerCase() === 'failed'
      ) {
        failedSaveTaskError = String(data.error || '').trim();
      }
      // Every edited file left this album since it was opened: nothing was changed; say which.
      if (data.error_code === 'tag_edit_files_moved') failedSaveTaskError = String(data.error || '').trim();
      if (data.log_entry) {
        failedLogHistoryEntryId = String(data.log_entry.id || '');
        try {
          await prependUtilityLogHistoryEntry(data.log_entry);
        } catch (historyError) {
          console.warn('[AlbumHaven][Utilities] Could not persist the failed tag edit in browser history.', historyError);
        }
      }
      failedSaveKeptNewTags = data.edit_outcome === 'recovery_pending';
      failedUnfinishedTracks = Array.isArray(data.unfinished_tracks) ? data.unfinished_tracks : [];
      // Owner (2026-11-23), "Name the songs": a refusal for tracks the library no longer holds shows the
      // server's text, which names them by title, never by path.
      // So does a refusal because another file lies where the edited song was.
      if (['tracks_not_in_library', 'file_replaced'].includes(data.code)) failedRefusalText = String(data.error || '').trim();
      throw new Error(data.error || 'Failed to apply tag edits');
    }
    const movedFiles = (Array.isArray(data.moved_files) ? data.moved_files : []).map(String).filter(Boolean);
    if (movedFiles.length) tagEditAlert.movedMessage = buildMovedFilesAlertMessage(editedPaths.length - movedFiles.length, movedFiles);
    const updatedAlbums = Array.isArray(data.updated_albums)
      ? data.updated_albums
      : [data.updated_album].filter(Boolean);
    const saveTaskCompleted = Boolean(data.save_task_id)
      && String(data.save_task_status || '').trim().toLowerCase() === 'completed';
    const responseIsTerminal = !data.save_task_id || saveTaskCompleted;
    // EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): the tracks that could be saved were saved; the others
    // keep their old values, and the save ends with an alert naming them instead of "Tags updated".
    const unsavedTracks = Array.isArray(data.unsaved_tracks) ? data.unsaved_tracks : [];
    const unsavedPaths = new Set(unsavedTracks.map((track) => String(track?.path || '')));
    const savedUpdates = unsavedTracks.length
      ? Object.fromEntries(Object.entries(updates).filter(([path]) => !unsavedPaths.has(path)))
      : updates;
    const unsavedLogHistoryEntryId = String(data.unsaved_log_entry?.id || '');
    const completionAlert = unsavedTracks.length
      ? {
        ...tagEditAlert,
        unsaved: {
          message: buildUnsavedTracksAlertMessage(album, editedPaths.length, unsavedTracks),
          options: {
            title: 'Some tracks not saved',
            logHistoryEntryId: unsavedLogHistoryEntryId,
            logHistoryLink: Boolean(unsavedLogHistoryEntryId),
          },
        },
      }
      : tagEditAlert;
    // Owner (2026-11-23): the files are written, so the save has succeeded; the library is still catching up.
    // Kept so a reload or another tab still shows the new values until the library holds them.
    if (
      String(data.save_task_status || '').trim().toLowerCase() === 'finishing'
      && clientRequestId && typeof window !== 'undefined' && window.AlbumHavenPendingTagEdits
    ) {
      window.AlbumHavenPendingTagEdits.addFinishing({
        id: clientRequestId,
        payload: unsavedTracks.length ? { ...requestPayload, updates: savedUpdates } : requestPayload,
        album,
      });
    }
    // Before anything is awaited: a page left during the refresh must not leave the save as pending.
    if (responseIsTerminal && saveFolds?.finish(data.folds)) renderView(renderOptions);
    // The server holds the save: a tree it sends from now on counts it (FTC-TAGS-052).
    if (responseIsTerminal && typeof settleArtistTreeEdit === 'function') {
      settleArtistTreeEdit(artistTreeEdit, { committedRevision: Number(data.inventory_mutation_revision) });
    }
    const savedOptimisticAlbums = unsavedTracks.length
      ? buildOptimisticUpdatedAlbumsFromEdits(album, savedUpdates)
      : null;
    // BUGFIX-05 (owner, 2026-12-11): a lookup notification's split follows the tracks the save wrote. Recorded
    // from every edited track, it lists releases the library does not have; the merge of the real release then
    // matches none of them, so the chooser stays after the album is one again.
    if (
      savedOptimisticAlbums
      && typeof recordCoverLookupOptimisticSplit === 'function'
      && tagEditViewMutationStillOwnsResources(tagEditMutationClaim)
    ) {
      if (coverLookupOptimisticSplit) clearCoverLookupOptimisticSplit(coverLookupOptimisticSplit);
      coverLookupOptimisticSplit = recordCoverLookupOptimisticSplit(album, savedOptimisticAlbums);
    }
    if (
      savedOptimisticAlbums
      && tagEditOriginStillOwnsView(originatingViewStateRevision)
      && tagEditViewMutationStillOwnsResources(tagEditMutationClaim)
    ) {
      // The optimistic Gallery showed every track edited: it now shows only the saved ones edited.
      const savedAlbums = applyUpdatedAlbumsToCurrentView(
        savedOptimisticAlbums,
        { skipRender: true, originalAlbum: album, tagEdits: savedUpdates, onSelectedArtistEmptied },
      );
      if (typeof applyTagEditsToNonAlbumView === 'function') {
        applyTagEditsToNonAlbumView(
          album,
          Object.fromEntries(Object.entries(inverseUpdates).filter(([path]) => unsavedPaths.has(path))),
        );
      }
      updateOpenTrackModalAfterTagEdit(album, savedAlbums, { tagEditMutationClaim });
      renderView(renderOptions);
    }
    if (data.unsaved_log_entry) {
      try {
        await prependUtilityLogHistoryEntry(data.unsaved_log_entry);
      } catch (historyError) {
        console.warn('[AlbumHaven][Utilities] Could not persist the unsaved tracks in browser history.', historyError);
      }
    }
    const terminalResponseNeedsCanonicalRefresh = responseIsTerminal
      && Boolean(data.requires_view_refresh);
    const committedValues = data.committed_values
      && typeof data.committed_values === 'object'
      && !Array.isArray(data.committed_values)
      ? data.committed_values
      : null;
    const authoritativeTagEdits = committedValues || savedUpdates;
    const responseOwnsVisibleResources = tagEditOriginStillOwnsView(originatingViewStateRevision)
      && tagEditViewMutationStillOwnsResources(tagEditMutationClaim);
    if (committedValues && responseOwnsVisibleResources) {
      installCommittedTagValues(album, committedValues);
    }
    if (
      responseIsTerminal
      && updatedAlbums.length
      && responseOwnsVisibleResources
      && !terminalResponseNeedsCanonicalRefresh
    ) {
      const reconciledUpdatedAlbums = applyUpdatedAlbumsToCurrentView(
        updatedAlbums,
        {
          skipRender: true,
          originalAlbum: album,
          preserveScroll: true,
          tagEdits: authoritativeTagEdits,
          onSelectedArtistEmptied,
        },
      );
      updateOpenTrackModalAfterTagEdit(album, reconciledUpdatedAlbums);
      saveFolds?.keep();
      renderView(renderOptions);
    }
    const saveTaskWatchOptions = {
      originalAlbum: album,
      tagEditorDraft,
      originatingViewStateRevision,
      originatingViewRequestUrl,
      tagEditMutationClaim,
      tagEdits: authoritativeTagEdits,
      preserveAbsoluteScroll: true,
      absoluteScrollPosition,
      ...(Number.isSafeInteger(absoluteScrollOwnerGeneration)
        ? { absoluteScrollOwnerGeneration }
        : {}),
      problematicMutationOriginKey,
      emptiedArtistDestination,
      optimisticAlbums: optimisticUpdatedAlbums,
      pendingProblematicEntry,
      tagEditAlert: completionAlert,
      musicBrainzUnlinked: !responseIsTerminal && musicbrainzChoice === 'unlink',
      coverLookupOptimisticSplit,
    };
    if (
      provisionalProblematicMutation
      && data.save_task_id
      && String(provisionalProblematicMutation.taskId || '') === pendingProblematicEntry.key
    ) {
      provisionalProblematicMutation.taskId = String(data.save_task_id);
    }
    if (provisionalProblematicMutation) {
      // The detail overlay ends with the acknowledgement. A completed save carries its album's own
      // Problematic Files entry, which updates the list at the same moment; the watch below then only
      // reconciles the Gallery.
      saveTaskWatchOptions.problematicMutationOriginKey = '';
      saveTaskWatchOptions.problematicEntryApplied = responseIsTerminal
        && Object.prototype.hasOwnProperty.call(data, 'updated_problematic_album');
      await settleProblematicSaveTaskMutation(String(provisionalProblematicMutation.taskId || ''), {
        reconcileSelection: true,
        ...(saveTaskWatchOptions.problematicEntryApplied
          ? { problematicAlbum: data.updated_problematic_album }
          : {}),
      });
    }
    if (terminalResponseNeedsCanonicalRefresh) {
      pendingProblematicEntry.accept();
      await watchSaveTask(data.save_task_id || pendingProblematicEntry.key, {
        ...saveTaskWatchOptions,
        terminalPayload: data,
      });
    } else if (data.save_task_id && !saveTaskCompleted) {
      pendingProblematicEntry.accept();
      scheduleTagEditSaveTaskWatch(data.save_task_id, saveTaskWatchOptions);
    } else if (
      !provisionalProblematicMutation
      && Object.prototype.hasOwnProperty.call(data, 'updated_problematic_album')
      && responseOwnsVisibleResources
    ) {
      applyRepairResultToProblematicFiles(album, data.updated_problematic_album);
    }
    if (responseIsTerminal && !terminalResponseNeedsCanonicalRefresh) {
      if (completionAlert.unsaved) {
        const completionWarnings = (Array.isArray(data.warnings) ? data.warnings : [])
          .map((warning) => String(warning || '').trim())
          .filter(Boolean);
        showRepairAlert(
          [completionAlert.unsaved.message, ...completionWarnings].join(' '),
          'warning',
          null,
          completionAlert.unsaved.options,
        );
      } else {
        const completion = buildTagEditCompletionAlert(tagEditAlert, data);
        showRepairAlert(completion.message, completion.severity, 8000, { title: completion.title });
      }
      // The saved collections replace the tree's counts from the edit (owner 2026-11-18).
      if (typeof syncCustomCollectionsAfterTagEdit === 'function') syncCustomCollectionsAfterTagEdit({ fresh: true });
    }
    // Unlinking the album started its MusicBrainz look up; a save still at work says so once it completes.
    if (responseIsTerminal && musicbrainzChoice === 'unlink') announceMusicBrainzLookup('album');
    if (responseIsTerminal) {
      pendingProblematicEntry.accept();
      pendingProblematicEntry.settle();
      if (!terminalResponseNeedsCanonicalRefresh) {
        settleTagEditViewMutation(tagEditMutationClaim);
      }
    }
  } catch (error) {
    saveFolds?.fail();
    if (
      coverLookupOptimisticSplit
      && tagEditViewMutationStillOwnsResources(tagEditMutationClaim)
      && typeof clearCoverLookupOptimisticSplit === 'function'
    ) {
      clearCoverLookupOptimisticSplit(coverLookupOptimisticSplit);
    }
    pendingProblematicEntry.settle();
    if (
      provisionalProblematicMutation
      && typeof settleProblematicSaveTaskMutation === 'function'
    ) {
      await settleProblematicSaveTaskMutation(
        String(provisionalProblematicMutation.taskId || ''),
      );
    }
    console.error('[AlbumHaven][Utilities] Failed to apply manual tag edits.', error);
    if (saveOutcomeUnknown) {
      releaseFailedTagEditViewMutation(tagEditMutationClaim);
      // Owner (2026-11-17): no answer is not a failure. The edit stays as shown and the save waits in the
      // Edit Queue until the server confirms or refuses it; it is never rolled back here.
      const pendingEdits = clientRequestId && typeof window !== 'undefined' ? window.AlbumHavenPendingTagEdits : null;
      if (pendingEdits) {
        if (!pendingEdits.add({ id: clientRequestId, payload: requestPayload, album, trackCount: editedPaths.length })) {
          // A device already keeping too many unsaved edits refused this one and said so (pending-tag-edits.js):
          // the Gallery shows what the library holds.
          if (typeof refreshCurrentViewAfterBackgroundCompletion === 'function') await refreshCurrentViewAfterBackgroundCompletion();
          return;
        }
        // Owner (2026-12-05), of this toast while the server answered slowly: "why? the server is right
        // there working". Only a network failure that health checks confirm is "couldn't reach"; an
        // answer without a verdict, or a lost connection to a server that still answers, is a save
        // still in progress, which the Edit Queue confirms when the server finishes. The device
        // without a network says so instead (owner, 2026-12-06: offline and server unavailable differ).
        const unreachable = error?.name === 'TypeError'
          && (typeof confirmServerUnreachable !== 'function' || await confirmServerUnreachable());
        const deviceOffline = typeof navigator !== 'undefined' && navigator?.onLine === false;
        showToast(!unreachable
          ? 'Still saving. Album Haven is busy, so your tag edit is kept and will be confirmed when it finishes.'
          : deviceOffline
            ? 'You’re offline. Your tag edit is kept and will be sent when you reconnect.'
            : 'Couldn’t reach the server. Your tag edit is kept and will be sent when it answers.',
        'info', 5200);
        return;
      }
      showRepairAlert(
        'The connection to the server was lost while saving. The tags may already be saved, so the Gallery is reloading to show what the library now holds.',
        'error',
      );
      if (typeof refreshCurrentViewAfterBackgroundCompletion === 'function') {
        await refreshCurrentViewAfterBackgroundCompletion();
      }
      return;
    }
    if (typeof settleArtistTreeEdit === 'function') settleArtistTreeEdit(artistTreeEdit, { failed: true });
    if (
      tagEditOriginStillOwnsView(originatingViewStateRevision)
      && tagEditViewMutationStillOwnsResources(tagEditMutationClaim)
    ) {
      const restoredAlbums = applyUpdatedAlbumsToCurrentView(
        [album],
        {
          skipRender: true,
          originalAlbum: album,
          preserveScroll: true,
          tagEdits: inverseUpdates,
        },
      );
      if (typeof applyTagEditsToNonAlbumView === 'function') {
        applyTagEditsToNonAlbumView(album, inverseUpdates);
      }
      updateOpenTrackModalAfterTagEdit(album, restoredAlbums);
      renderView(renderOptions);
    }
    if (!ratingChoiceCancelled) showRepairAlert(
      failedUnfinishedTracks.length ? buildUnfinishedTracksAlertMessage(failedUnfinishedTracks) : failedSaveKeptNewTags
        ? 'Tags were not saved, and some files could not be put back. Those files keep the new tags; the Gallery shows them after the next library scan.'
        // Owner (2026-11-22), their words: a file that can't be written. The path and error stay in View details.
        // A written file that did not keep a value (ID3 stores the year 200 as "0200") is not read-only.
        : ({
          media_write: 'Save failed: Read-only files',
          media_verification: 'Save failed: the files could not keep these values',
          // EDIT-TAGS-MISSING-FILE (owner, 2026-12-07): count the files and say they are missing. One Apply is
          // one batch (owner design, 2026-08-13), so the other files were put back and nothing changed.
          media_missing: failedFileCount > 0 ? (failedFileCount === 1
            ? "Save failed: 1 file's tags couldn't be saved because the file is missing, so no tags were changed."
            : `Save failed: ${failedFileCount} files' tags couldn't be saved because the files are missing, so no tags were changed.`) : '',
        }[failedSaveStage] || '')
          || failedRefusalText || failedSaveTaskError || 'Failed to edit tags.',
      'error',
      null,
      {
        logHistoryEntryId: failedLogHistoryEntryId,
        logHistoryLink: Boolean(failedLogHistoryEntryId),
      },
    );
    releaseFailedTagEditViewMutation(tagEditMutationClaim);
    // Owner (2026-11-18): a refused save leaves the Gallery exactly as the library is, without a page reload.
    // Undoing only the edited album cannot restore an album an optimistic merge or split absorbed
    // (a refused Ремиксы2 → Ремиксы merge left one "Ремиксы2" card and lost Ремиксы), so the view re-reads it.
    if (
      tagEditOriginStillOwnsView(originatingViewStateRevision)
      && typeof refreshCurrentViewAfterBackgroundCompletion === 'function'
    ) {
      // Owner (2026-11-29, FAILED-SAVE-GALLERY): the restored Gallery stays on screen while it is re-read; the
      // re-read never covers it with the Loading selection page.
      await refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true });
    }
  } finally {
    saveFolds?.finish();
    if (typeof settleArtistTreeEdit === 'function') settleArtistTreeEdit(artistTreeEdit);
  }
}


function flattenVisibleAlbums() {
  const sources = [state.view.primary_artist_groups, state.view.family_artist_groups, state.view.artist_groups];
  const seenGroups = new Set();
  const albums = [];
  sources.forEach((groups) => {
    (groups || []).forEach((group) => {
      const marker = `${group.artist}::${(group.albums || []).length}`;
      if (seenGroups.has(marker) && groups === state.view.artist_groups) return;
      seenGroups.add(marker);
      (group.albums || []).forEach((album) => albums.push(album));
    });
  });
  return albums;
}

function getVariantKeywordPattern() {
  return /(instrumental|remix|remaster|edition|special|deluxe|revisited|rerecord|version(?=\s*[\)\]\}]))/i;
}


function findVariantSuffixIndex(name) {
  const raw = String(name || '').trim();
  if (!raw) return -1;

  const keywordPattern = getVariantKeywordPattern();

  const bracketPatterns = [
    /\s*\(([^)]*)\)\s*$/i,
    /\s*\[([^\]]*)\]\s*$/i,
    /\s*\{([^}]*)\}\s*$/i,
  ];
  for (const pattern of bracketPatterns) {
    const match = raw.match(pattern);
    if (match && keywordPattern.test(match[1] || '')) {
      return match.index;
    }
  }

  const separatedPattern = /\s*[-:–—]\s*.*$/;
  const separatedMatch = raw.match(separatedPattern);
  if (separatedMatch && keywordPattern.test(separatedMatch[0] || '')) {
    return separatedMatch.index;
  }

  const wordPattern = /\S+/g;
  const words = [];
  let match;
  while ((match = wordPattern.exec(raw)) !== null) {
    words.push({
      text: match[0],
      index: match.index,
    });
  }

  for (let i = 1; i < words.length; i += 1) {
    const word = words[i].text || '';
    const bareWord = word.replace(/^[\(\[\{]+|[\)\]\}]+$/g, '');
    const nextWord = i + 1 < words.length ? (words[i + 1].text || '') : '';
    const startsVariant =
      keywordPattern.test(bareWord) ||
      (/^[\(\[\{]/.test(nextWord) && keywordPattern.test(nextWord));

    if (!startsVariant) continue;

    return words[i].index;
  }

  return -1;
}

function normalizeAlbumBaseName(name) {
  let text = String(name || '').trim();
  if (!text) return '';
  text = text
    .replace(/\s*\((?:19|20)\d{2}[^)]*\)$/i, '')
    .replace(/\s*\[(?:19|20)\d{2}[^\]]*\]$/i, '')
    .replace(/\s*\{(?:19|20)\d{2}[^}]*\}$/i, '');

  let previous = null;
  while (text && text !== previous) {
    previous = text;
    const suffixIndex = findVariantSuffixIndex(text);
    if (suffixIndex > 0) {
      text = text.slice(0, suffixIndex).trim();
    }
  }

  return text.replace(/\s+/g, ' ').trim().toLowerCase();
}

function isInstrumentalVariant(album) {
  const name = String((album && album.name) || '').toLowerCase();
  return /instrumental/i.test(name);
}

// Release title case, matching the server's title_case_tag_value: capitalise each
// word, keep all-caps (CD, MTV) and inner-capital words (iTunes) as tagged.
function titleCaseReleaseText(text) {
  // A word glued to digits (the "th" of "20th") is not a new word (owner, 2026-11-25).
  return String(text || '').replace(/(?<![\p{L}\p{N}])\p{L}+(?:['’]\p{L}+)?/gu, (word) => {
    const letters = word.replace(/['’]/g, '');
    if (letters.length > 1 && letters === letters.toUpperCase() && letters !== letters.toLowerCase()) return word;
    if (word.length > 1 && /\p{Lu}/u.test(word.slice(1))) return word;
    return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase();
  });
}

function extractVariantLabel(album, baseName, isFirst) {
  return titleCaseReleaseText(buildVariantLabel(album, baseName, isFirst));
}

function buildVariantLabel(album, baseName, isFirst) {
  const yearSuffix = album.year ? ` - ${album.year}` : '';
  const instrumental = isInstrumentalVariant(album);

  const rawName = String(album.name || '').trim();
  const suffixIndex = findVariantSuffixIndex(rawName);

  let variant = '';
  if (suffixIndex > 0) {
    variant = rawName.slice(suffixIndex).trim();
  } else {
    const base = String(baseName || '').trim();
    variant = rawName;
    if (base) {
      const escapedBase = base.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      variant = variant.replace(new RegExp(`^${escapedBase}\\s*`, 'i'), '').trim();
    }
  }

  variant = variant
    .replace(/^[-:–—]+\s*/, '')
    .replace(/^\((.*)\)$/, '$1')
    .replace(/^\[(.*)\]$/, '$1')
    .replace(/^\{(.*)\}$/, '$1')
    .trim();

  // The edition a corrected title lost comes before the tag, as wherever else the edition is shown.
  const editionText = String(album.display_edition || album.edition || '').trim();

  if (editionText) {
    if (instrumental && !/instrumental/i.test(editionText)) {
      return `${editionText} Instrumental${yearSuffix}`;
    }
    return `${editionText}${yearSuffix}`;
  }

  if (isFirst && !instrumental && !variant) {
    return `Original${yearSuffix}`;
  }

  if (!variant) {
    if (instrumental) return `Instrumental${yearSuffix}`;
    return album.year ? String(album.year) : 'Alternate Release';
  }

  return `${variant}${yearSuffix}`;
}

function isPlainAlbumVariant(album) {
  if (!album) return false;
  if (isInstrumentalVariant(album)) return false;
  if (String(album.edition || '').trim()) return false;
  return findVariantSuffixIndex(String(album.name || '').trim()) <= 0;
}

function pickOriginalAlbumVariant(albums, targetBase, rootKey = '') {
  const candidates = (albums || []).filter((item) => (
    isPlainAlbumVariant(item) && normalizeAlbumBaseName(item.name) === targetBase
  ));
  if (!candidates.length) {
    const rootedAlbum = (albums || []).find((item) => String(item?.key || '') === String(rootKey || ''));
    return rootedAlbum || null;
  }
  return sortAlbumVariants(candidates)[0] || null;
}

function compareAlbumVariants(a, b) {
  const ay = Number(a.year) || 0;
  const by = Number(b.year) || 0;
  if (ay !== by) return ay - by;

  const aPlain = isPlainAlbumVariant(a) ? 0 : 1;
  const bPlain = isPlainAlbumVariant(b) ? 0 : 1;
  if (aPlain !== bPlain) return aPlain - bPlain;

  const aReleaseDate = String(a.release_date || '');
  const bReleaseDate = String(b.release_date || '');
  if (aReleaseDate !== bReleaseDate) {
    if (!aReleaseDate) return 1;
    if (!bReleaseDate) return -1;
    return aReleaseDate.localeCompare(bReleaseDate, undefined, { sensitivity: 'base' });
  }

  const aInstrumental = isInstrumentalVariant(a) ? 1 : 0;
  const bInstrumental = isInstrumentalVariant(b) ? 1 : 0;
  if (aInstrumental !== bInstrumental) return aInstrumental - bInstrumental;

  const aEdition = String(a.edition || '');
  const bEdition = String(b.edition || '');
  const editionCmp = aEdition.localeCompare(bEdition, undefined, { sensitivity: 'base' });
  if (editionCmp !== 0) return editionCmp;

  return String(a.name || '').localeCompare(String(b.name || ''), undefined, { sensitivity: 'base' });
}

function sortAlbumVariants(albums) {
  return [...albums].sort(compareAlbumVariants);
}

function getManualVersionLinks() {
  const links = state.view?.manual_version_links;
  return links && typeof links === 'object' ? links : {};
}

function resolveManualVersionRoot(albumKey, manualVersionLinks = getManualVersionLinks()) {
  let current = String(albumKey || '');
  const seen = new Set();
  while (current && !seen.has(current)) {
    seen.add(current);
    const parent = String(manualVersionLinks[current] || '');
    if (!parent) break;
    current = parent;
  }
  return current;
}

function getManualVersionFamilyKeys(albumKey, manualVersionLinks = getManualVersionLinks()) {
  const key = String(albumKey || '');
  if (!key) return new Set();
  const root = resolveManualVersionRoot(key, manualVersionLinks);
  const familyKeys = new Set([key, root]);
  Object.entries(manualVersionLinks).forEach(([childKey]) => {
    if (resolveManualVersionRoot(childKey, manualVersionLinks) === root) {
      familyKeys.add(String(childKey || ''));
    }
  });
  return new Set([...familyKeys].filter(Boolean));
}

function prioritizeManualVersionOrder(albums, rootKey, manualFamilyKeys) {
  const root = String(rootKey || '');
  const manualKeys = manualFamilyKeys instanceof Set ? manualFamilyKeys : new Set();
  const rootAlbums = [];
  const regularAlbums = [];
  const manualChildren = [];

  albums.forEach((item) => {
    const key = String(item?.key || '');
    if (key && key === root) {
      rootAlbums.push(item);
      return;
    }
    if (key && manualKeys.has(key)) {
      manualChildren.push(item);
      return;
    }
    regularAlbums.push(item);
  });

  return [...rootAlbums, ...regularAlbums, ...manualChildren];
}

function albumReleaseIdentity(album) {
  if (!album || typeof album !== 'object') return '';
  const key = String(album.key || '').trim();
  if (key) return `key:${key}`;
  const artist = String(album.album_artist || '').trim().toLowerCase();
  const name = String(album.name || '').trim().toLowerCase();
  const edition = String(album.edition || '').trim().toLowerCase();
  const year = String(album.year || '').trim().toLowerCase();
  return [artist, name, edition, year].some(Boolean)
    ? `fallback:${artist}::${name}::${edition}::${year}`
    : '';
}

function replaceMatchingReleaseCandidate(albums, preferredAlbum) {
  const preferredIdentity = albumReleaseIdentity(preferredAlbum);
  if (!preferredIdentity) {
    return Array.isArray(albums) ? [...albums] : [];
  }

  let replaced = false;
  const nextAlbums = (Array.isArray(albums) ? albums : []).map((item) => {
    if (albumReleaseIdentity(item) !== preferredIdentity) {
      return item;
    }
    replaced = true;
    return preferredAlbum;
  });

  if (!replaced) {
    nextAlbums.push(preferredAlbum);
  }
  return nextAlbums;
}

function getAlbumReleaseRules(album) {
  const view = state.view;
  const fallback = album?.release_candidate_rules;
  return {
    ignored_version_keys: view?.version_rules_loaded?.ignored === false && fallback
      ? fallback.ignored_version_keys : view?.ignored_version_keys,
    manual_version_links: view?.version_rules_loaded?.manual === false && fallback
      ? fallback.manual_version_links : view?.manual_version_links,
  };
}

function getAlbumReleaseSet(album) {
  const visibleAlbums = flattenVisibleAlbums();
  const candidates = Array.isArray(album.release_candidates) ? album.release_candidates : visibleAlbums;
  const sameArtistAlbums = candidates.filter((item) => String(item.album_artist || '') === String(album.album_artist || ''));
  const rules = getAlbumReleaseRules(album);
  const ignoredVersionKeys = new Set(Array.isArray(rules?.ignored_version_keys) ? rules.ignored_version_keys.map(String) : []);
  const manualVersionLinks = rules?.manual_version_links || {};
  const manualFamilyKeys = getManualVersionFamilyKeys(String(album.key || ''), manualVersionLinks);
  const hasManualFamily = manualFamilyKeys.size > 1;
  if (ignoredVersionKeys.has(String(album.key || '')) && !hasManualFamily) {
    return {
      releases: [{
        ...album,
        tabLabel: extractVariantLabel(album, album.name || 'Album', true),
      }],
      selectedIndex: 0,
    };
  }
  const targetBase = normalizeAlbumBaseName(album.name);
  const grouped = [];
  if (hasManualFamily) {
    [...candidates, ...visibleAlbums].forEach((item) => {
      if (manualFamilyKeys.has(String(item.key || ''))) {
        grouped.push(item);
      }
    });
  }
  // Owner (11-08): a same-name album is a version only when the server found it shares at least half of the
  // tracks (shares_tracks); manual links above group regardless.
  sameArtistAlbums.forEach((item) => {
    if (
      normalizeAlbumBaseName(item.name) === targetBase
      && !ignoredVersionKeys.has(String(item.key || ''))
      && item.shares_tracks !== false
    ) {
      grouped.push(item);
    }
  });
  const deduped = [];
  const seen = new Set();
  grouped.forEach((item) => {
    const key = item.key || `${item.album_artist}::${item.name}::${item.year || ''}::${item.edition || ''}`;
    if (!seen.has(key)) {
      seen.add(key);
      deduped.push(item);
    }
  });
  const dedupedWithPreferredAlbum = replaceMatchingReleaseCandidate(deduped, album);
  const rootKey = hasManualFamily ? resolveManualVersionRoot(String(album.key || ''), manualVersionLinks) : '';
  const sortedVariants = prioritizeManualVersionOrder(
    sortAlbumVariants(dedupedWithPreferredAlbum.length ? dedupedWithPreferredAlbum : [album]),
    rootKey,
    manualFamilyKeys,
  );
  const rootAlbum = pickOriginalAlbumVariant(sortedVariants, targetBase, rootKey) || sortedVariants[0] || album;
  const variants = [
    rootAlbum,
    ...sortedVariants.filter((item) => String(item?.key || '') !== String(rootAlbum?.key || '')),
  ];
  const baseDisplayName = rootAlbum?.name || variants[0]?.name || album.name || 'Album';
  const releases = variants.map((item, index) => ({
    ...item,
    tabLabel: extractVariantLabel(item, baseDisplayName, index === 0),
  }));
  const selectedIndex = Math.max(0, releases.findIndex((item) => item.key === album.key));
  return { releases, selectedIndex };
}

// Each version change below takes `quiet`: a caller saving several changes shows one toast and one gallery
// refresh for all of them; a quiet change returns its success message and throws its failure.
async function ignoreAlbumVersion(albumKey, { quiet = false } = {}) {
  const key = String(albumKey || '');
  if (!key) return '';
  try {
    const response = await fetch('/versions/ignore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album_key: key }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to update version setting');
    }
    mergeViewPayload({
      ignored_version_keys: Array.isArray(data.ignored_version_keys) ? data.ignored_version_keys : [],
    }, { trackSidebarReveal: false });
    state.utility.rulesLoaded = false;
    hideVersionContextMenu();
    const currentAlbum = state.modalReleases[state.modalReleaseIndex] || null;
    if (currentAlbum) {
      const releaseSet = getAlbumReleaseSet(currentAlbum);
      state.modalReleases = releaseSet.releases;
      state.modalReleaseIndex = Math.min(releaseSet.selectedIndex, Math.max(0, state.modalReleases.length - 1));
      renderTrackModalRelease(state.modalReleases[state.modalReleaseIndex]);
    }
    const message = 'Release separated. The rule is listed in Settings › Rules.';
    if (quiet) return message;
    await refreshGalleryAfterVersionChange();
    showToast(message, 'success', 2600);
    return message;
  } catch (error) {
    console.error('[AlbumHaven][Versions] Failed to ignore album version.', error);
    if (quiet) throw error;
    showToast(error.message || 'Failed to update version setting.', 'error', 3200);
    return '';
  }
}

function refreshOpenTrackModalVersionState(preferredAlbumKey = '', preferredAlbum = null) {
  const trackModal = document.getElementById('track-modal');
  if (!trackModal || trackModal.hidden) return;
  const currentKey = String(preferredAlbumKey || state.modalReleases[state.modalReleaseIndex]?.key || '');
  const visibleAlbums = flattenVisibleAlbums();
  const currentAlbum = preferredAlbum
    || visibleAlbums.find((item) => String(item.key || '') === currentKey)
    || state.modalReleases[state.modalReleaseIndex]
    || visibleAlbums[0]
    || null;
  if (!currentAlbum) return;
  const releaseSet = getAlbumReleaseSet(currentAlbum);
  state.modalReleases = releaseSet.releases;
  state.modalReleaseIndex = Math.min(releaseSet.selectedIndex, Math.max(0, state.modalReleases.length - 1));
  renderTrackModalRelease(state.modalReleases[state.modalReleaseIndex]);
}

// UI-11 (owner): a version change updates the gallery in the background, like albums the watcher finds:
// the mounted gallery and its scroll stay; no Loading page.
function refreshGalleryAfterVersionChange() {
  return fetchAndRender(buildApiUrl(viewForSearchRefresh(state.view)), false, { preserveScroll: true });
}

function scheduleVersionGalleryRefresh() {
  scheduleBrowserAnimationFrame(() => {
    scheduleBrowserTimeout(() => {
      Promise.resolve()
        .then(() => refreshGalleryAfterVersionChange())
        .catch((error) => {
          console.error('[AlbumHaven][Versions] Failed to refresh the gallery after saving.', error);
        });
    }, 0);
  });
}

async function markAlbumVersion(albumKey, parentAlbumKey, { quiet = false } = {}) {
  const childKey = String(albumKey || '');
  const targetKey = String(parentAlbumKey || '');
  if (!childKey || !targetKey || childKey === targetKey) return '';
  try {
    const response = await fetchRetryingPendingProjection('/versions/mark', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album_key: childKey, parent_album_key: targetKey }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to mark album as a version');
    }
    mergeViewPayload({
      manual_version_links: data.manual_version_links && typeof data.manual_version_links === 'object'
        ? data.manual_version_links
        : {},
      // Owner (11-09): marking albums as versions removes their Separate release exceptions.
      ...(Array.isArray(data.ignored_version_keys) ? { ignored_version_keys: data.ignored_version_keys } : {}),
    }, { trackSidebarReveal: false });
    if (state.utility) state.utility.rulesLoaded = false;
    refreshOpenTrackModalVersionState(childKey);
    const message = 'Album marked as a version.';
    if (quiet) return message;
    showToast(message, 'success', 2600);
    scheduleVersionGalleryRefresh();
    return message;
  } catch (error) {
    console.error('[AlbumHaven][Versions] Failed to mark album as a version.', error);
    if (!quiet) showToast(error.message || 'Failed to mark album as a version.', 'error', 3200);
    throw error;
  }
}

async function unmarkAlbumVersion(albumKey, { quiet = false } = {}) {
  const key = String(albumKey || '');
  if (!key) return '';
  try {
    const response = await fetch('/versions/unmark', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album_key: key }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to unmark album version');
    }
    mergeViewPayload({
      manual_version_links: data.manual_version_links && typeof data.manual_version_links === 'object'
        ? data.manual_version_links
        : {},
    }, { trackSidebarReveal: false });
    refreshOpenTrackModalVersionState(key);
    const message = 'Album is no longer manually marked as a version.';
    if (quiet) return message;
    showToast(message, 'success', 2600);
    scheduleVersionGalleryRefresh();
    return message;
  } catch (error) {
    console.error('[AlbumHaven][Versions] Failed to unmark album version.', error);
    if (!quiet) showToast(error.message || 'Failed to unmark album version.', 'error', 3200);
    throw error;
  }
}

async function revertVersionException(albumKey) {
  const key = String(albumKey || '');
  if (!key) return;
  try {
    const response = await fetch('/utilities/rules/version-exceptions/revert', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album_key: key }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to revert rule');
    }
    state.utility.rules = Array.isArray(data.rules) ? data.rules : [];
    state.utility.rulesLoaded = true;
    if (Array.isArray(data.ignored_version_keys)) {
      mergeViewPayload({
        ignored_version_keys: data.ignored_version_keys,
      }, { trackSidebarReveal: false });
    }
    renderUtilityModalContent();
    await refreshGalleryAfterVersionChange();
    showToast('Rule reverted.', 'success', 2400);
    return true;
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to revert rule.', error);
    showToast(error.message || 'Failed to revert rule.', 'error', 3200);
    return false;
  }
}

async function revertProblemIgnore(item) {
  if (!item || !String(item.row_key || '').trim()) return;
  await queueProblemExclusionRevert(item);
}

function renderTrackModalTabs(els) {
  if (!els.tabs) return;
  const releases = state.modalReleases || [];
  // An album's edition is named by its tab, never by a label in the header, so one edition alone has its tab too.
  // An album without an edition and without another version has none.
  const shownEdition = release => (typeof albumShownEdition === 'function' ? albumShownEdition(release) : '');
  const alone = releases.length === 1 && shownEdition(releases[0]);
  if (releases.length <= 1 && !alone) {
    els.tabs.hidden = true;
    els.tabs.innerHTML = '';
    if (typeof carryHoverLabelOver === 'function') carryHoverLabelOver(() => null);
    hideVersionContextMenu();
    return;
  }
  els.tabs.hidden = false;
  const restoreTabFocus = els.tabs.contains?.(document.activeElement);
  els.tabs.innerHTML = buildInPageTabsHtml({
    id: 'album-edition-tabs',
    label: 'Album editions',
    selectedKey: String(state.modalReleaseIndex),
    // A tab made before the album's details came names the edition they brought.
    tabs: releases.map((release, index) => ({ key: String(index),
      label: shownEdition(release) ? extractVariantLabel(release, release.name || 'Album', index === 0) : release.tabLabel })),
  });
  const tablist = els.tabs.querySelector('.in-page-tabs');
  tablist?.querySelectorAll('[data-in-page-tab]').forEach((button, index) => {
    button.dataset.trackTabIndex = String(index);
    // Every version after the original can be separated into its own release.
    if (index > 0 && releases[index]?.key) button.dataset.versionContextKey = releases[index].key;
    // A name its tab cuts is shown whole by the app's label: on hover or keyboard focus, and on a phone by a long
    // hold, except on a tab whose long hold already opens the version menu.
    button.dataset.hoverLabel = '';
    if (!button.dataset.versionContextKey) button.dataset.hoverLabelHold = '';
  });
  mountInPageTabs(tablist);
  // A redraw makes the tabs anew. A label shown for a tab, and a finger held on one, stay with the tab that names the
  // same edition in the same place; with any other they go.
  if (typeof carryHoverLabelOver === 'function') {
    carryHoverLabelOver((old) => {
      const next = tablist?.querySelector(`[data-track-tab-index="${old.dataset?.trackTabIndex}"]`);
      return next && next.textContent === old.textContent ? next : null;
    });
  }
  const selected = tablist?.querySelector('[aria-selected="true"]');
  if (releases.length > 1 && selected && tablist.scrollWidth > tablist.clientWidth) {
    // A row too long for its width scrolls sideways; the selected tab is brought into its middle, and a tab wider
    // than the row to its start.
    const [tab, row] = [selected.getBoundingClientRect(), tablist.getBoundingClientRect()];
    if (tab.left < row.left || tab.right > row.right) tablist.scrollLeft += tab.left - row.left - Math.max(0, (row.width - tab.width) / 2);
  }
  if (restoreTabFocus) selected?.focus();
}

// Version releases reuse the shared album context menu; "Separate release" records a version rule.
function showVersionContextMenu(albumKey, x, y) {
  const key = String(albumKey || '');
  if (!key || isMobileClient() || usesMobilePageLayout()) return;
  const menu = ensureAlbumCardContextMenu();
  menu.dataset.albumKey = key;
  menu.dataset.menuKind = 'release';
  menu.innerHTML = `<button type="button" class="album-card-context-menu-item" data-album-card-action="separate-release" data-separate-release-key="${escapeHtml(key)}">Separate release</button>`;
  menu.hidden = false;
  placePointerMenu(menu, x, y);
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, hideAlbumCardContextMenu);
}

function hideVersionContextMenu() {
  const menu = document.getElementById('album-card-context-menu');
  if (menu?.dataset?.menuKind === 'release') hideAlbumCardContextMenu();
}

function separateAlbumRelease(albumKey) {
  const key = String(albumKey || '');
  if (!key) return Promise.resolve();
  return getManualVersionLinks()[key] ? unmarkAlbumVersion(key) : ignoreAlbumVersion(key);
}

function buildTrackModalCoverVisualHtml({
  albumName,
  localCoverRef,
  remoteCoverUrl,
}) {
  const localCoverAttribute = localCoverRef
    ? ` data-cover-ref="${escapeHtml(localCoverRef)}"` : '';
  const remoteCoverAttribute = remoteCoverUrl
    ? ` data-remote-cover-url="${escapeHtml(remoteCoverUrl)}"` : '';
  return `
    <span class="track-modal-cover-visual is-loading">
      <span class="cover-placeholder" aria-hidden="true"></span>
      <img
        alt="Album cover for ${escapeHtml(albumName)}"
        ${localCoverAttribute}${remoteCoverAttribute}
        data-cover-visual-state="pending"
        aria-hidden="true"
        onload="handleTrackModalCoverImageLoad(this)"
        onerror="handleAlbumDisplayCoverImageError(this)">
    </span>
  `;
}

function handleTrackModalCoverImageLoad(imageElement) {
  if (!(imageElement instanceof HTMLImageElement)) return;
  if (typeof handleAlbumDisplayCoverImageLoad === 'function') {
    handleAlbumDisplayCoverImageLoad(imageElement);
  }
  const visual = imageElement.closest('.track-modal-cover-visual');
  if (visual instanceof HTMLElement) {
    visual.classList.remove('is-loading');
  }
  // Shown at the display tier, the album's own local cover then sharpens on a dense screen.
  const album = state.modalReleases?.[state.modalReleaseIndex] || null;
  if (album && typeof sharpenAlbumDetailsCover === 'function'
      && String(album.cover_ref || '').trim() === imageElement.getAttribute('data-cover-ref')) {
    void sharpenAlbumDetailsCover(imageElement, album, () => imageElement.isConnected
      && document.querySelector('#track-modal-cover .track-modal-cover-visual img') === imageElement
      && state.modalReleases?.[state.modalReleaseIndex] === album);
  }
}

const trackModalCoverRenderTokens = new WeakMap();

// Album Details names its cover by the address it built, on every path (the loading state, a decoded swap and
// this load alike), so a restored cover reads exactly as before (FTC-COVERS-040); the loader records it absolute.
function loadTrackModalCoverImage(imageElement, coverSrc, isCurrent) {
  void loadGalleryCoverPreviewImage(imageElement, coverSrc, { isCurrent }).then((result) => {
    if (result && isCurrent()) imageElement.setAttribute('data-production-cover-src', coverSrc);
  }).catch((error) => {
    if (!isCurrent()) return;
    console.error('[AlbumHaven][Covers] Failed to load the track-modal cover preview.', error);
    handleAlbumDisplayCoverImageError(imageElement);
  });
}

function isCoverDecodedOnPage(coverSrc) {
  const absoluteSrc = new URL(coverSrc, window.location.href).href;
  return Array.from(document.images || []).some((image) => (
    image.currentSrc === absoluteSrc && image.complete && image.naturalWidth > 0
  ));
}

// The picture of a cover already on hand, to draw at once: the address itself when a page image decoded it, else the
// preview cache's picture of it (the gallery card's object URL). '' when neither holds one.
function decodedCoverDisplaySrc(coverSrc) {
  if (isCoverDecodedOnPage(coverSrc)) return coverSrc;
  return typeof galleryCoverPreviewCache !== 'undefined' && typeof galleryCoverPreviewCache.heldDisplayUrl === 'function'
    ? galleryCoverPreviewCache.heldDisplayUrl(coverSrc) : '';
}

// A changed cover never blanks the one on screen: it loads and decodes off the page first. One
// already decoded on the page, such as the cover just picked in Cover Look Up, needs no second
// load, but its new element still decodes before the swap, since its src completes only in a
// later task. One that cannot decode goes through the ordinary visible load, which owns the
// retry, remote fallback and placeholder.
async function replaceTrackModalCoverWhenDecoded(shownImage, coverSrc, visualHtml, ownsSwap, ownsModalCover) {
  const createVisual = () => {
    const host = document.createElement('span');
    host.innerHTML = visualHtml;
    const image = host.querySelector('img');
    return { image, visual: image.closest('.track-modal-cover-visual') };
  };
  if (isCoverDecodedOnPage(coverSrc)) {
    const next = createVisual();
    next.image.setAttribute('data-production-cover-src', coverSrc);
    next.image.setAttribute('src', coverSrc);
    try {
      if (typeof next.image.decode === 'function') await next.image.decode();
    } catch (_error) {
      // Not decodable after all: the off-page load below decides.
    }
    if (!ownsSwap()) return;
    if (next.image.complete && next.image.naturalWidth > 0) {
      handleTrackModalCoverImageLoad(next.image);
      shownImage.closest('.track-modal-cover-visual').replaceWith(next.visual);
      return;
    }
  }
  const replacement = createVisual();
  let decoded = false;
  try {
    if (await loadGalleryCoverPreviewImage(replacement.image, coverSrc, { isCurrent: ownsSwap })) {
      replacement.image.setAttribute('data-production-cover-src', coverSrc);
      if (typeof replacement.image.decode === 'function') await replacement.image.decode();
      decoded = true;
    }
  } catch (_error) {
    decoded = false;
  }
  if (!ownsSwap()) return;
  const next = decoded ? replacement : createVisual();
  if (decoded) handleTrackModalCoverImageLoad(next.image);
  shownImage.closest('.track-modal-cover-visual').replaceWith(next.visual);
  if (!decoded) loadTrackModalCoverImage(next.image, coverSrc, () => ownsModalCover(next.image));
}

function getAlbumDuplicateSources(album) {
  return Array.isArray(album?.duplicate_sources) ? album.duplicate_sources.filter((source) => source && Array.isArray(source.tracks)) : [];
}

function getTrackModalDuplicateSourceIndex(album, duplicateSources) {
  const albumKey = String(album?.key || '');
  const savedIndex = Number(state.modalDuplicateSourceIndices?.[albumKey]);
  if (Number.isInteger(savedIndex) && savedIndex >= 0 && savedIndex < duplicateSources.length) {
    return savedIndex;
  }
  // Opening Album Details shows the copy of the card it was opened from.
  const ownIndex = typeof albumOwnDuplicateSourceIndex === 'function'
    ? albumOwnDuplicateSourceIndex(album, duplicateSources) : -1;
  return ownIndex >= 0 ? ownIndex : 0;
}

function setTrackModalDuplicateSourceIndex(albumKey, sourceIndex) {
  const key = String(albumKey || '');
  if (!key) return;
  if (!state.modalDuplicateSourceIndices || typeof state.modalDuplicateSourceIndices !== 'object') {
    state.modalDuplicateSourceIndices = {};
  }
  state.modalDuplicateSourceIndices[key] = sourceIndex;
}

function getTrackModalAlbumRequestKey(album) {
  if (typeof getAlbumRequestKey === 'function') {
    return String(getAlbumRequestKey(album) || '').trim();
  }
  return String(album?.key || album?.album_ref || '').trim();
}

function getTrackModalAlbumIdentity(album) {
  if (typeof getAlbumIdentity === 'function') {
    return String(getAlbumIdentity(album) || '').trim();
  }
  return getTrackModalAlbumRequestKey(album);
}

function canConfirmMissingAlbumRemoval(album) {
  return Boolean(album?.allowed_actions?.['library.inventory.manage']);
}

function buildMissingAlbumRemovalConfirmation(album) {
  const albumName = String(album?.display_title || album?.name || 'this album').trim() || 'this album';
  return {
    title: 'Remove album?',
    message: `Remove “${albumName}” from Album Haven? Its local files are already missing. This removes the album and its Album Haven data. It does not delete files from disk.`,
    cancelLabel: 'Cancel',
    acceptLabel: 'Remove album',
    danger: true,
  };
}

const applyMissingAlbumRemovalToViewDefault = function applyMissingAlbumRemovalToViewDefault(albumKey, payload = {}) {
  const normalizedKey = String(albumKey || '').trim();
  if (!normalizedKey || !state?.view) return false;
  const groupFields = ['artist_groups', 'primary_artist_groups', 'family_artist_groups'];
  groupFields.forEach((field) => {
    const groups = Array.isArray(state.view[field]) ? state.view[field] : [];
    state.view[field] = groups.flatMap((group) => {
      const albums = Array.isArray(group?.albums) ? group.albums : [];
      const retainedAlbums = albums.filter((album) => {
        const matches = String(getTrackModalAlbumRequestKey(album) || album?.key || '').trim() === normalizedKey;
        return !matches;
      });
      return retainedAlbums.length ? [{ ...group, albums: retainedAlbums }] : [];
    });
  });

  // Mounted groups can be filtered or partial. The canonical view refresh owns
  // whole-library sidebar membership and counts.
  if (Number.isFinite(Number(payload.album_count))) {
    state.view.album_count = Number(payload.album_count);
  }
  if (Number.isFinite(Number(payload.artist_count))) {
    state.view.artist_count = Number(payload.artist_count);
  }
  if (state.gallery) {
    if (typeof rebuildAlbumIndex === 'function') rebuildAlbumIndex(state.view.artist_groups || []);
    else state.gallery.albumIndex?.delete?.(normalizedKey);
  }
  if (state.utility) {
    state.utility.problematicFiles = (Array.isArray(state.utility.problematicFiles)
      ? state.utility.problematicFiles
      : []).filter((album) => String(album?.key || '').trim() !== normalizedKey);
    if (String(state.utility.selectedProblematicKey || '').trim() === normalizedKey) {
      // Nothing stays selected; the list does not pick another album (clearProblematicSelection).
      state.utility.selectedProblematicKey = '';
      state.utility.problematicSelectionCleared = true;
    }
  }
  if (typeof renderView === 'function') renderView({ preserveScroll: true });
  return true;
};
if (typeof applyMissingAlbumRemovalToView !== 'function') {
  var applyMissingAlbumRemovalToView = applyMissingAlbumRemovalToViewDefault;
}

function getPendingMissingAlbumRefreshRequest() {
  return state.ui?.pendingViewRequest || (
    state.busy && state.ui?.activeViewRequestUrl
      ? { url: state.ui.activeViewRequestUrl, push: state.ui.activeViewRequestPush }
      : null
  );
}

// Re-render the gallery and, if its Album Details is still open, the album itself.
async function refreshMissingAlbumView(album, albumKey, pendingRefreshRequest) {
  if (typeof fetchAndRender === 'function' && typeof buildUrl === 'function') {
    const refreshOptions = { preserveScroll: true };
    if (pendingRefreshRequest) {
      Object.assign(refreshOptions, pendingRefreshRequest.options, {
        preserveScroll: pendingRefreshRequest.options?.preserveScroll ?? true,
        interruptCurrent: true,
        restartIfSameUrl: true,
      });
      if (typeof claimLocalViewStateNavigation === 'function') claimLocalViewStateNavigation();
    }
    await fetchAndRender(
      pendingRefreshRequest?.url || buildUrl(state.view),
      Boolean(pendingRefreshRequest?.push),
      refreshOptions,
    );
  }
  if (typeof loadProblematicFiles === 'function') await loadProblematicFiles(true);
  const modal = typeof getTrackModalElements === 'function' ? getTrackModalElements() : null;
  const currentAlbum = typeof getCurrentTrackModalAlbum === 'function' ? getCurrentTrackModalAlbum() : null;
  if (modal?.overlay && !modal.overlay.hidden
    && getTrackModalAlbumRequestKey(currentAlbum) === albumKey) {
    invalidateHydratedTrackModalAlbumDetails([currentAlbum]);
    const loadToken = invalidatePendingTrackModalLoad();
    const refreshedAlbum = await loadTrackModalAlbumDetails(albumKey);
    if (refreshedAlbum && !modal.overlay.hidden
      && loadToken === state.ui.pendingTrackModalLoadToken
      && getTrackModalAlbumRequestKey(getCurrentTrackModalAlbum()) === albumKey) {
      openTrackModal(refreshedAlbum, { coverLightboxGallery: state.ui.trackModalCoverLightboxGallery });
    }
  }
}

// Owner wording, 2026-11-22 (case 59).
const MISSING_ALBUM_RESCAN_MESSAGES = {
  restored: ['Album found and restored.', 'success'],
  moved: ['Album found in its new folder and restored.', 'success'],
  searching: ['Album is not found. Searching your library folders for it...', 'info'],
  deleted: [
    'Album must have been deleted or moved out of the library. Add it back to one of the library paths to see it in the app',
    'info',
  ],
  unreachable: ['Still missing: its drive or network share cannot be reached.', 'info'],
};
// The background search's result is asked for about every 1.5 s, for at most 30 s.
const MISSING_ALBUM_SEARCH_POLL_MS = 1500;
const MISSING_ALBUM_SEARCH_POLLS = 20;
// The last Re-scan's message, shown in that album's missing alert (or its found alert) until Album Details closes.
let missingAlbumRescanResult = null;
// Albums with a Re-scan running: one at a time per album, and its button renders disabled until it ends.
const missingAlbumRescansRunning = new Set();

function isMissingAlbumRescanRunning(albumKey) {
  return missingAlbumRescansRunning.has(albumKey);
}

function getMissingAlbumRescanResult(albumKey) {
  return missingAlbumRescanResult && missingAlbumRescanResult.albumKey === albumKey ? missingAlbumRescanResult : null;
}

function clearMissingAlbumRescanResult() {
  missingAlbumRescanResult = null;
}

async function rescanMissingAlbum(album, button) {
  if (!album || String(album?.inventory_status || '').trim().toLowerCase() !== 'missing') return false;
  const albumKey = getTrackModalAlbumRequestKey(album) || String(album?.key || '').trim();
  if (missingAlbumRescansRunning.has(albumKey)) return false;
  missingAlbumRescansRunning.add(albumKey);
  if (button) {
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
  }
  const url = `/api/library/albums/${encodeURIComponent(albumKey)}/rescan`;
  const request = async (method) => {
    const response = await fetch(url, { method, headers: { Accept: 'application/json' } });
    let payload = {};
    try {
      payload = await response.json();
    } catch (_error) {
      payload = {};
    }
    if (!response.ok) throw new Error((method === 'POST' && payload.error) || 'Unable to re-scan this album.');
    return payload;
  };
  // Each message stays in the album's alert (renders keep it); a toast carries it only when no alert shows it.
  const toastUnlessShown = ([message, tone], shown) => {
    if (!shown && typeof showToast === 'function') showToast(message, tone, 3600);
  };
  const report = ([message, tone]) => {
    missingAlbumRescanResult = { albumKey, message, tone };
    const alertMessage = button?.closest?.('.on-page-alert')?.querySelector('.on-page-alert__message');
    if (alertMessage) alertMessage.textContent = message;
    toastUnlessShown([message, tone], Boolean(alertMessage));
  };
  const reportAfterRefresh = async ([message, tone]) => {
    missingAlbumRescanResult = { albumKey, message, tone };
    // The refresh renders the album's alert again: its Re-scan is usable once more.
    missingAlbumRescansRunning.delete(albumKey);
    await refreshMissingAlbumView(album, albumKey, getPendingMissingAlbumRefreshRequest());
    toastUnlessShown([message, tone], typeof document !== 'undefined'
      && [...document.querySelectorAll('.missing-album-rescan-result')].some(node => node.checkVisibility?.() ?? true));
  };
  try {
    let payload = await request('POST');
    if (payload.status === 'searching') {
      report(MISSING_ALBUM_RESCAN_MESSAGES.searching);
      for (let poll = 0; payload.status === 'searching'; poll += 1) {
        // Still searching after 30 s: the button is freed with no further message.
        if (poll >= MISSING_ALBUM_SEARCH_POLLS) return false;
        await new Promise(resolve => scheduleBrowserTimeout(resolve, MISSING_ALBUM_SEARCH_POLL_MS));
        payload = await request('GET');
      }
    }
    await reportAfterRefresh(MISSING_ALBUM_RESCAN_MESSAGES[payload.status === 'missing' ? payload.reason : payload.status]
      || MISSING_ALBUM_RESCAN_MESSAGES.deleted);
    return payload.status !== 'missing';
  } catch (error) {
    report([error?.message || 'Unable to re-scan this album.', 'error']);
    return false;
  } finally {
    missingAlbumRescansRunning.delete(albumKey);
    // A render during the Re-scan drew its button disabled; that one is freed too.
    const rendered = typeof document !== 'undefined'
      ? [...(document.querySelectorAll?.('[data-rescan-missing-album="1"][aria-busy="true"]') || [])] : [];
    new Set([button, ...rendered]).forEach((control) => {
      if (!control?.isConnected) return;
      control.disabled = false;
      control.removeAttribute('aria-disabled');
      control.removeAttribute('aria-busy');
    });
  }
}

async function confirmMissingAlbumRemoval(album, options = {}) {
  if (!album || String(album?.inventory_status || '').trim().toLowerCase() !== 'missing') return false;
  if (!canConfirmMissingAlbumRemoval(album)) {
    if (typeof showToast === 'function') {
      showToast('Ask an owner or administrator to remove this album.', 'info', 3200);
    }
    return false;
  }
  const accepted = await showAppConfirmDialog(buildMissingAlbumRemovalConfirmation(album));
  if (!accepted) return false;
  const albumKey = getTrackModalAlbumRequestKey(album) || String(album?.key || '').trim();
  try {
    const response = await fetch(`/api/library/albums/${encodeURIComponent(albumKey)}/confirm-removal`, {
      method: 'POST',
      headers: { Accept: 'application/json' },
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch (_error) {
      payload = {};
    }
    const pendingRefreshRequest = getPendingMissingAlbumRefreshRequest();
    if (response.status === 409) {
      await refreshMissingAlbumView(album, albumKey, pendingRefreshRequest);
      const conflictMessage = String(
        payload.error || payload.detail || 'Album Haven found this album again.'
      ).trim() || 'Album Haven found this album again.';
      if (typeof showToast === 'function') showToast(conflictMessage, 'info', 3200);
      return false;
    }
    if (!response.ok) {
      throw new Error(payload.detail || payload.error || 'Unable to remove album from Album Haven.');
    }
    const refreshRequest = pendingRefreshRequest || {
      url: typeof buildUrl === 'function' ? buildUrl(state.view) : '', push: false,
    };
    if (typeof claimLocalViewStateNavigation === 'function') claimLocalViewStateNavigation();
    applyMissingAlbumRemovalToView(albumKey, payload);
    const modal = typeof getTrackModalElements === 'function' ? getTrackModalElements() : null;
    const currentAlbum = typeof getCurrentTrackModalAlbum === 'function' ? getCurrentTrackModalAlbum() : null;
    if (modal?.overlay && !modal.overlay.hidden
      && getTrackModalAlbumRequestKey(currentAlbum) === albumKey
      && typeof closeTrackModal === 'function') closeTrackModal();
    if (refreshRequest.url && typeof fetchAndRender === 'function') {
      await fetchAndRender(refreshRequest.url, Boolean(refreshRequest.push), {
        ...refreshRequest.options,
        preserveScroll: refreshRequest.options?.preserveScroll ?? true,
        interruptCurrent: true,
        restartIfSameUrl: true,
      });
    }
    if (typeof loadProblematicFiles === 'function') await loadProblematicFiles(true);
    if (typeof showToast === 'function') showToast('Album removed from Album Haven.', 'success', 3200);
    return true;
  } catch (error) {
    console.error('[AlbumHaven][Library] Missing album removal failed.', error);
    if (typeof showToast === 'function') {
      showToast(error?.message || 'Unable to remove album from Album Haven.', 'error', 3200);
    }
    return false;
  }
}

// The covers an artbox shows, in order: the album cover's selection (0) or the second artbox's own (1). The artbox
// chooses only whose covers are read; browsing and the stack are the same for both (owner 2026-12-11).
function getTrackModalArtboxCoverSlots(album, artbox = 0) {
  if (artbox) return typeof secondArtboxCoverSlots === 'function' ? secondArtboxCoverSlots(album) : [];
  return typeof resolveAlbumDetailsCoverSlots === 'function' ? resolveAlbumDetailsCoverSlots(album) : [];
}

function getTrackModalSelectedCoverIndex(album, artbox = 0) {
  const slots = getTrackModalArtboxCoverSlots(album, artbox);
  const albumKey = getTrackModalAlbumRequestKey(album);
  const browsing = state.ui?.trackModalSelectedCoverBrowser;
  if (!slots.length || !albumKey || browsing?.albumKey !== albumKey) return 0;
  // The album cover's browsed cover is `index`; another artbox's is its own entry in `artboxIndexes`.
  const index = Number(artbox ? browsing.artboxIndexes?.[artbox] : browsing.index);
  return Number.isInteger(index) && index >= 0 && index < slots.length ? index : 0;
}

function browseTrackModalSelectedCover(value, options = {}) {
  const album = typeof getCurrentTrackModalAlbum === 'function'
    ? getCurrentTrackModalAlbum() : state.modalReleases[state.modalReleaseIndex];
  const artbox = Number(options.artbox) || 0;
  const slots = getTrackModalArtboxCoverSlots(album, artbox);
  if (!album || slots.length < 2) return false;
  const current = getTrackModalSelectedCoverIndex(album, artbox);
  const requested = Number(value);
  if (!Number.isInteger(requested)) return false;
  const index = options.absolute === true
    ? requested
    : (current + requested + slots.length) % slots.length;
  if (index < 0 || index >= slots.length) return false;
  const albumKey = getTrackModalAlbumRequestKey(album);
  const browsing = state.ui.trackModalSelectedCoverBrowser;
  const kept = browsing?.albumKey === albumKey ? browsing : {};
  state.ui.trackModalSelectedCoverBrowser = artbox
    ? { ...kept, albumKey, artboxIndexes: { ...kept.artboxIndexes, [artbox]: index } }
    : { ...kept, albumKey, index };
  // An arrow shuffles in its own direction; a clicked rear cover takes the direction of its stack position.
  renderTrackModalRelease(album, {
    coverOnly: true,
    coverShuffle: options.absolute === true ? 'rear' : (requested < 0 ? -1 : 1),
    ...(artbox ? { coverArtbox: artbox } : {}),
  });
  return true;
}

// A selected local cover that a save downloaded keeps its provider's badge, unless the album page setting
// "Display provider badge for local covers" is off (owner 2026-11-17).
function buildAlbumDetailsLocalCoverSourceBadge(slot, context = {}) {
  if (slot?.kind !== 'local' || !slot.source || typeof buildTrackModalCoverSourceBadge !== 'function') return '';
  if (document.documentElement?.getAttribute?.('data-library-source-local-cover-badges') === 'false') return '';
  // The saved cover's provider album page (0351), else the badge falls back to a search link.
  return buildTrackModalCoverSourceBadge(slot.source, { ...context, albumUrl: slot.albumUrl });
}

const renderedTrackModalHeaderHtml = new WeakMap();

// The Album Details header in the chosen layout. The loading state renders it too, so the dialog takes
// that layout at once instead of after the details arrive (INT-040).
function buildTrackModalHeaderHtml(album, { missing = false } = {}) {
  return buildAlbumDetailsHeaderHtml({
    layout: String(document.documentElement?.getAttribute('data-album-details-layout') || 'classic_bar').trim().toLowerCase(),
    artist: albumDisplayArtist(album),
    artistCredit: albumDetailsArtistCredit(album),
    artistRomanized: albumDetailsRomanizedArtist(album),
    artistAlternatives: album.musicbrainz_release?.artist_alternative_names,
    album: album.display_title || album.display_name || album.name || 'Album',
    alternativeTitles: album.musicbrainz_release?.alternative_titles,
    year: albumShownYear(album),
    releaseType: albumDetailsReleaseType(album),
    genres: album.musicbrainz_genres,
    sourceMarkersHtml: buildAlbumCoverSourceMarkersHtml(album),
    // The edition is named by its tab (renderTrackModalTabs).
    tags: [missing ? 'Missing' : ''].filter(Boolean),
    poorArtQuality: album.poor_art_quality === true,
    actionsHtml: buildAlbumDetailsHeaderActionsHtml({ missing }),
  });
}

function trackModalArtboxCoverStack(cover, artbox) {
  return typeof albumDetailsArtboxCoverStack === 'function' ? albumDetailsArtboxCoverStack(cover, artbox) : null;
}

// After a step redrew one artbox's stack: its rear cards keep the pictures the stack showed, and it shuffles from its
// captured state (previous). The other artbox is not touched.
function settleTrackModalCoverShuffle(album, cover, artbox, previous, coverShuffle) {
  if (!previous) return;
  const stack = trackModalArtboxCoverStack(cover, artbox);
  if (typeof bindAlbumDetailsCoverStackPointer === 'function') bindAlbumDetailsCoverStackPointer(stack);
  if (typeof keepAlbumDetailsCoverStackPictures === 'function') keepAlbumDetailsCoverStackPictures(previous, stack);
  if (typeof animateAlbumDetailsCoverShuffle !== 'function') return;
  // A rear cover peeking from the bottom comes forward like Previous; from the top, like Next.
  const shownIndex = getTrackModalSelectedCoverIndex(album, artbox);
  const direction = coverShuffle === 'rear'
    ? (previous.poses[String(shownIndex)] === 'is-bottom' ? -1 : 1)
    : coverShuffle;
  animateAlbumDetailsCoverShuffle(previous, stack, direction);
}

function renderTrackModalRelease(album) {
  let els = getTrackModalElements();
  if (!els.overlay || !album) return;
  const coverOnly = arguments[1]?.coverOnly === true;
  const coverShuffle = arguments[1]?.coverShuffle;
  // The artbox whose stack shuffles; the other keeps its pictures as any redraw does.
  const coverArtbox = Number(arguments[1]?.coverArtbox) || 0;
  const previousCoverStack = coverShuffle && typeof captureAlbumDetailsCoverStack === 'function'
    ? captureAlbumDetailsCoverStack(trackModalArtboxCoverStack(els.cover, coverArtbox))
    : null;
  // Each artbox owns its stack: a step in the second redraws only the second, in its place, and the album cover keeps
  // its element and picture. Redrawing the whole column gave the album cover the second artbox's rear pictures, then
  // took them back, so it swapped, blanked and reloaded (owner 2026-12-11, Dragonland - Holy War).
  if (coverOnly && coverArtbox) {
    if (typeof renderAlbumAdditionalArtbox === 'function') renderAlbumAdditionalArtbox(els.cover, album, previousCoverStack);
    settleTrackModalCoverShuffle(album, els.cover, coverArtbox, previousCoverStack, coverShuffle);
    if (typeof preloadAlbumDetailsFullSizeArt === 'function') preloadAlbumDetailsFullSizeArt(els.cover, album);
    return;
  }
  // A step in the album cover redraws only the album cover's artbox, in its place: the second artbox, the alerts and
  // the links keep their elements.
  const albumCoverStepOnly = coverOnly && Boolean(previousCoverStack);
  const renderAlbumArtbox = typeof buildAlbumArtboxHtml === 'function'
    ? buildAlbumArtboxHtml
    : (config = {}) => String(config.coverHtml || '<div class="cover-placeholder">No cover art</div>');
  const selectedCoverSlots = typeof resolveAlbumDetailsCoverSlots === 'function'
    ? resolveAlbumDetailsCoverSlots(album) : [];
  const selectedCoverIndex = getTrackModalSelectedCoverIndex(album);
  const activeSelectedCover = selectedCoverSlots[selectedCoverIndex] || null;
  const resolvedAlbumKey = getTrackModalAlbumRequestKey(album) || getTrackModalAlbumIdentity(album) || String(album?.key || '');
  const albumKey = escapeHtml(resolvedAlbumKey);
  // The same album drawn again keeps each stack's rear cards' decoded pictures (keepAlbumDetailsRearPictures); the
  // album cover's shuffle keeps them through its own capture, and a second artbox left as it is needs neither.
  const sameAlbumShown = els.cover?.dataset?.coverAlbumKey === resolvedAlbumKey
    && typeof collectAlbumDetailsRearPictures === 'function';
  const previousRearPictures = [!previousCoverStack, !albumCoverStepOnly].map((redrawn, artbox) => (
    redrawn && sameAlbumShown ? collectAlbumDetailsRearPictures(trackModalArtboxCoverStack(els.cover, artbox)) : null
  ));
  // The second artbox's front keeps its picture too when the same album is drawn again (FTC-COVERS-073).
  const previousSecondArtboxPicture = !albumCoverStepOnly && sameAlbumShown
    && typeof collectAlbumAdditionalArtboxPicture === 'function'
    ? collectAlbumAdditionalArtboxPicture(els.cover) : null;
  const keptRearPicture = previousCoverStack && typeof albumDetailsShuffleKeptPicture === 'function'
    ? (rear) => albumDetailsShuffleKeptPicture(previousCoverStack, rear)
    : previousRearPictures[0] && typeof albumDetailsRedrawKeptPicture === 'function'
      ? (rear) => albumDetailsRedrawKeptPicture(previousRearPictures[0], rear)
      : null;
  const writeCoverMarkup = (html) => {
    const target = albumCoverStepOnly ? document.createElement('div') : els.cover;
    if (typeof writeAlbumDetailsCoverMarkup === 'function') writeAlbumDetailsCoverMarkup(target, html, keptRearPicture);
    else target.innerHTML = html;
    if (!albumCoverStepOnly) return;
    const shown = [...els.cover.children].filter((node) => node.matches('.track-modal-cover-source-beneath')
      || (node.matches('.track-modal-cover-shell') && !node.matches('.track-modal-additional-artbox')));
    if (shown.length) shown[0].before(...target.childNodes);
    else els.cover.prepend(...target.childNodes);
    shown.forEach((node) => node.remove());
  };
  const albumMissing = String(album?.inventory_status || '').trim().toLowerCase() === 'missing';
  const hasVersionTabs = Array.isArray(state.modalReleases) && state.modalReleases.length > 1;
  const candidateSnapshot = album?.cover_candidate_snapshot && typeof album.cover_candidate_snapshot === 'object'
    ? album.cover_candidate_snapshot
    : null;
  const hasUnseenAutomaticImprovement = Boolean(
    candidateSnapshot
    && String(candidateSnapshot.search_kind || '') === 'automatic'
    && candidateSnapshot.has_unseen_automatic_improvement
  );
  const coverLookupClass = hasUnseenAutomaticImprovement
    ? 'track-modal-cover-tool is-lookup has-unseen-automatic-improvement'
    : 'track-modal-cover-tool is-lookup';
  const coverLookupLabel = hasUnseenAutomaticImprovement
    ? 'Open cover art look up gallery; new automatic cover candidate available'
    : 'Open cover art look up gallery';
  const coverToolsHtml = `
    ${ButtonComponent.renderActionButton({
      icon: 'search',
      ariaLabel: coverLookupLabel,
      title: 'Cover Art Look Up',
      className: coverLookupClass,
      attributes: {
        'data-open-track-modal-cover-lookup': '1',
        'data-album-key': albumKey,
      },
    })}
    ${ButtonComponent.renderActionButton({
      icon: 'bolt',
      ariaLabel: 'Fetch cover art now',
      title: 'Fast Cover Fetch',
      className: 'track-modal-cover-tool is-fast-fetch',
      attributes: {
        'data-track-modal-fast-cover-fetch': '1',
        'data-album-key': albumKey,
      },
    })}
  `;
  // A selected cover from the stack keeps only its provider, so its badge links to the provider's search.
  const coverSourceContext = {
    artist: typeof albumDisplayArtist === 'function' ? albumDisplayArtist(album) : String(album?.album_artist || ''),
    album: album?.name || '',
  };
  const coverSourceBadge = activeSelectedCover
    ? buildAlbumDetailsLocalCoverSourceBadge(activeSelectedCover, coverSourceContext)
    : typeof buildTrackModalCoverSourceBadge === 'function'
      ? buildTrackModalCoverSourceBadge(album?.remote_cover_source || '', {
        ...coverSourceContext,
        albumUrl: album?.remote_cover_album_url,
        imageUrl: album?.remote_cover_url,
      })
      : '';
  // Spotify's mark never sits on the artwork: it goes centred beneath the cover (owner 2026-11-19).
  const coverSourceBadgeBeneath = Boolean(coverSourceBadge) && coverSourceBadgeSitsBeneathArt(
    activeSelectedCover ? activeSelectedCover.source : album?.remote_cover_source,
  );
  const coverSourceBeneathHtml = coverSourceBadgeBeneath
    ? `<div class="track-modal-cover-source-beneath">${coverSourceBadge}</div>` : '';
  let writtenHeaderHtml = '';
  if (!coverOnly && els.header) {
    const headerHtml = buildTrackModalHeaderHtml(album, { missing: albumMissing });
    // The summary render and the hydrated details usually build the same header;
    // rewriting it replaced Close and the header actions under the pointer
    // (a close click then waited ~500 ms for the new button). Other owners edit
    // the header in place (closing clears the title), so the live DOM must
    // still be exactly what this render wrote.
    const rendered = renderedTrackModalHeaderHtml.get(els.header);
    if (typeof restoreAlbumDetailsTitle === 'function') restoreAlbumDetailsTitle(els.header.querySelector?.('.album-details-header__primary'));
    if (rendered?.built !== headerHtml || !isHtmlAroundMetadataPillList(els.header, rendered.around)) {
      replaceHtmlKeepingOpenMetadataPillList(els.header, headerHtml, writeAlbumDetailsHeader);
      writtenHeaderHtml = headerHtml;
      els = getTrackModalElements();
    }
  }
  if (!coverOnly && els.folder) {
    els.folder.dataset.album = '';
    els.folder.dataset.albumKey = resolvedAlbumKey;
  }
  if (!coverOnly && els.editTags) {
    els.editTags.dataset.album = '';
    els.editTags.dataset.albumKey = resolvedAlbumKey;
  }
  // Recorded with the keys just set on its buttons, which are part of what this render wrote.
  if (writtenHeaderHtml) {
    renderedTrackModalHeaderHtml.set(els.header, {
      built: writtenHeaderHtml, around: htmlAroundMetadataPillList(els.header),
    });
  }
  if (!coverOnly && typeof watchAlbumDetailsTitle === 'function') watchAlbumDetailsTitle(els.header);
  if (!coverOnly && els.missingWarning) {
    const rescanResult = getMissingAlbumRescanResult(resolvedAlbumKey);
    let missingWarningHtml = '';
    if (albumMissing) {
      missingWarningHtml = buildMissingAlbumDetailsHtml({
        canRemove: canConfirmMissingAlbumRemoval(album),
        albumKey,
        reason: album.missing_reason,
        rescanMessage: rescanResult?.message,
        rescanRunning: isMissingAlbumRescanRunning(resolvedAlbumKey),
      });
    } else if (rescanResult?.tone === 'success') {
      missingWarningHtml = buildMissingAlbumRescanFoundHtml(rescanResult.message);
    }
    els.missingWarning.hidden = !missingWarningHtml;
    els.missingWarning.innerHTML = missingWarningHtml;
  }
  if (albumMissing) {
    els.cover.innerHTML = `
      <div class="track-modal-cover-shell">
        ${renderAlbumArtbox({ state: 'missing', label: `${album.name || 'Album'} artwork unavailable` })}
      </div>
    `;
  } else if (activeSelectedCover ? !activeSelectedCover.unavailable : albumHasDisplayCover(album)) {
    // Owner rule: Album Details shows the very preview the gallery already loaded. The primary cover is the
    // album's display cover (the gallery card's image); the others use the preview the gallery preloads and
    // the stack's rear cards show. A separate full-size URL left the cover black while it downloaded
    // (owner 2026-11-17). The lightbox still opens the full image.
    // A cover brought forward from the stack keeps the rear card's picture, already loaded and decoded: it is
    // never fetched again, which left one cover black while the others showed (owner 2026-11-18).
    const shuffledRearImage = typeof HTMLImageElement !== 'undefined'
      && previousCoverStack?.rearImages?.[String(selectedCoverIndex)] instanceof HTMLImageElement
      ? previousCoverStack.rearImages[String(selectedCoverIndex)]
      : null;
    if (shuffledRearImage) {
      shuffledRearImage.removeAttribute('loading');
      shuffledRearImage.setAttribute('data-cover-visual-state', 'ready');
    }
    const canInspectHtmlElements = typeof HTMLElement !== 'undefined' && typeof HTMLImageElement !== 'undefined';
    // The front cover's own picture: a rear card's comes first in the stack and is another cover.
    const existingCoverImage = canInspectHtmlElements && els.cover instanceof HTMLElement
      ? els.cover.querySelector('.track-modal-cover-visual img')
      : null;
    const coverImageIsDecoded = (image) => canInspectHtmlElements && image instanceof HTMLImageElement
      && image.getAttribute('data-cover-visual-state') === 'ready'
      && image.complete
      && image.naturalWidth > 0;
    const shownSelectionId = activeSelectedCover?.imageUrl && !(selectedCoverIndex === 0 && albumHasDisplayCover(album))
      ? String(activeSelectedCover.selectionId || '') : '';
    // The same selected cover drawn again keeps its decoded picture whatever address the album now names it by (a
    // save's Cover Look Up picture, then the loaded details' preview): loading the new address fetched the same cover
    // again in the middle of a shuffle (FTC-COVERS-067).
    const sameSelectionImage = !shuffledRearImage && shownSelectionId
      && els.cover.dataset?.coverAlbumKey === resolvedAlbumKey
      && coverImageIsDecoded(existingCoverImage)
      && existingCoverImage.getAttribute('data-album-details-cover-selection') === shownSelectionId
      ? existingCoverImage : null;
    const coverSrc = shuffledRearImage
      ? shuffledRearImage.getAttribute('src')
      : activeSelectedCover?.imageUrl && !(selectedCoverIndex === 0 && albumHasDisplayCover(album))
        ? albumDetailsCoverPreviewUrl(activeSelectedCover)
        : buildAlbumDisplayCoverUrl(album);
    // The address its full-size art is preloaded at (albumFullSizeArtUrl), so the viewer opens it at once.
    const lightboxSrc = (typeof albumFullSizeArtUrl === 'function' ? albumFullSizeArtUrl(album, activeSelectedCover) : '')
      || coverSrc;
    const existingProductionSrc = canInspectHtmlElements && existingCoverImage instanceof HTMLImageElement
      ? String(existingCoverImage.getAttribute('data-production-cover-src') || '').trim()
      : '';
    const reusableCoverImage = shuffledRearImage || sameSelectionImage || (canInspectHtmlElements && existingCoverImage instanceof HTMLImageElement
      && (
        existingProductionSrc === coverSrc
        // The preview loader records the absolute URL of the cover it loaded.
        || existingProductionSrc === new URL(coverSrc, window.location.href).href
        || existingCoverImage.getAttribute('src') === coverSrc
        || existingCoverImage.currentSrc === new URL(coverSrc, window.location.href).href
      )
      ? existingCoverImage
      : null);
    const existingCoverIsDecoded = coverImageIsDecoded(existingCoverImage);
    const retainedCoverImage = !reusableCoverImage
      && existingCoverIsDecoded
      && els.cover.dataset?.coverAlbumKey === resolvedAlbumKey
      ? existingCoverImage
      : null;
    const mountedCoverImage = reusableCoverImage || retainedCoverImage;
    const localCoverRefRaw = activeSelectedCover ? '' : String(album?.cover_ref || '').trim();
    const remoteCoverUrlRaw = activeSelectedCover
      ? '' : String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim();
    const localCoverRef = escapeHtml(localCoverRefRaw);
    const remoteCoverUrl = escapeHtml(remoteCoverUrlRaw);
    const lightboxGalleryAttribute = state.ui?.trackModalCoverLightboxGallery === false
      ? ''
      : ' data-lightbox-gallery="visible"';
    const frontCoverHtml = renderAlbumArtbox({
      state: 'ready',
      label: `Album cover for ${album.display_title || album.name}`,
      coverHtml: `<button class="track-modal-cover-button" type="button" data-open-lightbox="1" data-cover-src="${escapeHtml(lightboxSrc)}" data-cover-preview-src="${escapeHtml(coverSrc)}" data-cover-alt="${escapeHtml(`Album cover for ${album.display_title || album.name}`)}" data-album-key="${albumKey}" data-selected-cover-index="${selectedCoverIndex}"${lightboxGalleryAttribute}><span class="track-modal-cover-image-slot"></span></button>`,
      overlayHtml: coverToolsHtml,
    });
    const coverPresentationHtml = typeof buildAlbumDetailsCoverStackHtml === 'function'
      ? buildAlbumDetailsCoverStackHtml({
        frontHtml: frontCoverHtml,
        slots: selectedCoverSlots,
        activeIndex: selectedCoverIndex,
        albumName: album.name,
      })
      : frontCoverHtml;
    writeCoverMarkup(`
      <div class="track-modal-cover-shell">
      ${coverPresentationHtml}
      ${coverSourceBadgeBeneath ? '' : coverSourceBadge}
      </div>
      ${coverSourceBeneathHtml}
    `);
    const coverImageSlot = typeof els.cover?.querySelector === 'function'
      ? els.cover.querySelector('.track-modal-cover-image-slot')
      : null;
    if (canInspectHtmlElements && coverImageSlot instanceof HTMLElement) {
      const renderToken = {};
      trackModalCoverRenderTokens.set(els.cover, renderToken);
      if (els.cover.dataset) els.cover.dataset.coverAlbumKey = resolvedAlbumKey;
      const coverVisualHtml = buildTrackModalCoverVisualHtml({
        albumName: String(album?.name || ''),
        localCoverRef: localCoverRefRaw,
        remoteCoverUrl: remoteCoverUrlRaw,
      });
      let modalCoverImage = null;
      let mountedPictureShown = false;
      if (mountedCoverImage instanceof HTMLImageElement) {
        const visual = document.createElement('span');
        visual.classList.add('track-modal-cover-visual');
        if (!coverImageIsDecoded(mountedCoverImage)) {
          visual.classList.add('is-loading');
          const placeholder = document.createElement('span');
          placeholder.classList.add('cover-placeholder');
          placeholder.setAttribute('aria-hidden', 'true');
          visual.appendChild(placeholder);
          // The loading shell's card image carries no load handler; without these the cover stayed hidden behind
          // the placeholder once its bytes arrived (owner 2026-11-18, 2026-11-21).
          mountedCoverImage.setAttribute('onload', 'handleTrackModalCoverImageLoad(this)');
          mountedCoverImage.setAttribute('onerror', 'handleAlbumDisplayCoverImageError(this)');
        }
        // A retained cover keeps describing itself until its replacement takes its place.
        if (mountedCoverImage === reusableCoverImage) {
          if (localCoverRefRaw) mountedCoverImage.setAttribute('data-cover-ref', localCoverRefRaw);
          else mountedCoverImage.removeAttribute('data-cover-ref');
          if (remoteCoverUrlRaw) mountedCoverImage.setAttribute('data-remote-cover-url', remoteCoverUrlRaw);
          else mountedCoverImage.removeAttribute('data-remote-cover-url');
          mountedCoverImage.setAttribute('alt', `Album cover for ${String(album?.display_title || album?.name || '')}`);
        }
        visual.appendChild(mountedCoverImage);
        coverImageSlot.replaceWith(visual);
        modalCoverImage = mountedCoverImage;
        // The loading view's picture, decoded before the details came, still takes the sharp tier here.
        if (mountedCoverImage.getAttribute('data-loading-view-cover') === '1') {
          mountedCoverImage.removeAttribute('data-loading-view-cover');
          if (coverImageIsDecoded(mountedCoverImage)) handleTrackModalCoverImageLoad(mountedCoverImage);
        }
      } else {
        coverImageSlot.outerHTML = coverVisualHtml;
        modalCoverImage = els.cover.querySelector('.track-modal-cover-visual img');
        // A picture already decoded on the page (the card just saved in Cover Look Up) or held by the preview cache
        // (the gallery card's, on a reopen) shows with the artbox, never after an empty loading card (owner
        // 2026-12-09, FTC-ALBUM-DETAILS-045). The image still names the cover's real address; the picture on hand is
        // never loaded again, and the image's own load and error handlers finish it.
        const decodedSrc = modalCoverImage instanceof HTMLImageElement ? decodedCoverDisplaySrc(coverSrc) : '';
        if (decodedSrc) {
          modalCoverImage.setAttribute('data-production-cover-src', coverSrc);
          if (decodedSrc !== coverSrc) galleryCoverPreviewCache.retainImageObjectUrl(modalCoverImage, decodedSrc);
          modalCoverImage.setAttribute('src', decodedSrc);
          if (modalCoverImage.complete && modalCoverImage.naturalWidth > 0) handleTrackModalCoverImageLoad(modalCoverImage);
          mountedPictureShown = true;
        }
      }
      if (
        !reusableCoverImage
        && !mountedPictureShown
        && modalCoverImage instanceof HTMLImageElement
        && typeof loadGalleryCoverPreviewImage === 'function'
      ) {
        const ownsModalCover = (imageElement) => {
          if (els.overlay.hidden || !imageElement.isConnected) return false;
          if (els.cover.querySelector('.track-modal-cover-visual img') !== imageElement) return false;
          const currentAlbum = state.modalReleases[state.modalReleaseIndex] || null;
          return getTrackModalAlbumRequestKey(currentAlbum) === resolvedAlbumKey;
        };
        if (retainedCoverImage) {
          // A later render supersedes a swap; a visible load survives same-cover re-renders.
          const ownsSwap = () => ownsModalCover(retainedCoverImage)
            && trackModalCoverRenderTokens.get(els.cover) === renderToken;
          void replaceTrackModalCoverWhenDecoded(retainedCoverImage, coverSrc, coverVisualHtml, ownsSwap, ownsModalCover);
        } else {
          loadTrackModalCoverImage(modalCoverImage, coverSrc, () => ownsModalCover(modalCoverImage));
        }
      }
      // The selected cover the front shows, so drawing it again keeps its picture (sameSelectionImage).
      if (modalCoverImage instanceof HTMLImageElement) {
        if (shownSelectionId) modalCoverImage.setAttribute('data-album-details-cover-selection', shownSelectionId);
        else modalCoverImage.removeAttribute('data-album-details-cover-selection');
      }
      if (typeof applyCoverSourceBadgeTone === 'function') applyCoverSourceBadgeTone(els.cover);
    }
  } else {
    const emptyCoverHtml = renderAlbumArtbox({
      state: activeSelectedCover ? 'missing' : 'empty',
      label: activeSelectedCover
        ? `Selected cover ${selectedCoverIndex + 1} for ${album.display_title || album.name || 'Album'} is unavailable`
        : `${album.display_title || album.name || 'Album'} has no cover art`,
      overlayHtml: coverToolsHtml,
    });
    const coverPresentationHtml = typeof buildAlbumDetailsCoverStackHtml === 'function'
      ? buildAlbumDetailsCoverStackHtml({
        frontHtml: emptyCoverHtml,
        slots: selectedCoverSlots,
        activeIndex: selectedCoverIndex,
        albumName: album.name,
      })
      : emptyCoverHtml;
    writeCoverMarkup(`
      <div class="track-modal-cover-shell">
      ${coverPresentationHtml}
      </div>
    `);
  }
  if (!albumCoverStepOnly && !albumMissing && typeof renderAlbumAdditionalArtbox === 'function') {
    renderAlbumAdditionalArtbox(els.cover, album, null, previousSecondArtboxPicture);
  }
  // The art quality alert sits in the album cover's artbox on a desktop, so it is drawn with it.
  if (typeof renderAlbumArtQualityAlert === 'function') renderAlbumArtQualityAlert(els.cover, albumMissing ? null : album);
  const serviceLinksHtml = albumCoverStepOnly || albumMissing || typeof buildAlbumServiceLinksHtml !== 'function'
    ? '' : buildAlbumServiceLinksHtml(album.external_links);
  if (serviceLinksHtml) els.cover.insertAdjacentHTML('beforeend', serviceLinksHtml);
  previousRearPictures.forEach((pictures, artbox) => {
    const stack = trackModalArtboxCoverStack(els.cover, artbox);
    if (typeof bindAlbumDetailsCoverStackPointer === 'function') bindAlbumDetailsCoverStackPointer(stack);
    if (pictures && typeof keepAlbumDetailsRearPictures === 'function') keepAlbumDetailsRearPictures(pictures, stack);
  });
  settleTrackModalCoverShuffle(album, els.cover, 0, previousCoverStack, coverShuffle);
  if (typeof rememberDrawnAlbumDetailsCovers === 'function') rememberDrawnAlbumDetailsCovers(els.cover, album);
  // After the stacks keep their pictures: the preload waits for the previews the artboxes show.
  if (typeof preloadAlbumDetailsFullSizeArt === 'function') {
    preloadAlbumDetailsFullSizeArt(els.cover, albumMissing ? null : album);
  }
  if (coverOnly) return;
  // Moving to another album keeps Album Details open, so the tab title is renamed here too.
  if (typeof syncAlbumHavenDocumentTitle === 'function') syncAlbumHavenDocumentTitle();
  const duplicateSources = albumMissing ? [] : getAlbumDuplicateSources(album);
  const duplicateSourceIndex = getTrackModalDuplicateSourceIndex(album, duplicateSources);
  const activeDuplicateSource = duplicateSources[duplicateSourceIndex] || null;
  const tracks = Array.isArray(activeDuplicateSource?.tracks)
    ? activeDuplicateSource.tracks
    : (Array.isArray(album.tracks) ? album.tracks : []);
  const grouped = groupAlbumTracks(tracks, album);
  const bonusGroups = grouped.groups.filter((group) => group.isBonus);
  const mainGroups = grouped.groups.filter((group) => !group.isBonus);
  const mainSeconds = mainGroups.reduce((sum, group) => sum + group.tracks.reduce((inner, track) => inner + (Number(track.duration_seconds) || 0), 0), 0);
  const bonusSeconds = bonusGroups.reduce((sum, group) => sum + group.tracks.reduce((inner, track) => inner + (Number(track.duration_seconds) || 0), 0), 0);
  const totalLength = activeDuplicateSource?.total_duration_display || album.total_duration_display || formatAlbumDuration(album.total_duration_seconds);
  const mainLength = mainSeconds > 0 ? (formatTrackDuration(mainSeconds) || formatAlbumDuration(mainSeconds)) : '';
  const bonusLength = bonusSeconds > 0 ? (formatTrackDuration(bonusSeconds) || formatAlbumDuration(bonusSeconds)) : '';
  if (els.duplicateWarning && els.duplicateTabs) {
    if (duplicateSources.length > 1) {
      const capabilities = typeof window === 'undefined' ? null : window.AlbumHavenCapabilities;
      els.duplicateWarning.hidden = false;
      // Each copy's folder opens from its own tab (owner, 2026-12-07); the alert only names the problem.
      els.duplicateWarning.innerHTML = buildDuplicateCopyAlertsHtml(duplicateSources);
      els.duplicateTabs.hidden = false;
      els.duplicateTabs.innerHTML = buildDuplicateCopyTabsHtml(duplicateSources, {
        activeIndex: duplicateSourceIndex,
        albumKey: resolvedAlbumKey,
        canOpenFolders: !capabilities || capabilities.allows('library.files.open_location'),
      });
    } else {
      els.duplicateWarning.hidden = true;
      els.duplicateWarning.innerHTML = '';
      els.duplicateTabs.hidden = true;
      els.duplicateTabs.innerHTML = '';
    }
  }
  if (typeof syncMobileAlbumComposition === 'function') syncMobileAlbumComposition(album);
  // Duplicate copies show as the alert and copy tabs only; their review table lives in Problematic Files.
  els.list.innerHTML = albumMissing ? '' : buildTrackListHtml(tracks, album, totalLength);
  if (typeof syncAlbumTrackCreditMotion === 'function') syncAlbumTrackCreditMotion(els.list);
  if (!albumMissing && typeof requestSearchHighlights === 'function') {
    refreshAlbumTrackSearchHighlights(els.list, tracks, album);
  }
  if (els.footer) {
    els.footer.textContent = '';
    els.footer.hidden = true;
  }
  renderTrackModalTabs(els);
  refreshTrackModalPlaybackState();
  if (typeof attachSharedPlayer === 'function') attachSharedPlayer();
}


function formatDiscDisplayLabel(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  const cleaned = raw.replace(/\s+/g, ' ').trim();
  if (/\b(?:disc|cd)\b/i.test(cleaned)) {
    return cleaned;
  }
  return `${cleaned} Disc`;
}

function fallbackTrackSecondaryArtist(track, album) {
  const artist = String(track?.artist || '').trim();
  const albumArtist = String(track?.album_artist || album?.album_artist || '').trim();
  return artist && albumArtist && artist.toLocaleLowerCase() !== albumArtist.toLocaleLowerCase() ? artist : '';
}

function getTrackDiscLabel(track) {
  const raw = String((track && track.disc_number_raw) || '').trim();
  if (raw) {
    const firstPart = raw.split('/')[0].trim();
    if (firstPart) {
      if (/^\d+$/.test(firstPart)) {
        return `CD${firstPart}`;
      }
      return formatDiscDisplayLabel(firstPart);
    }
  }
  const numeric = Number(track && track.disc_number);
  if (Number.isFinite(numeric) && numeric > 0) {
    return `CD${numeric}`;
  }
  return '';
}

// Matches album_disc_key() in album_ratings_postgres.py, the identity of
// app-owned disc ratings.
function getTrackDiscRatingKey(track) {
  const raw = String((track && track.disc_number_raw) || '').split('/')[0].trim().replace(/\s+/g, ' ').toLowerCase();
  if (/^\d+$/.test(raw)) return String(Number(raw));
  if (raw) return raw;
  const numeric = Number(track && track.disc_number);
  return Number.isInteger(numeric) && numeric >= 1 ? String(numeric) : '';
}

function isBonusDiscTrack(track) {
  const rawDisc = [track?.disc_number_raw, track?.disc_subtitle]
    .map((value) => String(value || '').trim())
    .filter(Boolean)
    .join(' ');
  if (!rawDisc) return false;
  return /\b(bonus|extra|extras|instrumental|instrumentals|demo|demos|outtake|outtakes|rarity|rarities|interview|alternate version|alternate take)\b/i.test(rawDisc);
}


function groupAlbumTracks(tracks, album = null) {
  const safeTracks = orderAlbumTracks(tracks);
  // The matched MusicBrainz release decides where the main album ends; without it the
  // disc labels and tags are the local guess.
  const lastMainDisc = Number(album?.musicbrainz_release?.last_main_disc_number) || 0;

  const explicitDiscs = Array.from(new Set(
    safeTracks
      .map((track) => Number(track.disc_number))
      .filter((disc) => Number.isInteger(disc) && disc > 0)
  )).sort((a, b) => a - b);

  const explicitLabels = Array.from(new Set(
    safeTracks
      .map((track) => getTrackDiscLabel(track))
      .filter(Boolean)
  ));

  const hasExplicitCd1 = explicitDiscs.includes(1);
  const hasLaterExplicitDiscs = explicitDiscs.some((disc) => disc > 1);
  const inferredCd1FromMissingTags = hasLaterExplicitDiscs && !hasExplicitCd1;
  // One CD in one folder, some tracks missing the disc tag, is still one CD. Copies in
  // other folders (a duplicate or another edition) are never pooled into it.
  const soleDisc = explicitDiscs.length === 1
    && explicitLabels.length === 1
    && explicitLabels[0] === `CD${explicitDiscs[0]}`
    && new Set(safeTracks.map(getAlbumTrackPhysicalFolder)).size === 1
    ? explicitDiscs[0]
    : null;

  const groups = new Map();

  safeTracks.forEach((track) => {
    const numericDisc = Number(track.disc_number);
    let discLabel = getTrackDiscLabel(track);
    let effectiveDisc = Number.isInteger(numericDisc) && numericDisc > 0 ? numericDisc : null;

    if (!discLabel && inferredCd1FromMissingTags) {
      discLabel = 'CD1';
      effectiveDisc = 1;
    } else if (!discLabel && soleDisc != null) {
      discLabel = `CD${soleDisc}`;
      effectiveDisc = soleDisc;
    }

    const key = discLabel || (effectiveDisc ? `CD${effectiveDisc}` : 'single');
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        discNumber: effectiveDisc,
        discLabel: key === 'single' ? '' : key,
        discSubtitle: '',
        isBonus: false,
        tracks: [],
      });
    }
    const group = groups.get(key);
    group.discSubtitle ||= String(track?.disc_subtitle || '').trim();
    group.isBonus = group.isBonus || isBonusDiscTrack(track);
    group.tracks.push(track);
  });

  const orderedKeys = Array.from(groups.keys()).sort((a, b) => {
    const ga = groups.get(a);
    const gb = groups.get(b);
    if (a === 'single') return -1;
    if (b === 'single') return 1;
    if (ga.discNumber != null && gb.discNumber != null && ga.discNumber !== gb.discNumber) {
      return ga.discNumber - gb.discNumber;
    }
    if (ga.discNumber != null && gb.discNumber == null) return -1;
    if (ga.discNumber == null && gb.discNumber != null) return 1;
    return String(ga.discLabel || '').localeCompare(String(gb.discLabel || ''), undefined, { sensitivity: 'base' });
  });

  // Tracks inferred onto a disc sorted apart from it; within a disc, track order rules.
  const withoutDisc = (track) => ({ ...track, disc_number: null });
  groups.forEach((group) => group.tracks.sort((left, right) => (
    compareAlbumTracks(withoutDisc(left), withoutDisc(right))
  )));
  const multiDisc = orderedKeys.length > 1;

  return {
    multiDisc,
    inferredCd1FromMissingTags,
    groups: orderedKeys.map((key) => ({
      discNumber: groups.get(key).discNumber,
      discLabel: groups.get(key).discLabel,
      discSubtitle: groups.get(key).discSubtitle,
      isBonus: lastMainDisc
        ? (groups.get(key).discNumber || 1) > lastMainDisc
        : Boolean(groups.get(key).isBonus),
      tracks: groups.get(key).tracks,
    })),
  };
}


// Album Details tracks are not in a search response: during a search, ask the server which of their titles it
// matched, then mark them in the table on screen. Rows are updated in place, never redrawn, so a play
// click that lands while the answer arrives still reaches its button.
function refreshAlbumTrackSearchHighlights(list, tracks, album) {
  const query = activeSearchHighlightQuery();
  const render = {};
  list.albumTrackSearchHighlightRender = render;
  if (!query) return;
  const rows = Array.isArray(album?.track_rows) ? album.track_rows : [];
  // Every text a row can show: the tag title and credit line, and a correction shown in their place.
  const texts = [...(tracks || []), ...rows].flatMap((track) => [
    track?.title, track?.secondary_artist, track?.display_title, track?.display_artist]);
  void requestSearchHighlights(texts).then((answered) => {
    if (!answered || list.albumTrackSearchHighlightRender !== render || activeSearchHighlightQuery() !== query) return;
    list.querySelectorAll('.album-track-table__row').forEach((row) => {
      const title = row.querySelector('.album-track-table__title');
      const titleText = albumTrackTitleText(title);
      if (!titleText) return;
      // Album Details marks the matching track, not the letters in its title (owner 2026-11-21).
      const shownArtist = title.querySelector('.album-track-table__secondary')?.textContent;
      if (!searchMatchesTrackRow(titleText.textContent, shownArtist)) return;
      row.classList.add('album-track-table__row--search-match');
      row.dataset.trackSearchMatch = 'true';
    });
  }).catch(() => {});
}

// Song sets the album's matched release lacks, as the server marks their rows: a set on another edition
// (edition_disc) is that edition's disc, placed in disc order and never naming the edition; a set that is another
// release (release_set) follows the album's songs under that release's heading, one heading per release; a set
// found nowhere (local_extra) closes the last disc under "LOCAL EXTRAS". All leave the disc their tags name, except
// a song found nowhere that sits before its disc's last song of the release: it keeps its place (inOrderLocalOnly).
// The sets after the album's songs are numbered on from that disc's last number (continuedNumber), their tags kept.
// The bonus songs of a joined album (joined_bonus) stand in their edition's order (joined_position), whatever
// numbers their own files carry: on a bonus disc they are numbered by it.
function placeLeftoverSets(groups, trackRowByPath, inOrder) {
  const rowOf = (track) => trackRowByPath.get(String(track?.path || track?.cue_segment_ref || ''));
  const isLocalExtra = (track) => !inOrder.has(track) && Boolean(rowOf(track)?.local_extra || rowOf(track)?.release_set);
  const editionDisc = (track) => Number(rowOf(track)?.edition_disc?.number) || 0;
  const moved = (track) => isLocalExtra(track) || editionDisc(track) > 0;
  const joinedPosition = (track) => Number(rowOf(track)?.joined_position) || 0;
  const tracks = groups.flatMap((group) => group.tracks);
  if (!tracks.some(moved)) return groups;
  let placed = groups.map((group) => ({ ...group, tracks: group.tracks.filter((track) => !moved(track)) }))
    .filter((group) => group.tracks.length);
  const editionDiscs = new Map();
  tracks.filter((track) => !isLocalExtra(track) && editionDisc(track)).forEach((track) => {
    const number = editionDisc(track);
    if (!editionDiscs.has(number)) {
      editionDiscs.set(number, { discNumber: number, discLabel: `CD${number}`, isBonus: true, tracks: [],
        discSubtitle: String(rowOf(track).edition_disc.title || '').trim() });
    }
    editionDiscs.get(number).tracks.push(track);
  });
  editionDiscs.forEach((disc) => {
    disc.isJoinedBonus = disc.tracks.every((track) => Boolean(rowOf(track).joined_bonus));
    if (!disc.tracks.every(joinedPosition)) return;
    disc.tracks = disc.tracks.sort((left, right) => joinedPosition(left) - joinedPosition(right))
      .map((track) => ({ ...track, continuedNumber: joinedPosition(track) }));
  });
  [...editionDiscs.values()].sort((left, right) => left.discNumber - right.discNumber).forEach((disc) => {
    const at = placed.findIndex((group) => (group.discNumber || 0) > disc.discNumber);
    placed = at < 0 ? [...placed, disc] : [...placed.slice(0, at), disc, ...placed.slice(at)];
  });
  // Before a joined bonus disc shown as CD 2, the album's songs without a disc number are CD 1.
  const [first] = placed;
  if (first && !first.discLabel && !first.discNumber && !placed.some((group) => group.discNumber === 1)
    && placed.some((group) => group.isJoinedBonus && group.discNumber === 2)) {
    placed = [{ ...first, discLabel: 'CD1' }, ...placed.slice(1)];
  }
  // Release sets first, each release's songs together in its first song's place; LOCAL EXTRAS last.
  const headingRank = new Map();
  const extras = tracks.filter(isLocalExtra).map((track, index) => {
    const row = rowOf(track);
    const heading = row.local_extra ? '' : String(row.section || '');
    if (!headingRank.has(heading)) headingRank.set(heading, row.local_extra ? Infinity : index);
    return { track, rank: headingRank.get(heading), index };
  }).sort((left, right) => left.rank - right.rank || joinedPosition(left.track) - joinedPosition(right.track)
    || left.index - right.index).map((item) => item.track);
  if (!extras.length) return placed;
  const last = placed.length ? placed[placed.length - 1] : { ...groups[0], tracks: [] };
  const from = Math.max(0, ...last.tracks.map((track, index) => Number(getAlbumTrackDisplayNumber(track, index)) || 0));
  const numbered = extras.map((track, index) => ({ ...track, continuedNumber: from + index + 1 }));
  return [...placed.slice(0, -1), { ...last, tracks: [...last.tracks, ...numbered] }];
}

// The tracks found nowhere (local_extra) that come before their disc's last song of the matched release, at a track
// number no other file of the disc has (a place of the album's own numbering, not another folder's songs beside it):
// shown in their place, labelled "Local only", not under LOCAL EXTRAS.
function inOrderLocalOnly(groups, trackRowByPath) {
  const rowOf = (track) => trackRowByPath.get(String(track?.path || track?.cue_segment_ref || ''));
  const apart = (track) => Boolean(rowOf(track)?.local_extra || rowOf(track)?.release_set || rowOf(track)?.edition_disc);
  return new Set(groups.flatMap((group) => {
    const last = group.tracks.findLastIndex((track) => !apart(track));
    const number = (track) => Number(track.track_number) || 0;
    const files = new Map();
    group.tracks.forEach((track) => files.set(number(track), (files.get(number(track)) || 0) + 1));
    return group.tracks.filter((track, index) => index < last && rowOf(track)?.local_extra && number(track) > 0
      && files.get(number(track)) === 1);
  }));
}

// A broken file proposed for deletion (display_local_only, from the Edits Queue's waiting row) closes the album under
// "LOCAL ONLY" until it is removed; the album's other songs are headed with its name, unless they have a heading.
const LOCAL_ONLY_SECTION = 'LOCAL ONLY';
function placeLocalOnly(groups) {
  const localOnly = groups.flatMap((group) => group.tracks.filter((track) => track.display_local_only));
  if (!localOnly.length) return groups;
  const placed = groups.map((group) => ({ ...group, tracks: group.tracks.filter((track) => !track.display_local_only) }))
    .filter((group) => group.tracks.length);
  if (!placed.length) return [{ ...groups[0], tracks: localOnly }];
  const last = placed[placed.length - 1];
  return [...placed.slice(0, -1), { ...last, tracks: [...last.tracks, ...localOnly] }];
}

// The matched release's CD names, as the server marks each row (release_disc, disc_name): a CD's
// name, never a sub-section. A disc whose songs sit on one release CD takes that CD's name
// (a tag's own disc subtitle wins); one folder holding several release CDs is shown as those CDs.
function nameReleaseDiscs(groups, trackRowByPath) {
  const rowOf = (track) => trackRowByPath.get(String(track?.path || track?.cue_segment_ref || ''));
  const releaseDisc = (track) => Number(rowOf(track)?.release_disc) || 0;
  const discName = (track) => String(rowOf(track)?.disc_name || '').trim();
  // A song set placed apart (placeLeftoverSets) has no release CD and never decides one.
  const placedApart = (track) => Boolean(rowOf(track)?.local_extra || rowOf(track)?.release_set || rowOf(track)?.edition_disc);
  return groups.flatMap((found) => {
    const own = found.tracks.filter((track) => !placedApart(track));
    // A disc is named by its own songs' tags, not by those of a disc placed apart from it.
    const group = own.length && own.length < found.tracks.length ? { ...found,
      discSubtitle: own.map((track) => String(track.disc_subtitle || '').trim()).find(Boolean) || '' } : found;
    const discs = [...new Set(own.map(releaseDisc))].sort((left, right) => left - right);
    if (!own.length || discs.includes(0) || (discs.length > 1 && groups.length > 1)) return [group];
    if (discs.length === 1) return [{ ...group, discSubtitle: group.discSubtitle || discName(own[0]) }];
    const apart = group.tracks.filter(placedApart);
    return discs.map((number, index) => {
      const tracks = own.filter((track) => releaseDisc(track) === number);
      return { ...group, tracks: index ? tracks : [...tracks, ...apart], discNumber: number, discLabel: `CD${number}`,
        discSubtitle: discName(tracks[0]) };
    });
  });
}

// A track at the place a MusicBrainz correction shows it (the matched edition's order, a renumbered extra), as
// the server sends it beside the unchanged tags; the tags change when the Edits Queue writes them.
function shownAlbumTrackPlace(track) {
  const number = getPositiveAlbumTrackSortNumber(track?.display_track_number);
  const disc = getPositiveAlbumTrackSortNumber(track?.display_disc_number);
  if (number === null && disc === null) return track;
  return { ...track, ...(number === null ? {} : { track_number: number }), ...(disc === null ? {} : { disc_number: disc }) };
}

// Another copy of the album lists its own files, which the album's rows do not name. Each such file takes the row
// of the album's own song at its place with its title (the same song in another file), so a copy shows what the
// album shows for it: a cover's original band, guests, a corrected title. One pass over the album's songs and one
// over the copy's; a file whose song the album lacks stays without a row. Returns the corrected title of each such
// file, by its path: that one the album's song carries itself, not its row. The album's own files are listed again
// in their copy's tab, from the copy's list, which carries no corrected title: each takes its own by its path.
function addCopyTrackRows(trackRowByPath, tracks, album) {
  const pathOf = (track) => String(track?.path || track?.cue_segment_ref || track?.cueSegmentRef || '');
  const correctedTitles = new Map();
  for (const own of Array.isArray(album?.tracks) ? album.tracks : []) {
    if (own?.display_title && pathOf(own)) correctedTitles.set(pathOf(own), own.display_title);
  }
  if (!trackRowByPath.size || tracks.every((track) => trackRowByPath.has(pathOf(track)))) return correctedTitles;
  const songOf = (track) => [getPositiveAlbumTrackSortNumber(track?.disc_number) || 1,
    getPositiveAlbumTrackSortNumber(track?.track_number) || 0, String(track?.title || '').trim().toLocaleLowerCase()].join('\u0000');
  const rowBySong = new Map();
  for (const own of Array.isArray(album?.tracks) ? album.tracks : []) {
    const row = trackRowByPath.get(pathOf(own));
    if (row && !rowBySong.has(songOf(own))) rowBySong.set(songOf(own), [row, own.display_title]);
  }
  for (const track of tracks) {
    const path = pathOf(track);
    const [row, correctedTitle] = (path && !trackRowByPath.has(path) && rowBySong.get(songOf(track))) || [];
    if (row) trackRowByPath.set(path, row);
    if (row && correctedTitle) correctedTitles.set(path, correctedTitle);
  }
  return correctedTitles;
}

function buildTrackListHtml(tracks, album = null, totalLength = null) {
  const grouped = groupAlbumTracks((Array.isArray(tracks) ? tracks : []).map(shownAlbumTrackPlace), album);
  const playback = getPlayerPlaybackSnapshot();
  const currentTrackPath = String(state.player.current?.path || '');
  const trackRows = Array.isArray(album?.track_rows) ? album.track_rows : [];
  const trackRowByPath = new Map(
    trackRows
      .map((row) => {
        const rowPath = String(row?.path || row?.track_ref || '').trim();
        return rowPath ? [rowPath, row] : null;
      })
      .filter(Boolean)
  );
  const copyCorrectedTitles = addCopyTrackRows(trackRowByPath, Array.isArray(tracks) ? tracks : [], album);

  const query = String(state.view?.query || '').trim().toLocaleLowerCase();
  const albumPreference = album?.album_preference || {};
  // The literal search's own matcher marks rows; without it, the typed query matches title or shown artist.
  const rowMatchesSearch = typeof searchMatchesTrackRow === 'function'
    ? searchMatchesTrackRow
    : (title, artist) => matchesAlbumTrackSearch(query, title, artist);
  const discRatingByKey = new Map(
    (Array.isArray(albumPreference.disc_ratings) ? albumPreference.disc_ratings : [])
      .map((discRating) => [discRating?.disc_key, discRating?.rating])
  );
  const localOnly = inOrderLocalOnly(grouped.groups, trackRowByPath);
  const discGroups = placeLocalOnly(
    placeLeftoverSets(nameReleaseDiscs(grouped.groups, trackRowByPath), trackRowByPath, localOnly));
  const albumSection = discGroups.some((group) => group.tracks.some((track) => track.display_local_only))
    ? String(album?.display_title || album?.name || '').trim() : '';
  const componentGroups = discGroups.map((group) => {
    let discLabel = String(group.discLabel || '').trim();
    if (!discLabel && Number.isInteger(group.discNumber) && group.discNumber > 0) {
      discLabel = `CD ${group.discNumber}`;
    }
    discLabel = discLabel.replace(/^CD\s*(\d+)$/i, 'CD $1');
    if (group.discSubtitle) {
      discLabel = [discLabel, group.discSubtitle].filter(Boolean).join(' • ');
    } else if (group.isBonus) {
      discLabel = discLabel && !/^CD\s*\d+$/i.test(discLabel) ? discLabel : 'Bonus CD';
    }
    // Search also matches CD names, so every track on a matching disc is a search match.
    const discMatchesSearch = matchesAlbumTrackSearch(query, group.discSubtitle, '');
    const componentTracks = group.tracks.map((track, index) => {
      const cueSegmentRef = String(track.cue_segment_ref || track.cueSegmentRef || '');
      const trackPath = String(track.path || cueSegmentRef);
      const src = playerTrackSource({ path: track.path, cueSegmentRef });
      const duration = formatTrackDuration(track.duration_seconds);
      const isCurrentTrack = currentTrackPath && currentTrackPath === trackPath;
      const isActivelyPlaying = isCurrentTrack && !playback.paused && !playback.ended;
      const currentTimeDisplay = isCurrentTrack
        ? `${formatLoopTime(playback.currentTime || 0)} / ${duration || formatTrackDuration(playback.duration) || '0:00'}`
        : duration;
      const trackValue = track.continuedNumber || getAlbumTrackDisplayNumber(track, index);
      const trackRow = trackRowByPath.get(trackPath) || null;
      // An applied MusicBrainz data correction (S4) shows in place of the tag; the tag stays.
      const displayTitle = String(track.display_title || copyCorrectedTitles.get(trackPath) || trackRow?.title
        || track.title || '').trim();
      // The shown title's Latin form (S7): a corrected title has its own; the tag's shows beside the tag title alone.
      const latinForm = displayTitle === String(trackRow?.title || '').trim()
        ? { text: trackRow?.title_transliteration, language: trackRow?.title_transliteration_language }
        : { text: track.display_title_transliteration, language: track.display_title_transliteration_language };
      // Owner (2026-11-29, TRACK-ARTIST-FEATURED): a track without the server's row (an edited credit not yet read
      // back) still shows its own artist when that artist is not the album's.
      const taggedSecondary = trackRow
        ? String(trackRow.secondary_artist || '').trim()
        : fallbackTrackSecondaryArtist(track, album);
      // The server's row already holds a corrected artist's line and its names; only a track without that row
      // shows the corrected artist itself.
      const secondaryArtist = !trackRow && taggedSecondary && track.display_artist
        ? String(track.display_artist) : taggedSecondary;
      return {
        path: trackPath,
        ...(cueSegmentRef ? { cueSegmentRef } : {}),
        trackId: String(track.track_id || ''),
        fileFormat: String(track.file_format || ''),
        sampleRate: Number(track.sample_rate) || 0,
        src,
        title: displayTitle,
        playbackTitle: String(track.title || '').trim(),
        artist: track.artist || track.album_artist || '',
        albumArtist: track.album_artist || album?.album_artist || '',
        album: track.album || album?.name || '',
        coverRef: track.cover_ref || album?.cover_ref || '',
        durationSeconds: Number(track.duration_seconds) || 0,
        duration: currentTimeDisplay || duration,
        originalDuration: duration,
        trackNumber: trackValue,
        secondaryArtist,
        // The line's names, each linked to its gallery, while the line is the server's (not a corrected artist).
        secondaryCredit: trackRow && secondaryArtist === String(trackRow.secondary_artist || '').trim() ? trackRow.secondary_credit || null : null,
        // Not when Settings excludes its language (D2 row 21).
        titleTransliteration: typeof latinFormShown !== 'function' || latinFormShown(latinForm.language)
          ? String(latinForm.text || '').trim() : '',
        titleTransliterationLanguage: String(latinForm.language || ''),
        // Its translation, from a Latin-titled edition of the same recordings; none beside a corrected title.
        titleTranslation: displayTitle === String(trackRow?.title || '').trim()
          ? String(trackRow?.title_translation || '').trim() : '',
        // The matched release's sub-section heading (S8); never a tag.
        section: track.display_local_only ? LOCAL_ONLY_SECTION
          : localOnly.has(track) ? '' : String(trackRow?.section || '').trim() || albumSection,
        localOnly: localOnly.has(track),
        // A bonus track from another edition of the album (BONUS FROM ANOTHER EDITION): that edition's MBID.
        editionReleaseMbid: String(trackRow?.edition_release_mbid || ''),
        // A set on the album's Discogs release (EXTRA - Discogs): that release's id.
        editionDiscogsReleaseId: String(trackRow?.edition_discogs_release_id || ''),
        // A covered track's original band, "(Ironvale cover)" after the title; never a tag.
        coverOfArtist: String(trackRow?.cover_of_artist || '').trim(),
        isCurrent: Boolean(isCurrentTrack),
        isPlaying: Boolean(isActivelyPlaying),
        isProblematic: Boolean(track.is_problematic),
        problemReasons: Array.isArray(track.problem_reasons) ? track.problem_reasons : [],
        problemTrackPath: String(track.problem_track_path || ''),
        // A track whose title or shown artist the search matched is marked as a whole row, never its letters;
        // so is every track of a CD whose name the search matched.
        isSearchMatch: discMatchesSearch || rowMatchesSearch(displayTitle, secondaryArtist),
      };
    });
    const discSeconds = componentTracks.reduce((seconds, track) => (
      seconds + (Number.isFinite(track.durationSeconds) ? Math.max(0, track.durationSeconds) : 0)
    ), 0);
    return {
      discNumber: group.discNumber,
      discLabel,
      discSubtitle: group.discSubtitle,
      discMatchesSearch,
      isBonus: Boolean(group.isBonus),
      isJoinedBonus: Boolean(group.isJoinedBonus),
      lengthDisplay: discSeconds > 0 ? (formatTrackDuration(discSeconds) || formatAlbumDuration(discSeconds)) : '',
      discRating: discRatingByKey.get(getTrackDiscRatingKey(group.tracks[0])) ?? null,
      tracks: componentTracks,
    };
  });
  if (typeof buildAlbumTrackTableHtml !== 'function') {
    return componentGroups.flatMap((group) => group.tracks).map((track) => (
      `<div data-track-row-path="${escapeHtml(track.path)}"><button class="play-track-button" data-src="${escapeHtml(track.src)}" data-track-path="${escapeHtml(track.path)}" data-track-id="${escapeHtml(track.trackId)}" data-track-format="${escapeHtml(track.fileFormat)}" data-track-title="${escapeHtml(track.playbackTitle || track.title)}" data-track-artist="${escapeHtml(track.artist)}" data-track-album-artist="${escapeHtml(track.albumArtist)}" data-track-album="${escapeHtml(track.album)}" data-track-cover="${escapeHtml(track.coverRef)}" data-track-duration-seconds="${track.durationSeconds}" type="button">${ButtonComponent.renderIconSvg(track.isPlaying ? 'pause' : 'play', { className: `album-track-table__play-icon ui-icon--${track.isPlaying ? 'pause' : 'play'}` })}</button><span class="track-title">${escapeHtml(track.title)}${track.secondaryArtist ? `<span class="track-artist-name">${escapeHtml(track.secondaryArtist)}</span>` : ''}</span></div>`
    )).join('');
  }
  const hasMainAndBonusDiscs = componentGroups.some((group) => group.isBonus)
    && componentGroups.some((group) => !group.isBonus);
  // A later disc with its own name (e.g. Kultivator CD 2 "Waiting Paths") gets its own length.
  // A joined bonus disc always has a name, and closes with the main album's, its own and the total length instead.
  const hasNamedLaterDisc = componentGroups.some((group, index) => (
    index > 0 && Boolean(group.discSubtitle) && !group.isJoinedBonus));
  const durationForGroups = (isBonus) => componentGroups
    .filter((group) => group.isBonus === isBonus)
    .reduce((total, group) => total + group.tracks.reduce((seconds, track) => (
      seconds + (Number.isFinite(track.durationSeconds) ? Math.max(0, track.durationSeconds) : 0)
    ), 0), 0);
  return buildAlbumTrackTableHtml({
    groups: componentGroups,
    albumRating: albumPreference.rating ?? null,

    multiDisc: discGroups.length > 1,
    perDiscLengths: hasNamedLaterDisc,
    totalLength: totalLength ?? (album?.total_duration_display || formatAlbumDuration(album?.total_duration_seconds)),
    mainLength: hasMainAndBonusDiscs && durationForGroups(false) > 0 ? (formatTrackDuration(durationForGroups(false)) || formatAlbumDuration(durationForGroups(false))) : '',
    bonusLength: hasMainAndBonusDiscs && durationForGroups(true) > 0 ? (formatTrackDuration(durationForGroups(true)) || formatAlbumDuration(durationForGroups(true))) : '',
    playingAnimation: document.documentElement?.getAttribute('data-album-playing-row-animation') !== 'disabled',
  });
}

function buildPlayerTrackPayload(track, album = null) {
  if (!track) return null;
  const cueSegmentRef = String(track.cue_segment_ref || track.cueSegmentRef || '');
  const trackPath = String(track.path || cueSegmentRef);
  return {
    src: playerTrackSource({ path: track.path, cueSegmentRef }),
    path: trackPath,
    ...(cueSegmentRef ? { cueSegmentRef } : {}),
    ...(track.track_id ? { trackId: String(track.track_id) } : {}),
    ...(track.file_format ? { fileFormat: String(track.file_format) } : {}),
    ...(Number(track.sample_rate) > 0 ? { sampleRate: Number(track.sample_rate) } : {}),
    title: track.title || 'Track',
    artist: track.artist || track.album_artist || '',
    albumArtist: track.album_artist || album?.album_artist || '',
    album: track.album || '',
    coverRef: track.cover_ref || '',
    durationSeconds: Number(track.duration_seconds) || 0,
    year: String(album?.display_year || album?.year || track.year || '').trim(),
  };
}

function getAlbumPlaybackQueueRef(album) {
  if (typeof getAlbumRequestKey === 'function') {
    return String(getAlbumRequestKey(album) || album?.key || '').trim();
  }
  return String(album?.album_ref || album?.key || '').trim();
}

function getAlbumPlaybackContext(album) {
  if (album?.playback_context && typeof album.playback_context === 'object') {
    return album.playback_context;
  }
  const playbackContext = state?.view?.playback_context;
  if (!playbackContext || typeof playbackContext !== 'object') return null;
  const albumRef = getAlbumPlaybackQueueRef(album);
  const orderedAlbumRefs = Array.isArray(playbackContext.ordered_album_refs)
    ? playbackContext.ordered_album_refs.map((value) => String(value || '').trim()).filter(Boolean)
    : [];
  if (!albumRef || !orderedAlbumRefs.includes(albumRef)) return null;
  return playbackContext;
}

function buildQueueTracksForAlbum(album, startingTrackPath = '') {
  // Played in the order Album Details shows (shownAlbumTrackPlace).
  const tracks = (Array.isArray(album?.tracks) ? album.tracks : []).map(shownAlbumTrackPlace);
  const grouped = groupAlbumTracks(tracks, album);
  const matchingGroup = grouped.groups.find((group) => (
    Array.isArray(group.tracks) && group.tracks.some((track) => String(
      track.path || track.cue_segment_ref || track.cueSegmentRef || '',
    ) === String(startingTrackPath || ''))
  ));
  const startingGroup = matchingGroup || grouped.groups.find((group) => Array.isArray(group.tracks) && group.tracks.length);
  // A main CD plays on through the album's other main CDs in disc order; a bonus disc plays alone.
  const queueGroups = startingGroup && !startingGroup.isBonus
    ? grouped.groups.filter((group) => !group.isBonus)
    : [startingGroup].filter(Boolean);
  const queueTracks = queueGroups
    .flatMap((group) => (Array.isArray(group.tracks) ? group.tracks : []))
    .map((track) => buildPlayerTrackPayload(track, album))
    .filter(Boolean);
  const currentIndex = queueTracks.findIndex((track) => String(track.path || '') === String(startingTrackPath || ''));
  return {
    tracks: queueTracks,
    currentIndex: currentIndex >= 0 ? currentIndex : 0,
  };
}

function buildAlbumPlaybackQueueState(album, startingTrackPath = '', playbackContext = null) {
  const queueState = buildQueueTracksForAlbum(album, startingTrackPath);
  if (!queueState.tracks.length) return null;
  return {
    tracks: queueState.tracks,
    currentIndex: queueState.currentIndex,
    playbackContext: playbackContext || null,
    albumRef: getAlbumPlaybackQueueRef(album),
    albumSnapshot: album,
  };
}

function canPlaybackContextAlbumContinue(playbackContext, albumRef) {
  const normalizedAlbumRef = String(albumRef || '').trim();
  if (!normalizedAlbumRef) return false;
  const albums = Array.isArray(playbackContext?.albums) ? playbackContext.albums : [];
  const albumEntry = albums.find((item) => String(item?.album_ref || '').trim() === normalizedAlbumRef);
  if (albumEntry) {
    return Boolean(albumEntry.can_play);
  }
  return true;
}

function findPlaybackContextAlbumByRef(albumRef) {
  const normalizedAlbumRef = String(albumRef || '').trim();
  if (!normalizedAlbumRef) return null;
  return flattenVisibleAlbums().find((album) => (
    getAlbumPlaybackQueueRef(album) === normalizedAlbumRef
  )) || null;
}

function resolveNextPlaybackContextQueue(queue) {
  const playbackContext = queue?.playbackContext;
  if (
    typeof canEmitPlaybackSessionSideEffects === 'function'
    && !canEmitPlaybackSessionSideEffects()
  ) {
    return null;
  }
  const resolvedEndBehavior = typeof resolveGalleryPlaybackEndBehavior === 'function'
    ? resolveGalleryPlaybackEndBehavior(playbackContext)
    : String(playbackContext?.end_behavior || '').trim().toLowerCase();
  if (!playbackContext || resolvedEndBehavior !== 'continue') {
    return null;
  }
  const orderedAlbumRefs = Array.isArray(playbackContext.ordered_album_refs)
    ? playbackContext.ordered_album_refs.map((value) => String(value || '').trim()).filter(Boolean)
    : [];
  if (!orderedAlbumRefs.length) return null;
  const currentAlbumRef = String(queue.albumRef || '').trim();
  const currentIndex = orderedAlbumRefs.findIndex((value) => value === currentAlbumRef);
  if (currentIndex < 0) return null;
  for (let index = currentIndex + 1; index < orderedAlbumRefs.length; index += 1) {
    const nextAlbumRef = orderedAlbumRefs[index];
    if (!canPlaybackContextAlbumContinue(playbackContext, nextAlbumRef)) {
      continue;
    }
    const nextAlbum = findPlaybackContextAlbumByRef(nextAlbumRef);
    if (!nextAlbum) {
      continue;
    }
    const nextQueue = buildAlbumPlaybackQueueState(nextAlbum, '', playbackContext);
    if (!nextQueue) {
      continue;
    }
    return nextQueue;
  }
  return null;
}

function setAlbumPlaybackQueue(album, startingTrackPath) {
  state.player.playbackQueue = buildAlbumPlaybackQueueState(
    album,
    startingTrackPath,
    getAlbumPlaybackContext(album),
  );
}

function peekNextQueuedTrack() {
  const queue = state.player.playbackQueue;
  if (!queue || !Array.isArray(queue.tracks) || !queue.tracks.length) return null;
  const currentPath = String(state.player.current?.path || '');
  const currentIndex = queue.tracks.findIndex((track) => String(track.path || '') === currentPath);
  const resolvedIndex = currentIndex >= 0 ? currentIndex : Number(queue.currentIndex) || 0;
  const nextIndex = resolvedIndex + 1;
  if (nextIndex >= queue.tracks.length) {
    return resolveNextPlaybackContextQueue(queue)?.tracks?.[0] || null;
  }
  return queue.tracks[nextIndex];
}

// Natural playback into `track` crosses a consecutive album boundary only when `track` is the very
// next entry of the current album's queue; a continuation into another album never qualifies.
function isConsecutiveAlbumSuccessor(track) {
  const queue = state.player.playbackQueue;
  if (!track || !queue?.albumRef || !Array.isArray(queue.tracks)) return false;
  const currentPath = String(state.player.current?.path || '');
  const currentIndex = currentPath
    ? queue.tracks.findIndex((item) => String(item.path || '') === currentPath)
    : -1;
  return currentIndex >= 0 && queue.tracks[currentIndex + 1] === track;
}

function getNextQueuedTrack() {
  const queue = state.player.playbackQueue;
  const nextTrack = peekNextQueuedTrack();
  if (!queue || !Array.isArray(queue.tracks) || !queue.tracks.length || !nextTrack) {
    if (queue && Array.isArray(queue.tracks)) {
      const currentPath = String(state.player.current?.path || '');
      const currentIndex = queue.tracks.findIndex((track) => String(track.path || '') === currentPath);
      const resolvedIndex = currentIndex >= 0 ? currentIndex : Number(queue.currentIndex) || 0;
      if (resolvedIndex + 1 >= queue.tracks.length) {
        state.player.playbackQueue = resolveNextPlaybackContextQueue(queue);
      }
    }
    return state.player.playbackQueue?.tracks?.[0] || null;
  }
  const currentPath = String(state.player.current?.path || '');
  const currentIndex = queue.tracks.findIndex((track) => String(track.path || '') === currentPath);
  const resolvedIndex = currentIndex >= 0 ? currentIndex : Number(queue.currentIndex) || 0;
  const nextIndex = resolvedIndex + 1;
  if (nextIndex >= queue.tracks.length) {
    state.player.playbackQueue = resolveNextPlaybackContextQueue(queue);
    return state.player.playbackQueue?.tracks?.[0] || null;
  }
  queue.currentIndex = nextIndex;
  return nextTrack;
}

// Album Details and Loose Tracks show playback through the same AlbumTrackTable rows.
function refreshTrackTablePlaybackState(pageId) {
  const page = document.getElementById(pageId);
  if (!page || page.hidden) return;
  const playback = getPlayerPlaybackSnapshot();
  const selected = state.player.selectedTrack;
  const selectedTrackPath = String(selected?.path || '');
  const elapsed = selectedTrackPath ? '0:00' : formatTrackDuration(Math.floor(playback.currentTime || 0)) || '0:00';
  const total = formatTrackDuration(selectedTrackPath ? selected.durationSeconds : playback.duration) || '0:00';
  syncAlbumTrackTablePlayback(page, {
    trackPath: selectedTrackPath || String(state.player.current?.path || ''),
    playing: Boolean(selectedTrackPath) || (!playback.paused && !playback.ended),
    currentTime: `${elapsed} / ${total}`,
    animated: document.documentElement?.getAttribute('data-album-playing-row-animation') !== 'disabled',
  });
}

function refreshTrackModalPlaybackState() {
  refreshTrackTablePlaybackState('track-modal');
}

function refreshNonAlbumModalPlaybackState() {
  refreshTrackTablePlaybackState('non-album-modal');
}


function openProblemSuggestionsConfirm() {
  const album = getSelectedProblematicAlbum();
  const proposals = getApplicableProblemSuggestions();
  if (!album?.allowed_actions?.['library.files.edit_tags'] || !proposals.length || state.utility.proposalApplyBusy) return;
  state.utility.pendingProblemSuggestions = { albumKey: album.key, ids: proposals.map(item => item.id), proposals: proposals.map(item => ({ ...item })) };
  state.utility.pendingRepairKey = album.key;
  state.utility.pendingRepairAction = 'suggestions';
  openRepairConfirmModal();
}

async function confirmProblemSuggestions() {
  const pending = state.utility.pendingProblemSuggestions;
  const album = getSelectedProblematicAlbum();
  if (!pending || state.utility.proposalApplyBusy) return;
  const visible = getVisibleProblemSuggestions();
  const proposals = pending.ids.map(id => visible.find(item => item.id === id));
  if (!album?.allowed_actions?.['library.files.edit_tags'] || album.key !== pending.albumKey || proposals.some(item => !item)) {
    showToast('These edits are no longer available. Review the current suggestions.', 'error', 3200);
    return;
  }
  const updates = {};
  for (const proposal of proposals) {
    const target = updates[proposal.path] ||= {};
    for (const [field, value] of Object.entries(proposal.updates || {})) {
      if (Object.prototype.hasOwnProperty.call(target, field) && target[field] !== value) {
        showToast('Selected edits conflict. Review the current suggestions.', 'error', 3200);
        return;
      }
      target[field] = value;
    }
  }
  const originatingViewStateRevision = readTagEditOriginViewStateRevision();
  state.utility.proposalApplyBusy = true;
  const modal = getRepairConfirmElements();
  if (modal.accept) modal.accept.disabled = true;
  if (modal.cancel) modal.cancel.disabled = true;
  try {
    const response = await fetch('/utilities/edit-tags', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed: true, album, proposal_ids: pending.ids, updates, problematic_files_origin: true }),
    });
    const data = await response.json().catch(() => ({}));
    state.utility.proposalOutcomes = Array.isArray(data.proposal_outcomes) ? data.proposal_outcomes : [];
    const committedIds = new Set(state.utility.proposalOutcomes.filter(item => item.status === 'committed').map(item => item.id));
    if (!response.ok || !data.ok || pending.ids.some(id => !committedIds.has(id)) || (data.save_task_id && data.save_task_status !== 'completed')) {
      pending.ids.forEach(id => { (state.utility.proposalSelections ||= {})[id] = true; });
      throw new Error(data.error || 'Suggested edits were not committed.');
    }
    closeRepairConfirmModal();
    const mutation = data.save_task_id ? claimProblematicSaveTaskMutation(data.save_task_id, album, pending.albumKey) : null;
    const previousItems = state.utility.problematicFiles;
    const refreshed = await loadProblematicFiles(true, { render: false });
    if (!refreshed) {
      state.utility.problematicFiles = previousItems;
      if (mutation) await settleProblematicSaveTaskMutation(data.save_task_id);
      throw new Error('Edits were saved, but Problems could not refresh. Reload before retrying.');
    }
    pending.ids.forEach(id => { if (state.utility.proposalSelections) delete state.utility.proposalSelections[id]; });
    if (mutation) await settleProblematicSaveTaskMutation(data.save_task_id, { reconcileSelection: true });
    else {
      const selectedKey = state.utility.selectedProblematicKey;
      if ((state.utility.problematicFiles || []).some(item => item.key === selectedKey)) await loadProblematicAlbumDetail(selectedKey, true, { render: false });
      renderUtilityModalContent();
    }
    if (tagEditOriginStillOwnsView(originatingViewStateRevision) && Array.isArray(data.updated_albums) && data.updated_albums.length) {
      updateOpenTrackModalAfterTagEdit(album, applyUpdatedAlbumsToCurrentView(data.updated_albums, { originalAlbum: album, preserveScroll: true }));
    }
    showToast('Suggested edits applied.', 'success', 2400);
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Suggested edits failed.', error);
    showToast(error.message || 'Unable to apply suggested edits.', 'error', 4000);
  } finally {
    state.utility.proposalApplyBusy = false;
    if (modal.accept) modal.accept.disabled = false;
    if (modal.cancel) modal.cancel.disabled = false;
    syncProblemSuggestionSelection();
  }
}
