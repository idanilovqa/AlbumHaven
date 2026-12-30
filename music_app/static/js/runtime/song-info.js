// Song info (Delivery 5): a track's song, meaning the work, every version of it in the
// library, covers, related works and other releases. Built from the shared form dialog (a widget that expands to the
// whole screen; a bottom sheet on phones), section headings, alerts, compact tables and service links.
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

// How a related recording stands to this one: [when this recording is that of the other, when the other is that of
// this one]. Never MusicBrainz's bare "edit", which reads as a button.
const SONG_INFO_RECORDING_RELATIONS = {
  edit: ['Full version', 'Shortened version'],
  'music video': ['Audio version', 'Music video'],
  remaster: ['Before remastering', 'Remaster'],
  remix: ['Original mix', 'Remix'],
};

function songInfoLinkHtml(url, name, variant) {
  return ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', href: url, subject: name, text: name, variant });
}

function songInfoLineHtml(label, contentHtml) {
  return `<p class="song-info__line">${label ? `<span class="song-info__label">${escapeHtml(label)}</span>` : ''}${contentHtml}</p>`;
}

function songInfoTextHtml(value) {
  return value ? `<span>${escapeHtml(value)}</span>` : '';
}

// A recording or cover with its artist on one line: the title, a muted "by", the artist (and what else tells it apart).
function songInfoByHtml(artist, ...rest) {
  const text = [artist, ...rest].filter(Boolean).join(' • ');
  return artist ? `<span class="song-info__label">by</span>${songInfoTextHtml(text)}` : songInfoTextHtml(text);
}

// Opens a song's own page: a track, or the song-th song inside a track's file.
function songInfoOpenerHtml(trackId, song, title) {
  return ButtonComponent.renderButton({ label: title || 'Untitled', className: 'ui-text-link',
    attributes: { 'data-open-song-info': trackId, ...(song ? { 'data-song-info-song': song } : {}) } });
}

// Every row of a list has one shape: the MusicBrainz icon link, then the title. A song of the library opens its own
// page from its title; a row without a MusicBrainz address has no icon and never the service's name in its place.
function songInfoSongHtml(item) {
  const title = item.title || 'Untitled';
  const icon = ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', href: item.url, subject: title });
  return `${icon}${item.track_id ? songInfoOpenerHtml(item.track_id, null, title) : songInfoTextHtml(title)}`;
}

// A row of the facts table: what it is, its value, and the MusicBrainz badge link at the right where it has an address.
function songInfoFact(label, valueHtml, url = '', subject = '') {
  return { label, valueHtml, linkHtml: url ? ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', href: url, subject }) : '' };
}

// A song (work): its name, an English name, then every credit MusicBrainz keeps apart on a row of its own.
function songInfoWorkFacts(work) {
  const credits = new Map();
  (work.credits || []).forEach((credit) => credits.set(credit.role, [...(credits.get(credit.role) || []), credit.name]));
  return [
    songInfoFact('Song', `${songInfoLinkHtml(work.url, work.title, 'text')}${songInfoTextHtml(work.disambiguation)}${
      work.type ? buildStatusBadgeHtml({ label: work.type, size: 'compact' }) : ''}${
      (work.attributes || []).includes('partial') ? buildStatusBadgeHtml({ label: 'Partial', size: 'compact' }) : ''}${
      work.inferred ? buildStatusBadgeHtml({ label: 'Inferred', variant: 'warning', size: 'compact',
        title: 'MusicBrainz does not link this recording to a work. The artist and title match recordings it does link.' }) : ''}`, work.url, work.title),
    ...(work.english_title && work.english_title !== work.title
      ? [songInfoFact('English name from MusicBrainz', `<span class="song-info__translation">${escapeHtml(work.english_title)}</span>`)] : []),
    ...[...credits].map(([role, names]) => songInfoFact(role.charAt(0).toUpperCase() + role.slice(1), songInfoTextHtml(names.join(', ')))),
  ];
}

// The top block: the recording, the song and its credits, as one table of the shared kind.
function songInfoFactsHtml(page) {
  const { recording } = page;
  const facts = [
    ...(recording ? [songInfoFact('Recording', `${songInfoLinkHtml(recording.url, recording.title, 'text')}${
      songInfoByHtml(recording.artist_credit, recording.disambiguation, formatTrackDuration((recording.length_ms || 0) / 1000))}${
      page.decision_source === 'manual' ? buildStatusBadgeHtml({ label: 'Set by hand', size: 'compact' }) : ''}`, recording.url, recording.title)] : []),
    ...page.works.flatMap(songInfoWorkFacts),
  ];
  if (!facts.length) return '';
  return buildCompactDataTable({
    id: 'song-info-facts', ariaLabel: 'Recording and song', headers: 'absent', frame: 'outline',
    columns: '132px minmax(0, 1fr) 32px', mobile: 'grouped', mobileColumns: '104px minmax(0, 1fr) 24px',
    columnsConfig: [{ key: 'label', label: 'What' }, { key: 'value', label: 'Value' }, { key: 'link', label: 'MusicBrainz' }],
    rows: facts.map((fact, index) => ({ key: `${index}`, cells: {
      label: { content: `<span class="song-info__label">${escapeHtml(fact.label)}</span>` },
      value: { content: `<span class="song-info__line">${fact.valueHtml}</span>` },
      link: { content: fact.linkHtml },
    } })),
  });
}

// Every version in the library: the album it is on as the shared wide tree item (art, album, artist and year, then
// what kind of version it is and its length). A row plays its song; the album's name on it opens the album, and so
// does the whole row where nothing can be played from here.
function songInfoVersionsHtml(page) {
  if (!page.versions.length) return '';
  const items = page.versions.map((version) => {
    const label = version.album_title || 'Untitled album';
    const marks = `${version.this_track ? buildStatusBadgeHtml({ label: 'This track', variant: 'info', size: 'compact' }) : ''}${
      version.song ? buildStatusBadgeHtml({ label: `At ${formatTrackDuration(version.start_seconds) || '0:00'}`, size: 'compact',
        title: 'Where the song starts in its file, which holds several songs' }) : ''}${
      buildStatusBadgeHtml({ label: SONG_INFO_KINDS[version.kind] || 'Studio', size: 'compact',
        title: version.same_recording ? 'The same recording as this track' : 'Another recording of the song' })}${
      version.inferred ? buildStatusBadgeHtml({ label: 'Inferred', variant: 'warning', size: 'compact' }) : ''}<span class="song-info__length">${
      escapeHtml(formatTrackDuration(version.duration_seconds) || '')}</span>`;
    return window.NavigationTree.renderItem({
      variant: 'wide', action: true, key: `${version.track_id}:${version.song || 0}`, label, selected: version.this_track === true,
      subtitle: [version.artist, String(version.date || '').slice(0, 4)].filter(Boolean).join(' \u2022 '),
      artworkHtml: buildUtilityAlbumArtbox({ key: version.album_key, name: label, album_artist: version.artist,
        cover_ref: version.cover_ref, cover_revision: version.cover_revision }, { label: `Artwork for ${label}` }),
      trailingHtml: `<span class="song-info__marks">${marks}</span>`,
      attributes: { 'data-song-info-album': version.album_key, 'data-song-info-album-title': version.album_title || '',
        ...(version.play?.path ? { 'data-song-info-play': version.play.path, 'data-song-info-title': version.title || '',
          'data-song-info-track': version.play.track_id || '', 'data-song-info-format': version.play.file_format || '',
          'data-song-info-artist': version.artist || '', 'data-song-info-cover': version.cover_ref || '',
          'data-song-info-seconds': String(version.duration_seconds || 0), 'data-song-info-start': String(version.start_seconds || 0) } : {}) },
    });
  }).join('');
  return `${buildUtilitySectionHeading(songInfoCountTitle('In your library', page.versions, page.version_count))}
    <nav class="navigation-tree navigation-tree--choice" aria-label="Versions in your library">${items}</nav>`;
}

// A file that holds several songs lists them, each with where it starts; a song opens its own page.
function songInfoFileSongsHtml(page) {
  if (!page.file_songs?.length) return '';
  const table = buildCompactDataTable({
    id: 'song-info-file-songs', ariaLabel: 'Songs in this file', headers: 'visible', frame: 'outline',
    columns: '32px minmax(0, 1fr) 64px 54px', mobile: 'grouped', mobileColumns: '24px minmax(0, 1fr) 48px 44px',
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
  if (!groups.size) return '';
  return `${buildUtilitySectionHeading('Relationships')}${[...groups].map(([label, items]) => (
    `${buildUtilitySubsectionLabel(label)}${items.map((item) => songInfoLineHtml('', `${songInfoSongHtml(item)}${songInfoByHtml(item.artist_credit)}`)).join('')}`)).join('')}`;
}

// Recordings MusicBrainz relates to this one: each with its artist, the release it comes from and its year where
// those are known, and how it stands to this recording.
function songInfoRecordingRelationsHtml(page) {
  if (!page.recording_relations.length) return '';
  const mark = (item) => SONG_INFO_RECORDING_RELATIONS[item.relation]?.[item.direction === 'forward' ? 0 : 1]
    || `${item.relation.charAt(0).toUpperCase()}${item.relation.slice(1)}`;
  const table = buildCompactDataTable({
    id: 'song-info-related-recordings', ariaLabel: 'Related recordings', headers: 'absent', frame: 'outline',
    columns: '32px minmax(0, 1fr) auto', mobile: 'grouped', mobileColumns: '24px minmax(0, 1fr) auto',
    columnsConfig: [{ key: 'link', label: 'MusicBrainz' }, { key: 'recording', label: 'Recording' }, { key: 'relation', label: 'Relation' }],
    rows: page.recording_relations.map((item) => ({ key: `${item.mbid}:${item.relation}:${item.direction}`, cells: {
      link: { content: ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', href: item.url, subject: item.title || 'the recording' }) },
      recording: { content: `<span class="utility-detail-stack">${songInfoTextHtml(item.title || 'Untitled')}<span class="song-info__label">${
        escapeHtml([item.artist_credit, item.release_title, item.year].filter(Boolean).join(' \u2022 '))}</span></span>` },
      relation: { content: `${buildStatusBadgeHtml({ label: mark(item), size: 'compact' })}${
        item.video && item.relation !== 'music video' ? buildStatusBadgeHtml({ label: 'Video', size: 'compact' }) : ''}` },
    } })),
  });
  return `${buildUtilitySectionHeading(songInfoCountTitle('Related recordings', page.recording_relations, 0))}${table}`;
}

function buildSongInfoHtml(page) {
  const { track } = page;
  // The file itself is no one recording when its songs are listed: that is no problem to report.
  const alert = page.state === 'matched' || (page.reason === 'joined_track' && page.file_songs?.length) ? '' : buildOnPageAlertHtml({ severity: 'info', role: 'status', dialog: true,
    message: page.state === 'pending' ? 'This track has not been looked up on MusicBrainz yet.'
      : SONG_INFO_REASONS[page.reason] || 'This track’s MusicBrainz recording is not known.' });
  const waiting = page.details_pending ? buildOnPageAlertHtml({ severity: 'info', role: 'status', dialog: true, actionsPlacement: 'inline',
    message: page.can_request ? 'MusicBrainz is being asked for more about this song.'
      : 'MusicBrainz was not asked for more about this song yet. It is asked when someone who may request lookups opens this song.',
    // Only an asked question has an answer to refresh for.
    actionsHtml: page.can_request ? ButtonComponent.renderButton({ label: 'Refresh', size: 'small', attributes: { 'data-song-info-refresh': '1' } }) : '' }) : '';
  const covers = page.covers.length ? `${buildUtilitySectionHeading(songInfoCountTitle('Covers by other artists', page.covers, page.cover_count))}${
    page.covers.map((item) => songInfoLineHtml('', `${songInfoSongHtml(item)}${songInfoByHtml(item.artist_credit, item.date)}`)).join('')}` : '';
  const releases = page.releases.length ? `${buildUtilitySectionHeading(songInfoCountTitle('Releases with this recording', page.releases, page.release_count))}${
    page.releases.map((item) => songInfoLineHtml('', `${songInfoLinkHtml(item.url, item.title)}${
      songInfoTextHtml([item.artist_credit, item.date, item.country, item.type].filter(Boolean).join(' • '))}${
      item.local ? buildStatusBadgeHtml({ label: 'In your library', size: 'compact' }) : ''}`)).join('')}` : '';
  return `<div class="song-info">
    ${track.translated_title && !page.works.some((work) => work.english_title === track.translated_title) ? songInfoLineHtml('English name from MusicBrainz', `<span class="song-info__translation">${escapeHtml(track.translated_title)}</span>`) : ''}
    ${track.machine_title ? songInfoLineHtml('Machine translation', `<span class="song-info__translation">${escapeHtml(track.machine_title)}</span>`) : ''}
    ${alert}${waiting}
    ${songInfoFactsHtml(page)}
    ${songInfoFileSongsHtml(page)}${songInfoVersionsHtml(page)}${songInfoRecordingRelationsHtml(page)}${covers}${songInfoRelatedHtml(page)}${releases}
    ${page.can_review && !track.song ? songInfoCorrectionHtml(page) : ''}
  </div>`;
}

// A reviewer names the recording of a track: one of those the album's release has (the shared list of suggested
// links, each with its place and length as evidence), or a pasted one (the shared link field), with one click to
// each service's search.
function songInfoCorrectionHtml(page) {
  const { track } = page;
  return `${buildUtilitySectionHeading('Correct the recording')}${buildDetailSuggestedLinksHtml({
    id: 'song-info-candidates', ariaLabel: 'Recordings on the album\u2019s MusicBrainz release', inputName: 'song-info-candidate',
    heading: 'Recordings on the album\u2019s MusicBrainz release',
    rows: (page.candidates || []).map((item) => ({ value: item.mbid, name: item.title, facts: item.artist_credit, url: item.url,
      evidence: [`Place ${item.disc}.${item.position}`, formatTrackDuration(item.duration_seconds)] })) })}
    ${buildDetailLinkFieldHtml({ id: 'song-info-recording', kind: 'musicbrainz-recording', label: 'MusicBrainz recording URL or MBID',
    placeholder: 'Paste recording URL or MBID', attribute: 'data-song-info-recording' })}
    ${buildDetailSearchLinksHtml({ artist: track.artist, title: track.title, type: 'recording' })}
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
    // The sub-line under the song's name: artist, album and the track's number.
    description: [page.track.artist, page.track.album_title, page.track.track_number ? `track ${page.track.track_number}` : '',
      page.track.start_seconds == null ? '' : `starts at ${formatTrackDuration(page.track.start_seconds) || '0:00'} in its file`].filter(Boolean).join(' · '),
    mode: 'reading', expandable: true, phoneSheet: true, contentHtml: buildSongInfoHtml(page),
    // Closed by hand: an answer still on its way opens nothing.
    onClose: () => { songInfoLoad += 1; },
    // The dialog's content element outlives it and its first child does not: one listener per page shown.
    onMount: (content) => {
      content.firstElementChild.addEventListener('click', (event) => handleSongInfoClick(event, content, page));
      // A pasted recording shows the badge that opens it, at the field's right.
      content.firstElementChild.addEventListener('input', (event) => { if (event.target?.matches?.('[data-song-info-recording]')) syncDetailLinkField(event.target); });
    } });
  songInfoDialog = activeAppFormDialog;
}

async function handleSongInfoClick(event, content, page) {
  const trackId = page.track.track_id;
  const song = event.target.closest?.('[data-open-song-info]');
  const album = event.target.closest?.('[data-song-info-album]');
  if (song) { event.stopPropagation(); await openSongInfo(song.dataset.openSongInfo, song.dataset.songInfoSong || null); return; }
  if (album) {
    event.stopPropagation();
    if (album.dataset.songInfoPlay && !event.target.closest?.('.utility-list-item-title')) playSongInfoVersion(album.dataset);
    else openSongInfoAlbum(album.dataset);
    return;
  }
  if (event.target.closest?.('[data-song-info-refresh]')) { await openSongInfo(trackId, page.track.song); return; }
  if (event.target.closest?.('[data-song-info-propose]')) { await proposeSongInfoTags(trackId); return; }
  const clear = event.target.closest?.('[data-song-info-clear]');
  const save = event.target.closest?.('[data-song-info-save]');
  // One change at a time: a second click while the first is on its way would race it.
  if ((!clear && !save) || songInfoSaving) return;
  songInfoSaving = true;
  const helper = content.querySelector('[data-detail-link-helper]');
  const button = clear || save;
  // What is saved: the pasted recording, else the one picked from the release's.
  const named = save ? content.querySelector('[data-song-info-recording]').value.trim()
    || content.querySelector('[data-detail-suggestion]:checked')?.value || '' : '';
  if (save && !named) { songInfoSaving = false; helper.textContent = 'Pick a recording above or paste one.'; return; }
  ButtonComponent.setBusy(button, true);
  helper.textContent = save ? 'Checking with MusicBrainz…' : '';
  try {
    await saveSongInfoRecording(trackId, clear ? { clear: true }
      : { recording: named });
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

// Plays a version from its row, from where the song starts in its file. It plays alone: no album queue follows it.
function playSongInfoVersion(row) {
  const path = row.songInfoPlay;
  state.player.playbackQueue = null;
  const start = Number(row.songInfoStart) || 0;
  // As an album row names its track: the id names it to the stream, the format says how its file is sent.
  void playTrackFromPayload({ src: playerTrackSource({ path }), path, trackId: row.songInfoTrack || '', fileFormat: row.songInfoFormat || '',
    title: row.songInfoTitle || 'Track', artist: row.songInfoArtist || '',
    album: row.songInfoAlbumTitle || '', coverRef: row.songInfoCover || '', durationSeconds: Number(row.songInfoSeconds) || 0,
  }, start ? { startSeconds: start } : {}).catch(() => showToast('The song could not be played.', 'error', 3200));
}

function openSongInfoAlbum({ songInfoAlbum: key, songInfoAlbumTitle: title }) {
  activeAppFormDialog?.close?.();
  // The window is titled from name while its details load.
  openTrackModal({ album_key: key, key, name: title || '', preview_only: true, tracks: [] }, { foreground: true });
}

function handleSongInfoTriggerClick(event) {
  const trigger = event.target.closest?.('[data-open-song-info]');
  if (!trigger) return false;
  event.preventDefault();
  void openSongInfo(trigger.dataset.openSongInfo);
  return true;
}
