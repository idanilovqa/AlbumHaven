// MusicBrainz Info (album menu): one album's MusicBrainz release group or release, verified as it is typed
// and saved only on Save. Built from the shared form dialog (a bottom sheet on phones), section heading,
// OnPageAlert, the MusicBrainz manual field, the identity table and ExternalServiceLink.
const MUSICBRAINZ_INFO_VERIFY_DELAY_MS = 350;
const MUSICBRAINZ_INFO_HINT = 'Paste a MusicBrainz release group or release page URL or MBID.';

function musicBrainzInfoLinkHtml(service, page, id, name) {
  return ButtonComponent.renderExternalServiceLink({ service, href: `https://musicbrainz.org/${page}/${id}`, subject: name, text: name });
}

// A sentence with links in it: strings are text, arrays are [service, page, id, name].
function musicBrainzInfoLineHtml(parts) {
  return `<p class="musicbrainz-info__line">${parts.map((part) => (Array.isArray(part)
    ? musicBrainzInfoLinkHtml(...part) : `<span>${escapeHtml(part)}</span>`)).join('')}</p>`;
}

// A pasted page address says which page it is. A bare MBID does not: it has no page until the app knows its kind.
function musicBrainzInfoReferenceUrl(value) {
  const link = String(value || '').trim()
    .match(/^(?:https?:\/\/)?(?:[a-z0-9-]+\.)?musicbrainz\.org\/(release-group|release)\/([0-9a-f-]{36})(?:[/?#].*)?$/i);
  return link ? `https://musicbrainz.org/${link[1].toLowerCase()}/${link[2].toLowerCase()}` : '';
}

// Any other web page: never a value of the MusicBrainz field.
function musicBrainzInfoWebUrl(value) {
  const text = String(value || '').trim();
  return /^https?:\/\/[^\s"'<>]+$/i.test(text) && !/^https?:\/\/([a-z0-9-]+\.)*musicbrainz\.org(\/|$)/i.test(text) ? text : '';
}

// ``known`` is what the app knows the field's ID to be: the album's stored release, or a verified answer.
function musicBrainzInfoFieldActionHtml(value, known = null) {
  const url = known ? `https://musicbrainz.org/${known.release_mbid ? 'release' : 'release-group'}/${
    known.release_mbid || known.release_group_mbid}` : musicBrainzInfoReferenceUrl(value);
  return buildMusicBrainzExternalLinkHtml(url, 'Open entered release on MusicBrainz', {
    disabled: !url, className: 'search-field-button', title: 'Open release page',
    disabledTitle: 'Enter a valid release group or release URL or MBID first' });
}

// A credit's artists as links, with the credit's own joining words between them.
function musicBrainzInfoCreditParts(credits) {
  const credited = (credits || []).filter((credit) => credit.artist_mbid);
  return credited.flatMap((credit, index) => [
    ['musicbrainz', 'artist', credit.artist_mbid, credit.artist_name || credit.name],
    ...(index < credited.length - 1 && String(credit.join_phrase || '').trim() ? [String(credit.join_phrase).trim()] : []),
  ]);
}

// A release and its artist, as the sheet under the field shows them. ``artists``: links and words between them.
function musicBrainzInfoSheetHtml(release, artists, note = '') {
  const part = (item) => (Array.isArray(item) ? musicBrainzInfoLinkHtml(...item) : `<span>${escapeHtml(item)}</span>`);
  const [page, id] = release?.release_mbid ? ['release', release.release_mbid] : ['release-group', release?.release_group_mbid];
  return buildFactSheetHtml({ id: 'musicbrainz-info-release', label: 'MusicBrainz release', facts: [
    ['Release', release && `${musicBrainzInfoLinkHtml('musicbrainz', page, id, release.title)}${release.year ? `<small>${escapeHtml(release.year)}</small>` : ''}`],
    ['Artist', `${artists.map(part).join('')}${note ? `<small>${escapeHtml(note)}</small>` : ''}`],
  ] });
}

const MUSICBRAINZ_INFO_NO_ARTIST = 'No MusicBrainz artist match was found';

function musicBrainzInfoStoredHtml({ release, identity, credits }) {
  if (identity) {
    return musicBrainzInfoSheetHtml(release, [['musicbrainz', 'artist', identity.artist_mbid, identity.name]], identity.disambiguation);
  }
  // Without an artist of the album's own, the artists its release credits.
  const credited = musicBrainzInfoCreditParts(credits);
  return musicBrainzInfoSheetHtml(release, credited.length ? credited : [MUSICBRAINZ_INFO_NO_ARTIST]);
}

// What saving a verified reference would make of the album (S4, S5, S6) and a tracklist that differs.
function buildMusicBrainzInfoVerifiedHtml(verified) {
  const bands = musicBrainzInfoCreditParts(verified.credits);
  const line = verified.artist_line || {};
  const known = line.case !== 'no_artist' && bands.length > 0;
  const tracklist = verified.tracklist || {};
  return [
    musicBrainzInfoSheetHtml(verified, known ? bands : [MUSICBRAINZ_INFO_NO_ARTIST]),
    known && line.case === 'will_belong' ? musicBrainzInfoLineHtml(['This album will now belong to', ...bands]) : '',
    known && line.case === 'will_change' ? musicBrainzInfoLineHtml(['This album will change ownership from',
      ['musicbrainz', 'artist', line.previous.artist_mbid, line.previous.name], 'to', ...bands]) : '',
    tracklist.agrees === false ? buildOnPageAlertHtml({ severity: 'warning', role: 'status', className: 'on-page-alert--compact',
      message: `This album has ${tracklist.local_count} tracks; the release lists ${tracklist.remote_count}. Saving still links it.` }) : '',
  ].join('');
}

// How far a suggested release group agrees with the album (also Problematic Files' unlinked albums).
function musicBrainzSuggestionEvidence(item) {
  const tracks = (count) => `${count} track${count === 1 ? '' : 's'}`;
  return item.title_agrees && item.tracks_agree === item.track_count ? `Title and ${tracks(item.track_count)} agree`
    : `${item.tracks_agree} of ${tracks(item.track_count)} ${item.track_count === 1 ? 'agrees' : 'agree'}`;
}

function musicBrainzInfoSuggestionsHtml(suggestions) {
  if (!suggestions.length) return '';
  const table = buildMusicBrainzIdentityTableHtml({
    rows: suggestions.map((item) => ({
      mbid: item.release_group_mbid, name: item.title, facts: item.year ? String(item.year) : '',
      evidence: musicBrainzSuggestionEvidence(item),
      url: `https://musicbrainz.org/release-group/${item.release_group_mbid}`,
    })),
    selectedMbid: null, ariaLabel: 'MusicBrainz release group candidates', targetLabel: 'Candidate release group / MBID',
    mobile: 'stack', inputName: 'musicbrainz-info-candidate', id: 'musicbrainz-info-candidates', linkTitle: 'Open release group page',
  });
  return `${buildUtilitySubsectionLabel('Candidate release groups')}<div class="utility-detected-table">${table}</div>`;
}

function musicBrainzInfoStoredValue({ release }) {
  return release ? release.release_mbid || release.release_group_mbid : '';
}

// The album's Discogs release. "Matches on" names only what was compared and agreed.
function buildMusicBrainzInfoDiscogsHtml(release) {
  if (!release) return '';
  return buildUtilitySectionFold('Discogs', buildFactSheetHtml({ id: 'musicbrainz-info-discogs', label: 'Discogs release', facts: [
    ['Release', `${musicBrainzInfoLinkHtml('discogs', 'release', release.id, release.title)}${release.year ? `<small>${escapeHtml(release.year)}</small>` : ''}`],
    ['Label', (release.labels || []).map(({ name, catno }) => `<span>${escapeHtml(name)}${catno ? ` <small>${escapeHtml(catno)}</small>` : ''}</span>`).join('')],
    ['Format', (release.formats || []).map((format) => `<span>${escapeHtml(format)}</span>`).join('')],
    ['Country', release.country ? escapeHtml(release.country) : ''],
    ['Matches on', (release.matches_on || []).map((label) => buildStatusBadgeHtml({ label, size: 'compact' })).join('')],
  ] }));
}

function buildMusicBrainzAlbumInfoHtml(info, value = null) {
  const release = info.release;
  const stored = musicBrainzInfoStoredValue(info);
  const shown = value ?? stored;
  return `<div class="musicbrainz-info">
    ${buildUtilitySectionFold(release ? 'MusicBrainz' : 'Add MusicBrainz release', `<div class="musicbrainz-info__part">
    ${release || info.web_page ? '' : buildOnPageAlertHtml({ severity: 'info', role: 'status', className: 'on-page-alert--compact',
    message: 'No release group matched this album' })}
    ${buildAlbumLinkFieldHtml({ id: 'musicbrainz-info-reference', value: shown, attributes: { 'data-musicbrainz-info-reference': '1' },
    label: 'Release group or release', placeholder: 'Paste a MusicBrainz link or MBID',
    actionHtml: musicBrainzInfoFieldActionHtml(shown, shown === stored ? release : null) })}
    <div class="musicbrainz-manual-helper" role="status" aria-live="polite" data-musicbrainz-info-helper></div>
    <div class="musicbrainz-info__result" data-musicbrainz-info-result>${musicBrainzInfoStoredHtml(info)}</div>
    ${['not_found', 'several_releases'].includes(info.sound) ? musicBrainzInfoLineHtml([soundLookupText(info.sound)]) : ''}
    ${release ? '' : musicBrainzInfoSuggestionsHtml(info.suggestions || [])}</div>`)}
    ${info.discogs_edition ? buildDiscogsEditionHtml(info.discogs_edition, info.discogs_release)
    : buildMusicBrainzInfoDiscogsHtml(info.discogs_release)}
    ${buildAlbumRemoteResourcesHtml(info)}
    ${info.research ? `${buildUtilitySectionHeading('Album research')}${buildAlbumResearchHtml(info.research)}` : ''}
    ${info.artist_research ? `${buildUtilitySectionHeading('Artist research')}${buildAlbumResearchHtml(info.artist_research)}` : ''}
    ${info.web_facts?.length || info.web_genres?.length ? `${buildUtilitySectionHeading('Also found on the web')}${
    buildWebFactsHtml([...(info.web_genres || []), ...(info.web_facts || [])])}` : ''}
  </div>`;
}

function musicBrainzInfoJson(method, body) {
  return { method, headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) };
}

async function readMusicBrainzInfoAnswer(response) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload?.detail || 'MusicBrainz Info is unavailable. Try again shortly.');
  return payload;
}

async function readMusicBrainzAlbumInfo(albumKey) {
  return readMusicBrainzInfoAnswer(await fetch(`/api/musicbrainz/albums/identity?album_key=${encodeURIComponent(albumKey)}`,
    { headers: { Accept: 'application/json' } }));
}

async function verifyMusicBrainzAlbumInfo(albumKey, reference) {
  return readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/verify',
    musicBrainzInfoJson('POST', { album_key: albumKey, reference })));
}

// change: {url}, the page to connect ({url, confirmed: true}: as far as it is known), or {refuse}, the address of the shown
// one to take off: it is not proposed again. Resolves to {status, message, fit}.
async function saveMusicBrainzAlbumWebPage(albumKey, change) {
  return readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/web-page',
    musicBrainzInfoJson('PUT', { album_key: albumKey, ...change })));
}

// change: { reference } or { clear: true }. Resolves to the server's status; a refusal rejects with its reason.
async function saveMusicBrainzAlbumInfo(albumKey, revision, change) {
  return (await readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity',
    musicBrainzInfoJson('PUT', { album_key: albumKey, revision, ...change })))).status;
}

const MUSICBRAINZ_INFO_REFUSALS = {
  invalid: 'Enter a MusicBrainz release group or release URL or MBID.',
  wrong_entity: 'That is not a release group or release. Paste a release group or release page.',
  other_site: 'Only a MusicBrainz release group or release goes here. Connect any other page under Remote resources.',
  not_found: 'MusicBrainz has no release group or release with that ID.',
  unavailable: 'MusicBrainz did not answer. Try again shortly.',
};

function wireMusicBrainzAlbumInfo(content, dialog, info, albumKey) {
  const input = content.querySelector('[data-musicbrainz-info-reference]');
  const helper = content.querySelector('[data-musicbrainz-info-helper]');
  const result = content.querySelector('[data-musicbrainz-info-result]');
  const action = content.querySelector('[data-musicbrainz-info-action]');
  const view = { timer: null, verified: null };
  const settle = () => {
    const value = input.value.trim();
    const stored = musicBrainzInfoStoredValue(info);
    const verified = view.verified?.status === 'ok' ? view.verified : null;
    result.innerHTML = verified ? buildMusicBrainzInfoVerifiedHtml(verified) : musicBrainzInfoStoredHtml(info);
    if (verified) action.innerHTML = musicBrainzInfoFieldActionHtml(value, verified);
    helper.textContent = !value ? (stored ? 'Saving with an empty field unlinks this album from MusicBrainz.' : MUSICBRAINZ_INFO_HINT)
      : view.verifying ? 'Verifying with MusicBrainz…'
        : view.verified && !verified ? MUSICBRAINZ_INFO_REFUSALS[view.verified.status] || MUSICBRAINZ_INFO_REFUSALS.invalid : '';
    helper.classList.toggle('is-error', Boolean(view.verified && !verified && value));
    // A release that credits no artist cannot decide the album's band, so it is never saved.
    const changed = verified ? (verified.release_mbid || verified.release_group_mbid) !== stored
      && verified.artist_line?.case !== 'no_artist' : Boolean(stored) && !value;
    dialog.setSubmitEnabled(changed && !view.verifying);
  };
  const verify = async (value) => {
    view.verifying = true; view.verified = null; settle();
    let answer;
    try { answer = await verifyMusicBrainzAlbumInfo(albumKey, value); } catch { answer = { status: 'unavailable' }; }
    // An answer for a value no longer in the field is dropped.
    if (input.value.trim() !== value) return;
    view.verifying = false; view.verified = answer; settle();
  };
  const changeValue = (value) => {
    clearTimeout(view.timer);
    const trimmed = value.trim();
    const stored = musicBrainzInfoStoredValue(info);
    // Another site's page is refused here at once: nobody is asked about it.
    view.verified = musicBrainzInfoWebUrl(trimmed) ? { status: 'other_site' } : null;
    view.verifying = false;
    action.innerHTML = musicBrainzInfoFieldActionHtml(trimmed, trimmed === stored ? info.release : null);
    if (trimmed && trimmed !== stored && !view.verified) view.timer = setTimeout(() => void verify(trimmed), MUSICBRAINZ_INFO_VERIFY_DELAY_MS);
    settle();
  };
  content.addEventListener('input', (event) => {
    if (event.target === input) changeValue(input.value);
  });
  content.addEventListener('change', (event) => {
    if (!event.target.matches?.('[data-musicbrainz-select-identity]')) return;
    input.value = event.target.value;
    changeValue(input.value);
  });
  content.addEventListener('click', (event) => {
    const link = event.target.closest?.('[data-open-musicbrainz-url]');
    if (!link) return;
    event.preventDefault();
    const url = link.dataset.openMusicbrainzUrl;
    if (url && /^https:\/\/musicbrainz\.org\//.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
  });
  wireAlbumRemoteResources(content, info, albumKey, { onChanged: settle, takeRelease: (value) => {
    input.value = value;
    input.closest('details').open = true;
    changeValue(value);
  } });
  settle();
  return () => {
    clearTimeout(view.timer);
    const value = input.value.trim();
    return value ? { reference: value } : { clear: true };
  };
}

// ``album``: the album whose menu opened this; its next menu names what was saved.
async function openMusicBrainzAlbumInfo(albumKey, album = null) {
  let info;
  try {
    info = await readMusicBrainzAlbumInfo(albumKey);
  } catch {
    showToast('MusicBrainz Info is unavailable. Try again shortly.', 'error', 3200);
    return null;
  }
  let readChange = () => null;
  let change = null;
  const saved = await showAppFormDialog({
    title: 'MusicBrainz Info', submitLabel: 'Save', submitEnabled: false, phoneSheet: true, width: 'wide',
    contentHtml: buildMusicBrainzAlbumInfoHtml(info),
    onMount: (content, dialog) => { readChange = wireMusicBrainzAlbumInfo(content, dialog, info, albumKey); },
    onSubmit: async () => {
      change = readChange();
      return saveMusicBrainzAlbumInfo(albumKey, info.revision, change);
    },
  });
  if (saved === 'saved') {
    showToast('MusicBrainz Info saved.', 'success', 2400);
    if (album) album.has_musicbrainz_id = !change?.clear;
    // An emptied field unlinks the album, which starts its look up.
    if (change?.clear) announceMusicBrainzLookup('album');
    else void refreshMusicBrainzLookupNotifications({ force: true });
  }
  return saved;
}
