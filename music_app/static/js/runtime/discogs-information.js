// What Discogs says of an album, in the surfaces that show it: MusicBrainz Info and Problematic Files. Stored facts
// only, always named as Discogs'.
function discogsLinkHtml(page, id, name) {
  return ButtonComponent.renderExternalServiceLink({ service: 'discogs', href: `https://www.discogs.com/${page}/${id}`, subject: name, text: name })
    || `<span>${escapeHtml(name)}</span>`;
}

function discogsLabelText(label) {
  return [label.name, label.catno].filter(Boolean).join(' · ');
}

// Values are HTML; a fact without one is left out.
function discogsFactsHtml(facts) {
  const rows = facts.filter(([, value]) => value).map(([name, value]) => `<dt>${escapeHtml(name)}</dt><dd>${value}</dd>`).join('');
  return rows ? `<dl class="musicbrainz-retry-status">${rows}</dl>` : '';
}

function discogsEditionLineHtml(lead, release, markHtml = '') {
  const title = release.year ? `${release.title} (${release.year})` : release.title;
  return `<p class="musicbrainz-info__line"><span>${escapeHtml(lead)}</span>${discogsLinkHtml('release', release.id, title)}${markHtml}</p>`;
}

function discogsOtherEditionHtml(edition) {
  const facts = [edition.country, (edition.formats || []).join(', '), discogsLabelText({ name: edition.label, catno: edition.catno })]
    .filter(Boolean).join(' · ');
  return `<p class="musicbrainz-info__line">${discogsLinkHtml('release', edition.id, edition.year ? `${edition.title} (${edition.year})` : edition.title)}<span>${escapeHtml(facts)}</span></p>`;
}

// What the edition and the files agree on, as short marks; what speaks against it as a warning mark. The score the
// reasons add up to ranks editions and is never shown.
const DISCOGS_MATCH_MARKS = {
  lengths: ['Track lengths'], barcode: ['Barcode'], country: ['Country', 'Another country'], year: ['Year', 'Another year'],
  format: ['Format', 'Another format'], linked: ['MusicBrainz link'], catno: ['Catalogue number'], label: ['Label'],
};

function discogsMatchMarksHtml(reasons) {
  const marks = reasons.map((reason) => {
    const [agreed, against] = DISCOGS_MATCH_MARKS[reason.key] || [];
    const label = reason.agrees === true ? agreed || reason.text.replace(/ agrees?$/, '') : reason.agrees === false && against || reason.text;
    return buildStatusBadgeHtml({ label, size: 'compact', title: label === reason.text ? '' : reason.text,
      variant: reason.agrees === false ? 'warning' : reason.agrees === null ? 'info' : 'neutral' });
  }).join(' ');
  return marks;
}

// Files the edition lacks that another edition of the album holds.
function discogsBonusHtml(held) {
  const title = held.year ? `${held.title} (${held.year})` : held.title;
  return `<p class="musicbrainz-info__line"><span>Bonus from another edition:</span>${discogsLinkHtml('release', held.id, title)}<span>${escapeHtml(held.tracks.join(', '))}</span></p>`;
}

// MusicBrainz Info's Discogs block: the release's link always, then only the facts the server sends. Where
// MusicBrainz names the album's one release, those are the facts that release lacks, without marks or other
// editions. `used` is the certain release tag suggestions compare the album with, which may be another edition
// than the one that fits best; `listed` says that the album's connected resources name it already.
function buildDiscogsEditionHtml(edition, used = null, listed = false) {
  const usedHtml = used && !listed && used.id !== edition?.release?.id
    ? discogsEditionLineHtml(edition?.release ? 'Used for tag suggestions:' : 'Release:', used) : '';
  if (!edition?.release) {
    const message = { waiting: 'This album still waits to be compared with Discogs editions.',
      not_found: used || listed ? '' : edition?.reasons?.[0]?.text || 'Discogs has no release that matches this album.' }[edition?.state];
    if (!usedHtml && !message) return '';
    return buildUtilitySectionHeading('Discogs') + usedHtml
      + (message ? `<p class="musicbrainz-info__line"><span>${escapeHtml(message)}</span></p>` : '');
  }
  const { release } = edition;
  // Only where the app has chosen no one MusicBrainz release in the album's group ("names_edition").
  const fromDiscogs = edition.note === 'names_edition'
    ? buildStatusBadgeHtml({ label: 'Edition from Discogs', variant: 'info', size: 'compact' }) : '';
  const others = edition.others || [];
  return [
    buildUtilitySectionHeading('Discogs'),
    discogsEditionLineHtml(edition.state === 'partial' ? 'Closest release:' : 'Release:', release, fromDiscogs),
    usedHtml,
    (edition.bonus || []).map(discogsBonusHtml).join(''),
    discogsFactsHtml([
      ['Label', (release.labels || []).map((label) => escapeHtml(discogsLabelText(label))).join('<br>')],
      ['Barcode', escapeHtml(release.barcode || '')],
      ['Released', escapeHtml(release.released || '')],
      ['Country', escapeHtml(release.country || '')],
      ['Format', (release.formats || []).map(escapeHtml).join('<br>')],
      ['Matches', discogsMatchMarksHtml(edition.reasons || [])],
    ]),
    others.length ? buildCompactDataTableDisclosure({ variant: 'inline', summaryHtml: `Other editions that fit (${others.length})`,
      contentHtml: others.map(discogsOtherEditionHtml).join('') }) : '',
  ].join('');
}

// "Discogs: Missing the album" and "Discogs: Missing the edition" in Problematic Files: the releases something speaks
// for (the same artist, or tracks the files hold), each saying what fits and what differs, or the closest edition
// (proposed when it holds part of the files) and what differs; each with its Discogs page, and the owner's answer
// that Discogs lacks it, which keeps the label away. A missing album has no sentence: its label says it, and without
// a suggestion no table is drawn.
function buildDiscogsLacksHtml(lacks) {
  const edition = lacks.missing === 'edition';
  const rows = edition ? [lacks.closest].filter(Boolean) : lacks.seen;
  const files = lacks.proposed ? 'all your files. The proposed one holds part of them.' : 'your files.';
  const compared = lacks.compared === 1 ? `The one edition compared does not fit ${files}`
    : `None of the ${lacks.compared} editions compared fits ${files}`;
  const editionLabel = `${lacks.proposed ? 'Proposed' : 'Closest'} edition on Discogs`;
  const message = edition ? `Discogs has this album, but not this edition. ${compared}` : '';
  const table = rows.length ? buildUtilityCompactTable({
    id: 'problematic-discogs-closest', ariaLabel: edition ? editionLabel : 'Suggested releases on Discogs',
    columns: 'minmax(0,1.4fr) minmax(0,1fr) 72px', actionTrackWidth: '72px',
    columnsConfig: [{ key: 'release', label: edition ? editionLabel : 'Suggested release on Discogs' },
      { key: 'why', label: edition ? 'Difference' : 'Fits and differs' }, { key: 'action', label: 'Actions', action: true, header: 'screen-reader' }],
    headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline',
    rows: rows.map((release) => ({ key: String(release.id), cells: {
      release: `<span class="musicbrainz-identity-line"><strong>${escapeHtml(release.title)}</strong>${
        [release.artist, release.year].filter(Boolean).map((part) => `<small>${escapeHtml(part)}</small>`).join('')}</span>`,
      why: (release.differs || [...release.fits, release.why]).map(escapeHtml).join('<br>'),
      action: ButtonComponent.renderExternalServiceLink({ service: 'discogs', variant: 'icon', subject: release.title, href: release.discogs_url }),
    } })),
  }) : '';
  const answer = canReviewMusicBrainzMatches() ? ButtonComponent.renderButton({
    label: edition ? 'Edition not on Discogs' : 'Not on Discogs',
    attributes: { 'data-not-on-discogs': lacks.album_key, 'data-discogs-missing': lacks.missing },
  }) : '';
  return `${message ? `<p class="utility-detail-meta">${escapeHtml(message)}</p>` : ''}
    ${table ? `<div class="utility-detected-table">${table}</div>` : ''}
    ${answer ? `<div class="utility-detected-actions">${answer}</div>` : ''}`;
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
