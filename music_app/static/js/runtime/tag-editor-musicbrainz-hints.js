// Edit Tags against the album's MusicBrainz match (Delivery 2 tag warnings):
// a near spelling glows and shows "MusicBrainz: X (Use this)" under its field; a big difference glows
// and is listed in one warning panel above the fields; a difference the editor opened with is explained
// once in the footer. Each keystroke compares at most three fields against values album details already
// carries (musicbrainz_release.tag_values); opening compares each of the album's tracks once.

const TAG_EDITOR_MUSICBRAINZ_FIELDS = [['album_artist', 'Album artist'], ['album', 'Album'], ['artist', 'Artist'], ['title', 'Track name']];

// Edit Tags can open from the gallery's copy of the album before Album Details has loaded it, and that copy
// carries no match. The editor then reads the loaded details, settling the values once they are known.
function tagEditorMusicBrainzValues() {
  const editor = state.tagEditor;
  if (!editor) return null;
  if (editor.musicbrainzRelease === undefined) {
    const own = editor.album?.musicbrainz_release;
    const loaded = own ? null : getCachedHydratedTrackModalAlbum(getAlbumRequestKey(editor.album));
    if (own || loaded) editor.musicbrainzRelease = (own || loaded.musicbrainz_release)?.tag_values || null;
  }
  return editor.musicbrainzRelease || null;
}

// Album Details finished loading an album: an editor open on it without its match yet takes it now.
function refreshTagEditorMusicBrainzRelease(albumKey, album) {
  const editor = state.tagEditor;
  if (!editor?.album || editor.musicbrainzRelease !== undefined
    || String(getAlbumRequestKey(editor.album) || '') !== albumKey) return;
  editor.musicbrainzRelease = album?.musicbrainz_release?.tag_values || null;
  syncTagEditorMusicBrainzHints();
}

// The MusicBrainz value each compared field is checked against, for the tracks selected now. Album and
// album artist are compared while every selected track holds one value; a song's artist while they also share one
// MusicBrainz artist; a title while one track is selected.
function tagEditorMusicBrainzExpected(release, selectedPaths) {
  return TAG_EDITOR_MUSICBRAINZ_FIELDS.map(([field, label]) => {
    if (field === 'title') {
      const expected = selectedPaths.length === 1 ? release.tracks?.[selectedPaths[0]] : '';
      return { field, label, expected: expected || '', value: String(state.tagEditor.values?.[selectedPaths[0]]?.title ?? '') };
    }
    const shown = getTagEditorFieldDisplayValue(field, selectedPaths);
    const theirs = field === 'artist' ? new Set(selectedPaths.map((path) => release.track_artists?.[path] || '')) : [release[field]];
    const [expected] = theirs;
    return { field, label, expected: shown.mixed || [...theirs].length !== 1 ? '' : String(expected || ''), value: String(shown.value ?? '') };
  }).filter((entry) => entry.expected);
}

// Measured on the tags the editor opened with: the match may arrive after the first keystrokes.
function tagEditorOpenedWithMusicBrainzDifferences(release) {
  const differs = (field, value, expected) => Boolean(expected)
    && window.AlbumHavenTagWarnings.assess(field, value, expected).level !== 'same';
  return (state.tagEditor.tracks || []).some((track) => {
    const values = getTrackTagInitialValues(track, state.tagEditor.album);
    return differs('album', values.album, release.album) || differs('album_artist', values.album_artist, release.album_artist)
      || differs('artist', values.artist, release.track_artists?.[getTagEditorTrackIdentity(track)])
      || differs('title', values.title, release.tracks?.[getTagEditorTrackIdentity(track)]);
  });
}

function tagEditorMusicBrainzSuggestion(field, expected) {
  const button = ButtonComponent.renderButton({ label: 'Use this', className: 'ui-text-link ui-text-link--underlined',
    attributes: { 'data-use-musicbrainz-value': field } });
  return `<span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span><span>MusicBrainz: <span class="tag-editor-musicbrainz-hint__value">${escapeHtml(expected)}</span> (${button})</span>`;
}

// Leaves a hint or panel whose content is unchanged in place: a field's change re-syncs on the mousedown that
// leaves it, and a rebuilt "Use this" under the pointer would lose that click.
function syncTagEditorMusicBrainzHints() {
  const form = document.getElementById('tag-editor-form');
  if (!form || !state.tagEditor) return;
  const release = tagEditorMusicBrainzValues();
  if (release && state.tagEditor.musicbrainzOpenedDifferent === undefined) {
    state.tagEditor.musicbrainzOpenedDifferent = tagEditorOpenedWithMusicBrainzDifferences(release);
  }
  const note = document.getElementById('tag-editor-musicbrainz-note');
  if (note) note.hidden = !state.tagEditor.musicbrainzOpenedDifferent;
  const glowing = new Set();
  const hints = new Map();
  const panelEntries = [];
  if (release) {
    tagEditorMusicBrainzExpected(release, getSelectedTagEditorPaths(state.tagEditor.tracks || [])).forEach((entry) => {
      const { level } = window.AlbumHavenTagWarnings.assess(entry.field, entry.value, entry.expected);
      if (level === 'same') return;
      const input = form.querySelector(`[data-tag-field="${entry.field}"]`);
      if (input) glowing.add(input);
      if (level !== 'hint') panelEntries.push(entry);
      else if (input) hints.set(input, entry);
    });
  }
  form.querySelectorAll('.ui-field-warning-glow').forEach((input) => {
    if (!glowing.has(input)) input.classList.remove('ui-field-warning-glow');
  });
  glowing.forEach((input) => input.classList.add('ui-field-warning-glow'));
  // A shown hint or panel keeps the MusicBrainz values it offers as its key (an attribute reads back exactly).
  form.querySelectorAll('.tag-editor-musicbrainz-hint').forEach((hint) => {
    const input = hint.previousElementSibling;
    if (hints.get(input)?.expected === hint.dataset.musicbrainzExpected) hints.delete(input);
    else hint.remove();
  });
  hints.forEach((entry, input) => {
    input.insertAdjacentHTML('afterend', `<span class="tag-editor-musicbrainz-hint" data-musicbrainz-expected="${escapeHtml(entry.expected)}">${tagEditorMusicBrainzSuggestion(entry.field, entry.expected)}</span>`);
  });
  const key = panelEntries.length ? JSON.stringify(panelEntries.map((entry) => [entry.field, entry.expected])) : '';
  const shown = form.querySelector('[data-tag-editor-musicbrainz-panel]');
  if (shown && shown.getAttribute('data-tag-editor-musicbrainz-panel') === key) return;
  shown?.remove();
  if (!key) return;
  const lines = panelEntries.map((entry) => (
    `<li>${escapeHtml(entry.label)}: ${tagEditorMusicBrainzSuggestion(entry.field, entry.expected)}</li>`)).join('');
  const panel = AlertComponent.buildOnPageAlertHtml({ severity: 'warning', dialog: true,
    title: 'Tags differ significantly from MusicBrainz match', message: `This album is matched to ${release.release}.`,
    className: 'tag-editor-musicbrainz-panel', detailsHtml: `<ul class="musicbrainz-differs-list">${lines}</ul>` });
  const anchor = document.getElementById('tag-editor-artwork');
  if (anchor?.parentElement === form) anchor.insertAdjacentHTML('afterend', panel);
  else form.insertAdjacentHTML('afterbegin', panel);
  form.querySelector('.tag-editor-musicbrainz-panel')?.setAttribute('data-tag-editor-musicbrainz-panel', key);
}

// "Use this" types the MusicBrainz value into its field through the field's own input path.
function handleTagEditorMusicBrainzHintClick(event) {
  const use = event.target.closest?.('#tag-editor-form [data-use-musicbrainz-value]');
  if (use) {
    event.preventDefault();
    const field = use.getAttribute('data-use-musicbrainz-value');
    const entry = tagEditorMusicBrainzExpected(tagEditorMusicBrainzValues() || {},
      getSelectedTagEditorPaths(state.tagEditor.tracks || [])).find((item) => item.field === field);
    const input = document.querySelector(`#tag-editor-form [data-tag-field="${field}"]`);
    if (!entry || !input) return true;
    input.value = entry.expected;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
    return true;
  }
  if (!event.target.closest?.('[data-open-edits-queue-data-correction]')) return false;
  event.preventDefault();
  closeTagEditor();
  openEditsQueueDataCorrection();
  return true;
}

// Rows 7-8 (approved E5): Apply on an edit that moves the album away from its match asks first: the album and
// album artist, and a song's artist or name on any track, only for a difference that asks (never a near spelling or
// an artist one letter away). True when the confirm is in MusicBrainz mode.
// The two answers say what happens to the album's match: saved and still linked, or saved and unlinked. Songs given
// another album or album artist while others keep theirs leave the album, whose match stays as it is: there is
// nothing to answer then, only to save or not.
const TAG_EDIT_CONFIRM_PLAIN = { title: 'Apply tag edits', text: 'Are you sure?', save: 'Yes, apply tags' };
const TAG_EDIT_CONFIRM_MUSICBRAINZ = { title: 'This edit no longer matches MusicBrainz',
  text: 'Are you sure to apply these tag edits?', continue: 'Save, keep match', unlink: 'Save & unlink', save: 'Save',
  leaves: (songs) => `${songs === 1 ? 'This song leaves' : 'These songs leave'} the album. The album keeps its MusicBrainz match.`,
  joins: (name, artist, songs) => `“${name}” is already an album of ${artist}. ${songs === 1 ? 'This song' : 'These songs'} will join it.` };

function tagEditMusicBrainzDifferences(updates) {
  const release = tagEditorMusicBrainzValues();
  const edited = Object.values(updates || {});
  const tracks = state.tagEditor?.tracks || [];
  if (!release || !edited.length) return [];
  const songs = tagEditSongArtistDifferences(release, updates, tracks);
  const leaves = edited.length < tracks.length;
  return TAG_EDITOR_MUSICBRAINZ_FIELDS.filter(([field]) => field.startsWith('album')).flatMap(([field, label]) => {
    const values = new Set(edited.map((changes) => changes?.[field]));
    const [value] = values;
    if (values.size !== 1 || value === undefined || !release[field]) return [];
    return window.AlbumHavenTagWarnings.assess(field, value, release[field]).confirm
      ? [{ field, label, value: String(value), musicbrainz: String(release[field]), leaves }] : [];
  }).concat(songs);
}

// Each change of a song's artist or name that asks, once per pair of values. A song given another album or album
// artist while others keep theirs leaves the album: its match says nothing about that song.
function tagEditSongArtistDifferences(release, updates, tracks) {
  const edited = Object.entries(updates || {});
  const partial = edited.length < tracks.length;
  const found = new Map();
  edited.forEach(([path, changes]) => {
    if (partial && (changes?.album !== undefined || changes?.album_artist !== undefined)) return;
    for (const [field, label, theirs] of [['artist', 'Artist', release.track_artists], ['title', 'Track name', release.tracks]]) {
      const musicbrainz = theirs?.[path];
      if (changes?.[field] === undefined || !musicbrainz) continue;
      const value = String(changes[field]);
      if (!window.AlbumHavenTagWarnings.assess(field, value, musicbrainz).confirm) continue;
      found.set(JSON.stringify([field, musicbrainz, value]), { field, label, value, musicbrainz });
    }
  });
  return [...found.values()];
}

function syncTagEditConfirmMusicBrainz(updates) {
  const modal = document.getElementById('tag-edit-confirm-modal');
  if (!modal) return false;
  const differences = tagEditMusicBrainzDifferences(updates);
  const asking = differences.length > 0;
  // Whether one of the two answers would do anything.
  const answered = differences.some((line) => !line.leaves);
  const copy = asking ? TAG_EDIT_CONFIRM_MUSICBRAINZ : TAG_EDIT_CONFIRM_PLAIN;
  modal.querySelector('#tag-edit-confirm-title').textContent = copy.title;
  modal.querySelector('#tag-edit-confirm-text').textContent = copy.text;
  const body = modal.querySelector('#tag-edit-musicbrainz-differs');
  body.hidden = !asking;
  // The typed album name is another album of the artist (the new-album check's answer at this Apply).
  const joins = state.tagEditor?.joinsAlbum;
  const joined = Boolean(joins) && differences.some((line) => line.field === 'album' && line.value === joins.title);
  body.innerHTML = asking ? `${tagEditMusicBrainzDifferencesHtml(differences)}${differences.some((line) => line.leaves)
    ? `<p class="confirm-modal-text" data-musicbrainz-leaves>${escapeHtml(copy.leaves(Object.keys(updates).length))}</p>` : ''}${joined
    ? `<p class="confirm-modal-text" data-musicbrainz-joins>${escapeHtml(copy.joins(joins.title, joins.artist, Object.keys(updates).length))}</p>` : ''}` : '';
  const save = modal.querySelector('[data-confirm-tag-edit]:not([data-musicbrainz-choice])');
  save.textContent = copy.save;
  save.hidden = answered;
  for (const choice of ['continue', 'unlink']) {
    const button = modal.querySelector(`[data-musicbrainz-choice="${choice}"]`);
    button.querySelector('.ui-button__content').textContent = TAG_EDIT_CONFIRM_MUSICBRAINZ[choice];
    button.hidden = !answered || (choice === 'unlink' && !tagEditMayUnlink());
  }
  return asking;
}

// The matched release and each field the edit takes away from it: the matched value, an arrow, the typed value
// (the Edits Queue's change line).
function tagEditMusicBrainzDifferencesHtml(differences) {
  return `<p class="tag-editor-musicbrainz-hint"><span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span><span>MusicBrainz: <span class="tag-editor-musicbrainz-hint__value">${escapeHtml(tagEditorMusicBrainzValues().release)}</span></span></p>
    <ul class="musicbrainz-differs-list">${differences.map((line) => `<li>${escapeHtml(line.label)}: <span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span>${window.AlertComponent.buildAlertLabelChangeHtml({ from: line.musicbrainz, to: line.value, severity: 'warning' })}</li>`).join('')}</ul>`;
}

// Unlinking also needs match review (row 10).
function tagEditMayUnlink() {
  return window.AlbumHavenCapabilities?.allows?.('library.metadata_matches.review') === true;
}

// The album Album Details matched only on Discogs: its key, else ''. Read once, at Apply.
function tagEditorDiscogsAlbumKey() {
  const album = state.tagEditor?.album;
  const details = album?.musicbrainz_release || getCachedHydratedTrackModalAlbum(getAlbumRequestKey(album))?.musicbrainz_release;
  return details?.source === 'discogs' ? String(details.album_key || '') : '';
}

// Row 11: Apply on a rename of a matched album, on every track, to a title found
// in neither the band's MusicBrainz nor its Discogs releases asks first. One action beside No: "Save anyway"
// keeps the user's title; choosing a suggestion turns it into "Save", which takes that release's title.
// When the rename also no longer matches MusicBrainz (rows 7–8), the two are one dialog:
// it lists what changes against the match and adds "Save anyway & Unlink" (with match review), and its answer goes
// with the save. Returns false to stay in the editor with the edits kept, true to go on to the confirm as built, or
// { musicbrainzChoice } to save at once with that answer ('' when a chosen suggestion leaves nothing to answer).
async function askBeforeNewAlbum() {
  // An album matched only on Discogs asks alone: it has no MusicBrainz match to differ from or unlink.
  const albumKey = tagEditorMusicBrainzValues()?.album_key || tagEditorDiscogsAlbumKey();
  const updates = buildChangedTagEditorUpdates(state.tagEditor.album, state.tagEditor.tracks || [], state.tagEditor.values || {});
  const edited = Object.entries(updates);
  const titles = new Set(edited.map(([, changes]) => changes?.album));
  const [title] = titles;
  state.tagEditor.joinsAlbum = null;
  if (!albumKey || !edited.length || titles.size !== 1 || title === undefined
    || (edited.length === 1 && (state.tagEditor.tracks || []).length > 1)) return true;
  let answer;
  try {
    const query = new URLSearchParams({ album_key: albumKey, title: String(title) });
    const response = await fetch(`/api/musicbrainz/albums/new-album-check?${query}`, { headers: { Accept: 'application/json' } });
    // A check that cannot run never blocks a save.
    if (!response.ok) return true;
    answer = await response.json();
  } catch (_error) {
    return true;
  }
  if (answer?.joins_album === true) state.tagEditor.joinsAlbum = { title: String(title), artist: String(answer.artist_name || '') };
  if (answer?.new_album !== true) return true;
  const suggestions = Array.isArray(answer.suggestions) ? answer.suggestions : [];
  const rows = suggestions.map((item, index) => window.NavigationTree.renderItem({
    variant: 'wide', action: true, key: String(index), label: String(item.title || ''),
    subtitle: String(answer.artist_name || ''), year: String(item.year || ''),
    attributes: { 'data-new-album-suggestion': String(index) } })).join('');
  const differences = tagEditMusicBrainzDifferences(updates);
  const unlink = differences.some((line) => !line.leaves) && tagEditMayUnlink();
  let chosen = -1;
  const result = await showAppFormDialog({
    title: 'Saving makes a new album',
    contentHtml: `<p class="confirm-modal-text">No MusicBrainz or Discogs release of ${escapeHtml(answer.artist_name)} is titled “${escapeHtml(answer.title)}”. Saving makes a new local album with no MusicBrainz/Discogs match.</p>${differences.length
      ? tagEditMusicBrainzDifferencesHtml(differences) : ''}${rows
      ? `<p class="confirm-modal-text">Suggested:</p><nav class="navigation-tree navigation-tree--choice" aria-label="Suggested releases">${rows}</nav>` : ''}`,
    submitLabel: 'Save anyway',
    cancelLabel: 'No',
    ...(unlink ? { alternateLabel: 'Save anyway & Unlink',
      onAlternate: () => (chosen < 0 ? 'anyway' : `suggestion:${chosen}`) + '|unlink' } : {}),
    onMount: (content, dialog) => {
      content.addEventListener('click', (event) => {
        const item = event.target.closest('[data-new-album-suggestion]');
        if (!item) return;
        event.preventDefault();
        const index = Number(item.getAttribute('data-new-album-suggestion'));
        chosen = chosen === index ? -1 : index;
        content.querySelectorAll('[data-new-album-suggestion]').forEach((node) => (
          window.NavigationTree.setItemSelected(node, Number(node.getAttribute('data-new-album-suggestion')) === chosen)));
        dialog?.setSubmitLabel(chosen < 0 ? 'Save anyway' : 'Save');
      });
    },
    onSubmit: () => (chosen < 0 ? 'anyway' : `suggestion:${chosen}`),
  });
  if (!result) return false;
  const [answered, choice = 'continue'] = String(result).split('|');
  if (answered !== 'anyway') {
    const picked = String(suggestions[Number(answered.slice('suggestion:'.length))]?.title || title);
    edited.forEach(([path]) => { state.tagEditor.values[path] = { ...(state.tagEditor.values[path] || {}), album: picked }; });
    const input = document.querySelector('#tag-editor-form [data-tag-field="album"]');
    if (input) input.value = picked;
    syncTagEditorMusicBrainzHints();
  }
  if (!differences.length) return true;
  // A chosen suggestion may match MusicBrainz again: then there is nothing left to answer.
  const remaining = tagEditMusicBrainzDifferences(
    buildChangedTagEditorUpdates(state.tagEditor.album, state.tagEditor.tracks || [], state.tagEditor.values || {}));
  return { musicbrainzChoice: choice === 'unlink' || remaining.length ? choice : '' };
}

async function openTagEditConfirmAfterNewAlbumCheck() {
  if (typeof tagEditorReadyToSave === 'function' && !tagEditorReadyToSave()) return;
  const answer = await askBeforeNewAlbum();
  if (answer === true) openTagEditConfirmModal();
  else if (answer) confirmManualTagEdit(answer.musicbrainzChoice);
}
