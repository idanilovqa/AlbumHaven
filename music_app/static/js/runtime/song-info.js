// Song info (Delivery 5): the "i" of a track row opens its song, meaning the work, every version of it in the
// library, covers, related works and other releases. Built from the shared form dialog (a widget that expands to the
// whole screen; a bottom sheet on phones), section headings, alerts, compact tables and service links.
const SONG_INFO_SWIPE_PX = 48;
const SONG_INFO_REASONS = {
  album_undecided: 'The album has no MusicBrainz release yet, so its songs are not known either.',
  edition_undecided: 'The album’s MusicBrainz editions have different recordings of this track.',
  not_on_release: 'The album’s MusicBrainz release has no track like this one.',
  position_unclear: 'This file’s place on the MusicBrainz release is unclear.',
  joined_track: 'This file holds more than one track of the MusicBrainz release.',
  length_conflict: 'The recording at this place on the MusicBrainz release has another length.',
  title_conflict: 'The recording at this place on the MusicBrainz release has another title.',
  credit_conflict: 'The recording at this place on the MusicBrainz release is by another artist.',
  recording_missing: 'The album’s MusicBrainz release has no track at this file’s place.',
  release_missing: 'MusicBrainz no longer has the album’s release.',
  provider_unavailable: 'MusicBrainz did not answer. It will be asked again.',
  mirror_catching_up: 'MusicBrainz does not know the album’s release yet. It will be asked again.',
  provider_exhausted: 'MusicBrainz did not answer in several attempts. It is asked again when the album changes or at the next Sync.',
};
const SONG_INFO_KINDS = { live: 'Live', demo: 'Demo', remix: 'Remix', studio: 'Studio' };
// [as the work's own statement, as the other work's].
const SONG_INFO_WORK_RELATIONS = {
  part_of: ['Part of', 'Parts'],
  based_on: ['Based on', 'Basis for'],
  arrangement_of: ['Arrangement of', 'Arrangements'],
  medley_of: ['Medley of', 'In medleys'],
};

// Album Details' column: the button at desktop widths; on phones a left swipe on the row uncovers it (CSS).
const SONG_INFO_COLUMN = {
  key: 'song-info', label: 'Song info', header: 'absent', width: 'var(--album-track-table-info-column, 28px)', action: true,
  // The track's own number: its trackId is the file's opaque reference.
  cell: (track) => (/^[1-9][0-9]*$/.test(track.localTrackId || '') ? ButtonComponent.renderActionButton({
    icon: 'info', ariaLabel: `Song info: ${track.title || 'track'}`, title: 'Song info', size: 'small', presentation: 'bare',
    className: 'album-track-table__song-info', attributes: { 'data-open-song-info': track.localTrackId } }) : ''),
};

function songInfoLinkHtml(url, name, text = name) {
  return ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', href: url, subject: name, text });
}

function songInfoLineHtml(label, contentHtml) {
  return `<p class="song-info__line">${label ? `<span class="song-info__label">${escapeHtml(label)}</span>` : ''}${contentHtml}</p>`;
}

function songInfoTextHtml(value) {
  return value ? `<span>${escapeHtml(value)}</span>` : '';
}

// Opens a song's own page: a track, or the song-th song inside a track's file.
function songInfoOpenerHtml(trackId, song, title) {
  return ButtonComponent.renderButton({ label: title || 'Untitled', className: 'ui-text-link',
    attributes: { 'data-open-song-info': trackId, ...(song ? { 'data-song-info-song': song } : {}) } });
}

// A song of the library opens its own page here, beside its MusicBrainz link; any other is that link alone.
function songInfoSongHtml(item) {
  return `${item.track_id ? songInfoOpenerHtml(item.track_id, null, item.title) : ''}${
    songInfoLinkHtml(item.url, item.title, item.track_id ? 'MusicBrainz' : item.title)}`;
}

function songInfoWorkHtml(work) {
  const credits = new Map();
  (work.credits || []).forEach((credit) => credits.set(credit.role, [...(credits.get(credit.role) || []), credit.name]));
  return `<div class="song-info__work">
    ${songInfoLineHtml('', `${songInfoLinkHtml(work.url, work.title)}${songInfoTextHtml(work.disambiguation)}${
    work.type ? buildStatusBadgeHtml({ label: work.type, size: 'compact' }) : ''}${
    (work.attributes || []).includes('partial') ? buildStatusBadgeHtml({ label: 'Partial', size: 'compact' }) : ''}${
    work.inferred ? buildStatusBadgeHtml({ label: 'Inferred', variant: 'warning', size: 'compact',
      title: 'MusicBrainz does not link this recording to a work. The artist and title match recordings it does link.' }) : ''}`)}
    ${work.english_title && work.english_title !== work.title
    ? songInfoLineHtml('English name from MusicBrainz', `<span class="song-info__translation">${escapeHtml(work.english_title)}</span>`) : ''}
    ${[...credits].map(([role, names]) => songInfoLineHtml(role.charAt(0).toUpperCase() + role.slice(1), songInfoTextHtml(names.join(', ')))).join('')}
  </div>`;
}

function songInfoVersionsHtml(page) {
  if (!page.versions.length) return '';
  const table = buildCompactDataTable({
    id: 'song-info-versions', ariaLabel: 'Versions in your library', headers: 'visible', frame: 'outline', mobile: 'stack',
    columns: 'minmax(0, 1.4fr) minmax(0, 1fr) 128px 84px 54px',
    columnsConfig: [{ key: 'album', label: 'Album' }, { key: 'artist', label: 'Artist' }, { key: 'kind', label: 'Version' },
      { key: 'date', label: 'Date' }, { key: 'length', label: 'Length' }],
    rows: page.versions.map((version) => ({
      key: `${version.track_id}:${version.song || 0}`,
      cells: {
        album: { content: `${ButtonComponent.renderButton({ label: version.album_title || 'Untitled album', className: 'ui-text-link', title: 'Open this album at the track',
          attributes: { 'data-song-info-album': version.album_key, 'data-song-info-album-title': version.album_title || '', 'data-song-info-track': version.track_id } })}${
          version.this_track ? buildStatusBadgeHtml({ label: 'This track', size: 'compact' }) : ''}${
          version.song ? buildStatusBadgeHtml({ label: `At ${formatTrackDuration(version.start_seconds) || '0:00'}`, size: 'compact',
            title: 'Where the song starts in its file, which holds several songs' }) : ''}` },
        artist: { content: escapeHtml(version.artist || '') },
        kind: { content: `${buildStatusBadgeHtml({ label: SONG_INFO_KINDS[version.kind] || 'Studio', size: 'compact',
          title: version.same_recording ? 'The same recording as this track' : 'Another recording of the song' })}${
          version.inferred ? buildStatusBadgeHtml({ label: 'Inferred', variant: 'warning', size: 'compact' }) : ''}` },
        date: { content: escapeHtml(version.date || '') },
        length: { content: escapeHtml(formatTrackDuration(version.duration_seconds) || '') },
      },
    })),
  });
  return `${buildUtilitySectionHeading(songInfoCountTitle('Versions in your library', page.versions, page.version_count))}${table}`;
}

// A file that holds several songs lists them, each with where it starts; a song opens its own page.
function songInfoFileSongsHtml(page) {
  if (!page.file_songs?.length) return '';
  const table = buildCompactDataTable({
    id: 'song-info-file-songs', ariaLabel: 'Songs in this file', headers: 'visible', frame: 'outline',
    columns: '32px minmax(0, 1fr) 64px 54px',
    columnsConfig: [{ key: 'number', label: '#' }, { key: 'title', label: 'Song' }, { key: 'start', label: 'Starts' },
      { key: 'length', label: 'Length' }],
    rows: page.file_songs.map((song) => ({
      key: String(song.song),
      cells: {
        number: { content: escapeHtml(song.song) },
        title: { content: `${songInfoOpenerHtml(page.track.track_id, song.song, song.title)}${
          song.song === page.track.song ? buildStatusBadgeHtml({ label: 'This song', size: 'compact' }) : ''}` },
        start: { content: escapeHtml(formatTrackDuration(song.start_seconds) || '0:00') },
        length: { content: escapeHtml(formatTrackDuration(song.duration_seconds) || '') },
      },
    })),
  });
  return `${buildUtilitySectionHeading(`Songs in this file (${page.file_songs.length})`)}${
    songInfoLineHtml('', songInfoTextHtml('Starts are worked out from the lengths MusicBrainz gives for the release.'))}${table}`;
}

function songInfoCountTitle(title, items, count) {
  return count > items.length ? `${title} (first ${items.length} of ${count})` : `${title} (${items.length})`;
}

function songInfoRelatedHtml(page) {
  const groups = new Map();
  page.related_works.forEach((item) => {
    const label = SONG_INFO_WORK_RELATIONS[item.relation]?.[item.direction === 'to' ? 0 : 1] || 'Related';
    groups.set(label, [...(groups.get(label) || []), item]);
  });
  page.recording_relations.forEach((item) => {
    const label = `Recording: ${item.relation}`;
    groups.set(label, [...(groups.get(label) || []), item]);
  });
  if (!groups.size) return '';
  return `${buildUtilitySectionHeading('Relationships')}${[...groups].map(([label, items]) => (
    `${buildUtilitySubsectionLabel(label)}${items.map((item) => songInfoLineHtml('', `${songInfoSongHtml(item)}${songInfoTextHtml(item.artist_credit)}`)).join('')}`)).join('')}`;
}

function buildSongInfoHtml(page) {
  const { track, recording } = page;
  // The file itself is no one recording when its songs are listed: that is no problem to report.
  const alert = page.state === 'matched' || (page.reason === 'joined_track' && page.file_songs?.length) ? '' : buildOnPageAlertHtml({ severity: 'info', role: 'status', className: 'on-page-alert--compact',
    message: page.state === 'pending' ? 'This track has not been looked up on MusicBrainz yet.'
      : SONG_INFO_REASONS[page.reason] || 'This track’s MusicBrainz recording is not known.' });
  const waiting = page.details_pending ? buildOnPageAlertHtml({ severity: 'info', role: 'status', className: 'on-page-alert--compact',
    message: page.can_request ? 'MusicBrainz is being asked for more about this song.'
      : 'MusicBrainz was not asked for more about this song yet. It is asked when someone who may request lookups opens this song.',
    // Only an asked question has an answer to refresh for.
    actionsHtml: page.can_request ? ButtonComponent.renderButton({ label: 'Refresh', size: 'small', attributes: { 'data-song-info-refresh': '1' } }) : '' }) : '';
  const covers = page.covers.length ? `${buildUtilitySectionHeading(songInfoCountTitle('Covers by other artists', page.covers, page.cover_count))}${
    page.covers.map((item) => songInfoLineHtml('', `${songInfoSongHtml(item)}${songInfoTextHtml([item.artist_credit, item.date].filter(Boolean).join(' • '))}`)).join('')}` : '';
  const releases = page.releases.length ? `${buildUtilitySectionHeading(songInfoCountTitle('Releases with this recording', page.releases, page.release_count))}${
    page.releases.map((item) => songInfoLineHtml('', `${songInfoLinkHtml(item.url, item.title)}${
      songInfoTextHtml([item.artist_credit, item.date, item.country, item.type].filter(Boolean).join(' • '))}${
      item.local ? buildStatusBadgeHtml({ label: 'In your library', size: 'compact' }) : ''}`)).join('')}` : '';
  return `<div class="song-info">
    ${track.translated_title ? songInfoLineHtml('English name from MusicBrainz', `<span class="song-info__translation">${escapeHtml(track.translated_title)}</span>`) : ''}
    ${track.machine_title ? songInfoLineHtml('Machine translation', `<span class="song-info__translation">${escapeHtml(track.machine_title)}</span>`) : ''}
    ${alert}${waiting}
    ${recording ? songInfoLineHtml('Recording', `${songInfoLinkHtml(recording.url, recording.title)}${
    songInfoTextHtml([recording.artist_credit, recording.disambiguation].filter(Boolean).join(' • '))}${
    page.decision_source === 'manual' ? buildStatusBadgeHtml({ label: 'Set by hand', size: 'compact' }) : ''}`) : ''}
    ${page.works.length ? `${buildUtilitySectionHeading('Song')}${page.works.map(songInfoWorkHtml).join('')}` : ''}
    ${songInfoFileSongsHtml(page)}${songInfoVersionsHtml(page)}${covers}${songInfoRelatedHtml(page)}${releases}
    ${page.can_review && !track.song ? songInfoCorrectionHtml(page) : ''}
    ${recording && typeof buildContributionButtonHtml === 'function' ? buildContributionButtonHtml('track_id', track.track_id) : ''}
  </div>`;
}

// The recordings the album's release has for a track without one: a reviewer picks instead of pasting an ID.
function songInfoCandidatesHtml(page) {
  if (!page.candidates?.length) return '';
  return `${buildUtilitySubsectionLabel('Recordings on the album’s MusicBrainz release')}${page.candidates.map((item) => songInfoLineHtml('',
    `${songInfoLinkHtml(item.url, item.title)}${songInfoTextHtml([item.artist_credit, `${item.disc}.${item.position}`,
      formatTrackDuration(item.duration_seconds)].filter(Boolean).join(' • '))}${ButtonComponent.renderButton({
      label: 'Use this recording', size: 'small', attributes: { 'data-song-info-candidate': item.mbid } })}`)).join('')}`;
}

function songInfoCorrectionHtml(page) {
  return `${buildUtilitySectionHeading('Correct the recording')}${songInfoCandidatesHtml(page)}
    <label class="musicbrainz-manual-field-label" for="song-info-recording">MusicBrainz recording URL or MBID</label>
    <div class="search-field musicbrainz-manual-field"><div class="search-field-control ui-input-action">
      <input id="song-info-recording" type="search" autocomplete="off" spellcheck="false" placeholder="Paste recording URL or MBID" data-song-info-recording>
    </div></div>
    <div class="musicbrainz-manual-helper" role="status" aria-live="polite" data-song-info-helper></div>
    <div class="song-info__actions">${ButtonComponent.renderButton({ label: 'Save recording', size: 'small', attributes: { 'data-song-info-save': '1' } })}${
    page.decision_source === 'manual' ? ButtonComponent.renderButton({ label: 'Use automatic match', size: 'small', attributes: { 'data-song-info-clear': '1' } }) : ''}</div>
    ${page.tags_proposable ? `${buildUtilitySectionHeading('Tags')}<div class="song-info__actions">${ButtonComponent.renderButton({
    label: 'Propose album tags', size: 'small', title: 'Lists recording and work IDs, composers and lyricists in the Edits Queue for approval',
    attributes: { 'data-song-info-propose': '1' } })}</div>` : ''}`;
}

// Names a song inside a track's file by its number there; a track that is one song needs none.
function songInfoQuery(song) {
  return song ? `?song=${encodeURIComponent(song)}` : '';
}

async function readSongInfo(trackId, song) {
  const response = await fetch(`/api/songs/${encodeURIComponent(trackId)}${songInfoQuery(song)}`, { headers: { Accept: 'application/json' } });
  if (!response.ok) {
    // What the server says of a track or a feature that is not there; anything else is worth another try.
    const answer = response.status === 404 ? await response.json().catch(() => ({})) : {};
    throw new Error(answer?.detail || 'Song info is unavailable. Try again shortly.');
  }
  return response.json();
}

async function saveSongInfoRecording(trackId, change) {
  const response = await fetch(`/api/songs/${encodeURIComponent(trackId)}/recording`, { method: 'PUT',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(change) });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer?.detail || 'The recording was not saved. Try again shortly.');
}

// Once each time a song is opened or refreshed: what MusicBrainz was not asked about yet is queued. The page never
// polls for it.
async function requestSongInfoDetails(page) {
  if (!page.details_pending || !page.can_request) return;
  await fetch(`/api/songs/${encodeURIComponent(page.track.track_id)}/lookup${songInfoQuery(page.track.song)}`, { method: 'POST', headers: { Accept: 'application/json' } })
    .catch(() => {});
}

async function proposeSongInfoTags(trackId) {
  const response = await fetch(`/api/songs/${encodeURIComponent(trackId)}/tag-proposals`, { method: 'POST', headers: { Accept: 'application/json' } })
    .catch(() => null);
  showToast(response?.ok ? 'The Edits Queue will list this album’s MusicBrainz tags for approval.'
    : 'The tags were not requested. Try again shortly.', response?.ok ? 'success' : 'error', 3200);
}

let songInfoLoad = 0;
let songInfoAlbumTrack = null;
let songInfoDialog = null;
let songInfoSaving = false;

async function openSongInfo(trackId, song = null) {
  const load = ++songInfoLoad;
  let page;
  try { page = await readSongInfo(trackId, song); } catch (error) {
    if (load === songInfoLoad) showToast(error.message, 'error', 3200);
    return false;
  }
  // Another song was asked for since, or another dialog was opened: that one is not closed under its user.
  if (load !== songInfoLoad || (activeAppFormDialog && activeAppFormDialog !== songInfoDialog)) return false;
  activeAppFormDialog?.close?.();
  void requestSongInfoDetails(page);
  void showAppFormDialog({ title: page.track.title || 'Song info',
    description: [page.track.artist, page.track.album_title,
      page.track.start_seconds == null ? '' : `starts at ${formatTrackDuration(page.track.start_seconds) || '0:00'} in its file`].filter(Boolean).join(' • '),
    mode: 'reading', expandable: true, phoneSheet: true, contentHtml: buildSongInfoHtml(page),
    // Closed by hand: an answer still on its way opens nothing.
    onClose: () => { songInfoLoad += 1; },
    // The dialog's content element outlives it and its first child does not: one listener per page shown.
    onMount: (content) => content.firstElementChild.addEventListener('click', (event) => handleSongInfoClick(event, content, page)) });
  songInfoDialog = activeAppFormDialog;
}

async function handleSongInfoClick(event, content, page) {
  const trackId = page.track.track_id;
  const song = event.target.closest?.('[data-open-song-info]');
  const album = event.target.closest?.('[data-song-info-album]');
  if (song) { event.stopPropagation(); await openSongInfo(song.dataset.openSongInfo, song.dataset.songInfoSong || null); return; }
  if (album) { event.stopPropagation(); openSongInfoAlbum(album.dataset); return; }
  if (event.target.closest?.('[data-song-info-refresh]')) { await openSongInfo(trackId, page.track.song); return; }
  if (event.target.closest?.('[data-song-info-propose]')) { await proposeSongInfoTags(trackId); return; }
  const clear = event.target.closest?.('[data-song-info-clear]');
  const picked = event.target.closest?.('[data-song-info-candidate]');
  const save = picked || event.target.closest?.('[data-song-info-save]');
  // One change at a time: a second click while the first is on its way would race it.
  if ((!clear && !save) || songInfoSaving) return;
  songInfoSaving = true;
  const helper = content.querySelector('[data-song-info-helper]');
  const button = clear || save;
  ButtonComponent.setBusy(button, true);
  helper.textContent = save ? 'Checking with MusicBrainz…' : '';
  try {
    await saveSongInfoRecording(trackId, clear ? { clear: true }
      : { recording: picked ? picked.dataset.songInfoCandidate : content.querySelector('[data-song-info-recording]').value.trim() });
    songInfoSaving = false;
    // Closed meanwhile: it stays closed.
    if (!button.isConnected) return;
    await openSongInfo(trackId);
    // Saved, and the page could not be read again: it stays, and says so.
    if (button.isConnected) { helper.textContent = 'Saved. Close and open Song info to see it.'; ButtonComponent.setBusy(button, false); }
  } catch (error) {
    helper.textContent = error.message;
    ButtonComponent.setBusy(button, false);
  } finally {
    songInfoSaving = false;
  }
}

function openSongInfoAlbum({ songInfoAlbum: key, songInfoAlbumTitle: title, songInfoTrack: trackId }) {
  activeAppFormDialog?.close?.();
  songInfoAlbumTrack = { key, trackId, until: 0 };
  // The album already on screen is not opened again: the track is shown in it.
  const modal = typeof getTrackModalElements === 'function' ? getTrackModalElements() : null;
  if (modal?.overlay && !modal.overlay.hidden && modal.list?.querySelector(`[data-open-song-info="${trackId}"]`)) {
    revealSongInfoTrack(modal.list, key);
    return;
  }
  // The window is titled from name while its details load.
  openTrackModal({ album_key: key, key, name: title || '', preview_only: true, tracks: [] }, { foreground: true });
}

// Album Details drew its rows: the version it was opened at comes into view and blinks, again after a redraw.
function revealSongInfoTrack(list, albumKey) {
  const wanted = songInfoAlbumTrack;
  if (!wanted) return;
  if (wanted.key !== albumKey) { songInfoAlbumTrack = null; return; }
  const row = list?.querySelector(`[data-open-song-info="${wanted.trackId}"]`)?.closest('[data-track-row-path]');
  if (!row) return;
  wanted.until ||= Date.now() + ALBUM_TRACK_TABLE_FOUND_FLASH_MS;
  scheduleBrowserAnimationFrame(() => {
    if (!flashAlbumTrackTableFoundRow(row, wanted.until) && songInfoAlbumTrack === wanted) songInfoAlbumTrack = null;
  });
}

function handleSongInfoTriggerClick(event) {
  const trigger = event.target.closest?.('[data-open-song-info]');
  if (!trigger) return false;
  event.preventDefault();
  trigger.closest('[data-song-info-swiped]')?.removeAttribute('data-song-info-swiped');
  void openSongInfo(trigger.dataset.openSongInfo);
  return true;
}

// Phones: a left swipe on a track row uncovers its "i"; a right swipe, or a swipe on another row, covers it.
function bindSongInfoSwipe(root) {
  let start = null;
  root.addEventListener('touchstart', (event) => {
    const row = event.touches.length === 1 ? event.target.closest?.('.album-track-table__row') : null;
    start = row?.querySelector('[data-open-song-info]')
      ? { row, x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
  }, { passive: true });
  root.addEventListener('touchcancel', () => { start = null; }, { passive: true });
  root.addEventListener('touchend', (event) => {
    const origin = start;
    start = null;
    if (!origin || event.touches.length) return;
    const dx = event.changedTouches[0].clientX - origin.x;
    if (Math.abs(dx) < SONG_INFO_SWIPE_PX || Math.abs(dx) < Math.abs(event.changedTouches[0].clientY - origin.y) * 1.5) return;
    // The swipe is no tap on the row.
    event.preventDefault();
    root.querySelector('[data-song-info-swiped]')?.removeAttribute('data-song-info-swiped');
    if (dx < 0) origin.row.setAttribute('data-song-info-swiped', '1');
  }, { passive: false });
}
