// MusicBrainz Info (album menu): one album's MusicBrainz release group or release, verified as it is typed
// and saved only on Save. Built from the shared form dialog (a bottom sheet on phones), section heading,
// OnPageAlert, the MusicBrainz manual field, the identity table and ExternalServiceLink.
const MUSICBRAINZ_INFO_VERIFY_DELAY_MS = 350;
// A web page is opened by the server: not one for each pause in typing its address.
const MUSICBRAINZ_INFO_PAGE_DELAY_MS = 1500;
const MUSICBRAINZ_INFO_HINT = 'Paste a MusicBrainz release group or release page URL or MBID, or any web page that shows this album.';

function musicBrainzInfoLinkHtml(service, page, id, name) {
  const href = service === 'discogs' ? `https://www.discogs.com/${page}/${id}` : `https://musicbrainz.org/${page}/${id}`;
  return ButtonComponent.renderExternalServiceLink({ service, href, subject: name, text: name });
}

function musicBrainzInfoTitle(title, year) {
  return year ? `${title} (${year})` : String(title || '');
}

// A sentence with links in it: strings are text, arrays are [service, page, id, name].
function musicBrainzInfoLineHtml(parts) {
  return `<p class="musicbrainz-info__line">${parts.map((part) => (Array.isArray(part)
    ? musicBrainzInfoLinkHtml(...part) : `<span>${escapeHtml(part)}</span>`)).join('')}</p>`;
}

function musicBrainzInfoBandName(identity) {
  return identity.disambiguation ? `${identity.name} (${identity.disambiguation})` : identity.name;
}

// A pasted page address says which page it is. A bare MBID does not: it has no page until the app knows its kind.
function musicBrainzInfoReferenceUrl(value) {
  const link = String(value || '').trim()
    .match(/^(?:https?:\/\/)?(?:[a-z0-9-]+\.)?musicbrainz\.org\/(release-group|release)\/([0-9a-f-]{36})(?:[/?#].*)?$/i);
  return link ? `https://musicbrainz.org/${link[1].toLowerCase()}/${link[2].toLowerCase()}` : '';
}

// Any other web page: checked against the album and kept as the owner's own choice.
function musicBrainzInfoWebUrl(value) {
  const text = String(value || '').trim();
  return /^https?:\/\/[^\s"'<>]+$/i.test(text) && !/^https?:\/\/([a-z0-9-]+\.)*musicbrainz\.org(\/|$)/i.test(text) ? text : '';
}

// The page itself, and whether it shows this album. ``stored``: with the button that takes it off the album. ``listed``:
// the album's Connected Resources name it below, so only how it fits is said here.
function buildMusicBrainzInfoWebPageHtml(page, { stored = false, listed = false } = {}) {
  const fits = page.problem ? `Most of this album's songs are on it. ${page.problem}` : !page.proves_album ? 'You chose this page.'
    : page.match_note ? `This is the album, with a difference: ${page.match_note}` : 'Its tracks and lengths are this album\'s.';
  return `${listed ? '' : `<p class="musicbrainz-info__line"><span>Web page:</span> ${albumResearchLinkHtml(page.url, page.site)}</p>`}${
    page.problem && page.outcome !== 'fits' ? buildOnPageAlertHtml({ severity: 'warning', role: 'status',
      message: `${page.fit ? albumPageFewFitText(page.fit) : page.problem}${page.outcome === 'unread' ? ' On Save, Claude reads it.' : ''}` })
      : musicBrainzInfoLineHtml([fits])}${stored ? window.ButtonComponent.renderButton({
      label: 'Remove web page', attributes: { 'data-musicbrainz-info-remove-page': '1' } }) : ''}`;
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

function musicBrainzInfoStoredHtml(info) {
  const release = info.release;
  const lines = [];
  if (info.web_page) lines.push(buildMusicBrainzInfoWebPageHtml(info.web_page, { stored: true,
    listed: Boolean(info.resources?.some((resource) => resource.url === info.web_page.url)) }));
  if (release) {
    const [page, id] = release.release_mbid ? ['release', release.release_mbid] : ['release-group', release.release_group_mbid];
    lines.push(musicBrainzInfoLineHtml(['Release:', ['musicbrainz', page, id, musicBrainzInfoTitle(release.title, release.year)]]));
  }
  // The album's artist; without one, the artists its release credits.
  const credited = musicBrainzInfoCreditParts(info.credits);
  lines.push(info.identity
    ? musicBrainzInfoLineHtml(['This album belongs to',
      ['musicbrainz', 'artist', info.identity.artist_mbid, musicBrainzInfoBandName(info.identity)]])
    : musicBrainzInfoLineHtml(credited.length ? ['This album belongs to', ...credited]
      : ['No MusicBrainz artist match was found']));
  return lines.join('');
}

// What saving a verified reference would make of the album (S4, S5, S6) and a tracklist that differs.
function buildMusicBrainzInfoVerifiedHtml(verified) {
  const [page, id] = verified.release_mbid ? ['release', verified.release_mbid] : ['release-group', verified.release_group_mbid];
  const bands = musicBrainzInfoCreditParts(verified.credits);
  const line = verified.artist_line || {};
  const artistLine = line.case === 'no_artist' || !bands.length ? ['No MusicBrainz artist match was found']
    : line.case === 'will_belong' ? ['This album will now belong to', ...bands]
      : line.case === 'will_change' ? ['This album will change ownership from',
        ['musicbrainz', 'artist', line.previous.artist_mbid, line.previous.name], 'to', ...bands]
        : ['This album belongs to', ...bands];
  const tracklist = verified.tracklist || {};
  return [
    musicBrainzInfoLineHtml(['Release:', ['musicbrainz', page, id, musicBrainzInfoTitle(verified.title, verified.year)]]),
    musicBrainzInfoLineHtml(artistLine),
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

function musicBrainzInfoStoredValue({ release, web_page: page }) {
  return release ? (release.release_mbid || release.release_group_mbid) : page?.url || '';
}

function buildMusicBrainzAlbumInfoHtml(info, value = null) {
  const release = info.release;
  const stored = musicBrainzInfoStoredValue(info);
  const shown = value ?? stored;
  const discogs = info.discogs_release;
  return `<div class="musicbrainz-info">
    ${buildUtilitySectionHeading(release ? 'MusicBrainz' : 'Add MusicBrainz release')}
    ${release || info.web_page ? '' : buildOnPageAlertHtml({ severity: 'info', role: 'status', className: 'on-page-alert--compact',
    message: 'No release group matched this album' })}
    ${buildAlbumLinkFieldHtml({ id: 'musicbrainz-info-reference', value: shown, attributes: { 'data-musicbrainz-info-reference': '1' },
    actionHtml: musicBrainzInfoFieldActionHtml(shown, shown === stored ? release : null) })}
    <div class="musicbrainz-manual-helper" role="status" aria-live="polite" data-musicbrainz-info-helper></div>
    <div class="musicbrainz-info__result" data-musicbrainz-info-result>${musicBrainzInfoStoredHtml(info)}</div>
    ${['not_found', 'several_releases'].includes(info.sound) ? musicBrainzInfoLineHtml([soundLookupText(info.sound)]) : ''}
    ${release ? '' : musicBrainzInfoSuggestionsHtml(info.suggestions || [])}
    ${info.resources?.length ? buildAlbumResourcesHtml({ musicbrainz_resources: info.resources }, false,
    { id: 'musicbrainz-info-resources', actions: false }) : ''}
    ${discogs && !info.resources?.some((resource) => /^https?:\/\/(www\.)?discogs\.com\//.test(resource.url)) ? `${buildUtilitySectionHeading('Discogs')}${musicBrainzInfoLineHtml(['Release:',
    ['discogs', 'release', discogs.id, musicBrainzInfoTitle(discogs.title, discogs.year)]])}` : ''}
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

async function verifyMusicBrainzAlbumInfo(albumKey, reference) {
  return readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/verify',
    musicBrainzInfoJson('POST', { album_key: albumKey, reference })));
}

async function verifyMusicBrainzAlbumWebPage(albumKey, url) {
  return readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/web-page/verify',
    musicBrainzInfoJson('POST', { album_key: albumKey, url })));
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
  invalid: 'Enter a MusicBrainz release group or release URL or MBID, or the address of a web page.',
  wrong_entity: 'That is not a release group or release. Paste a release group or release page.',
  not_found: 'MusicBrainz has no release group or release with that ID.',
  unavailable: 'MusicBrainz did not answer. Try again shortly.',
};

function wireMusicBrainzAlbumInfo(content, dialog, info, albumKey) {
  const input = content.querySelector('[data-musicbrainz-info-reference]');
  const helper = content.querySelector('[data-musicbrainz-info-helper]');
  const result = content.querySelector('[data-musicbrainz-info-result]');
  const action = content.querySelector('[data-musicbrainz-info-action]');
  const stored = musicBrainzInfoStoredValue(info);
  const view = { timer: null, verified: null, removesPage: false };
  const settle = () => {
    const value = input.value.trim();
    const verified = view.verified?.status === 'ok' ? view.verified : null;
    const page = verified && musicBrainzInfoWebUrl(value) ? verified : null;
    result.innerHTML = page ? buildMusicBrainzInfoWebPageHtml(page)
      : verified ? buildMusicBrainzInfoVerifiedHtml(verified) : musicBrainzInfoStoredHtml(info);
    // Without a release the page's own address fills the field, so an empty one removes the page too.
    const removesPage = Boolean(info.web_page) && (view.removesPage || !value && !info.release);
    if (verified && !page) action.innerHTML = musicBrainzInfoFieldActionHtml(value, verified);
    helper.textContent = removesPage ? 'Saving removes this web page from the album. It will not be proposed again.'
      : !value ? (stored ? 'Saving with an empty field unlinks this album from MusicBrainz.' : MUSICBRAINZ_INFO_HINT)
      : view.verifying ? (musicBrainzInfoWebUrl(value) ? 'Reading the page…' : 'Verifying with MusicBrainz…')
        : view.verified && !verified ? (view.verified.status === 'unavailable' && musicBrainzInfoWebUrl(value)
          ? 'The page could not be checked. Try again shortly.'
          : MUSICBRAINZ_INFO_REFUSALS[view.verified.status] || MUSICBRAINZ_INFO_REFUSALS.invalid) : '';
    helper.classList.toggle('is-error', Boolean(view.verified && !verified && value));
    // A release that credits no artist cannot decide the album's band, so it is never saved.
    const changed = removesPage || (page ? page.url !== info.web_page?.url : verified ? (verified.release_mbid || verified.release_group_mbid) !== stored
      && verified.artist_line?.case !== 'no_artist' : Boolean(stored) && !value);
    dialog.setSubmitEnabled(changed && !view.verifying);
  };
  const verify = async (value) => {
    view.verifying = true; view.verified = null; settle();
    let answer;
    const url = musicBrainzInfoWebUrl(value);
    try { answer = await (url ? verifyMusicBrainzAlbumWebPage(albumKey, url) : verifyMusicBrainzAlbumInfo(albumKey, value)); }
    catch { answer = { status: 'unavailable' }; }
    // An answer for a value no longer in the field is dropped.
    if (input.value.trim() !== value) return;
    view.verifying = false; view.verified = answer; settle();
  };
  const changeValue = (value) => {
    clearTimeout(view.timer);
    view.verified = null; view.verifying = false; view.removesPage = false;
    const trimmed = value.trim();
    action.innerHTML = musicBrainzInfoFieldActionHtml(trimmed, trimmed === stored ? info.release : null);
    if (trimmed && trimmed !== stored) {
      view.timer = setTimeout(() => void verify(trimmed), musicBrainzInfoWebUrl(trimmed) ? MUSICBRAINZ_INFO_PAGE_DELAY_MS : MUSICBRAINZ_INFO_VERIFY_DELAY_MS);
    }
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
    if (event.target.closest?.('[data-musicbrainz-info-remove-page]')) {
      view.removesPage = true;
      settle();
      return;
    }
    const link = event.target.closest?.('[data-open-musicbrainz-url]');
    if (!link) return;
    event.preventDefault();
    const url = link.dataset.openMusicbrainzUrl;
    if (url && /^https:\/\/musicbrainz\.org\//.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
  });
  settle();
  return () => {
    clearTimeout(view.timer);
    const value = input.value.trim();
    if (view.removesPage || (!value && !info.release && info.web_page)) return { refuse: info.web_page.url };
    if (musicBrainzInfoWebUrl(value)) return { url: value };
    return value ? { reference: value } : { clear: true };
  };
}

// The dialog's own save of a page: it stays open while Claude reads, and a page that does not connect is told and kept
// only when saved once more.
function albumPageSaver(albumKey) {
  let told = '';
  return async (change, content) => {
    let answer = await saveMusicBrainzAlbumWebPage(albumKey, change.url && change.url === told ? { ...change, confirmed: true } : change);
    if (answer.status === 'asking') {
      content.querySelector('[data-musicbrainz-info-helper]').textContent = 'Claude is reading this page…';
      const link = await waitForAlbumPage(albumKey, () => content.isConnected !== false);
      if (!link) throw new Error('Claude is still reading this page. The answer will be shown in Problematic Files.');
      answer = link.state ? { ...link, status: link.state } : { status: 'saved' };
    }
    if (answer.status === 'saved') return 'saved';
    told = change.url;
    throw new Error(answer.fit ? `${albumPageFewFitText(answer.fit)} Save again to connect it anyway.` : `${answer.message} Save again to keep it as a link.`);
  };
}

// ``album``: the album whose menu opened this; its next menu names what was saved.
async function openMusicBrainzAlbumInfo(albumKey, album = null) {
  let info;
  try {
    const response = await fetch(`/api/musicbrainz/albums/identity?album_key=${encodeURIComponent(albumKey)}`,
      { headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error();
    info = await response.json();
  } catch {
    showToast('MusicBrainz Info is unavailable. Try again shortly.', 'error', 3200);
    return null;
  }
  let readChange = () => null;
  const savePage = albumPageSaver(albumKey);
  let change = null;
  const saved = await showAppFormDialog({
    title: 'MusicBrainz Info', submitLabel: 'Save', submitEnabled: false, phoneSheet: true, width: 'wide',
    contentHtml: buildMusicBrainzAlbumInfoHtml(info),
    onMount: (content, dialog) => { readChange = wireMusicBrainzAlbumInfo(content, dialog, info, albumKey); },
    onSubmit: async (content) => {
      change = readChange();
      return 'url' in change || 'refuse' in change ? savePage(change, content)
        : saveMusicBrainzAlbumInfo(albumKey, info.revision, change);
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
