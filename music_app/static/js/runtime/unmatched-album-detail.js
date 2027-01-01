// Problematic Files, an album matched with no MusicBrainz release for certain ("MBID: Album not found", "MBID: Match not
// confirmed", or unlinked by its owner): the suggested releases, the picked one's tracks beside the album's, a field to
// connect a page by hand, searches, and what was looked at. Its parts are problematic-detail-builders.js'; the
// suggestions come with the album's resources, in one read (services/album_suggested_matches.py).

// The suggested releases, best first. Before they are read, or for an account that may not, an unlinked album's row
// already names them, without their tracks.
function unmatchedAlbumMatches(album) {
  return album.musicbrainz_matches || (album.musicbrainz_unlinked?.suggestions || []).map((suggestion) => ({
    reference: suggestion.musicbrainz_url, url: suggestion.musicbrainz_url, title: suggestion.title, year: suggestion.year,
    evidence: [musicBrainzSuggestionEvidence(suggestion)],
  }));
}

function pickedAlbumMatch(album) {
  const matches = unmatchedAlbumMatches(album);
  return matches.find((match) => match.reference === album.musicbrainz_match_ui?.picked) || matches[0] || null;
}

function buildAlbumMatchComparisonHtml(match) {
  const { finding, paired, rows } = match.comparison;
  const own = rows.filter((row) => row.title !== null).length;
  return buildUtilitySectionHeading(`Compared with ${match.title}`) + buildDetailCompareTableHtml({
    id: 'problematic-album-match', ariaLabel: `Your tracks beside ${match.title}`, finding,
    line: paired === rows.length ? 'Every track is on this release.' : `${paired} of your ${own} tracks are on this release.`,
    rows: rows.map((row) => ({ key: row.key, position: row.position, title: row.title, remoteTitle: row.remote_title,
      seconds: row.seconds, remoteSeconds: row.remote_seconds, change: row.change,
      note: row.title === null ? 'Not in your files' : row.remote_title === null ? 'Not on this release' : '' })),
  });
}

function buildAlbumMatchesHtml(matches, picked) {
  const table = buildDetailSuggestedLinksHtml({ id: 'problematic-album-matches', ariaLabel: 'Suggested MusicBrainz releases',
    inputName: 'problematic-album-match', selected: picked?.reference,
    rows: matches.map((match) => ({ value: match.reference, name: match.title, url: match.url, evidence: match.evidence,
      facts: [match.artist, match.year, ...(match.edition || []), match.track_count && `${match.track_count} track${match.track_count === 1 ? '' : 's'}`].filter(Boolean).join(' · ') })) });
  return table && `<div class="utility-detected-table">${table}</div>`;
}

// Discogs' own page is linked by its badge in the detail's header.
function unmatchedAlbumLookedAt(album, matches) {
  const missing = album.musicbrainz_edition_missing;
  const note = album.musicbrainz_research;
  const searches = Number(note?.searches) || 0;
  const provider = ALBUM_RESEARCH_PROVIDERS[note?.provider];
  const proof = pickedAlbumMatch(album)?.titles_proven_by;
  const notFound = album.problem_reasons?.includes(MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL);
  const known = album.musicbrainz_matches || matches.length || notFound;
  const none = notFound || album.musicbrainz_unlinked ? 'No release fits this album' : 'No release is certain';
  return [
    known && { label: 'MusicBrainz', detail: matches.length ? `${matches.length} release${matches.length === 1 ? '' : 's'} suggested` : none },
    missing?.source === 'discogs_edition' && { label: 'Discogs', detail: 'It has this album' },
    proof && { label: proof.site, detail: 'It lists this album with your titles',
      ...(/^https:\/\/www\.discogs\.com\//.test(proof.url) ? { service: 'discogs', url: proof.url } : {}) },
    note && { label: `${searches ? `${searches} web search${searches === 1 ? '' : 'es'}` : 'The web'}${provider ? ` by ${provider}` : ''}`,
      detail: [note.reason, note.check_note].filter(Boolean).join(' ') || 'No certain match' },
    ...(note?.related || []).map((page) => ({ label: page.site, detail: 'Looked at, not proven to be this album' })),
  ].filter(Boolean);
}

function buildUnmatchedAlbumHtml(album) {
  // An unlinked album's row may name its key there alone; its resources are read by it.
  album.musicbrainz_album_key ||= album.musicbrainz_unlinked.album_key;
  const matches = unmatchedAlbumMatches(album);
  const picked = pickedAlbumMatch(album);
  const ui = album.musicbrainz_match_ui || {};
  const mayLookUp = album.problem_reasons?.includes(MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL)
    && typeof canRequestMusicBrainzLookups === 'function' && canRequestMusicBrainzLookups();
  // MusicBrainz is said to be wrong only where another source lists the album's own titles.
  const wrong = picked?.titles_proven_by && picked.comparison?.finding === 'rename' ? picked.titles_proven_by : null;
  // What a release would change is known once its tracks are read.
  const reading = !album.musicbrainz_matches && !album.musicbrainz_resources_unread;
  const changes = Boolean(picked?.comparison?.finding);
  const { type, edit } = musicBrainzAlbumButtons(album);
  const apply = picked && canConnectAlbums() ? { disabled: ui.busy === true || reading, attributes: { 'data-album-match-apply': '1', ...(ui.busy ? { 'aria-busy': 'true' } : {}) },
    title: changes ? 'Connects this release and corrects your tags from it' : 'Connects this release' } : null;
  return `<div class="utility-unmatched-album" data-unmatched-album="${escapeHtml(album.musicbrainz_album_key)}">
    ${album.musicbrainz_unlinked ? '<p class="utility-detail-meta">You unlinked this album from MusicBrainz.</p>' : ''}
    ${picked?.comparison ? buildAlbumMatchComparisonHtml(picked) : ''}
    ${buildAlbumMatchesHtml(matches, picked)}
    ${album.musicbrainz_matches && !matches.length ? '<p class="utility-detail-meta">No matching album or edition was found on MusicBrainz.</p>' : ''}
    ${buildAlbumResearchNoteHtml(album.musicbrainz_research, { pagesOnly: true })}
    ${buildAlbumLinkHtml(album, { unmatched: true })}
    ${buildDetailSearchLinksHtml({ artist: album.album_artist, title: album.name })}
    ${buildDetailLookedAtHtml(unmatchedAlbumLookedAt(album, matches), { open: true })}
    ${ui.error ? buildOnPageAlertHtml({ severity: 'error', title: 'This release was not applied', message: ui.error }) : ''}
    ${buildDetailFooterHtml({
    others: [
      mayLookUp && { label: 'Look up again', title: 'Search MusicBrainz for the album again',
        attributes: { 'data-musicbrainz-lookup-album': album.musicbrainz_album_key, 'data-musicbrainz-lookup': 'album' } },
      type,
      wrong && { label: 'Fix titles on MusicBrainz', title: `${wrong.site} lists this album with your titles`,
        attributes: { 'data-open-musicbrainz-url': `https://musicbrainz.org/release/${picked.release_mbid}/edit` } },
      apply && edit,
    ].filter(Boolean),
    // Without a release to apply, adding the album to MusicBrainz is what is left to do.
    apply: apply || edit,
  })}
  </div>`;
}

// Connects the picked release; where its tracks differ in titles or order, the album's tags are then corrected from it.
async function applyAlbumMatch(album) {
  const match = pickedAlbumMatch(album);
  if (!match || album.musicbrainz_match_ui?.busy || !canConnectAlbums()) return;
  const albumKey = album.musicbrainz_album_key;
  const show = (ui) => { album.musicbrainz_match_ui = { picked: match.reference, ...ui }; showAlbumLink(album); };
  let connected = false;
  show({ busy: true });
  try {
    let answer = await connectAlbumToRelease(albumKey, match.reference, false);
    if (answer.status === 'differs') {
      if (!await showAppConfirmDialog({ title: 'Connect anyway?', acceptLabel: 'Connect anyway', message: answer.message })) return show({});
      answer = await connectAlbumToRelease(albumKey, match.reference, true);
    }
    if (answer.status !== 'saved' && answer.status !== 'unchanged') throw new Error(answer.message || 'The release could not be connected. Try again shortly.');
    connected = true;
    const corrects = Boolean(match.release_mbid && match.comparison?.finding);
    if (corrects) await saveAlbumTagSource(albumKey, { source: 'musicbrainz', reference: match.release_mbid });
    showToast(corrects ? 'Connected. Your tags are corrected from this release; each change can be undone in the Edits Queue.'
      : 'Connected to this MusicBrainz release.', 'success', 3600);
    album.musicbrainz_match_ui = {};
    await loadProblematicFiles(true);
  } catch (error) {
    const reason = error?.message || 'Try again shortly.';
    show({ error: connected ? `The release is connected, but your tags were not corrected. ${reason}` : reason });
  }
}

function handleUnmatchedAlbumEvent(event) {
  const album = event.target?.closest?.('[data-unmatched-album]') && selectedProblematicItem();
  if (!album) return false;
  if (event.type === 'change' && event.target.matches?.('[data-detail-suggestion]')) {
    if (album.musicbrainz_match_ui?.busy) return true;
    album.musicbrainz_match_ui = { picked: event.target.value };
    showAlbumLink(album);
    return true;
  }
  if (event.type !== 'click' || !event.target.closest('[data-album-match-apply]')) return false;
  event.preventDefault();
  void applyAlbumMatch(album);
  return true;
}
