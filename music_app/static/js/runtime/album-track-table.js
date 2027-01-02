const albumTrackCreditMotion = new WeakMap();

function disposeAlbumTrackCreditMotion(root) {
  albumTrackCreditMotion.get(root)?.();
  albumTrackCreditMotion.delete(root);
}

function syncAlbumTrackCreditMotion(root) {
  disposeAlbumTrackCreditMotion(root);
  if (!root?.querySelectorAll || typeof ResizeObserver !== 'function') return;
  const rows = Array.from(root.querySelectorAll('.album-track-table__secondary'));
  if (!rows.length) return;
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  let frame = 0;
  let disposed = false;
  // Only on-screen credits pan; hundreds of off-screen infinite animations
  // (long Loose Tracks lists) kept the compositor and style engine busy.
  const visible = new Set();
  const refresh = () => {
    frame = 0;
    // Read every width before writing any class: interleaving forced one
    // synchronous layout per row.
    const motions = rows.map((row) => (!reduced.matches && visible.has(row)
      ? resolveRunningLineMotion({ clientWidth: row.clientWidth, scrollWidth: row.firstElementChild.scrollWidth })
      : null));
    // The pan's distance and duration are custom properties: without them its animation
    // shorthand is invalid and the credit never moves.
    rows.forEach((row, index) => {
      const motion = motions[index];
      row.classList.toggle('is-credit-overflowing', Boolean(motion?.overflowing));
      if (motion?.overflowing) applyRunningLineMotion(row, motion);
      else clearRunningLineMotion(row);
    });
  };
  const schedule = () => {
    if (!disposed && !frame) frame = requestAnimationFrame(refresh);
  };
  const observer = new ResizeObserver(schedule);
  const visibility = typeof IntersectionObserver === 'function'
    ? new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) visible.add(entry.target);
        else visible.delete(entry.target);
      }
      schedule();
    })
    : null;
  for (const row of rows) {
    observer.observe(row);
    observer.observe(row.firstElementChild);
    if (visibility) visibility.observe(row);
    else visible.add(row);
  }
  reduced.addEventListener('change', schedule);
  document.fonts?.ready.then(schedule);
  albumTrackCreditMotion.set(root, () => {
    disposed = true;
    cancelAnimationFrame(frame);
    observer.disconnect();
    visibility?.disconnect();
    reduced.removeEventListener('change', schedule);
    for (const row of rows) { row.classList.remove('is-credit-overflowing'); clearRunningLineMotion(row); }
  });
  schedule();
}

function buildAlbumTrackPlayButtonHtml(track = {}) {
  const trackPath = String(track.path || '');
  const mediaRef = String(track.mediaRef || track.media_ref || '');
  const cueSegmentRef = String(track.cueSegmentRef || track.cue_segment_ref || '');
  const trackIdentity = trackPath || mediaRef || cueSegmentRef;
  const playbackRef = String(track.playbackRef || track.playback_ref || '');
  const playbackRefExpiresAt = String(track.playbackRefExpiresAt || track.playback_ref_expires_at || '');
  const trackId = String(track.trackId || '');
  const fileFormat = String(track.fileFormat || track.file_format || '');
  const sampleRate = Number(track.sampleRate || track.sample_rate) || 0;
  const title = String(track.playbackTitle || track.title || 'Track');
  const artist = String(track.artist || '');
  const albumArtist = String(track.albumArtist || track.album_artist || '');
  const album = String(track.album || '');
  const coverRef = String(track.coverRef || track.cover_ref || '');
  const durationSeconds = Number(track.durationSeconds || track.duration_seconds || 0);
  const isPlaying = Boolean(track.isPlaying);
  const iconName = isPlaying ? 'pause' : 'play';
  const icon = ButtonComponent.renderIconSvg(iconName, {
    className: `album-track-table__play-icon ui-icon--${iconName}`,
  });
  const source = playerTrackSource({ path: trackPath, mediaRef, cueSegmentRef });
  return `<button class="play-track-button album-track-table__play" data-src="${source}" data-track-path="${escapeHtml(trackIdentity)}" data-track-id="${escapeHtml(trackId)}" data-track-format="${escapeHtml(fileFormat)}"${sampleRate > 0 ? ` data-track-sample-rate="${sampleRate}"` : ''}${mediaRef ? ` data-media-ref="${escapeHtml(mediaRef)}"` : ''}${cueSegmentRef ? ` data-cue-segment-ref="${escapeHtml(cueSegmentRef)}"` : ''}${playbackRef ? ` data-playback-ref="${escapeHtml(playbackRef)}"` : ''}${playbackRefExpiresAt ? ` data-playback-ref-expires-at="${escapeHtml(playbackRefExpiresAt)}"` : ''} data-track-title="${escapeHtml(title)}" data-track-artist="${escapeHtml(artist)}" data-track-album-artist="${escapeHtml(albumArtist)}" data-track-album="${escapeHtml(album)}" data-track-cover="${escapeHtml(coverRef)}" data-track-duration-seconds="${durationSeconds}" type="button" aria-label="${isPlaying ? 'Pause track' : 'Play track'}">${icon}</button>`;
}

function buildAlbumTrackCreditHtml(credit) {
  return credit ? `<span class="album-track-table__secondary" title="${escapeHtml(credit)}"><span>${escapeHtml(credit)}</span></span>` : '';
}

// A header sorts its table by that column: first the way the column reads best, then the other way, then the
// album's own order again. Only the rows on screen move; what plays next stays the album's order.
const ALBUM_TRACK_SORT_FIRST = { number: 'ascending', title: 'ascending', duration: 'ascending' };
const ALBUM_TRACK_LOVE_ORDER = { loved: 1, obsessed: 2 };

function albumTrackSortValue(row, key) {
  const cell = row.querySelector(`[data-cdt-column="${key}"]`);
  if (key === 'title') return String(row.querySelector('.album-track-table__title')?.firstChild?.textContent || '').trim().toLocaleLowerCase();
  if (key === 'rating') return Number(cell?.querySelector('[data-rating-value]')?.dataset.ratingValue) || 0;
  if (key === 'listens') return Number(cell?.querySelector('[data-listens]')?.dataset.listens) || 0;
  if (key === 'popularity') return Number(cell?.querySelector('[data-popularity]')?.dataset.popularity) || 0;
  if (key === 'love') return ALBUM_TRACK_LOVE_ORDER[cell?.querySelector('[data-love-tier]')?.dataset.loveTier] || 0;
  const text = String(cell?.textContent || '');
  if (key === 'duration') return text.trim().split(':').reduce((seconds, part) => seconds * 60 + (Number(part) || 0), 0);
  return Number(text.replace(/[^\d.]/g, '')) || 0;
}

function sortAlbumTrackTable(header) {
  const table = header.closest('.compact-data-table');
  const key = header.getAttribute('data-cdt-column');
  const rows = Array.from(table.querySelectorAll('[data-track-row-path]'));
  if (!key || rows.length < 2) return;
  rows.forEach((row, index) => { row.dataset.trackOrder ??= String(index); });
  table.querySelectorAll('.album-track-table__section-row').forEach((section) => {
    section.dataset.sectionBefore ??= section.nextElementSibling?.dataset.trackOrder || '';
  });
  const first = ALBUM_TRACK_SORT_FIRST[key] || 'descending';
  const now = header.getAttribute('aria-sort');
  const next = !now ? first : now === first ? (first === 'ascending' ? 'descending' : 'ascending') : '';
  table.querySelectorAll('[role="columnheader"][aria-sort]').forEach((other) => other.removeAttribute('aria-sort'));
  const way = next === 'descending' ? -1 : 1;
  const values = new Map(rows.map((row) => [row, next ? albumTrackSortValue(row, key) : 0]));
  rows.sort((left, right) => {
    const [one, two] = [values.get(left), values.get(right)];
    const order = typeof one === 'string' ? one.localeCompare(two) : one - two;
    return (next ? order * way : 0) || Number(left.dataset.trackOrder) - Number(right.dataset.trackOrder);
  });
  if (next) header.setAttribute('aria-sort', next);
  table.toggleAttribute('data-track-sorted', Boolean(next));
  // In the album's order a section heading goes back before its first song.
  const sections = next ? [] : Array.from(table.querySelectorAll('.album-track-table__section-row'));
  const parent = rows[0].parentElement;
  rows.forEach((row) => parent.append(row));
  sections.forEach((section) => {
    const own = section.dataset.sectionBefore && parent.querySelector(`[data-track-order="${section.dataset.sectionBefore}"]`);
    if (own) parent.insertBefore(section, own);
  });
}

// Track rows (display titles and credits) that arrive after a gallery copy rendered the table are
// written into the rendered rows, so every row keeps its element, order and place (a compact row's
// credit shares its Play button's height; album-track-table.css).
// `albumPopularity`: the details' album_popularity, for the album's own Last.fm line.
function applyAlbumTrackRows(root, trackRows, albumPopularity = null) {
  if (!root?.querySelectorAll || !Array.isArray(trackRows)) return;
  if (typeof applyTrackPreferences === 'function') applyTrackPreferences(root, trackRows);
  const byPath = new Map(trackRows.map((row) => [String(row?.path || ''), row]));
  applyAlbumTrackNumbers(root, byPath, albumPopularity);
  let credited = false;
  for (const row of root.querySelectorAll('[data-track-row-path]')) {
    const trackRow = byPath.get(row.getAttribute('data-track-row-path'));
    const title = row.querySelector('.album-track-table__title');
    if (!trackRow || !title || title.querySelector('.album-track-table__secondary')) continue;
    const displayTitle = String(trackRow.title || '').trim();
    if (displayTitle && title.firstChild?.nodeType === 3) title.firstChild.nodeValue = displayTitle;
    const credit = String(trackRow.secondary_artist || '').trim();
    if (!credit) continue;
    title.insertAdjacentHTML('beforeend', buildAlbumTrackCreditHtml(credit));
    row.classList.add('album-track-table__row--secondary');
    credited = true;
  }
  if (credited) syncAlbumTrackCreditMotion(root);
}

// A gallery copy has no plays or listens either: they are written into the cells the table already drew, and
// the album's listens into their place above the table.
function applyAlbumTrackNumbers(root, trackRowsByPath, albumPopularity) {
  for (const row of root.querySelectorAll('[data-track-row-path]')) {
    const stats = trackRowsByPath.get(row.getAttribute('data-track-row-path'))?.track_stats;
    if (!stats) continue;
    for (const [column, html] of [['plays', buildTrackPlaysHtml(stats)], ['listens', buildTrackListensHtml(stats)], ['popularity', buildTrackPopularityHtml(stats)]]) {
      const cell = row.querySelector(`[data-cdt-column="${column}"]`);
      if (cell && html) cell.innerHTML = html;
    }
  }
  const albumListens = root.querySelector('[data-album-listens]');
  if (albumListens) albumListens.innerHTML = buildAlbumListensHtml(albumPopularity);
}

// Only a playing row carries the perimeter spectrum (album-track-table.css).
const ALBUM_TRACK_SPECTRUM_HTML = '<span class="album-track-table__spectrum" aria-hidden="true"></span>';

// The Problematic Files "!": opens the Problematic Files entry that lists trackPath. compact sits beside a label
// (a duplicate copy's tab) without making it taller.
function buildTrackProblemLinkHtml({
  trackPath, title, ariaLabel = 'Open this track in Problematic Files', compact = false,
}) {
  return `<button class="track-problem-link${compact ? ' track-problem-link--compact' : ''}" type="button" data-open-track-problematic="1" data-track-path="${escapeHtml(String(trackPath || ''))}" title="${escapeHtml(title)}" aria-label="${escapeHtml(ariaLabel)}">!</button>`;
}

function buildAlbumTrackTableRow(track = {}, index = 0, config = {}) {
  const trackPath = String(track.path || '');
  const trackIdentity = trackPath || String(
    track.mediaRef || track.media_ref || track.cueSegmentRef || track.cue_segment_ref || '',
  );
  const classes = ['album-track-table__row'];
  if (track.isCurrent) classes.push('album-track-table__row--current');
  if (track.isPlaying) classes.push('album-track-table__row--playing');
  if (track.isSearchMatch) classes.push('album-track-table__row--search-match');
  if (track.isPlaying && config.playingAnimation !== false) classes.push('album-track-table__row--animated');
  const secondary = String(track.secondaryArtist || track.secondary_artist || '').trim();
  if (secondary) classes.push('album-track-table__row--secondary');
  const mobileTitleSupplement = typeof config.mobileTitleSupplement === 'function'
    ? String(config.mobileTitleSupplement(track, index) || '')
    : '';
  // titlePrefix (e.g. "Artist / ") is drawn before the title without becoming part of the title text.
  const titlePrefix = String(track.titlePrefix || '').trim();
  const titleHtml = `<span class="album-track-table__title"${titlePrefix ? ` data-title-prefix="${escapeHtml(`${titlePrefix} / `)}"` : ''}>${escapeHtml(track.title || '')}${buildAlbumTrackCreditHtml(secondary)}${mobileTitleSupplement ? `<span class="album-track-table__mobile-meta">${mobileTitleSupplement}</span>` : ''}</span>`;
  const problemReasons = (Array.isArray(track.problemReasons) ? track.problemReasons : [])
    .map((reason) => String(reason || '').trim()).filter(Boolean);
  // The reasons arrive with Album Details, so hovering never loads Problematic Files.
  const problemTitle = problemReasons.length
    ? `${problemReasons.join(', ')}. Open this track in Problematic Files`
    : 'Open this track in Problematic Files';
  const problemHtml = track.isProblematic
    // A track whose problem is a copy outside the album folder leads to that copy's entry (owner, 2026-11-24).
    ? buildTrackProblemLinkHtml({ trackPath: String(track.problemTrackPath || '').trim() || trackPath, title: problemTitle })
    : '';
  const displayPath = String(track.displayPath || track.display_path || track.file_name || '').trim();
  // A track without a number shows _, never its row position (owner, 2026-11-24).
  const taggedNumber = 'trackNumber' in track ? track.trackNumber
    : ('track_number' in track ? track.track_number : index + 1);
  const trackNumber = String(taggedNumber ?? '').trim() || '_';
  const optionalCells = Object.fromEntries((config.optionalColumns || []).map((column) => [
    column.key,
    { content: String(column.cell(track, index) || '') },
  ]));
  const preferenceCells = config.preferences ? {
    rating: { content: buildTrackRatingHtml({ identity: trackIdentity, value: trackRatingValue(track.trackPreference), title: track.title }) },
    plays: { content: buildTrackPlaysHtml(track.trackStats) },
    listens: { content: buildTrackListensHtml(track.trackStats) },
    popularity: { content: buildTrackPopularityHtml(track.trackStats) },
    love: { content: buildLoveButtonHtml({ identity: trackIdentity, tier: trackLoveTier(track.trackPreference), differs: trackLoveDiffers(track.trackPreference), shared: trackLoveShared(track.trackPreference) }) },
  } : {};
  return {
    key: trackIdentity || `${index + 1}`,
    className: classes.join(' '),
    dataAttributes: {
      'track-row-path': trackIdentity,
      'track-search-match': track.isSearchMatch ? 'true' : '',
      'track-playing': track.isPlaying ? 'true' : '',
    },
    cells: {
      number: { content: `${track.isPlaying ? ALBUM_TRACK_SPECTRUM_HTML : ''}<span class="album-track-table__number-play"><span class="album-track-table__number">${escapeHtml(trackNumber)}</span>${buildAlbumTrackPlayButtonHtml(track)}</span>` },
      title: { content: titleHtml },
      ...preferenceCells,
      ...optionalCells,
      path: { content: `<span class="album-track-table__path" title="${escapeHtml(displayPath)}">${escapeHtml(displayPath)}</span>` },
      problem: { content: problemHtml },
      duration: { content: `<span class="track-duration" data-track-duration-path="${escapeHtml(trackIdentity)}" data-original-duration="${escapeHtml(track.originalDuration || track.duration || '')}">${escapeHtml(track.duration || '')}</span>` },
    },
  };
}

// A song's plays. Plays of a title the artist used on several albums are divided between them, and say so.
function buildTrackPlaysHtml(stats) {
  const plays = Number(stats?.scrobble_count) || 0;
  if (!plays) return '';
  const estimate = stats.estimated
    ? hoverNoteAttributes('Estimated. Last.fm counts every song with this title as one, so its plays are divided by the albums you played them with.')
    : '';
  return `<span class="album-track-table__plays"${estimate}>${estimate ? '~' : ''}${plays.toLocaleString('en-US')}</span>`;
}

// Everyone's plays of a song on Last.fm. A title the artist recorded more than once has one number there, so
// each recording's share is an estimate and says so.
// Plays under a classical piece's composer are part of the number: a dot tells, and hovering says how many.
// The column shows the number short; hovering gives it whole, and sorting reads it whole.
function buildTrackListensHtml(stats) {
  const listens = Number(stats?.listens) || 0;
  if (!listens) return '';
  const composerListens = Number(stats.listens_composer) || 0;
  const note = composerListens
    ? `Public play counts for classical pieces may come partially from the composer's name, not the specific recording.\nThis performer: ${Math.max(0, listens - composerListens).toLocaleString('en-US')}\nComposer's name: ${composerListens.toLocaleString('en-US')}`
    : stats.listens_estimated
      ? `Estimated at ${listens.toLocaleString('en-US')}. Last.fm counts every song with this title as one, so its listens are divided between your recordings of it.`
      : `${listens.toLocaleString('en-US')} plays by everyone on Last.fm`;
  return `<span class="album-track-table__listens" data-listens="${listens}"${hoverNoteAttributes(note)}>${stats.listens_estimated ? '~' : ''}${formatShortListens(listens)}${composerListens ? '<span class="album-track-table__composer-dot" aria-hidden="true"></span>' : ''}</span>`;
}

// Everyone's listens of the whole album on Last.fm, said above its table's right corner.
function buildAlbumListensHtml(albumPopularity) {
  const listens = albumPopularity?.is_visible ? Number(albumPopularity.scrobble_count) || 0 : 0;
  if (!listens || !showsTrackListens()) return '';
  const about = albumPopularity.estimated ? '~' : '';
  const note = `Played ${about}${listens.toLocaleString('en-US')} times by everyone on Last.fm${albumPopularity.estimated ? ' (estimated: added up from its songs)' : ''}. Your own plays are in the My plays column.`;
  return `<span class="album-track-table__album-listens"${hoverNoteAttributes(note)}>${LASTFM_MARK_HTML}<span>${about}${formatShortListens(listens)} listens</span></span>`;
}

// The song's 0-100 score, worked out from everyone's listens: a bar, with its number for a pointer and a screen reader.
function buildTrackPopularityHtml(stats) {
  const score = Number(stats?.popularity) || 0;
  return score
    ? `<span class="album-track-table__popularity" role="img" data-popularity="${score}" style="--track-popularity:${score}%" aria-label="Popularity ${score} of 100"${hoverNoteAttributes(`Popularity ${score} of 100, from everyone's listens on Last.fm`)}></span>`
    : '';
}

function matchesAlbumTrackSearch(query, ...values) {
  const normalizedQuery = String(query || '').trim().toLocaleLowerCase();
  return Boolean(normalizedQuery && values
    .some(value => String(value || '').toLocaleLowerCase().includes(normalizedQuery)));
}

// Loading rows keep the real row geometry: number, title and secondary line, optional path, length.
function buildAlbumTrackTableSkeletonRow(index) {
  const line = (modifier, width) => `<span class="album-track-table__skeleton album-track-table__skeleton--${modifier}"${width ? ` style="width:${width}%"` : ''}></span>`;
  const widths = [62, 48, 70, 55];
  return {
    key: `skeleton-${index + 1}`,
    className: 'album-track-table__row album-track-table__row--skeleton',
    cells: {
      number: { content: line('number') },
      title: { content: `${line('title', widths[index % widths.length])}${line('secondary', 28)}` },
      path: { content: line('path', 74) },
      problem: { content: '' },
      duration: { content: line('duration') },
    },
  };
}

function isValidAlbumRating(value) {
  return Number.isInteger(value) && value >= 1 && value <= 10;
}

// A disc after the first shows its own rating only when it and the album are
// both rated and the two ratings differ; the first disc never does.
function buildDiscRatingHtml(group, groupIndex, albumRating) {
  const discRating = group?.discRating;
  if (groupIndex < 1 || !isValidAlbumRating(discRating) || !isValidAlbumRating(albumRating)) return '';
  if (discRating === albumRating) return '';
  return buildGalleryRatingHtml({
    value: discRating,
    maximum: 10,
    label: `Disc rating ${discRating}/10`,
    className: 'album-track-table__disc-rating',
  });
}

// One section's table, as buildAlbumTrackTableHtml writes it. A section's rows may start at `group.rowOffset`
// when a long table appends them after its first paint (buildAlbumTrackTableSectionRowsHtml,
// renderAlbumTrackTableProgressively).
function albumTrackSectionTableConfig(config, groups, group, groupIndex) {
  const showPath = Boolean(config.showPath);
  const ariaLabel = String(config.ariaLabel || 'Album tracks').trim() || 'Album tracks';
  const idPrefix = String(config.idPrefix || 'album-track-table').trim() || 'album-track-table';
  const label = albumTrackGroupLabel(group);
  // Column priority: number, title and length always fit; the Problematic Files slot exists only when a
  // listed track needs it (or the caller, rendering part of a list, says one does); File path is optional and
  // yields first when the table narrows (see CSS).
  const hasProblemColumn = albumTrackTableHasProblemColumn(config, groups);
  const tracks = Array.isArray(group?.tracks) ? group.tracks : [];
  const rowOffset = Number(group?.rowOffset) || 0;
  // Caller columns (Loose Tracks' album and artist, for example) sit between the title and the path.
  const optionalColumns = (Array.isArray(config.optionalColumns) ? config.optionalColumns : []).filter((column) => (
    column && /^[a-z][a-z0-9_-]*$/.test(String(column.key || '')) && typeof column.cell === 'function'
  ));
  const mobile = config.mobile === 'grouped' ? 'grouped' : 'preserve';
  const desktopOnly = mobile === 'grouped' ? 'desktop' : undefined;
  const rowConfig = { ...config, optionalColumns };
  // Optional columns carry their own widths, so such a table names its grid; otherwise the CSS one applies.
  const columns = optionalColumns.length ? [
    '36px',
    'minmax(0, 1fr)',
    ...optionalColumns.map((column) => String(column.width || 'auto')),
    ...(showPath ? ['minmax(0, .9fr)'] : []),
    ...(hasProblemColumn ? ['20px'] : []),
    'minmax(54px, auto)',
  ].join(' ') : `var(--album-track-${config.preferences ? 'preference' : 'table'}-columns)`;
  return {
    id: `${idPrefix}-tracks-${groupIndex + 1}`,
    ariaLabel: label ? `${ariaLabel} — ${label}` : ariaLabel,
    // Collapsible sections each carry their own column headers so any section can be read alone.
    headers: groupIndex === 0 || config.collapsibleGroups ? 'visible' : 'absent',
    columns,
    mobileColumns: config.mobileColumns,
    columnsConfig: [
      { key: 'number', label: '#' },
      { key: 'title', label: config.preferences ? 'Title' : 'Track' },
      ...(config.preferences ? [
        { key: 'rating', label: 'Rating' },
        { key: 'plays', label: 'My plays' },
        { key: 'listens', label: 'Listens' },
        { key: 'popularity', label: 'Popularity' },
        { key: 'love', label: 'Love' },
      ] : []),
      ...optionalColumns.map((column) => ({
        key: column.key,
        label: column.label,
        visibility: column.visibility,
        header: column.header,
        action: column.action,
      })),
      ...(showPath ? [{ key: 'path', label: 'File path', visibility: desktopOnly }] : []),
      // The "!" shows at phone width too: a grouped caller's mobile columns give it a cell.
      ...(hasProblemColumn ? [{ key: 'problem', label: 'Problem', header: 'absent', action: true }] : []),
      { key: 'duration', label: 'Length', action: true },
    ],
    // A named section (provider tracklist heading) is a shaded full-span row before its first track.
    rows: group?.loadingRows ? Array.from({ length: Number(group.loadingRows) }, (_, index) => buildAlbumTrackTableSkeletonRow(index)) : tracks.flatMap((track, index) => {
      const row = buildAlbumTrackTableRow(track, rowOffset + index, rowConfig);
      const sectionTitle = String(track?.sectionTitle || '').trim();
      return sectionTitle ? [{
        key: `section:${row.key}`,
        className: 'album-track-table__section-row',
        ariaLabel: sectionTitle,
        fullSpanContent: `<span class="album-track-table__section-title">${escapeHtml(sectionTitle)}</span>`,
      }, row] : [row];
    }),
    density: config.density === 'default' ? 'default' : 'compact',
    frame: 'outline',
    overflow: 'none',
    mobile,
  };
}

function albumTrackGroupLabel(group) {
  return String(group?.discLabel || (group?.discNumber ? `CD ${group.discNumber}` : '')).trim();
}

function albumTrackTableHasProblemColumn(config, groups) {
  return typeof config.problemColumn === 'boolean'
    ? config.problemColumn
    : groups.some((group) => (Array.isArray(group?.tracks) ? group.tracks : []).some((track) => Boolean(track?.isProblematic)));
}

// Rows appended to section `groupIndex` of a table built with the same config (Loose Tracks, INT-033).
function buildAlbumTrackTableSectionRowsHtml(config, groupIndex, group) {
  const groups = Array.isArray(config.groups) ? config.groups : [];
  return buildCompactDataTableRowsHtml(albumTrackSectionTableConfig(config, groups, group, groupIndex));
}

// Above the table: a narrow table's field picker, and at the right corner the album's listens. An album names
// `albumPopularity` even before it is known, so the number arrives into a place already kept for it.
function buildTrackTableToolsHtml(config) {
  const albumListens = 'albumPopularity' in config
    ? `<div class="album-track-table__album-listens-place" data-album-listens${showsTrackListens() ? '' : ' hidden'}>${buildAlbumListensHtml(config.albumPopularity)}</div>`
    : '';
  return `<div class="album-track-table__tools">${buildTrackFieldButtonHtml()}${albumListens}</div>`;
}

function buildAlbumTrackTableHtml(config = {}) {
  const groups = Array.isArray(config.groups) ? config.groups : [];
  const forceGroupLabels = Boolean(config.forceGroupLabels);
  const collapsibleGroups = Boolean(config.collapsibleGroups);
  const showPath = Boolean(config.showPath);
  // Album Details keeps the approved compact rows; a page of loose tracks asks for the roomier default density.
  const density = config.density === 'default' ? 'default' : 'compact';
  const multiDisc = Boolean(config.multiDisc) || groups.length > 1;
  const mainDiscCount = groups.filter((group) => !group?.isBonus).length;
  const totalLength = String(config.totalLength || '').trim();
  const mainLength = String(config.mainLength || '').trim();
  const bonusLength = String(config.bonusLength || '').trim();
  const summaryLine = (className, label, value) => (
    `<div class="${className}">${escapeHtml(label)}: ${escapeHtml(value)}</div>`
  );
  const summaryBox = (lines) => {
    const html = lines.filter(Boolean).join('');
    return html ? `<div class="album-track-table__total">${html}</div>` : '';
  };
  const hasProblemColumn = albumTrackTableHasProblemColumn(config, groups);
  const groupLabel = albumTrackGroupLabel;
  // The main-album total closes the last main disc; bonus discs then end with their own length and the album total.
  const bonusGroups = groups.filter((group) => group?.isBonus);
  const lastMainIndex = groups.reduce((last, group, index) => (group?.isBonus ? last : index), -1);
  const splitTotals = Boolean(mainLength) && lastMainIndex >= 0 && lastMainIndex < groups.length - 1;
  const bonusLabel = bonusGroups.length === 1 ? (groupLabel(bonusGroups[0]) || 'Bonus Disc') : 'Bonus Discs';
  // perDiscLengths: every disc closes with its own length and the album ends with one Total Length
  // (used when a later disc has its own name). Otherwise main/bonus totals apply.
  const perDiscLengths = Boolean(config.perDiscLengths) && groups.length > 1;
  const mainSummaryHtml = splitTotals && !perDiscLengths
    ? summaryBox([summaryLine('album-track-table__main-total', 'Total Main Album Length', mainLength)])
    : '';
  const discSummaryHtml = (group, groupIndex) => {
    const length = String(group?.lengthDisplay || '').trim();
    const label = groupLabel(group) || `CD ${groupIndex + 1}`;
    return length ? summaryBox([summaryLine('album-track-table__disc-total', `${label} Length`, length)]) : '';
  };
  const finalSummaryHtml = summaryBox(perDiscLengths ? [
    totalLength ? summaryLine('album-track-table__aggregate-total', 'Total Length', totalLength) : '',
  ] : [
    !splitTotals && mainLength ? summaryLine('album-track-table__main-total', 'Total Main Album Length', mainLength) : '',
    bonusLength ? summaryLine('album-track-table__bonus-total', `${bonusLabel} Length`, bonusLength) : '',
    totalLength ? summaryLine('album-track-table__aggregate-total', 'Total Length', totalLength) : '',
  ]);
  const tableSections = groups.map((group, groupIndex) => {
    const label = groupLabel(group);
    const showLabel = Boolean(label) && (
      forceGroupLabels
      || groups.length > 1
      || (multiDisc && Boolean(group?.isBonus))
    );
    const table = buildCompactDataTable(albumTrackSectionTableConfig(config, groups, group, groupIndex));
    const summaryHtml = perDiscLengths ? discSummaryHtml(group, groupIndex) : '';
    // A CD whose name the search matched; Album Details opens scrolled to it.
    const searchMatchAttribute = group?.discMatchesSearch && showLabel ? ' data-disc-search-match="true"' : '';
    const mainSummarySectionHtml = groupIndex === lastMainIndex && mainSummaryHtml
      ? `<section class="album-track-table__disc">${mainSummaryHtml}</section>` : '';
    if (collapsibleGroups && (showLabel || group?.loadingRows)) {
      // Section super-header: title and muted count. Its length is in the totals below the table (owner, 11-29).
      const count = String(group?.countLabel || '').trim();
      const headingContent = group?.loadingRows
        ? '<span class="album-track-table__skeleton album-track-table__skeleton--heading"></span>'
        : `<span class="album-track-table__disc-title">${escapeHtml(label)}</span>${count ? `<span class="album-track-table__disc-count">${escapeHtml(count)}</span>` : ''}`;
      return `<details class="album-track-table__disc album-track-table__disc--collapsible"${searchMatchAttribute} open><summary class="album-track-table__disc-heading" aria-expanded="true">${headingContent}</summary>${table}${summaryHtml}</details>${mainSummarySectionHtml}`;
    }
    const headingHtml = showLabel
      ? `<h4 class="album-track-table__disc-heading">${escapeHtml(label)}</h4>`
      : '';
    const ratingHtml = showLabel ? buildDiscRatingHtml(group, groupIndex, config.albumRating) : '';
    const heading = ratingHtml
      ? `<div class="album-track-table__disc-header">${headingHtml}${ratingHtml}</div>`
      : headingHtml;
    return `<section class="album-track-table__disc"${searchMatchAttribute}>${heading}${table}${summaryHtml}</section>${mainSummarySectionHtml}`;
  }).join('');
  const loading = groups.some((group) => group?.loadingRows);
  return `<div class="album-track-table"${config.preferences ? ` data-track-preference-columns data-track-field="${trackTableField()}"${showsTrackListens() ? ' data-track-listens' : ''}${showsTrackPopularity() ? ' data-track-popularity' : ''} data-track-mobile="${config.mobile === 'grouped' ? 'grouped' : 'preserve'}"` : ''}${showPath ? ' data-track-path-column' : ''}${hasProblemColumn ? ' data-track-problem-column' : ''}${loading ? ' aria-busy="true"' : ''} data-playing-animation="${config.playingAnimation === false ? 'disabled' : 'enabled'}" data-density="${density}">${config.preferences ? buildTrackTableToolsHtml(config) : ''}<div class="album-track-table__frame">${tableSections}${finalSummaryHtml}</div></div>`;
}

// Renders a track table into container without one long task: the first screen of rows paints at
// once and the remaining rows are appended to their sections, one batch per animation frame. A newer
// render into the same container cancels the batches of the previous one. onBatch({ complete })
// runs after every batch; whole-table work belongs only in the complete call.
function renderAlbumTrackTableProgressively(container, config = {}, options = {}) {
  // About one screen of rows first; later batches stay well under a frame budget on phones.
  const initialRows = Math.max(1, Number(options.initialRows) || 24);
  const batchRows = Math.max(1, Number(options.batchRows) || 48);
  const onBatch = typeof options.onBatch === 'function' ? options.onBatch : () => {};
  const groups = Array.isArray(config.groups) ? config.groups : [];
  // The first paint holds only part of the rows: the Problematic Files column is decided by all of them.
  const tableConfig = { ...config, problemColumn: albumTrackTableHasProblemColumn(config, groups) };
  const pending = [];
  let budget = initialRows;
  const firstGroups = groups.map((group, groupIndex) => {
    const tracks = Array.isArray(group?.tracks) ? group.tracks : [];
    if (group?.loadingRows || tracks.length <= budget) {
      budget -= group?.loadingRows ? 0 : tracks.length;
      return group;
    }
    // A group keeps at least one row so its table, header and empty state are built normally.
    const shown = Math.max(1, budget);
    budget = 0;
    pending.push({ group, groupIndex, next: shown });
    return { ...group, tracks: tracks.slice(0, shown) };
  });
  const render = {};
  container.albumTrackTableRender = render;
  container.innerHTML = buildAlbumTrackTableHtml({ ...tableConfig, groups: firstGroups });
  const appendBatch = () => {
    if (container.albumTrackTableRender !== render || !pending.length) return;
    const target = pending[0];
    const tracks = target.group.tracks.slice(target.next, target.next + batchRows);
    const sectionConfig = albumTrackSectionTableConfig(
      tableConfig, groups, { ...target.group, tracks, rowOffset: target.next }, target.groupIndex,
    );
    container.querySelector(`#${sectionConfig.id} .compact-data-table-body`)
      ?.insertAdjacentHTML('beforeend', buildCompactDataTableRowsHtml(sectionConfig));
    target.next += tracks.length;
    if (target.next >= target.group.tracks.length) pending.shift();
    onBatch({ complete: !pending.length });
    if (pending.length) scheduleBrowserAnimationFrame(appendBatch);
  };
  if (pending.length) scheduleBrowserAnimationFrame(appendBatch);
}

// Collapsible sections keep their summary's aria-expanded current, and the table hides its
// aggregate totals while any section is collapsed. A class set here replaces a relational
// selector on [open] that restyled every row of a long Loose Tracks list per toggle (INT-034).
function syncAlbumTrackTableSections(root) {
  root?.querySelectorAll?.('.album-track-table__disc--collapsible').forEach((details) => {
    const summary = details.querySelector?.('summary');
    const trackTable = details.closest?.('.album-track-table');
    const syncExpanded = () => {
      summary?.setAttribute('aria-expanded', details.open ? 'true' : 'false');
      trackTable?.classList?.toggle('album-track-table--collapsed-disc',
        Boolean(trackTable.querySelector?.('.album-track-table__disc--collapsible:not([open])')));
    };
    syncExpanded();
    details.addEventListener?.('toggle', syncExpanded);
  });
}

// A playback tick reaches only the rows whose state can change: those marked current or
// playing, and those of the current track. A 1,000-row Loose Tracks page then costs a
// tick what one album does, and an unchanged cell is never rewritten.
function syncAlbumTrackTablePlayback(root, { trackPath = '', playing = false, currentTime = '', animated = true } = {}) {
  if (!root?.querySelectorAll) return;
  const quotedPath = trackPath.replace(/["\\]/g, '\\$&');
  const selector = ['--current', '--playing'].map(state => `[data-track-row-path].album-track-table__row${state}`)
    .concat(trackPath ? [`[data-track-row-path="${quotedPath}"]`] : []).join(', ');
  root.querySelectorAll(selector).forEach((row) => {
    const isCurrent = Boolean(trackPath) && row.getAttribute('data-track-row-path') === trackPath;
    const isPlaying = isCurrent && playing;
    row.classList.toggle('is-current', isCurrent);
    row.classList.toggle('is-playing', isPlaying);
    row.classList.toggle('album-track-table__row--current', isCurrent);
    row.classList.toggle('album-track-table__row--playing', isPlaying);
    row.classList.toggle('album-track-table__row--animated', isPlaying && animated);
    if (isPlaying && !row.querySelector('.album-track-table__spectrum')) {
      row.querySelector('.album-track-table__number-play')?.insertAdjacentHTML('beforebegin', ALBUM_TRACK_SPECTRUM_HTML);
    }
    const trackPlaying = isPlaying ? 'true' : '';
    if (row.dataset && row.dataset.trackPlaying !== trackPlaying) row.dataset.trackPlaying = trackPlaying;
    const button = row.querySelector('.play-track-button');
    const label = isPlaying ? 'Pause track' : 'Play track';
    if (button && button.getAttribute('aria-label') !== label) {
      const iconName = isPlaying ? 'pause' : 'play';
      button.innerHTML = ButtonComponent.renderIconSvg(iconName, { className: `album-track-table__play-icon ui-icon--${iconName}` });
      button.setAttribute('aria-label', label);
    }
    const duration = row.querySelector('[data-track-duration-path]');
    if (duration) {
      const text = isCurrent ? currentTime : duration.dataset.originalDuration || '';
      if (duration.textContent !== text) duration.textContent = text;
    }
  });
}

function findAlbumTrackTableScroller(node) {
  for (let candidate = node?.parentElement; candidate; candidate = candidate.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(candidate).overflowY) && candidate.scrollHeight > candidate.clientHeight) {
      return candidate;
    }
  }
  return null;
}

// Centres a row in the visible track area, then moves it clear of anything pinned over its top edge inside the
// scroller (the sticky column header), so the whole row shows.
function revealAlbumTrackTableRow(row) {
  const scroller = findAlbumTrackTableScroller(row);
  if (!row.isConnected || !scroller) return;
  const view = scroller.getBoundingClientRect();
  const box = row.getBoundingClientRect();
  scroller.scrollTop += Math.round(box.top + (box.height / 2) - (view.top + (view.height / 2)));
  const top = row.getBoundingClientRect();
  const cover = document.elementFromPoint(top.left + 1, top.top + 1);
  if (cover && !row.contains(cover) && scroller.contains(cover)) {
    scroller.scrollTop -= Math.ceil(cover.getBoundingClientRect().bottom - top.top);
  }
}

// Keeps a revealed row where its reveal put it while the list's layout settles. Rows not drawn yet take an
// estimated height; the ones near the list's earlier scroll position are drawn only after the reveal, the list
// above the row gets shorter, and the row would end above the list's top edge. Each change of the list's height
// reveals the row again, for `duration` ms or until the user scrolls, presses a key or touches the list.
let releaseAlbumTrackTableRowHold = () => {};

function keepAlbumTrackTableRowRevealed(row, duration) {
  releaseAlbumTrackTableRowHold();
  const scroller = findAlbumTrackTableScroller(row);
  if (!scroller || typeof ResizeObserver !== 'function') return;
  const userEvents = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  let timer = 0;
  const release = () => {
    observer.disconnect();
    clearBrowserTimeout(timer);
    userEvents.forEach((type) => scroller.removeEventListener(type, release, { capture: true }));
    if (releaseAlbumTrackTableRowHold === release) releaseAlbumTrackTableRowHold = () => {};
  };
  const observer = new ResizeObserver(() => {
    if (row.isConnected) revealAlbumTrackTableRow(row);
    else release();
  });
  // The scroller's own box keeps its size; its children carry the list's height.
  Array.from(scroller.children).forEach((child) => observer.observe(child));
  userEvents.forEach((type) => scroller.addEventListener(type, release, { capture: true, passive: true }));
  timer = scheduleBrowserTimeout(release, duration);
  releaseAlbumTrackTableRowHold = release;
}

// Brings a disc into view: when its heading or first search match is out of view, the heading moves to the
// top of the visible track area, below anything pinned over it inside the scroller.
function revealAlbumTrackTableDisc(disc) {
  const heading = disc.querySelector('.album-track-table__disc-heading') || disc;
  const scroller = findAlbumTrackTableScroller(disc);
  if (!disc.isConnected || !scroller) return;
  const view = scroller.getBoundingClientRect();
  const headingBox = heading.getBoundingClientRect();
  const firstMatch = disc.querySelector('[data-track-search-match="true"]') || heading;
  if (headingBox.top >= view.top && firstMatch.getBoundingClientRect().bottom <= view.bottom
    && disc.contains(document.elementFromPoint(headingBox.left + 1, headingBox.top + 1))) return;
  // Whole pixels, rounded so the heading is never clipped at the top edge.
  scroller.scrollTop += Math.floor(headingBox.top - view.top);
  // A header pinned inside the scroller (the small-screen album page) still covers the top: clear it.
  const top = heading.getBoundingClientRect();
  const cover = document.elementFromPoint(top.left + 1, top.top + 1);
  if (cover && !disc.contains(cover) && scroller.contains(cover)) {
    scroller.scrollTop -= Math.ceil(cover.getBoundingClientRect().bottom - top.top);
  }
}

var TrackSelectionController = class {
  constructor(root, options = {}) {
    this.root = root;
    this.onChange = typeof options.onChange === 'function' ? options.onChange : () => {};
    this.onCountChange = typeof options.onCountChange === 'function' ? options.onCountChange : () => {};
    this.scrollTarget = options.scrollTarget || root?.closest?.('.non-album-modal-table-wrap') || root;
    this.selectedPaths = new Set();
    this.anchorPath = '';
    this.gesture = null;
    this.holdTimer = 0;
    this.suppressClick = false;
    this.pointerReleaseTarget = root?.ownerDocument || globalThis.document;
    this.rowList = Array.from(this.root?.querySelectorAll?.('[data-track-row-path]') || []);
    this.pathList = this.rowList.map(row => this.pathForRow(row)).filter(Boolean);
    this.rowByPath = new Map(this.rowList.map(row => [this.pathForRow(row), row]).filter(([path]) => path));
    this.indexByPath = new Map(this.pathList.map((path, index) => [path, index]));
    const rootHandlers = {
      pointerdown: event => this.handlePointerDown(event),
      pointermove: event => this.handlePointerMove(event),
      pointerup: event => this.handlePointerUp(event),
      pointercancel: event => this.handlePointerCancel(event),
      click: event => this.handleClick(event),
      dblclick: event => this.handleDoubleClick(event),
      keydown: event => this.handleKeyDown(event),
    };
    // A local handler, so discovery resolves the scroll listener to handleScroll.
    const onScroll = () => this.handleScroll();
    this.handlers = { ...rootHandlers, scroll: onScroll };
    Object.entries(rootHandlers).forEach(([type, handler]) => {
      this.root?.addEventListener?.(type, handler, type === 'click');
    });
    this.pointerReleaseTarget?.addEventListener?.('pointerup', this.handlers.pointerup, true);
    this.pointerReleaseTarget?.addEventListener?.('pointercancel', this.handlers.pointercancel, true);
    this.scrollTarget?.addEventListener?.('scroll', onScroll, { passive: true });
    this.rows().forEach(row => row.setAttribute?.('tabindex', '0'));
  }

  rows() {
    return this.rowList;
  }

  // Rows appended after construction (progressive rendering) join selection and keyboard order.
  refreshRows() {
    this.rowList = Array.from(this.root?.querySelectorAll?.('[data-track-row-path]') || []);
    this.pathList = this.rowList.map(row => this.pathForRow(row)).filter(Boolean);
    this.rowByPath = new Map(this.rowList.map(row => [this.pathForRow(row), row]).filter(([path]) => path));
    this.indexByPath = new Map(this.pathList.map((path, index) => [path, index]));
    this.rowList.forEach(row => row.setAttribute?.('tabindex', '0'));
  }

  rowFromEvent(event) {
    if (event?.target?.closest?.('button, a, input, textarea, select, [contenteditable=true]')) return null;
    const row = event?.target?.closest?.('[data-track-row-path]');
    return row && this.root?.querySelectorAll ? row : null;
  }

  pathForRow(row) {
    return String(row?.dataset?.trackRowPath || '').trim();
  }

  getSelectedPaths() {
    return Array.from(this.selectedPaths);
  }

  clearHold() {
    if (this.holdTimer) clearBrowserTimeout(this.holdTimer);
    this.holdTimer = 0;
  }

  sync(nextPaths) {
    const previousPaths = this.selectedPaths;
    this.selectedPaths = new Set(nextPaths);
    const changedPaths = new Set([
      ...[...previousPaths].filter(path => !this.selectedPaths.has(path)),
      ...[...this.selectedPaths].filter(path => !previousPaths.has(path)),
    ]);
    changedPaths.forEach((path) => {
      this.syncRow(path, this.selectedPaths.has(path));
    });
    this.onCountChange(this.selectedPaths.size);
    this.onChange(this.getSelectedPaths());
  }

  syncRow(path, selected) {
    const row = this.rowByPath.get(path);
    if (!row) return;
    row.classList?.[selected ? 'add' : 'remove']('album-track-table__row--selected');
    if (selected) row.setAttribute?.('aria-selected', 'true');
    else row.removeAttribute?.('aria-selected');
  }

  toggle(path) {
    const next = new Set(this.selectedPaths);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    this.anchorPath = path;
    this.sync(next);
  }

  clear() {
    this.anchorPath = '';
    this.sync([]);
  }

  selectRange(fromPath, toPath, additive = false) {
    const paths = this.pathList;
    const from = this.indexByPath.get(fromPath) ?? -1;
    const to = this.indexByPath.get(toPath) ?? -1;
    if (from < 0 || to < 0) return;
    const next = additive ? new Set(this.gesture?.baseSelection || this.selectedPaths) : new Set();
    paths.slice(Math.min(from, to), Math.max(from, to) + 1).forEach(path => next.add(path));
    this.sync(next);
  }

  selectGestureRange(toPath) {
    const gesture = this.gesture;
    const from = this.indexByPath.get(gesture?.path) ?? -1;
    const to = this.indexByPath.get(toPath) ?? -1;
    if (!gesture || from < 0 || to < 0) return;
    const previousTo = gesture.rangeToIndex;
    const previousMin = previousTo === null ? 1 : Math.min(from, previousTo);
    const previousMax = previousTo === null ? 0 : Math.max(from, previousTo);
    const nextMin = Math.min(from, to);
    const nextMax = Math.max(from, to);
    const changes = new Map();
    for (let index = previousMin; index <= previousMax; index += 1) {
      if (index >= nextMin && index <= nextMax) continue;
      const path = this.pathList[index];
      changes.set(path, gesture.baseSelection.has(path));
    }
    for (let index = nextMin; index <= nextMax; index += 1) {
      if (index >= previousMin && index <= previousMax) continue;
      const path = this.pathList[index];
      changes.set(path, gesture.rangeSelected);
    }
    changes.forEach((selected, path) => {
      if (this.selectedPaths.has(path) === selected) return;
      if (selected) this.selectedPaths.add(path);
      else this.selectedPaths.delete(path);
      this.syncRow(path, selected);
    });
    if (changes.size) {
      this.onCountChange(this.selectedPaths.size);
    }
    gesture.rangeToIndex = to;
  }

  handlePointerDown(event) {
    if (event.button !== undefined && event.button !== 0) return;
    const row = this.rowFromEvent(event);
    const path = this.pathForRow(row);
    if (!path) return;
    if (String(event.pointerType || 'mouse') !== 'touch') event.preventDefault?.();
    this.suppressClick = false;
    this.clearHold();
    const startSelected = this.selectedPaths.has(path);
    const additive = Boolean(event.ctrlKey || event.metaKey);
    this.gesture = {
      pointerId: event.pointerId,
      pointerType: String(event.pointerType || 'mouse'),
      path,
      startX: Number(event.clientX || 0),
      startY: Number(event.clientY || 0),
      startScrollTop: Number(this.scrollTarget?.scrollTop || 0),
      startScrollLeft: Number(this.scrollTarget?.scrollLeft || 0),
      additive,
      shift: Boolean(event.shiftKey),
      selectionWasActive: this.selectedPaths.size > 0,
      baseSelection: new Set(startSelected || additive ? this.selectedPaths : []),
      rangeSelected: !startSelected,
      rangeToIndex: null,
      dragging: false,
      held: false,
      cancelled: false,
    };
    // Holding a row selects it, with a mouse too and without moving (owner 2026-11-21); touch always could.
    if (!this.gesture.selectionWasActive && !additive && !this.gesture.shift) {
      this.holdTimer = scheduleBrowserTimeout(() => {
        if (!this.gesture || this.gesture.cancelled) return;
        this.gesture.held = true;
        this.toggle(path);
        this.suppressClick = true;
      }, 550);
    }
  }

  handlePointerMove(event) {
    const gesture = this.gesture;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    if (gesture.pointerType !== 'touch' && event.buttons === 0) {
      this.handlePointerCancel(event);
      return;
    }
    if (gesture.pointerType === 'touch') {
      if (!gesture.held && Math.hypot(Number(event.clientX || 0) - gesture.startX, Number(event.clientY || 0) - gesture.startY) > 8) {
        gesture.cancelled = true;
        this.clearHold();
      }
      if (!gesture.held) return;
      const path = this.pathForRow(this.rowFromEvent(event));
      if (!path || path === gesture.path) return;
      gesture.dragging = true;
      this.anchorPath = gesture.path;
      this.selectGestureRange(path);
      this.suppressClick = true;
      event.preventDefault?.();
      return;
    }
    const path = this.pathForRow(this.rowFromEvent(event));
    if (!path || path === gesture.path) return;
    // A drag selects its range instead; a hold that already fired stays part of it.
    this.clearHold();
    gesture.dragging = true;
    this.anchorPath = gesture.path;
    this.selectGestureRange(path);
    this.suppressClick = true;
    event.preventDefault?.();
  }

  handlePointerUp(event) {
    const gesture = this.gesture;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    this.clearHold();
    this.gesture = null;
    if (gesture.dragging) {
      this.onChange(this.getSelectedPaths());
      return;
    }
    if (gesture.cancelled || gesture.held) return;
    if (gesture.pointerType === 'touch') {
      if (gesture.selectionWasActive) {
        this.toggle(gesture.path);
        this.suppressClick = true;
      }
      return;
    }
    if (gesture.shift && this.anchorPath) {
      this.selectRange(this.anchorPath, gesture.path, gesture.additive);
      this.suppressClick = true;
    } else if (gesture.additive || gesture.selectionWasActive) {
      this.toggle(gesture.path);
      this.suppressClick = true;
    }
  }

  handlePointerCancel(event) {
    if (this.gesture && this.gesture.pointerId === event.pointerId) {
      if (this.gesture.dragging) this.onChange(this.getSelectedPaths());
      this.gesture = null;
    }
    this.clearHold();
  }

  handleScroll() {
    const gesture = this.gesture;
    if (!gesture || gesture.pointerType !== 'touch') return;
    const distance = Math.max(
      Math.abs(Number(this.scrollTarget?.scrollTop || 0) - gesture.startScrollTop),
      Math.abs(Number(this.scrollTarget?.scrollLeft || 0) - gesture.startScrollLeft),
    );
    if (distance <= 8) return;
    gesture.cancelled = true;
    this.clearHold();
  }

  handleClick(event) {
    if (!this.rowFromEvent(event) || !this.suppressClick) return;
    this.suppressClick = false;
    event.preventDefault?.();
    event.stopImmediatePropagation?.();
  }

  handleDoubleClick(event) {
    if (!this.rowFromEvent(event) || !this.selectedPaths.size) return;
    event.preventDefault?.();
    event.stopImmediatePropagation?.();
  }

  handleKeyDown(event) {
    const row = this.rowFromEvent(event);
    const path = this.pathForRow(row);
    if (!path) return;
    if (event.key === 'Escape' && this.selectedPaths.size) {
      this.clear();
      event.preventDefault?.();
      return;
    }
    if (event.key !== ' ' && event.key !== 'Spacebar') return;
    if (event.shiftKey && this.anchorPath) this.selectRange(this.anchorPath, path, event.ctrlKey || event.metaKey);
    else this.toggle(path);
    event.preventDefault?.();
  }

  destroy() {
    this.clearHold();
    this.pointerReleaseTarget?.removeEventListener?.('pointerup', this.handlers.pointerup, true);
    this.pointerReleaseTarget?.removeEventListener?.('pointercancel', this.handlers.pointercancel, true);
    Object.entries(this.handlers).forEach(([type, handler]) => {
      if (type !== 'scroll') this.root?.removeEventListener?.(type, handler, type === 'click');
    });
    this.scrollTarget?.removeEventListener?.('scroll', this.handlers.scroll);
    this.rows().forEach((row) => {
      row.classList?.remove('album-track-table__row--selected');
      row.removeAttribute?.('aria-selected');
      row.removeAttribute?.('tabindex');
    });
    this.selectedPaths.clear();
    this.gesture = null;
    this.onChange([]);
  }
};

function triggerAlbumTrackPlayActivation(button) {
  if (!button?.classList?.add || !button?.classList?.remove) return;
  button.classList.remove('album-track-table__play--activating');
  void button.offsetWidth;
  button.classList.add('album-track-table__play--activating');
  button.addEventListener?.('animationend', () => {
    button.classList.remove('album-track-table__play--activating');
  }, { once: true });
}

const albumTrackRowTaps = new WeakMap();
function handleAlbumTrackRowClick(event) {
  if (event.defaultPrevented) return;
  if (typeof usesMobilePageLayout !== 'function' || !usesMobilePageLayout()) return;
  if (event.target.closest?.('button, a, input, textarea, select, [contenteditable=true]')) return;
  const now = Date.now(), last = albumTrackRowTaps.get(event.currentTarget);
  const doubleTap = event.detail > 1 || (last !== undefined && now - last <= 320);
  if (doubleTap) albumTrackRowTaps.delete(event.currentTarget);
  else albumTrackRowTaps.set(event.currentTarget, now);
  activateAlbumTrackRow(event, { restart: doubleTap });
}
function handleAlbumTrackRowDoubleClick(event) {
  if (event.defaultPrevented) return;
  // Touch click timing above also supports browsers that do not emit dblclick.
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) return;
  activateAlbumTrackRow(event);
}
function activateAlbumTrackRow(event, { restart = false } = {}) {
  if (event.target.closest?.('button, a, input, textarea, select, [contenteditable=true]')) return;
  const row = event.currentTarget;
  event.preventDefault();
  const selection = row.ownerDocument.getSelection();
  if (selection && row.contains(selection.anchorNode) && row.contains(selection.focusNode)) selection.removeAllRanges();
  const mobile = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  if (!mobile && row.dataset.trackPlaying === 'true') return;
  const button = row.querySelector('.play-track-button');
  if (restart && button) activateSharedTrackButton(button, { restart: true });
  else button?.click();
}
