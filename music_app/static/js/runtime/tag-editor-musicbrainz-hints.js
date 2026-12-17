// Edit Tags against the album's MusicBrainz match (Delivery 2 tag warnings, approved 2026-11-21/22):
// a near spelling glows and shows "MusicBrainz: X (Use this)" under its field; a big difference glows
// and is listed in one warning panel above the fields; a difference the editor opened with is explained
// once in the footer. Each keystroke compares at most three fields against values album details already
// carries (musicbrainz_release.tag_values); opening compares each of the album's tracks once.

const TAG_EDITOR_MUSICBRAINZ_FIELDS = [['album_artist', 'Album artist'], ['album', 'Album'], ['title', 'Track name']];

function tagEditorMusicBrainzValues() {
  return state.tagEditor?.album?.musicbrainz_release?.tag_values || null;
}

// The MusicBrainz value each compared field is checked against, for the tracks selected now. Album and
// album artist are compared while every selected track holds one value; a title while one track is selected.
function tagEditorMusicBrainzExpected(release, selectedPaths) {
  return TAG_EDITOR_MUSICBRAINZ_FIELDS.map(([field, label]) => {
    if (field === 'title') {
      const expected = selectedPaths.length === 1 ? release.tracks?.[selectedPaths[0]] : '';
      return { field, label, expected: expected || '', value: String(state.tagEditor.values?.[selectedPaths[0]]?.title ?? '') };
    }
    const shown = getTagEditorFieldDisplayValue(field, selectedPaths);
    return { field, label, expected: shown.mixed ? '' : String(release[field] || ''), value: String(shown.value ?? '') };
  }).filter((entry) => entry.expected);
}

function tagEditorOpenedWithMusicBrainzDifferences(release) {
  const differs = (field, value, expected) => Boolean(expected)
    && window.AlbumHavenTagWarnings.assess(field, value, expected).level !== 'same';
  return Object.entries(state.tagEditor.values || {}).some(([path, values]) => (
    differs('album', values.album, release.album) || differs('album_artist', values.album_artist, release.album_artist)
    || differs('title', values.title, release.tracks?.[path])));
}

function tagEditorMusicBrainzSuggestion(field, expected) {
  const button = ButtonComponent.renderButton({ label: 'Use this', className: 'ui-text-link ui-text-link--underlined',
    attributes: { 'data-use-musicbrainz-value': field } });
  return `<span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span><span>MusicBrainz: <span class="tag-editor-musicbrainz-hint__value">${escapeHtml(expected)}</span> (${button})</span>`;
}

function syncTagEditorMusicBrainzHints() {
  const form = document.getElementById('tag-editor-form');
  if (!form || !state.tagEditor) return;
  form.querySelectorAll('.tag-editor-musicbrainz-hint, [data-tag-editor-musicbrainz-panel]').forEach((node) => node.remove());
  form.querySelectorAll('.ui-field-warning-glow').forEach((input) => input.classList.remove('ui-field-warning-glow'));
  const release = tagEditorMusicBrainzValues();
  if (state.tagEditor.musicbrainzOpenedDifferent === undefined) {
    state.tagEditor.musicbrainzOpenedDifferent = Boolean(release) && tagEditorOpenedWithMusicBrainzDifferences(release);
  }
  const note = document.getElementById('tag-editor-musicbrainz-note');
  if (note) note.hidden = !state.tagEditor.musicbrainzOpenedDifferent;
  if (!release) return;
  const panelLines = [];
  tagEditorMusicBrainzExpected(release, getSelectedTagEditorPaths(state.tagEditor.tracks || [])).forEach((entry) => {
    const { level } = window.AlbumHavenTagWarnings.assess(entry.field, entry.value, entry.expected);
    if (level === 'same') return;
    const input = form.querySelector(`[data-tag-field="${entry.field}"]`);
    input?.classList.add('ui-field-warning-glow');
    if (level === 'hint') {
      input?.insertAdjacentHTML('afterend', `<span class="tag-editor-musicbrainz-hint">${tagEditorMusicBrainzSuggestion(entry.field, entry.expected)}</span>`);
    } else {
      panelLines.push(`<li>${escapeHtml(entry.label)}: ${tagEditorMusicBrainzSuggestion(entry.field, entry.expected)}</li>`);
    }
  });
  if (!panelLines.length) return;
  const panel = AlertComponent.buildOnPageAlertHtml({ severity: 'warning', title: 'Tags differ significantly from MusicBrainz match',
    message: `This album is matched to ${release.release}.`, className: 'tag-editor-musicbrainz-panel',
    detailsHtml: `<ul class="musicbrainz-differs-list">${panelLines.join('')}</ul>` });
  const anchor = document.getElementById('tag-editor-artwork');
  if (anchor?.parentElement === form) anchor.insertAdjacentHTML('afterend', panel);
  else form.insertAdjacentHTML('afterbegin', panel);
  form.querySelector('.tag-editor-musicbrainz-panel')?.setAttribute('data-tag-editor-musicbrainz-panel', '1');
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

// Rows 7-8 (approved E5): Apply on an edit that moves the album away from its match asks first. Only the
// album and album artist, edited on every track or on a one-track album, and only a difference that asks
// (never a near spelling or an artist one letter away). True when the confirm is in MusicBrainz mode.
const TAG_EDIT_CONFIRM_PLAIN = { title: 'Apply tag edits', text: 'Are you sure?', cancel: 'Cancel' };
const TAG_EDIT_CONFIRM_MUSICBRAINZ = { title: 'This edit no longer matches MusicBrainz',
  text: 'Are you sure to apply these tag edits?', cancel: 'No' };

function tagEditMusicBrainzDifferences(updates) {
  const release = tagEditorMusicBrainzValues();
  const edited = Object.values(updates || {});
  const tracks = state.tagEditor?.tracks || [];
  if (!release || !edited.length || (edited.length === 1 && tracks.length > 1)) return [];
  return TAG_EDITOR_MUSICBRAINZ_FIELDS.filter(([field]) => field !== 'title').flatMap(([field, label]) => {
    const values = new Set(edited.map((changes) => changes?.[field]));
    const [value] = values;
    if (values.size !== 1 || value === undefined || !release[field]) return [];
    return window.AlbumHavenTagWarnings.assess(field, value, release[field]).confirm
      ? [{ field, label, value: String(value), musicbrainz: String(release[field]) }] : [];
  });
}

function syncTagEditConfirmMusicBrainz(updates) {
  const modal = document.getElementById('tag-edit-confirm-modal');
  if (!modal) return false;
  const differences = tagEditMusicBrainzDifferences(updates);
  const asking = differences.length > 0;
  const copy = asking ? TAG_EDIT_CONFIRM_MUSICBRAINZ : TAG_EDIT_CONFIRM_PLAIN;
  modal.querySelector('#tag-edit-confirm-title').textContent = copy.title;
  modal.querySelector('#tag-edit-confirm-text').textContent = copy.text;
  modal.querySelector('[data-close-tag-edit-confirm]').textContent = copy.cancel;
  const body = modal.querySelector('#tag-edit-musicbrainz-differs');
  body.hidden = !asking;
  body.innerHTML = asking ? `<p class="tag-editor-musicbrainz-hint"><span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span><span>MusicBrainz: <span class="tag-editor-musicbrainz-hint__value">${escapeHtml(tagEditorMusicBrainzValues().release)}</span></span></p>
    <ul class="musicbrainz-differs-list">${differences.map((line) => `<li>${escapeHtml(line.label)}: <span class="ui-external-link__icon ui-external-link__icon--small ui-external-link--musicbrainz" aria-hidden="true"></span><span>MusicBrainz: <strong>${escapeHtml(line.musicbrainz)}</strong> → <strong>${escapeHtml(line.value)}</strong></span></li>`).join('')}</ul>` : '';
  modal.querySelector('[data-confirm-tag-edit]:not([data-musicbrainz-choice])').hidden = asking;
  modal.querySelector('[data-musicbrainz-choice="continue"]').hidden = !asking;
  // Unlinking also needs match review (row 10).
  modal.querySelector('[data-musicbrainz-choice="unlink"]').hidden = !asking
    || window.AlbumHavenCapabilities?.allows?.('library.metadata_matches.review') !== true;
  return asking;
}
