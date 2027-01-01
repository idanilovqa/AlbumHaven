// Album research: what an AI provider answered about an album or artist MusicBrainz lookups left open, why, and the
// pages it read. One builder for MusicBrainz Info, Problematic Files and the Edits Queue.
const ALBUM_RESEARCH_PROVIDERS = { claude: 'Claude', openai: 'OpenAI' };

// Only a web address becomes a link; anything else stays text.
function albumResearchLinkHtml(url, text) {
  const label = escapeHtml(String(text || url || ''));
  return /^https?:\/\/[^\s"'<>]+$/i.test(String(url || ''))
    ? `<a class="ui-text-link ui-text-link--underlined" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`
    : label;
}

function albumResearchVerdict(answer) {
  const matched = answer.asked_state === 'release' || answer.asked_state === 'release_group';
  if (matched) {
    return { same: 'The match is right.', not_same: 'The match is wrong.' }[answer.verdict] || 'Not sure the match is right.';
  }
  return { same: 'Found on the web.', not_found: 'Not found anywhere.' }[answer.verdict] || 'Not sure what this is.';
}

// The reason, what the app's own check adds, and the sources.
function buildAlbumResearchEvidenceHtml(answer) {
  // Pages that did not prove it, with why; a page that lists the tracks without lengths is told apart.
  const tried = (answer.tried || []).filter((page) => page.problem).map((page) =>
    `${albumResearchLinkHtml(page.url, page.site)}: ${escapeHtml(page.names_tracks
      ? 'It names this album and its tracks, but gives no lengths.' : page.problem)}`);
  const sources = (answer.sources || []).map((source) => albumResearchLinkHtml(source.url, source.site || source.title));
  return [
    answer.reason ? `<p class="utility-detail-meta">${escapeHtml(answer.reason)}</p>` : '',
    answer.check_note ? `<p class="utility-detail-meta">${escapeHtml(answer.check_note)}</p>` : '',
    sources.length ? `<p class="utility-detail-meta">Sources: ${sources.join(', ')}</p>` : '',
    ...tried.map((line) => `<p class="utility-detail-meta">${line}</p>`),
  ].join('');
}

function albumResearchReplacements(answer) {
  return (answer.replacements || []).map((item) => albumResearchLinkHtml(item.url,
    [item.artist, item.title].filter(Boolean).join(' - ') + (item.year ? ` (${item.year})` : '')));
}

function buildAlbumResearchHtml(answer) {
  if (!answer) return '';
  const proposed = answer.proposed_release_mbid
    ? albumResearchLinkHtml(`https://musicbrainz.org/release/${answer.proposed_release_mbid}`, answer.proposed_release_title) : '';
  const replacements = albumResearchReplacements(answer);
  const provider = ALBUM_RESEARCH_PROVIDERS[answer.provider];
  return `<p class="utility-detail-meta">${escapeHtml(albumResearchVerdict(answer))}</p>${
    proposed ? `<p class="utility-detail-meta">Suggested release: ${proposed}</p>` : ''}${
    buildAlbumResearchEvidenceHtml(answer)}${
    replacements.length ? `<p class="utility-detail-meta">Could replace it: ${replacements.join(', ')}</p>` : ''}${
    provider ? `<p class="utility-detail-meta">Answered by ${escapeHtml(`${provider} (${answer.model})`)}</p>` : ''}`;
}

// Problematic Files, for an album research could not settle: what was done and why nothing is certain, then the pages
// that have part of the album (services/album_research_note.py). It informs only: nothing here changes the album.
const ALBUM_RESEARCH_SEARCHES_KEPT = 40;

function albumResearchDecision(note) {
  const matched = note.asked_state === 'release' || note.asked_state === 'release_group';
  return { not_found: 'Not found on the web', not_same: 'The match is probably wrong' }[note.verdict]
    || (matched ? 'It is not certain that the match is right' : 'No certain match');
}

const albumResearchSongs = (count) => `${count} song${count === 1 ? '' : 's'}`;
// A song can be on a page under another title, so only its title is said to be missing.
const albumResearchTitles = (count, kind = '') => `${count} ${kind}title${count === 1 ? '' : 's'}`;

function albumResearchFits(fit) {
  const titled = fit.by_title + fit.apart_count;
  return [
    fit.same ? `${fit.same} of ${albumResearchSongs(fit.files)} with your length${fit.same === 1 ? '' : 's'}` : '',
    fit.same && fit.by_title ? `${fit.by_title} more by title` : '',
    !fit.same ? `${titled} of ${albumResearchSongs(fit.files)} by title` : '',
  ].filter(Boolean);
}

// What speaks for a page, as the chips of every suggestion say it.
function albumResearchEvidence(fit) {
  const titled = fit.by_title + fit.apart_count;
  const of = (count, noun) => (count === fit.files && count > 1 ? `All ${count} ${noun}s` : `${count} of ${fit.files} ${noun}${fit.files === 1 ? '' : 's'}`);
  return [
    of(fit.same || titled, fit.same ? 'length' : 'title'),
    fit.same && fit.by_title ? `${fit.by_title} more by title` : '',
  ].filter(Boolean);
}

function albumResearchMisfits(fit) {
  const paired = fit.same + fit.by_title + fit.apart_count;
  const rest = fit.apart_count - fit.apart.length;
  const more = (fit.listed || 0) - paired;
  return [
    ...fit.apart.map((song) => `“${song.title}” differs by ${musicBrainzEditionLength(song.seconds)}`),
    rest > 0 ? `${albumResearchSongs(rest)} more with another length` : '',
    fit.has_lengths ? '' : 'It gives no lengths',
    fit.listed === null ? 'It has single songs, not the album'
      : fit.files > paired ? `${albumResearchTitles(fit.files - paired)} not on it` : '',
    more > 0 ? `${albumResearchTitles(more, 'other ')} on it` : '',
    fit.from_search ? 'Seen only in a search result' : '',
  ].filter(Boolean);
}

function albumResearchTableHtml(config) {
  const table = buildDetailSuggestedLinksHtml(config);
  return table && `<div class="utility-detected-table">${table}</div>`;
}

// Pages with part of the album, as every detail lists what it suggests: the page's name, its site and what differs on
// it, what fits, and its site's badge. They are shown to look at, not to pick from.
function albumResearchPagesTableHtml(pages, { id = 'problematic-album-research-pages', heading = 'Suggested web pages' } = {}) {
  return albumResearchTableHtml({ id, ariaLabel: heading, heading,
    rows: pages.map(({ url, site, icon, fit }, index) => ({ value: `page-${index}`, service: 'web', url, site, icon, evidence: albumResearchEvidence(fit),
      name: fit.title || (fit.listed === null ? 'Single songs' : 'Track list'), facts: [fit.artist, site, ...albumResearchMisfits(fit)].filter(Boolean).join(' \u00b7 ') })) });
}

// Releases that could stand in for the album, in the same table.
function albumResearchReplacementsTableHtml(replacements) {
  return albumResearchTableHtml({ id: 'problematic-album-research-replacements', ariaLabel: 'Releases that could replace it', heading: 'Could replace it',
    rows: replacements.map(({ url, site, icon, title, artist, year }, index) => ({ value: `release-${index}`, service: 'web', url, site, icon, name: title,
      facts: [artist, year, site].filter(Boolean).join(' \u00b7 ') })) });
}

// What research did, for "What was looked at": its searches, then every other page it read. The reason stands in the
// decision; here only what the app's own check adds to it. Of a site with several pages each says which one it is.
function albumResearchLookedAt(note) {
  if (!note) return [];
  const searches = Number(note.searches) || 0;
  const provider = ALBUM_RESEARCH_PROVIDERS[note.provider];
  const related = note.related || [];
  const which = (page) => (related.filter((other) => other.site === page.site).length > 1 ? `${page.url.replace(/^https?:\/\/[^/]*/i, '')} \u00b7 ` : '');
  return [
    { label: `${searches ? `${searches >= ALBUM_RESEARCH_SEARCHES_KEPT ? 'At least ' : ''}${searches} web search${searches === 1 ? '' : 'es'}` : 'The web'}${provider ? ` by ${provider}` : ''}`,
      detail: note.reason && note.check_note },
    ...related.map((page) => ({ label: page.site, url: page.url, icon: page.icon, detail: `${which(page)}Looked at, not proven to be this album` })),
  ];
}

// An unmatched album's detail lists what was looked at itself, with the other sources (`lookedAt` false).
function buildAlbumResearchNoteHtml(note, { lookedAt = true } = {}) {
  if (!note) return '';
  return buildDetailDecisionHtml({ title: albumResearchDecision(note), reason: note.reason || note.check_note || '' })
    + albumResearchPagesTableHtml(note.pages || []) + albumResearchReplacementsTableHtml(note.replacements || [])
    + (lookedAt ? buildDetailLookedAtHtml(albumResearchLookedAt(note)) : '');
}

// Facts web pages give that MusicBrainz lacks: one line for each value, with every page it was read on, when and how
// sure it is. A page's track lengths are one line: how many there are.
const WEB_FACT_FIELDS = { date: 'Release date', label: 'Label', catalogue_number: 'Catalogue number', length: 'Track length',
  person: 'Credit', member: 'Member', country: 'Country', begin: 'Began', end: 'Ended', note: 'Note', genre: 'Genre' };
const WEB_FACT_CONFIDENCE = { high: 'sure', medium: 'fairly sure', low: 'not checked' };
// A genre: whether the page names it or it was concluded from what the page tells.
const WEB_GENRE_BASIS = { stated: 'named there', judged: 'concluded from the page' };

function webFactText(fact, lengthCount) {
  if (fact.field === 'length') return `Track lengths: ${lengthCount}`;
  const place = fact.subject_kind === 'track' ? `Disc ${fact.disc_number}, track ${fact.track_number}: ` : '';
  if (fact.field === 'genre') return `${fact.subject_kind === 'artist' ? "Artist's genre" : 'Genre'}: ${fact.value}`;
  return `${place}${WEB_FACT_FIELDS[fact.field] || 'Fact'}: ${fact.value}${fact.role ? ` (${(fact.role.startsWith('other') && fact.written) || fact.role})` : ''}`;
}

function buildWebFactsHtml(facts) {
  const lengths = new Map();
  for (const fact of facts || []) {
    if (fact.field === 'length') lengths.set(fact.url, (lengths.get(fact.url) || 0) + 1);
  }
  const lines = new Map();
  for (const fact of facts || []) {
    const text = webFactText(fact, lengths.get(fact.url));
    const read = String(fact.read_at || '').slice(0, 10);
    const pages = lines.get(text) || new Map();
    pages.set(fact.url, `${albumResearchLinkHtml(fact.url, fact.site)}, ${
      escapeHtml(`${read ? `read ${read}, ` : ''}${WEB_GENRE_BASIS[fact.basis] || WEB_FACT_CONFIDENCE[fact.confidence] || 'not checked'}`)}`);
    lines.set(text, pages);
  }
  return [...lines].map(([text, pages]) =>
    `<p class="utility-detail-meta">${escapeHtml(text)} (${[...pages.values()].join('; ')})</p>`).join('');
}

// "Remote info update needed": the fields a provider lacks, each with a page that has it.
function buildWebFactGapsHtml(gaps) {
  if (!gaps?.length) return '';
  const fields = gaps.map((gap) => `${escapeHtml(WEB_FACT_FIELDS[gap.field] || 'Fact')}${
    gap.count > 1 ? ` ×${Number(gap.count)}` : ''} (${albumResearchLinkHtml(gap.url, gap.site)})`);
  return `<p class="utility-detail-meta">Found on the web, missing on MusicBrainz: ${fields.join(', ')}</p>`;
}
