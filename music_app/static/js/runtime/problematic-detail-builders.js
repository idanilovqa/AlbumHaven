// The parts every Problematic Files detail shares (and Song info's "Correct the recording"), written once: the
// table that compares the user's tracks with a release, the evidence chips of a suggestion, the list of suggested
// links to pick from, the field to connect a link by hand, the line of searches, what was looked at, and the buttons
// at the detail's end. Its header is buildUtilityAlbumDetailHeaderHtml (utility-list-builders.js). Each is built from
// the app's own components (status badges, the compact data table, the search field, the service links); a detail
// passes data and never draws these itself.

// What a hand-connected link may be, by kind: the service whose page it opens and the pages a pasted address may name.
// A 'web-page' is any address but one of the other two services'.
const DETAIL_LINK_KINDS = {
  'musicbrainz-album': { service: 'musicbrainz', pages: ['release-group', 'release'] },
  'musicbrainz-recording': { service: 'musicbrainz', pages: ['recording'], bare: 'recording' },
  'musicbrainz-artist': { service: 'musicbrainz', pages: ['artist'], bare: 'artist' },
  'discogs-release': { service: 'discogs', pages: ['release'] },
  'discogs-artist': { service: 'discogs', pages: ['artist'] },
  'web-page': { service: 'website' },
};
const DETAIL_MBID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';

// Whose page a pasted address is: 'musicbrainz', 'discogs' or 'website'; '' for what is no address.
function detailLinkService(value) {
  const text = String(value || '').trim();
  const own = text.match(/^(?:https?:\/\/)?(?:[a-z0-9-]+\.)*(musicbrainz\.org|discogs\.com)(?:[/?#:]|$)/i);
  return own ? own[1].toLowerCase().split('.')[0] : /^https?:\/\//i.test(text) ? 'website' : '';
}

// Why a field refuses an address as it is pasted: another field's link, or a page of Discogs that is no release. '' while
// nothing is known against it. `fields`: the kinds that stand beside it, which the sentence may name.
const DETAIL_LINK_NAMES = { musicbrainz: 'MusicBrainz', discogs: 'Discogs', website: 'web page' };
function detailLinkRefusal(kind, value, fields = []) {
  const own = DETAIL_LINK_KINDS[kind].service;
  const given = detailLinkService(value);
  if (!given) return '';
  if (given === own) return kind === 'discogs-release' && !detailLinkUrl(kind, value) ? 'Paste the address of one release on Discogs.' : '';
  const what = given === 'website' ? `This is not a ${DETAIL_LINK_NAMES[own]} link.` : `This is a ${DETAIL_LINK_NAMES[given]} link.`;
  return fields.some((field) => DETAIL_LINK_KINDS[field].service === given) ? `${what} Paste it in the ${DETAIL_LINK_NAMES[given]} field.` : what;
}

// The page a typed or pasted value names, as its address, or '' while it names none of the kind's pages. A bare
// MusicBrainz ID names a page only for a kind with one page; an album's may be a release or a release group.
function detailLinkUrl(kind, value) {
  const known = DETAIL_LINK_KINDS[kind];
  const text = String(value || '').trim();
  if (!known || !text) return '';
  if (known.service === 'website') return /^https?:\/\/[^\s"'<>]+$/i.test(text) && detailLinkService(text) === 'website' ? text : '';
  if (known.service === 'discogs') {
    const found = text.match(new RegExp(`^(?:(?:https?://)?(?:www\\.)?discogs\\.com/(?:[a-z]{2}/)?(${known.pages.join('|')})/)([1-9][0-9]{0,11})(?:[-/?#].*)?$`, 'i'));
    return found ? `https://www.discogs.com/${found[1].toLowerCase()}/${found[2]}` : '';
  }
  const page = text.match(new RegExp(`^(?:https?://)?(?:[a-z0-9-]+\\.)?musicbrainz\\.org/(${known.pages.join('|')})/(${DETAIL_MBID})(?:[/?#].*)?$`, 'i'));
  if (page) return `https://musicbrainz.org/${page[1].toLowerCase()}/${page[2].toLowerCase()}`;
  return known.bare && new RegExp(`^${DETAIL_MBID}$`, 'i').test(text) ? `https://musicbrainz.org/${known.bare}/${text.toLowerCase()}` : '';
}

// The chips that say why a suggestion fits ("All 9 lengths", "Artist", "Year"), under their label.
function buildDetailEvidenceHtml(chips) {
  const shown = (Array.isArray(chips) ? chips : []).map((chip) => String(chip || '').trim()).filter(Boolean);
  if (!shown.length) return '';
  return `<span class="utility-detail-evidence"><span class="utility-detail-evidence__label">Evidence</span>${
    shown.map((label) => buildStatusBadgeHtml({ label, size: 'compact' })).join('')}</span>`;
}

// The badge that opens a web page: the service's own for a MusicBrainz or Discogs page, else its site's icon and name
// (services/music_sites.py). The badge takes https pages alone; an http one is a text link.
const DETAIL_PAGE_SERVICES = { MusicBrainz: 'musicbrainz', Discogs: 'discogs' };
function buildDetailPageLinkHtml({ url, site, icon, variant, subject = '' }) {
  const service = DETAIL_PAGE_SERVICES[site];
  const badge = (service && ButtonComponent.renderExternalServiceLink({ service, href: url, variant, subject }))
    || buildAlbumServiceLinkHtml({ provider: 'web', url, name: site, icon, variant, subject });
  if (badge || variant !== 'icon') return badge || albumResearchLinkHtml(url, site);
  return /^http:/i.test(url) ? albumResearchLinkHtml(url, 'Open') : '';
}

// The suggested links of a detail, to pick one from: the app's selectable table. A row: value (what picking it
// names), name, facts (a muted line), evidence (chips), service and url (its page, opened by the service's badge; service
// 'web' with site and icon for any other site's), artHtml (an artbox before the name). A row is the table's own choice (a radio drawn as the app's selection
// check) carrying `data-detail-suggestion`; the detail's own action (its solid button) applies the picked one. Without an
// `inputName` the rows only show what is suggested: a choice of one is none.
function buildDetailSuggestedLinksHtml({ id, ariaLabel, inputName, heading = 'Suggested', rows = [], selected = '' }) {
  if (!rows.length) return '';
  return buildCompactDataTable({
    id, ariaLabel, headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline', selection: inputName ? 'single' : 'none',
    columns: 'minmax(0,1.4fr) minmax(0,1fr) 44px', actionTrackWidth: '44px',
    columnsConfig: [{ key: 'target', label: heading }, { key: 'evidence', label: 'Evidence', header: 'screen-reader' },
      { key: 'action', label: 'Actions', action: true, header: 'screen-reader' }],
    rows: rows.map((row) => {
      const picked = Boolean(inputName) && String(selected) === String(row.value);
      const name = `<span class="musicbrainz-identity-line"><strong>${escapeHtml(row.name || 'Untitled')}</strong>${
        row.facts ? `<span class="musicbrainz-identity-evidence">${escapeHtml(row.facts)}</span>` : ''}</span>`;
      const labelHtml = row.artHtml ? `<span class="utility-detail-suggestion"><span class="utility-detail-suggestion__art">${row.artHtml}</span>${name}</span>` : name;
      return { key: String(row.value), ariaSelected: picked, className: picked ? 'is-selected' : '', cells: {
        target: inputName ? buildCompactDataTableChoice({ name: inputName, value: row.value, checked: picked,
          attributes: { 'data-detail-suggestion': row.value }, labelHtml }) : labelHtml,
        evidence: buildDetailEvidenceHtml(row.evidence),
        action: row.service === 'web' ? buildDetailPageLinkHtml({ ...row, variant: 'icon', subject: row.name })
          : row.url ? ButtonComponent.renderExternalServiceLink({ service: row.service || 'musicbrainz', variant: 'icon', href: row.url, subject: row.name || '' }) : '',
      } };
    }),
  });
}

// The badge that opens the page a field's value names, in a new tab; nothing while the value names no page. `known`: the
// page of an ID that does not say itself what it is, once the app knows.
function detailLinkFieldOpenHtml(kind, value, known = '') {
  const url = detailLinkUrl(kind, value) || known;
  return url ? ButtonComponent.renderExternalServiceLink({ service: DETAIL_LINK_KINDS[kind].service, variant: 'icon', href: url, subject: 'the pasted page' }) : '';
}

// "Connect it yourself": the app's link input. `attribute` (a data-* name) marks the input for the detail's own
// handler; the field carries its kind, so syncDetailLinkField can show the open badge once a page is pasted. The badge of
// its service stands before its name. `connect` ({ disabled, busy }): with a button that connects at once, for a field
// that no Save of a dialog's footer is for; `buttonsHtml`: what else stands beside it.
function buildDetailLinkFieldHtml({ id, kind, label, placeholder = 'Paste an ID or a link', value = '', attribute, helper = '', error = false, disabled = false,
  known = '', connect = null, buttonsHtml = '' }) {
  if (!DETAIL_LINK_KINDS[kind]) throw new TypeError('Unknown link kind.');
  if (!/^data-[a-z][a-z0-9-]*$/.test(String(attribute || ''))) throw new TypeError('Invalid link field attribute.');
  const buttons = (connect ? ButtonComponent.renderButton({ label: 'Connect', disabled: connect.disabled || connect.busy,
    attributes: { 'data-detail-link-connect': '1', ...(connect.busy ? { 'aria-busy': 'true' } : {}) } }) : '') + buttonsHtml;
  return `<div class="utility-detail-link-field" data-detail-link-field="${escapeHtml(kind)}">
    <span class="utility-detail-link-field__name">${ButtonComponent.renderServiceBadge(DETAIL_LINK_KINDS[kind].service)}<label class="musicbrainz-manual-field-label" for="${escapeHtml(id)}">${escapeHtml(label)}</label></span>
    <div class="musicbrainz-manual-field-row"><div class="search-field musicbrainz-manual-field"><div class="search-field-control ui-input-action">
      <input id="${escapeHtml(id)}" type="search" autocomplete="off" spellcheck="false" placeholder="${escapeHtml(placeholder)}" value="${escapeHtml(value)}" ${attribute}="1"${disabled ? ' disabled' : ''}>
      <span class="search-field-action" data-detail-link-open>${detailLinkFieldOpenHtml(kind, value, known)}</span>
    </div></div>${buttons}</div>
    <div class="musicbrainz-manual-helper${error ? ' is-error' : ''}" role="status" aria-live="polite" data-detail-link-helper>${escapeHtml(helper)}</div>
  </div>`;
}

// After a paste or a keystroke in a link field: its open badge follows what the value names now.
function syncDetailLinkField(input) {
  const field = input?.closest?.('[data-detail-link-field]');
  const open = field?.querySelector?.('[data-detail-link-open]');
  if (!open) return false;
  open.innerHTML = detailLinkFieldOpenHtml(field.getAttribute('data-detail-link-field'), input.value);
  return true;
}

// The line under a link field: what became of its value, or why it is refused.
function setDetailLinkHelper(helper, text, error = false) {
  helper.textContent = text;
  helper.classList.toggle('is-error', error);
}

// One query for every search of a detail: the artist and the title, never a year or a file name.
function detailSearchQuery({ artist = '', title = '' } = {}) {
  return [artist, title].map((part) => String(part || '').trim()).filter(Boolean).join(' ');
}

// "Search for it": one click to each service's own search for the artist and title. `type`: what MusicBrainz and
// Discogs search for (an album by default).
function buildDetailSearchLinksHtml({ artist = '', title = '', type = 'album', services = ['musicbrainz', 'discogs', 'google', 'yandex'] } = {}) {
  const query = detailSearchQuery({ artist, title });
  if (!query) return '';
  const links = services.map((service) => ButtonComponent.renderExternalSearchLink({ service, query, type, size: 'large' })).filter(Boolean);
  return links.length ? `<p class="utility-detail-search"><span class="utility-detail-search__label">Search for it:</span><span class="ui-external-link-list">${links.join('')}</span></p>` : '';
}

// "What was looked at": the sources a finding was checked against, in the app's folding section, folded until asked
// for (`open` draws it expanded). An item: label, and optionally detail (a muted line), and url (its page): a service's
// page is opened by its badge before the label; with any other site's the label is that site's name, drawn as its badge
// (`icon`: the site's own, where it has one).
function buildDetailLookedAtHtml(items, { open = false } = {}) {
  const shown = (Array.isArray(items) ? items : []).filter((item) => String(item?.label || '').trim());
  if (!shown.length) return '';
  // Drawn as the app's other folded lists are ("Other editions that fit (3)").
  return buildCompactDataTableDisclosure({ className: 'musicbrainz-info__more utility-detail-looked-at', open,
    summaryHtml: `What was looked at (${shown.length})`,
    contentHtml: `<ul>${shown.map((item) => {
      const badge = item.url ? ButtonComponent.renderExternalServiceLink({ service: item.service || 'musicbrainz', variant: 'icon', href: item.url, subject: item.label }) : '';
      const page = item.url && !badge ? buildDetailPageLinkHtml({ url: item.url, site: item.label, icon: item.icon }) : '';
      return `<li>${badge}${page || `<span>${escapeHtml(item.label)}</span>`}${item.detail ? `<span class="utility-detail-looked-at__detail">${escapeHtml(item.detail)}</span>` : ''}</li>`;
    }).join('')}</ul>` });
}

// What a comparison of tracks with a release found. The two are never mixed: each allows one kind of change alone.
const DETAIL_COMPARE_FINDINGS = {
  rename: { field: 'title', line: 'Same lengths in place; MusicBrainz has other titles for these tracks.' },
  reorder: { field: 'position', line: 'The lengths show these files stand in another order than the release.' },
};
const DETAIL_CHANGE_LABELS = { title: 'Track title', position: 'Position' };
// Two lengths this close are one length, as the server judges them.
const DETAIL_LENGTH_TOLERANCE_SECONDS = 2;

// What a row proposes, in the Edits Queue's words ("Track title: old \u2192 new"), or ''. A title or a place is
// proposed only by the finding it belongs to; any other field (a year, an artist) names itself with `label`.
function detailChangeText(change, finding = null) {
  const field = String(change?.field || '');
  const label = DETAIL_CHANGE_LABELS[field] || String(change?.label || '').trim();
  if (!label || (DETAIL_CHANGE_LABELS[field] && DETAIL_COMPARE_FINDINGS[finding]?.field !== field)) return '';
  return `${label}: ${change.old ?? ''} \u2192 ${change.new ?? ''}`;
}

// The user's tracks beside a release's: number, both titles, the length and, last, the change proposed for the row.
// `finding`: 'rename' (the lengths agree in place, titles differ), 'reorder' (the lengths show another order) or none.
// A row: key, position, title, remoteTitle, seconds, remoteSeconds, change ({ field, old, new }), note (shown where
// nothing is proposed) and, for a title that opens something, titleAttributes and titleHint. What differs from the
// user's side is marked. A reorder marks lengths alone: titles that stand elsewhere are no other titles. On a phone the
// table stacks as every other does.
function buildDetailCompareTableHtml({ id, ariaLabel, finding = null, line = '', ownLabel = 'Your track', remoteLabel = 'On MusicBrainz', rows = [] }) {
  if (!rows.length) return '';
  const known = (value) => String(value ?? '').trim();
  const same = (left, right) => known(left).toLowerCase() === known(right).toLowerCase();
  const differing = (text) => buildAlertLabelHtml({ severity: 'warning', message: text, wrap: true });
  const length = (seconds) => (Number(seconds) > 0 ? musicBrainzEditionLength(seconds) : '');
  const remoteTitle = (row) => {
    const text = known(row.remoteTitle);
    return !text || finding === 'reorder' || same(row.title, text) ? escapeHtml(text) : differing(text);
  };
  // One length where both agree; both, the release's marked, where they differ.
  const lengths = (row) => {
    const [own, remote] = [length(row.seconds), length(row.remoteSeconds)];
    return own && remote && Math.abs(Number(row.seconds) - Number(row.remoteSeconds)) > DETAIL_LENGTH_TOLERANCE_SECONDS
      ? `${escapeHtml(own)} ${differing(remote)}` : escapeHtml(own || remote);
  };
  const table = buildCompactDataTable({
    id, ariaLabel, headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline',
    columns: '40px minmax(0,1fr) minmax(0,1fr) 96px minmax(0,1.2fr)',
    columnsConfig: [{ key: 'track', label: '#' }, { key: 'title', label: ownLabel }, { key: 'remote', label: remoteLabel },
      { key: 'length', label: 'Length' }, { key: 'proposed', label: 'Proposed' }],
    rows: rows.map((row) => ({ key: String(row.key), cells: {
      track: escapeHtml(row.position ?? ''),
      title: row.titleAttributes ? ButtonComponent.renderButton({ label: known(row.title) || '\u2014', className: 'ui-text-link',
        title: row.titleHint || '', attributes: row.titleAttributes }) : escapeHtml(known(row.title) || '\u2014'),
      remote: remoteTitle(row), length: lengths(row),
      proposed: escapeHtml(detailChangeText(row.change, finding) || known(row.note)),
    } })),
  });
  const said = DETAIL_COMPARE_FINDINGS[finding]?.line || known(line);
  return `${said ? `<p class="utility-detail-meta">${escapeHtml(said)}</p>` : ''}<div class="utility-detected-table">${table}</div>`;
}

// The buttons at a detail's end, where they have always been. `apply` is the one solid button and always the rightmost
// ("Apply" unless it names itself); `quiet` ("Keep my titles", in the neutral style) and `others` stand before it,
// hollow. Each: label, attributes, disabled, title. `inText`: the buttons of one finding, which on a phone stay under
// its text; only the detail's own last row is held at the bottom.
function buildDetailFooterHtml({ apply = null, quiet = null, others = [], inText = false } = {}) {
  const hollow = [quiet && { ...quiet, quiet: true }, ...others].filter(Boolean).map((button) => ButtonComponent.renderButton({ ...button, variant: 'secondary' }));
  const solid = apply ? [ButtonComponent.renderButton({ label: 'Apply', ...apply, variant: 'primary', className: 'utility-detail-apply' })] : [];
  const buttons = [...hollow, ...solid];
  return buttons.length ? `<div class="utility-detected-actions${inText ? ' utility-detected-actions--in-text' : ''}">${buttons.join('')}</div>` : '';
}

// A text's sentences. A full stop inside a web address or a number, or after an abbreviation or an initial, ends none.
function detailSentences(text) {
  const pieces = String(text ?? '').replace(/\s+/g, ' ').trim().match(/[^.!?\u2026]+(?:[.!?\u2026]+["\u201d\u2019')\]]*|$)|[.!?\u2026]+/g) || [];
  const sentences = [];
  for (const piece of pieces) {
    const last = sentences.length - 1;
    const begins = last < 0 || (/^\s+["\u201c\u2018'(\[]?[^\p{Ll}\s]/u.test(piece)
      && !/(?:^|[\s(])(?:\p{L}|vol|no|nos|feat|ft|st|mr|mrs|ms|dr|vs|pt|op|e\.g|i\.e)\.$/iu.test(sentences[last]));
    if (begins) sentences.push(piece.trim());
    else sentences[last] += piece;
  }
  return sentences;
}

// A stored reason as a detail shows it: its first two whole sentences. A sentence that only repeats the verdict the
// block's title gives ("The verdict is wrong.", "This cover looks wrong.") is left out, unless nothing else is said.
function conciseDetailReason(reason) {
  const sentences = detailSentences(reason);
  const said = sentences.filter((sentence) => !/^(?:(?:so )?the (?:verdict|answer|result) (?:is|stays|remains)\b|this cover looks wrong\.$)/i.test(sentence));
  return (said.length ? said : sentences).slice(0, 2).join(' ');
}

// What a check decided about the album, and why: a compact block in the detail's body, never a sentence in a label.
function buildDetailDecisionHtml({ title, reason = '' }) {
  return buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true, compact: 'wrapped', title, message: conciseDetailReason(reason) });
}

// What the id of a suggested cover proves (cover_judgment_processor.py). One found by a search was looked at instead.
const SUGGESTED_COVER_EVIDENCE = new Map([['release', 'Cover of your release'], ['release_group', 'The album\u2019s main cover'], ['edition', 'Cover of another edition']]);

// "Cover looks wrong": what was found, the cover suggested in its place with what speaks for it, where to search for
// another, what was looked at, and the way to Cover Look Up, which shows the covers found and saves the chosen one.
// Drawn from the item alone: the picture is the one request. `beside`: the detail has a solid button already, so this
// one is hollow.
function buildWrongCoverDetailHtml(album, { beside = false } = {}) {
  const { cover, places, checked_at: checkedAt } = album?.cover_suggestion || {};
  const title = String(album?.name || 'this album').trim();
  const source = String(cover?.source || '').trim();
  const page = detailLinkUrl('musicbrainz-album', cover?.page_url) || detailLinkUrl('discogs-release', cover?.page_url);
  const service = page.startsWith('https://www.discogs.com/') ? 'discogs' : 'musicbrainz';
  const picture = cover ? buildRemoteCoverLookupImageUrl(cover.thumbnail_url || cover.url, '', { preview: true }) : '';
  const label = `Suggested cover for ${title}`;
  const size = Number(cover?.width) > 0 && Number(cover?.height) > 0 ? `${Number(cover.width)} \u00d7 ${Number(cover.height)}` : '';
  const day = checkedAt ? new Date(checkedAt) : null;
  const suggested = cover ? buildDetailSuggestedLinksHtml({ id: 'problematic-suggested-cover', ariaLabel: 'Suggested cover', heading: 'Suggested cover', rows: [{
    value: cover.id, name: source || 'Suggested cover', facts: [size, cover.year].filter(Boolean).join(' \u00b7 '), url: page, service,
    evidence: [SUGGESTED_COVER_EVIDENCE.get(String(cover.id || '').split(':')[0]) || 'Checked'],
    artHtml: buildAlbumArtboxHtml({ state: picture ? 'ready' : 'missing', label,
      coverHtml: picture ? `<img src="${escapeHtml(picture)}" alt="${escapeHtml(label)}" loading="lazy" decoding="async">` : '' }) }] }) : '';
  const lookedAt = [
    { label: 'The cover you have', detail: day && !Number.isNaN(day.getTime())
      ? `Checked on ${day.toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' })}` : '' },
    ...(cover ? [{ label: 'The suggested cover', detail: source, url: page || cover.page_url, service }] : []),
    ...(Array.isArray(places) ? places : []).filter((place) => place !== source).map((place) => ({ label: place })),
  ];
  const lookUp = offersCoverLookUp(album) && { label: 'Open Cover Look Up', attributes: { 'data-open-problematic-cover-lookup': '1' } };
  // An unmatched album's detail has the line of searches already.
  const searches = isUnmatchedAlbum(album) ? '' : buildDetailSearchLinksHtml({ artist: album?.album_artist, title: album?.name });
  return `${buildDetailDecisionHtml({ title: 'The cover looks wrong', reason: album?.cover_doubt })}${
    suggested ? `<div class="utility-detected-table">${suggested}</div>` : ''}${
    searches}${buildDetailLookedAtHtml(lookedAt)}${
    lookUp ? buildDetailFooterHtml({ inText: true, ...(beside ? { others: [lookUp] } : { apply: lookUp }) }) : ''}`;
}

// An album listed by its labels alone names no files, and Cover Look Up finds an album's covers by them: its details
// are loaded by key first. Another album selected meanwhile leaves the window closed.
async function openProblematicCoverLookup(item) {
  if (!item) return;
  if (!item.musicbrainz_album_key || getAlbumTrackPaths(item).size) {
    openCoverLookupModal(item);
    return;
  }
  try {
    const album = await loadTrackModalAlbumDetails(item.musicbrainz_album_key);
    if (getSelectedProblematicAlbum()?.key === item.key) openCoverLookupModal(album);
  } catch (error) {
    console.error('[AlbumHaven][CoverLookup] Failed to load the album for Cover Look Up.', error);
    showToast('Unable to load album details.', 'error', 3200);
  }
}

// A text's sentences. A full stop inside a web address or a number, or after an abbreviation or an initial, ends none.
function detailSentences(text) {
  const pieces = String(text ?? '').replace(/\s+/g, ' ').trim().match(/[^.!?\u2026]+(?:[.!?\u2026]+["\u201d\u2019')\]]*|$)|[.!?\u2026]+/g) || [];
  const sentences = [];
  for (const piece of pieces) {
    const last = sentences.length - 1;
    const begins = last < 0 || (/^\s+["\u201c\u2018'(\[]?[^\p{Ll}\s]/u.test(piece)
      && !/(?:^|[\s(])(?:\p{L}|vol|no|nos|feat|ft|st|mr|mrs|ms|dr|vs|pt|op|e\.g|i\.e)\.$/iu.test(sentences[last]));
    if (begins) sentences.push(piece.trim());
    else sentences[last] += piece;
  }
  return sentences;
}

// A stored reason as a detail shows it: its first two whole sentences. A sentence that only repeats the verdict the
// block's title gives ("The verdict is wrong.", "This cover looks wrong.") is left out, unless nothing else is said.
function conciseDetailReason(reason) {
  const sentences = detailSentences(reason);
  const said = sentences.filter((sentence) => !/^(?:(?:so )?the (?:verdict|answer|result) (?:is|stays|remains)\b|this cover looks wrong\.$)/i.test(sentence));
  return (said.length ? said : sentences).slice(0, 2).join(' ');
}

// What a check decided about the album, and why: a compact block in the detail's body, never a sentence in a label.
function buildDetailDecisionHtml({ title, reason = '' }) {
  return buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true, compact: 'wrapped', title, message: conciseDetailReason(reason) });
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { detailLinkUrl, detailLinkService, detailLinkRefusal, setDetailLinkHelper, detailSearchQuery, buildDetailEvidenceHtml, buildDetailPageLinkHtml, buildDetailSuggestedLinksHtml, buildDetailLinkFieldHtml,
    syncDetailLinkField, buildDetailSearchLinksHtml, buildDetailLookedAtHtml, detailChangeText, buildDetailCompareTableHtml,
    buildDetailFooterHtml, conciseDetailReason, buildDetailDecisionHtml, buildWrongCoverDetailHtml };
}
