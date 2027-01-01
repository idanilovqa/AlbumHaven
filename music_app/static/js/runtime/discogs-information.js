// What Discogs says of an album, in the surfaces that show it: MusicBrainz Info and Problematic Files. Stored facts
// only, always named as Discogs'.
function discogsLinkHtml(page, id, name) {
  return ButtonComponent.renderExternalServiceLink({ service: 'discogs', href: `https://www.discogs.com/${page}/${id}`, subject: name, text: name })
    || `<span>${escapeHtml(name)}</span>`;
}

function discogsOtherEditionHtml(edition) {
  const facts = [edition.country, (edition.formats || []).join(', '), [edition.label, edition.catno].filter(Boolean).join(' · ')]
    .filter(Boolean).join(' · ');
  return `<p class="musicbrainz-info__line">${discogsLinkHtml('release', edition.id, edition.year ? `${edition.title} (${edition.year})` : edition.title)}<span>${escapeHtml(facts)}</span></p>`;
}

// What MusicBrainz Info's Discogs section tells, one sheet of facts whichever job found the release. `edition`: what the edition
// check stored ({ state, release, matches_on, differs, notes, others, bonus }); `used`: the certain release the tags are
// compared with, which stands alone while no edition is stored and has a row of its own where it is another one.
// "Matches on" names only what of the files was compared and agrees. `given`: the release the user connected, which is the
// one shown whatever a job found; what was found about another one is then not told.
function buildDiscogsInfoHtml(edition, used = null, given = null) {
  if (given && given.id !== edition?.release?.id) return buildDiscogsInfoHtml(null, given.id === used?.id ? used : given);
  const release = edition?.release || used;
  const line = (message) => (message ? `<p class="musicbrainz-info__line"><span>${escapeHtml(message)}</span></p>` : '');
  const waiting = edition?.state === 'waiting' ? 'This album still waits to be compared with Discogs editions.' : '';
  if (!release) {
    const message = waiting || (edition?.state === 'not_found' ? edition.reasons?.[0]?.text || 'Discogs has no release that matches this album.' : '');
    return line(message);
  }
  const own = used?.id === release.id ? used : {};
  const known = (name) => (release[name]?.length ? release[name] : own[name] || []);
  const spans = (values) => (values || []).map((value) => `<span>${escapeHtml(value)}</span>`).join('');
  const badges = (labels, variant) => (labels || []).map((label) => buildStatusBadgeHtml({ label, variant, size: 'compact' })).join('');
  const differing = (texts) => (texts || []).map((message) => buildAlertLabelHtml({ severity: 'warning', message, wrap: true })).join('');
  const linked = (item) => `${discogsLinkHtml('release', item.id, item.title)}${item.year ? `<small>${escapeHtml(item.year)}</small>` : ''}`;
  const others = edition?.others || [];
  return [
    buildFactSheetHtml({ id: 'musicbrainz-info-discogs', label: 'Discogs release', facts: [
      // The mark: only where the app has chosen no one MusicBrainz release in the album's group ("names_edition").
      [edition?.state === 'partial' ? 'Closest release' : 'Release',
        linked(release) + (edition?.note === 'names_edition' ? badges(['Edition from Discogs'], 'info') : '')],
      ['Used for tags', used && used.id !== release.id ? linked(used) : ''],
      ['Bonus tracks from', (edition?.bonus || []).map((held) => linked(held) + spans([held.tracks.join(', ')])).join('')],
      ['Label', known('labels').map(({ name, catno }) => `<span>${escapeHtml(name)}${catno ? ` <small>${escapeHtml(catno)}</small>` : ''}</span>`).join('')],
      ['Format', spans(known('formats'))],
      ['Country', escapeHtml(release.country || own.country || '')],
      ['Released', escapeHtml(release.released || '')],
      ['Barcode', escapeHtml(release.barcode || '')],
      ['Matches on', badges(edition?.matches_on?.length ? edition.matches_on : own.matches_on)],
      ['Differs', differing(edition?.differs)],
      ['Note', spans(edition?.notes)],
    ] }),
    line(waiting),
    others.length ? buildCompactDataTableDisclosure({ variant: 'inline', summaryHtml: `Other editions that fit (${others.length})`,
      contentHtml: others.map(discogsOtherEditionHtml).join('') }) : '',
  ].join('');
}

// The releases a "Discogs: Missing" detail suggests: for the edition the closest one, for the album those seen. The
// server sends only releases whose songs support them (shown_lacks).
function discogsSuggestions(lacks) {
  return lacks.missing === 'edition' ? [lacks.closest].filter(Boolean) : lacks.seen;
}

// The one the "Apply" button connects: the picked one, or the only one there is.
function pickedDiscogsSuggestion(album) {
  const suggestions = discogsSuggestions(album.discogs_lacks);
  return suggestions.find((release) => String(release.id) === String(album.discogs_suggestion))
    || (suggestions.length === 1 ? suggestions[0] : null);
}

// What a track of the user's and its track on the closest edition differ in.
function discogsTrackChange(track) {
  if (track.change === 'position') return detailChangeText({ field: 'position', old: track.position, new: track.remote_position }, 'reorder');
  if (track.change === 'title') return detailChangeText({ field: 'title', old: track.title, new: track.remote_title }, 'rename');
  return { absent: 'Not on this edition', length: 'Another length', missing: `Track ${track.remote_position}, not in your files` }[track.change] || '';
}

// "Discogs: Missing the album" and "Discogs: Missing the edition": the suggested releases with their evidence, the
// tracks in which the closest edition differs from the files, a search, and what was looked at. "Apply" connects the
// picked release by the detail's own link field (connectAlbumLink), which says what became of it and asks first where
// the release does not fit; "Not on Discogs" keeps the label away. Without a suggestion the detail says so.
function buildDiscogsLacksHtml(album) {
  const lacks = album.discogs_lacks;
  const edition = lacks.missing === 'edition';
  const suggestions = discogsSuggestions(lacks);
  const picked = pickedDiscogsSuggestion(album);
  const heading = edition ? `${lacks.proposed ? 'Proposed' : 'Closest'} edition on Discogs` : 'Suggested releases on Discogs';
  const files = lacks.proposed ? 'all your files. The proposed one holds part of them.' : 'your files.';
  const compared = lacks.compared === 1 ? `The one edition compared does not fit ${files}`
    : `None of the ${lacks.compared} editions compared fits ${files}`;
  const line = (text) => `<p class="utility-detail-meta">${escapeHtml(text)}</p>`;
  const links = buildDetailSuggestedLinksHtml({
    id: 'problematic-discogs-suggestions', ariaLabel: heading, inputName: 'discogs-suggestion', heading, selected: picked?.id,
    rows: suggestions.map((release) => ({ value: release.id, name: release.title, service: 'discogs', url: release.discogs_url,
      facts: [release.artist, release.year, release.why].filter(Boolean).join(' · '), evidence: release.fits })),
  });
  // An answer stored before the tracks were kept says in words what differs.
  const tracks = (edition && lacks.closest?.tracks) || [];
  const differs = (edition && (tracks.length ? lacks.closest.album_differs : lacks.closest?.differs)) || [];
  const table = buildDetailCompareTableHtml({
    id: 'problematic-discogs-tracks', ariaLabel: 'Tracks that differ from this edition', remoteLabel: 'On Discogs',
    rows: tracks.map((track, index) => ({ key: index, position: track.position, title: track.title, remoteTitle: track.remote_title,
      seconds: track.seconds, remoteSeconds: track.remote_seconds, note: discogsTrackChange(track) })),
  });
  const busy = album.musicbrainz_link_ui?.busy === true;
  const connected = picked && (album.musicbrainz_resources || []).some((resource) => resource.url === picked.discogs_url);
  return [
    suggestions.length ? '' : line('No matching release was found on Discogs.'),
    edition ? line(`${suggestions.length ? 'Discogs has this album, but not this edition. ' : ''}${compared}`) : '',
    links ? `<div class="utility-detected-table">${links}</div>` : '',
    ...differs.map(line),
    table,
    buildDetailSearchLinksHtml({ artist: album.album_artist, title: album.name, services: ['discogs', 'google', 'yandex'] }),
    buildDetailLookedAtHtml([...lacks.asked.map((asked) => ({ label: asked.charAt(0).toUpperCase() + asked.slice(1) })),
      { label: lacks.compared ? `${lacks.compared} edition${lacks.compared === 1 ? '' : 's'} of this album compared with your files` : '' }]),
    buildDetailFooterHtml({
      apply: suggestions.length && canConnectAlbums() ? { disabled: !picked || busy || connected, title: 'Connect the picked release to this album',
        attributes: { 'data-discogs-apply': '1', ...(busy ? { 'aria-busy': 'true' } : {}) } } : null,
      others: canReviewMusicBrainzMatches() ? [{ label: edition ? 'Edition not on Discogs' : 'Not on Discogs',
        attributes: { 'data-not-on-discogs': lacks.album_key, 'data-discogs-missing': lacks.missing } }] : [],
    }),
  ].join('');
}

function applyDiscogsSuggestion(album) {
  const picked = pickedDiscogsSuggestion(album);
  if (!picked || album.musicbrainz_link_ui?.busy) return;
  album.musicbrainz_link_ui = { value: picked.discogs_url };
  void connectAlbumLink(album);
}

// A pick, "Apply" or "Not on Discogs" in the open detail; whether the event was one of them.
function handleDiscogsLacksEvent(event) {
  const target = event.target;
  const picking = event.type === 'change' && target?.name === 'discogs-suggestion';
  const pressed = event.type === 'click' ? target?.closest?.('[data-discogs-apply], [data-not-on-discogs]') : null;
  if (!picking && !pressed) return false;
  if (pressed) event.preventDefault();
  if (pressed?.dataset.notOnDiscogs) {
    void keepAlbumOffDiscogs(pressed.dataset.notOnDiscogs, pressed.dataset.discogsMissing);
    return true;
  }
  const album = selectedProblematicItem();
  if (!album?.discogs_lacks) return false;
  if (picking) {
    album.discogs_suggestion = target.value;
    renderProblematicFiles({ preserveProblematicTree: true });
  } else applyDiscogsSuggestion(album);
  return true;
}

const albumsKeptOffDiscogs = new Set();

async function keepAlbumOffDiscogs(albumKey, missing) {
  if (albumsKeptOffDiscogs.has(albumKey)) return;
  albumsKeptOffDiscogs.add(albumKey);
  try {
    const response = await fetch('/api/discogs/albums/not-on-discogs', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ album_key: albumKey, missing }),
    });
    // 404: a later check says something else of the album, so the list shown is old.
    if (!response.ok && response.status !== 404) throw new Error('This could not be saved. Try again shortly.');
    await loadProblematicFiles(true);
  } catch (error) {
    showToast(error.message, 'error', 3200);
  } finally {
    albumsKeptOffDiscogs.delete(albumKey);
  }
}
