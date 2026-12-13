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
  const trackId = String(track.trackId || '');
  const fileFormat = String(track.fileFormat || track.file_format || '');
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
  return `<button class="play-track-button album-track-table__play" data-src="/track?path=${encodeURIComponent(trackPath)}" data-track-path="${escapeHtml(trackPath)}" data-track-id="${escapeHtml(trackId)}" data-track-format="${escapeHtml(fileFormat)}" data-track-title="${escapeHtml(title)}" data-track-artist="${escapeHtml(artist)}" data-track-album-artist="${escapeHtml(albumArtist)}" data-track-album="${escapeHtml(album)}" data-track-cover="${escapeHtml(coverRef)}" data-track-duration-seconds="${durationSeconds}" type="button" aria-label="${isPlaying ? 'Pause track' : 'Play track'}">${icon}</button>`;
}

function buildAlbumTrackCreditHtml(credit) {
  return credit ? `<span class="album-track-table__secondary" title="${escapeHtml(credit)}"><span>${escapeHtml(credit)}</span></span>` : '';
}

// Track rows (display titles and credits) that arrive after a gallery copy rendered the table are
// written into the rendered rows, so every row keeps its element, order and place (a compact row's
// credit shares its Play button's height; album-track-table.css).
function applyAlbumTrackRows(root, trackRows) {
  if (!root?.querySelectorAll || !Array.isArray(trackRows)) return;
  const byPath = new Map(trackRows.map((row) => [String(row?.path || ''), row]));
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

// Only a playing row carries the perimeter spectrum (album-track-table.css).
const ALBUM_TRACK_SPECTRUM_HTML = '<span class="album-track-table__spectrum" aria-hidden="true"></span>';

function buildAlbumTrackTableRow(track = {}, index = 0, config = {}) {
  const trackPath = String(track.path || '');
  const classes = ['album-track-table__row'];
  if (track.isCurrent) classes.push('album-track-table__row--current');
  if (track.isPlaying) classes.push('album-track-table__row--playing');
  if (track.isSearchMatch) classes.push('album-track-table__row--search-match');
  if (track.isPlaying && config.playingAnimation !== false) classes.push('album-track-table__row--animated');
  const secondary = String(track.secondaryArtist || track.secondary_artist || '').trim();
  if (secondary) classes.push('album-track-table__row--secondary');
  // A title in another script than Latin or Cyrillic: its Latin form after a dot (1A).
  const latin = String(track.titleTransliteration || '').trim();
  const latinHtml = latin
    ? `<span class="album-track-table__transliteration"><span aria-hidden="true">•</span>${escapeHtml(latin)}</span>`
    : '';
  // titlePrefix (e.g. "Artist / ") is drawn before the title without becoming part of the title text.
  const titlePrefix = String(track.titlePrefix || '').trim();
  const titleHtml = `<span class="album-track-table__title"${titlePrefix ? ` data-title-prefix="${escapeHtml(`${titlePrefix} / `)}"` : ''}>${escapeHtml(track.title || '')}${latinHtml}${buildAlbumTrackCreditHtml(secondary)}</span>`;
  const problemReasons = (Array.isArray(track.problemReasons) ? track.problemReasons : [])
    .map((reason) => String(reason || '').trim()).filter(Boolean);
  // The reasons arrive with Album Details, so hovering never loads Problematic Files.
  const problemTitle = problemReasons.length
    ? `${problemReasons.join(', ')}. Open this track in Problematic Files`
    : 'Open this track in Problematic Files';
  const problemHtml = track.isProblematic
    // A track whose problem is a copy outside the album folder leads to that copy's entry (owner, 2026-11-24).
    ? `<button class="track-problem-link" type="button" data-open-track-problematic="1" data-track-path="${escapeHtml(String(track.problemTrackPath || '').trim() || trackPath)}" title="${escapeHtml(problemTitle)}" aria-label="Open this track in Problematic Files">!</button>`
    : '';
  const displayPath = String(track.displayPath || track.display_path || track.file_name || '').trim();
  // A track without a number shows _, never its row position (owner, 2026-11-24).
  const taggedNumber = 'trackNumber' in track ? track.trackNumber
    : ('track_number' in track ? track.track_number : index + 1);
  const trackNumber = String(taggedNumber ?? '').trim() || '_';
  return {
    key: trackPath || `${index + 1}`,
    className: classes.join(' '),
    dataAttributes: {
      'track-row-path': trackPath,
      'track-search-match': track.isSearchMatch ? 'true' : '',
      'track-playing': track.isPlaying ? 'true' : '',
    },
    cells: {
      number: { content: `${track.isPlaying ? ALBUM_TRACK_SPECTRUM_HTML : ''}<span class="album-track-table__number-play"><span class="album-track-table__number">${escapeHtml(trackNumber)}</span>${buildAlbumTrackPlayButtonHtml(track)}</span>` },
      title: { content: titleHtml },
      path: { content: `<span class="album-track-table__path" title="${escapeHtml(displayPath)}">${escapeHtml(displayPath)}</span>` },
      problem: { content: problemHtml },
      duration: { content: `<span class="track-duration" data-track-duration-path="${escapeHtml(trackPath)}" data-original-duration="${escapeHtml(track.originalDuration || track.duration || '')}">${escapeHtml(track.duration || '')}</span>` },
    },
  };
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

// A provider sub-section ("Bonus EP", S8) splits a disc's rows wherever
// track.section changes; the disc itself stays one disc.
function splitAlbumTrackSections(tracks) {
  const segments = [];
  tracks.forEach((track, index) => {
    const section = String(track?.section || '').trim();
    const last = segments.at(-1);
    if (last?.section === section) last.rows.push([track, index]);
    else segments.push({ section, rows: [[track, index]] });
  });
  return segments.length ? segments : [{ section: '', rows: [] }];
}

function buildAlbumTrackLengthHtml(className, label, rows) {
  const seconds = rows.reduce((total, [track]) => total + Math.max(0, Number(track?.durationSeconds) || 0), 0);
  return seconds > 0
    ? `<div class="${className}">${escapeHtml(label)}: ${escapeHtml(formatTrackDuration(seconds))}</div>`
    : '';
}

// One section's table, as buildAlbumTrackTableHtml writes it. A section's rows may start at `group.rowOffset`
// when a long table appends them after its first paint (buildAlbumTrackTableSectionRowsHtml). A disc split by
// provider sub-sections (S8) has one table per part: `segmentIndex` numbers the part, `group.subSection` names it.
function albumTrackSectionTableConfig(config, groups, group, groupIndex, segmentIndex = 0) {
  const showPath = Boolean(config.showPath);
  const ariaLabel = String(config.ariaLabel || 'Album tracks').trim() || 'Album tracks';
  const idPrefix = String(config.idPrefix || 'album-track-table').trim() || 'album-track-table';
  const label = String(group?.subSection || '').trim() || albumTrackGroupLabel(group);
  // Column priority: number, title and length always fit; the Problematic Files slot exists only when a
  // listed track needs it (or the caller, rendering part of a list, says one does); File path is optional and
  // yields first when the table narrows (see CSS).
  const hasProblemColumn = albumTrackTableHasProblemColumn(config, groups);
  const tracks = Array.isArray(group?.tracks) ? group.tracks : [];
  const rowOffset = Number(group?.rowOffset) || 0;
  return {
    id: `${idPrefix}-tracks-${groupIndex + 1}${segmentIndex ? `-${segmentIndex + 1}` : ''}`,
    ariaLabel: label ? `${ariaLabel} — ${label}` : ariaLabel,
    // Collapsible sections each carry their own column headers so any section can be read alone;
    // a disc's later sub-section parts never repeat them.
    headers: !segmentIndex && (groupIndex === 0 || config.collapsibleGroups) ? 'visible' : 'absent',
    columns: 'var(--album-track-table-columns)',
    columnsConfig: [
      { key: 'number', label: '#' },
      { key: 'title', label: 'Track' },
      ...(showPath ? [{ key: 'path', label: 'File path' }] : []),
      ...(hasProblemColumn ? [{ key: 'problem', label: 'Problem', header: 'absent', action: true }] : []),
      { key: 'duration', label: 'Length', action: true },
    ],
    // A named section (provider tracklist heading) is a shaded full-span row before its first track.
    rows: group?.loadingRows ? Array.from({ length: Number(group.loadingRows) }, (_, index) => buildAlbumTrackTableSkeletonRow(index)) : tracks.flatMap((track, index) => {
      const row = buildAlbumTrackTableRow(track, rowOffset + index, config);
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
    mobile: 'preserve',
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

function buildAlbumTrackTableHtml(config = {}) {
  const groups = Array.isArray(config.groups) ? config.groups : [];
  const showPath = Boolean(config.showPath);
  const forceGroupLabels = Boolean(config.forceGroupLabels);
  const collapsibleGroups = Boolean(config.collapsibleGroups);
  // Album Details keeps the approved compact rows; a page of loose tracks asks for the roomier default density.
  const density = config.density === 'default' ? 'default' : 'compact';
  const multiDisc = Boolean(config.multiDisc) || groups.length > 1;
  const mainDiscCount = groups.filter((group) => !group?.isBonus).length;
  // Provider sub-sections (S8) split a disc into parts; with them every part ends with its length
  // (approved look): the main album (everything before the first sub-section), then each sub-section.
  const segmentedGroups = groups.map((group) => splitAlbumTrackSections(Array.isArray(group?.tracks) ? group.tracks : []));
  const segments = segmentedGroups.flat();
  const firstSection = segments.findIndex((segment) => segment.section);
  const lengthAfter = (position) => {
    const segment = segments[position];
    if (firstSection < 0) return '';
    if (segment.section) return buildAlbumTrackLengthHtml('album-track-table__section-total', `${segment.section} Length`, segment.rows);
    if (position !== firstSection - 1) return '';
    return buildAlbumTrackLengthHtml('album-track-table__main-total', 'Total Main Album Length',
      segments.slice(0, firstSection).flatMap((part) => part.rows));
  };
  let position = -1;
  const totalLength = String(config.totalLength || '').trim();
  // With sub-sections the main album's length already follows its rows.
  const mainLength = firstSection < 0 ? String(config.mainLength || '').trim() : '';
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
  // The last sub-section's length joins the album totals.
  const lastSectionLength = segments.length ? lengthAfter(segments.length - 1) : '';
  const finalSummaryHtml = summaryBox(perDiscLengths ? [
    lastSectionLength,
    totalLength ? summaryLine('album-track-table__aggregate-total', 'Total Length', totalLength) : '',
  ] : [
    lastSectionLength,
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
    const parts = segmentedGroups[groupIndex];
    const table = parts.map((segment, segmentIndex) => {
      position += 1;
      const part = parts.length === 1 && !segment.section ? group : {
        ...group,
        subSection: segment.section,
        tracks: segment.rows.map(([track]) => track),
        rowOffset: (Number(group?.rowOffset) || 0) + (segment.rows[0]?.[1] || 0),
      };
      const tableHtml = buildCompactDataTable(albumTrackSectionTableConfig(config, groups, part, groupIndex, segmentIndex));
      const sectionHeading = segment.section
        ? `<h4 class="album-track-table__disc-heading">${escapeHtml(segment.section)}</h4>`
        : '';
      // The last part's length joins the album totals below.
      const length = position < segments.length - 1 ? lengthAfter(position) : '';
      return `${sectionHeading}${tableHtml}${length ? `<div class="album-track-table__total">${length}</div>` : ''}`;
    }).join('');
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
  return `<div class="album-track-table"${showPath ? ' data-track-path-column' : ''}${hasProblemColumn ? ' data-track-problem-column' : ''}${loading ? ' aria-busy="true"' : ''} data-playing-animation="${config.playingAnimation === false ? 'disabled' : 'enabled'}" data-density="${density}"><div class="album-track-table__frame">${tableSections}${finalSummaryHtml}</div></div>`;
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
  if (typeof usesMobilePageLayout !== 'function' || !usesMobilePageLayout()) return;
  if (event.target.closest?.('button, a, input, textarea, select, [contenteditable=true]')) return;
  const now = Date.now(), last = albumTrackRowTaps.get(event.currentTarget);
  const doubleTap = event.detail > 1 || (last !== undefined && now - last <= 320);
  if (doubleTap) albumTrackRowTaps.delete(event.currentTarget);
  else albumTrackRowTaps.set(event.currentTarget, now);
  activateAlbumTrackRow(event, { restart: doubleTap });
}
function handleAlbumTrackRowDoubleClick(event) {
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
