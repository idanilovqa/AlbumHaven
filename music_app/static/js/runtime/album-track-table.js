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
  return `<button class="play-track-button album-track-table__play" data-src="${source}" data-track-path="${escapeHtml(trackIdentity)}" data-track-id="${escapeHtml(trackId)}"${fileFormat ? ` data-track-format="${escapeHtml(fileFormat)}"` : ''}${sampleRate > 0 ? ` data-track-sample-rate="${sampleRate}"` : ''}${mediaRef ? ` data-media-ref="${escapeHtml(mediaRef)}"` : ''}${cueSegmentRef ? ` data-cue-segment-ref="${escapeHtml(cueSegmentRef)}"` : ''}${playbackRef ? ` data-playback-ref="${escapeHtml(playbackRef)}"` : ''}${playbackRefExpiresAt ? ` data-playback-ref-expires-at="${escapeHtml(playbackRefExpiresAt)}"` : ''} data-track-title="${escapeHtml(title)}" data-track-artist="${escapeHtml(artist)}" data-track-album-artist="${escapeHtml(albumArtist)}" data-track-album="${escapeHtml(album)}"${coverRef ? ` data-track-cover="${escapeHtml(coverRef)}"` : ''} data-track-duration-seconds="${durationSeconds}" type="button" aria-label="${isPlaying ? 'Pause track' : 'Play track'}">${icon}</button>`;
}

// A credit line's featured artists, underlined on the dimmed line (album-track-table.css): the names after "feat."
// (at the start or after a space, comma or slash, never inside a name such as "Defeat."), up to a " / " join or the
// " • " before a year.
const albumTrackCreditGuestHtml = (html) => `<span class="album-track-table__credit-guest">${html}</span>`;
const ALBUM_TRACK_CREDIT_FEAT = /(^|[\s,/])feat\. $/;

function markAlbumTrackCreditGuests(text) {
  return text.replace(/(^|[\s,/])feat\. (.+?)(?= \/ | • |$)/g, (match, lead, names) =>
    `${lead}feat. ${albumTrackCreditGuestHtml(names)}`);
}

// With its parts, each credited name: a guest after a part led by "feat." or joined to the one before it by
// " feat. ", and each name after it until a " / " join.
function buildAlbumTrackCreditPartsHtml(parts) {
  let guest = false;
  return parts.map((part, index) => {
    const before = String(parts[index - 1]?.join || '');
    if (before.includes('/')) guest = false;
    if (ALBUM_TRACK_CREDIT_FEAT.test(String(part.lead || '')) || ALBUM_TRACK_CREDIT_FEAT.test(before)) guest = true;
    const name = buildCreditPartsHtml([{ ...part, lead: '', join: '' }], { underlined: guest });
    return `${escapeHtml(part.lead || '')}${guest ? albumTrackCreditGuestHtml(name) : name}${escapeHtml(part.join || '')}`;
  }).join('');
}

// A track's credit line under its title. With its parts (Album Details), each credited name in the library links to
// its gallery; the line stays one text line, so it pans like plain text when it overflows.
// `album` (a table of songs) shows where the table has no room for its Album column: after the credit, or as a line
// above it.
function buildAlbumTrackCreditHtml(credit, parts = null, album = '') {
  if (!credit && !album) return '';
  const named = Array.isArray(parts) ? parts.filter((part) => part?.name) : [];
  const linked = named.length > 0 && typeof buildCreditPartsHtml === 'function' && typeof ButtonComponent !== 'undefined';
  const text = linked ? buildAlbumTrackCreditPartsHtml(named) : markAlbumTrackCreditGuests(escapeHtml(credit));
  const rest = album ? `<span class="album-track-table__secondary-album">${credit ? '<span class="album-track-table__secondary-mark"> • </span>' : ''}${escapeHtml(album)}</span>` : '';
  // A cut line names itself in the app's HoverLabel (hover-label.js), never the browser's tooltip.
  return `<span class="album-track-table__secondary" data-hover-label="${escapeHtml(credit || album)}"><span>${rest ? `<span>${text}</span>${rest}` : text}</span></span>`;
}

// A title no tag reader could read (empty, or question marks alone) shows as "[unknown]".
function albumTrackDisplayTitle(title) {
  const text = String(title || '').trim();
  return /^\?*$/.test(text) ? '[unknown]' : text;
}

// A title's version notes at its end ("(Instrumental)", "[2011 Remaster]", " - Live") are drawn dimmed; the song's
// name is not. The words are the matcher's version words (track_identity.py); a bracket is a note only in one of
// the shapes below, and any other bracket is part of the name ("(Confession Of A King)", "(Live and Let Die)").
const ALBUM_TRACK_VERSION_WORDS = ['live', 'demo', 'instrumental', 'acoustic', 'unplugged', 'karaoke', 'a ?cappella', 'mono', 'stereo',
  'rehearsal', 'outtake', 'alternate', 'bonus', 'remaster(?:ed)?', 'remix', 'mix', 'edit', 'version', 'session', 'feat', 'featuring', 'ft', 'take \\d+'];
const ALBUM_TRACK_VERSION_NOTE = (() => {
  const alone = 'live|demo|instrumental|acoustic|unplugged|karaoke|a ?cappella|mono|stereo|rehearsal|outtake|alternate|bonus|remaster(?:ed)?|remix|session';
  const last = 'version|mix|remix|edit|remaster(?:ed)?|demo|session';
  // "(Radio Edit)" and "(Extended Version)" are notes; a phrase is not ("(In the Mix)").
  const words = 'the|a|an|in|of|to|and|for|on|my|your|our|i|you|we|it|is|this|that|no|not';
  return new RegExp(`^(?:(?:${alone})(?: (?:version|mix|edit|take|track))?(?: \\d{4})?|(?:\\d{4} )?(?:${last})(?: \\d{4})?`
    + `|live (?:at|in|from|on) .+|(?:feat|featuring|ft)\\.? .+|take \\d+|(?!(?:.* )?(?:${words}) )(?:\\S+ ){1,3}(?:${last})(?: \\d{4})?)$`, 'i');
})();

function albumTrackTitleParts(title) {
  const text = albumTrackDisplayTitle(title);
  let end = text.length;
  for (;;) {
    const head = text.slice(0, end);
    const note = head.match(/\s*[(\[]([^()\[\]]*)[)\]]$/) || head.match(/\s+[-–—]\s+([^-–—()\[\]]*)$/);
    if (!note || !note.index || !ALBUM_TRACK_VERSION_NOTE.test(note[1].trim())) break;
    end = note.index;
  }
  return { name: text.slice(0, end), note: text.slice(end) };
}

// One string for readers and copying: the note follows the name with nothing between them.
function albumTrackTitleHtml(title) {
  const { name, note } = albumTrackTitleParts(title);
  return `${escapeHtml(name)}${note ? `<span class="album-track-table__title-note">${escapeHtml(note)}</span>` : ''}`;
}

// The title's own text node: the first child, or the text of the line it shares with a badge.
function albumTrackTitleText(title) {
  const text = (title?.querySelector?.('.album-track-table__title-text') || title)?.firstChild;
  return text?.nodeType === 3 ? text : null;
}

// A covered track's original band after its title, dimmed: "(Ironvale cover)" (MusicBrainz Delivery 2). A phone's
// line may break at the space before it (the row's --covered class).
function buildAlbumTrackCoverHtml(band) {
  const name = String(band || '').trim();
  return name ? `<span class="album-track-table__cover-of"> (${escapeHtml(name)} cover)</span>` : '';
}

function albumTrackTitleNote(titleText) {
  const next = titleText?.nextSibling;
  return next?.classList?.contains?.('album-track-table__title-note') ? next : null;
}

// The whole title a row shows, its dimmed note included.
function albumTrackShownTitle(title) {
  const titleText = albumTrackTitleText(title);
  return titleText ? `${titleText.nodeValue}${albumTrackTitleNote(titleText)?.textContent || ''}` : '';
}

function writeAlbumTrackTitle(titleText, title) {
  const { name, note } = albumTrackTitleParts(title);
  const shown = albumTrackTitleNote(titleText);
  titleText.nodeValue = name;
  const labelled = titleText.parentNode?.closest?.('[data-hover-label]');
  if (labelled?.getAttribute('data-hover-label')) labelled.setAttribute('data-hover-label', `${name}${note}`);
  if (!note) return void shown?.remove();
  const span = shown || document.createElement('span');
  span.className = 'album-track-table__title-note';
  span.textContent = note;
  if (!shown) titleText.parentNode.insertBefore(span, titleText.nextSibling);
}

// Track rows (display titles and credits) that arrive after a gallery copy rendered the table are
// written into the rendered rows, so every row keeps its element, order and place (a compact row's
// credit shares its Play button's height; album-track-table.css). A row without a title keeps the shown one.
function applyAlbumTrackRows(root, trackRows) {
  if (!root?.querySelectorAll || !Array.isArray(trackRows)) return;
  if (typeof applyTrackPreferences === 'function') applyTrackPreferences(root, trackRows);
  const byPath = new Map(trackRows.map((row) => [String(row?.path || ''), row]));
  let credited = false;
  for (const row of root.querySelectorAll('[data-track-row-path]')) {
    const trackRow = byPath.get(row.getAttribute('data-track-row-path'));
    const title = row.querySelector('.album-track-table__title');
    if (!trackRow || !title || title.querySelector('.album-track-table__secondary')) continue;
    const titleText = albumTrackTitleText(title);
    if (trackRow.title != null && titleText) writeAlbumTrackTitle(titleText, trackRow.title);
    // Right after the title text and its version note, before its Latin form.
    if (trackRow.cover_of_artist && !title.querySelector('.album-track-table__cover-of')) {
      const coverHtml = buildAlbumTrackCoverHtml(trackRow.cover_of_artist);
      const line = title.querySelector('.album-track-table__title-line');
      const note = albumTrackTitleNote(titleText);
      const next = line ? line.nextElementSibling : note ? note.nextElementSibling : titleText?.nextElementSibling || (titleText ? null : title.firstElementChild);
      if (next) next.insertAdjacentHTML('beforebegin', coverHtml);
      else title.insertAdjacentHTML('beforeend', coverHtml);
      row.classList.add('album-track-table__row--covered');
    }
    const credit = String(trackRow.secondary_artist || '').trim();
    if (!credit) continue;
    title.insertAdjacentHTML('beforeend', buildAlbumTrackCreditHtml(credit, trackRow.secondary_credit));
    row.classList.add('album-track-table__row--secondary');
    credited = true;
  }
  if (credited) syncAlbumTrackCreditMotion(root);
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
  const songAlbum = config.songColumns ? [track.album, track.year].filter(Boolean).join(' • ') : '';
  if (secondary || songAlbum) classes.push('album-track-table__row--secondary');
  // A title in another script than Latin or Cyrillic: its Latin form after a dot on the title's own line (1A), at
  // every width.
  const latin = String(track.titleTransliteration || '').trim();
  if (latin) classes.push('album-track-table__row--latin');
  const coverHtml = buildAlbumTrackCoverHtml(track.coverOfArtist);
  if (coverHtml) classes.push('album-track-table__row--covered');
  // The title's translation from an edition in Latin script (matcher 12): a dimmed line of its own under the title,
  // apart from the credit line.
  const translation = String(track.titleTranslation || '').trim();
  if (translation) classes.push('album-track-table__row--translated');
  // A machine's translation (title_translations) says so; one from an edition or from MusicBrainz does not.
  const byMachine = translation && track.titleTranslationByMachine === true;
  const translationHtml = translation
    ? `<span class="album-track-table__translation" data-hover-label${byMachine ? ' data-machine-translation' : ''}>${escapeHtml(translation)}${byMachine ? ' (machine translation)' : ''}</span>` : '';
  const latinHtml = latin
    ? `<span class="album-track-table__transliteration" data-latin-language="${escapeHtml(track.titleTransliterationLanguage || '')}"><span aria-hidden="true">•</span>${escapeHtml(latin)}</span>`
    : '';
  const mobileTitleSupplement = typeof config.mobileTitleSupplement === 'function'
    ? String(config.mobileTitleSupplement(track, index) || '')
    : '';
  // A file the matched release lacks, kept in the album order (placeLeftoverSets): labelled on its title's line.
  const localOnlyHtml = track.localOnly && typeof buildStatusBadgeHtml === 'function'
    ? buildStatusBadgeHtml({ label: 'Local only', title: 'Not on the MusicBrainz release.', size: 'compact' })
    : '';
  // The badge shares the title's own line; a long title ellipsizes before it (albumTrackTitleText reads the title
  // inside it).
  const titleText = albumTrackTitleHtml(track.title);
  const titleLineHtml = localOnlyHtml
    ? `<span class="album-track-table__title-line"><span class="album-track-table__title-text" data-hover-label>${titleText}</span>${localOnlyHtml}</span>`
    : titleText;
  // titlePrefix (e.g. "Artist / ") is drawn before the title without becoming part of the title text.
  const titlePrefix = String(track.titlePrefix || '').trim();
  // The title's own box is the cut one unless a badge shares its line; its label is the title alone, not the lines under it.
  const titleLabel = localOnlyHtml ? '' : ` data-hover-label="${escapeHtml(albumTrackDisplayTitle(track.title))}"`;
  const titleHtml = `<span class="album-track-table__title"${titleLabel}${titlePrefix ? ` data-title-prefix="${escapeHtml(`${titlePrefix} / `)}"` : ''}>${titleLineHtml}${coverHtml}${latinHtml}${translationHtml}${buildAlbumTrackCreditHtml(secondary, track.secondaryCredit, songAlbum)}${mobileTitleSupplement ? `<span class="album-track-table__mobile-meta">${mobileTitleSupplement}</span>` : ''}</span>`;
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
  const songCells = config.songColumns ? {
    cover: { content: buildUtilityAlbumArtbox({ cover_ref: track.coverRef }, { label: `Cover of ${track.album || track.title || 'this song'}`, interactive: true, loading: 'lazy' }) },
    album: { content: escapeHtml(songAlbum) },
  } : {};
  const preferenceCells = config.preferences ? {
    rating: { content: buildTrackRatingHtml({ identity: trackIdentity, value: trackRatingValue(track.trackPreference), title: track.title, foobarTaste: track.foobarTaste }) },
    plays: { content: buildTrackPlaysHtml(track.trackStats) },
    love: { content: buildLoveButtonHtml({ identity: trackIdentity, tier: trackLoveTier(track.trackPreference), differs: trackLoveDiffers(track.trackPreference), foobarTaste: track.foobarTaste }) },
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
      number: { content: `${config.movable ? songGripHtml(track.title) : ''}${track.isPlaying ? ALBUM_TRACK_SPECTRUM_HTML : ''}<span class="album-track-table__number-play"><span class="album-track-table__number"${config.movable ? ' data-album-number' : ''}>${escapeHtml(trackNumber)}</span>${buildAlbumTrackPlayButtonHtml(track)}</span>` },
      title: { content: titleHtml },
      ...songCells,
      ...preferenceCells,
      ...optionalCells,
      path: { content: `<span class="album-track-table__path" title="${escapeHtml(displayPath)}">${escapeHtml(displayPath)}</span>` },
      problem: { content: problemHtml },
      duration: { content: `<span class="track-duration" data-track-duration-path="${escapeHtml(trackIdentity)}" data-original-duration="${escapeHtml(track.originalDuration || track.duration || '')}">${escapeHtml(track.duration || '')}</span>` },
    },
  };
}

// A song's plays, with a hover that says what each source counted. Plays of a title the artist used on several
// albums are divided between them, and say so.
function buildTrackPlaysHtml(stats) {
  const plays = Number(stats?.scrobble_count) || 0;
  if (!plays) return '';
  const count = (value, noun = 'play') => `${Number(value).toLocaleString('en-US')} ${noun}${Number(value) === 1 ? '' : 's'}`;
  const sources = stats.play_sources;
  const lines = [];
  if (sources) {
    if (sources.lastfm != null) lines.push(`Last.fm: ${count(sources.lastfm)}`);
    const undated = Number(sources.undated) ? ` (${Number(sources.undated).toLocaleString('en-US')} without an exact time)` : '';
    lines.push(`foobar2000: ${count(sources.foobar)}${undated}`);
    if (sources.album_haven) lines.push(`Album Haven: ${count(sources.album_haven)}`);
    const seenTwice = (Number(sources.lastfm) || 0) + Number(sources.foobar) + Number(sources.album_haven) - plays;
    if (seenTwice > 0) lines.push(`${count(seenTwice)} seen by more than one of them, counted once.`);
    if (Number(sources.uncertain)) lines.push(`${count(sources.uncertain)} matched by a looser time, counted once.`);
  }
  if (stats.estimated) lines.push('Estimated. Last.fm counts every song with this title as one, so its plays are divided by the albums you played them with.');
  const note = lines.length ? ` data-hover-note="${escapeHtml(lines.join('\n'))}"` : '';
  return `<span class="album-track-table__plays"${note}>${stats.estimated ? '~' : ''}${plays.toLocaleString('en-US')}</span>`;
}

// HoverNote: the app's own note for a hovered value, in place of the browser's title tooltip. An element names its
// lines in data-hover-note, one per line; the page's one bubble shows each on a line of its own beside the element.
// The bubble belongs to the page, not to the element, so a row that clips its content cannot cut it.
let hoverNoteAnchor = null;

function showHoverNote(event) {
  const anchor = event.target?.closest?.('[data-hover-note]') || null;
  if (anchor === hoverNoteAnchor) return;
  hoverNoteAnchor = anchor;
  let note = document.getElementById('hover-note');
  if (!anchor) {
    if (note) note.hidden = true;
    return;
  }
  if (!note) {
    note = document.createElement('div');
    note.id = 'hover-note';
    note.className = 'hover-note';
    note.setAttribute('role', 'tooltip');
    document.body.appendChild(note);
  }
  note.textContent = anchor.getAttribute('data-hover-note');
  note.hidden = false;
  const at = anchor.getBoundingClientRect();
  const size = note.getBoundingClientRect();
  const above = at.top - size.height - 8;
  note.style.left = `${Math.max(8, Math.min(at.right - size.width, window.innerWidth - size.width - 8))}px`;
  note.style.top = `${above >= 8 ? above : at.bottom + 8}px`;
}

// The pointer left the window: nothing is hovered any more.
function hideHoverNote(event) {
  if (event.relatedTarget || !hoverNoteAnchor) return;
  hoverNoteAnchor = null;
  const note = document.getElementById('hover-note');
  if (note) note.hidden = true;
}

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('pointerover', showHoverNote);
  document.addEventListener('pointerout', hideHoverNote);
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

// A sub-section starts where its title or its edition changes: bonus tracks from two other editions are two
// sections of the same title.
function albumTrackSectionKey(track) {
  const section = String(track?.section || '').trim();
  const edition = track?.editionReleaseMbid || track?.editionDiscogsReleaseId;
  return section && edition ? `${section}\u0000${edition}` : section;
}

// A sub-section's heading. Bonus tracks from another edition: the heading links that edition on MusicBrainz, or on
// Discogs where only Discogs names it, as the service's icon after it. A set on the album's Discogs release
// ("EXTRA - Discogs (<release title>)"): the Discogs
// badge the album art shows, linking that release, stands in the heading for the word "Discogs".
const ALBUM_TRACK_DISCOGS_SECTION = /^(EXTRA - )Discogs(.*)$/;
function albumTrackSectionHeadingHtml(section, track) {
  const title = (text) => `<span class="album-track-table__section-title">${escapeHtml(text.trim())}</span>`;
  const discogs = ALBUM_TRACK_DISCOGS_SECTION.exec(section);
  if (track?.editionDiscogsReleaseId && discogs && typeof buildAlbumServiceLinkHtml === 'function') {
    const badge = buildAlbumServiceLinkHtml({ provider: 'discogs',
      url: `https://www.discogs.com/release/${track.editionDiscogsReleaseId}` });
    return `${title(discogs[1])}${badge}${discogs[2].trim() ? title(discogs[2]) : ''}`;
  }
  if (track?.editionDiscogsReleaseId && !track.editionReleaseMbid && typeof ButtonComponent !== 'undefined') {
    return title(section) + ButtonComponent.renderExternalServiceLink({ service: 'discogs', variant: 'icon',
      subject: 'this edition', href: `https://www.discogs.com/release/${track.editionDiscogsReleaseId}` });
  }
  const edition = track?.editionReleaseMbid && typeof ButtonComponent !== 'undefined'
    ? ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', subject: 'this edition',
      href: `https://musicbrainz.org/release/${track.editionReleaseMbid}` })
    : '';
  return `${title(section)}${edition}`;
}

// One section's table, as buildAlbumTrackTableHtml writes it. A section's rows may start at `group.rowOffset`
// when a long table appends them after its first paint (buildAlbumTrackTableSectionRowsHtml,
// renderAlbumTrackTableProgressively); `group.sectionBefore` is then the sub-section of the row before them.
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
      // Songs of many albums (a playlist): each row has its own cover and album; the artist is under the title.
      ...(config.songColumns ? [{ key: 'cover', label: 'Cover', header: 'absent' }] : []),
      { key: 'title', label: 'Track' },
      ...(config.songColumns ? [{ key: 'album', label: 'Album' }] : []),
      ...(config.preferences ? [
        { key: 'rating', label: 'Rating' },
        { key: 'plays', label: 'Plays' },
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
    // A provider sub-section ("Bonus EP", S8) is a shaded full-span row where its tracks start, inside
    // the disc's one table; only a real disc starts another table.
    rows: group?.loadingRows ? Array.from({ length: Number(group.loadingRows) }, (_, index) => buildAlbumTrackTableSkeletonRow(index)) : tracks.flatMap((track, index) => {
      const row = buildAlbumTrackTableRow(track, rowOffset + index, rowConfig);
      const section = String(track?.section || '').trim();
      const before = index ? albumTrackSectionKey(tracks[index - 1]) : String(group?.sectionBefore || '');
      return section && albumTrackSectionKey(track) !== before ? [{
        key: `section:${row.key}`,
        className: 'album-track-table__section-row',
        ariaLabel: section,
        fullSpanContent: `<span class="album-track-table__section-heading">${albumTrackSectionHeadingHtml(section, track)}</span>`,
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

// A collapsible section: its super-header (title and muted count) over its own table. Album Details and the Edits
// Queue (one section per kind, each a table of its own) draw the same section.
function buildAlbumTrackCollapsibleSectionHtml({ headingHtml = '', bodyHtml = '', attributes = '', open = true } = {}) {
  return `<details class="album-track-table__disc album-track-table__disc--collapsible"${attributes}${open ? ' open' : ''}><summary class="album-track-table__disc-heading" aria-expanded="${open}">${headingHtml}</summary>${bodyHtml}</details>`;
}

function buildAlbumTrackSectionHeadingHtml(title, count = '') {
  return `<span class="album-track-table__disc-title">${escapeHtml(title)}</span>${count ? `<span class="album-track-table__disc-count">${escapeHtml(count)}</span>` : ''}`;
}

// Sections that each bring their own table, in the track table's frame: { title, count, bodyHtml, attributes, open }
// (open unless open is false).
function buildAlbumTrackSectionsHtml(sections = []) {
  const attributes = (values = {}) => Object.entries(values).map(([name, value]) => (
    /^data-[a-z0-9-]+$/.test(name) ? ` ${name}="${escapeHtml(value)}"` : '')).join('');
  return `<div class="album-track-table" data-density="compact"><div class="album-track-table__frame">${sections.map((section) => (
    buildAlbumTrackCollapsibleSectionHtml({ headingHtml: buildAlbumTrackSectionHeadingHtml(section.title, section.count),
      bodyHtml: section.bodyHtml, attributes: attributes(section.attributes), open: section.open !== false }))).join('')}</div></div>`;
}

// The table's own header: on its right, the Problematic Files "!" of the album itself (`albumProblem`: the labels the
// list shows the album under, and one of its track paths, by which the list finds its entry). No header without one.
function buildAlbumTrackTableHeaderHtml(config = {}) {
  const reasons = (Array.isArray(config.albumProblem?.reasons) ? config.albumProblem.reasons : [])
    .map((reason) => String(reason || '').trim()).filter(Boolean);
  const trackPath = String(config.albumProblem?.trackPath || '').trim();
  if (!reasons.length || !trackPath) return '';
  return `<div class="album-track-table__header"><span class="album-track-table__header-actions">${buildTrackProblemLinkHtml({
    trackPath, title: `${reasons.join(', ')}. Open this album in Problematic Files`,
    ariaLabel: `Open this album in Problematic Files: ${reasons.join(', ')}`,
  })}</span></div>`;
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
      const headingHtml = group?.loadingRows
        ? '<span class="album-track-table__skeleton album-track-table__skeleton--heading"></span>'
        : buildAlbumTrackSectionHeadingHtml(label, String(group?.countLabel || '').trim());
      return `${buildAlbumTrackCollapsibleSectionHtml({ headingHtml, bodyHtml: `${table}${summaryHtml}`,
        attributes: searchMatchAttribute })}${mainSummarySectionHtml}`;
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
  return `<div class="album-track-table"${config.preferences ? ` data-track-preference-columns data-track-field="${trackTableField()}" data-track-mobile="${config.mobile === 'grouped' ? 'grouped' : 'preserve'}"` : ''}${config.songColumns ? ' data-track-song-columns' : ''}${config.movable ? ' data-track-movable' : ''}${showPath ? ' data-track-path-column' : ''}${hasProblemColumn ? ' data-track-problem-column' : ''}${loading ? ' aria-busy="true"' : ''} data-playing-animation="${config.playingAnimation === false ? 'disabled' : 'enabled'}" data-density="${density}">${config.preferences ? buildTrackFieldButtonHtml() : ''}${buildAlbumTrackTableHeaderHtml(config)}<div class="album-track-table__frame">${tableSections}${finalSummaryHtml}</div></div>`;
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
    const first = tracks.slice(0, shown);
    // The sub-section a later batch continues, from rows already read.
    pending.push({ group, groupIndex, next: shown, sectionBefore: albumTrackSectionKey(first.at(-1)) });
    return { ...group, tracks: first };
  });
  const render = {};
  container.albumTrackTableRender = render;
  container.innerHTML = buildAlbumTrackTableHtml({ ...tableConfig, groups: firstGroups });
  const appendBatch = () => {
    if (container.albumTrackTableRender !== render || !pending.length) return;
    const target = pending[0];
    const tracks = target.group.tracks.slice(target.next, target.next + batchRows);
    const sectionConfig = albumTrackSectionTableConfig(
      tableConfig, groups, { ...target.group, tracks, rowOffset: target.next, sectionBefore: target.sectionBefore },
      target.groupIndex,
    );
    container.querySelector(`#${sectionConfig.id} .compact-data-table-body`)
      ?.insertAdjacentHTML('beforeend', buildCompactDataTableRowsHtml(sectionConfig));
    target.next += tracks.length;
    target.sectionBefore = albumTrackSectionKey(tracks.at(-1));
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

// A found row (a cleared search's track in Loose Tracks, the Edits Queue opened at a change) comes into view and
// blinks exactly twice, slowly, then goes plain: .album-track-table__row--found, two 1.2 s blinks
// (LOOSE-SEARCH-CLEAR-01). Called again on each redraw while the flash lasts (until), it keeps the row in view and
// blinking: a redrawn row continues the blinks already shown, so it blinks twice in all; a row kept through the
// redraw is already blinking. False once the flash is over; onEnd runs as the class goes. `reveal: false` leaves the
// list where it is (the row is on screen already).
const ALBUM_TRACK_TABLE_FOUND_FLASH_MS = 2400;
const ALBUM_TRACK_TABLE_FOUND_FLASH_SETTLE_MS = 250;

function flashAlbumTrackTableFoundRow(row, until, onEnd = () => {}, { reveal = true } = {}) {
  const left = until - Date.now();
  if (left <= 0) return false;
  if (!row) return true;
  if (reveal) revealAlbumTrackTableRow(row);
  if (!row.classList.contains('album-track-table__row--found')) {
    const shown = ALBUM_TRACK_TABLE_FOUND_FLASH_MS - left;
    if (shown > 0) row.style?.setProperty?.('animation-delay', `-${shown}ms`);
    row.classList.add('album-track-table__row--found');
  }
  // The class goes a moment after the second blink ends, never cutting it short: the animation starts with the
  // next style pass, after this timer is set.
  scheduleBrowserTimeout(() => {
    row.classList.remove('album-track-table__row--found');
    row.style?.removeProperty?.('animation-delay');
    onEnd();
  }, left + ALBUM_TRACK_TABLE_FOUND_FLASH_SETTLE_MS);
  return true;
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

// Whether (x, y) is on a glyph of selectable text inside `container`: one hit test and one text node's boxes.
function isPointOnSelectableText(container, x, y) {
  const doc = container?.ownerDocument;
  const caret = doc?.caretPositionFromPoint?.(x, y);
  const node = caret ? caret.offsetNode : doc?.caretRangeFromPoint?.(x, y)?.startContainer;
  if (node?.nodeType !== 3 || !node.data.trim() || !container.contains(node)) return false;
  if (node.parentElement?.closest?.('button, a, input, textarea, select')) return false;
  if (doc.defaultView?.getComputedStyle?.(node.parentElement).userSelect === 'none') return false;
  const range = doc.createRange();
  range.selectNodeContents(node);
  return Array.from(range.getClientRects()).some(box => x >= box.left && x <= box.right && y >= box.top && y <= box.bottom);
}

function hasTextSelectionIn(container) {
  const selection = container?.ownerDocument?.getSelection?.();
  return Boolean(selection && !selection.isCollapsed && String(selection).trim()
    && (container.contains(selection.anchorNode) || container.contains(selection.focusNode)));
}

var TrackSelectionController = class {
  // options.rowKey names the rows' dataset key (default trackRowPath: data-track-row-path); the Edits Queue
  // selects its change rows (editsQueueRow) the same way. options.rowOrder: a windowed list's keys of every listed row,
  // in order, as only some are mounted; a range reads it once, when it starts.
  constructor(root, options = {}) {
    this.root = root;
    this.rowKey = /^[a-z][a-zA-Z]*$/.test(options.rowKey || '') ? options.rowKey : 'trackRowPath';
    this.rowSelector = `[data-${this.rowKey.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)}]`;
    this.onChange = typeof options.onChange === 'function' ? options.onChange : () => {};
    // Takes selected rows that are dragged sideways, or answers false to leave the drag to the selection.
    this.onCarry = typeof options.onCarry === 'function' ? options.onCarry : () => false;
    this.onCountChange = typeof options.onCountChange === 'function' ? options.onCountChange : () => {};
    this.rowOrder = typeof options.rowOrder === 'function' ? options.rowOrder : null;
    this.scrollTarget = options.scrollTarget || root?.closest?.('.non-album-modal-table-wrap') || root;
    this.selectedPaths = new Set();
    this.anchorPath = '';
    this.gesture = null;
    this.holdTimer = 0;
    this.suppressClick = false;
    this.pointerReleaseTarget = root?.ownerDocument || globalThis.document;
    this.rowList = Array.from(this.root?.querySelectorAll?.(this.rowSelector) || []);
    this.rowByPath = new Map(this.rowList.map(row => [this.pathForRow(row), row]).filter(([path]) => path));
    this.setOrder(this.rowOrder ? [] : [...this.rowByPath.keys()]);
    const rootHandlers = {
      pointerdown: event => { this.markInput(true); this.handlePointerDown(event); },
      pointermove: event => this.handlePointerMove(event),
      pointerup: event => this.handlePointerUp(event),
      pointercancel: event => this.handlePointerCancel(event),
      click: event => this.handleClick(event),
      dblclick: event => this.handleDoubleClick(event),
      keydown: event => {
        // Shift or Ctrl held for a click is no keyboard use.
        if (!['Shift', 'Control', 'Alt', 'Meta'].includes(event?.key)) this.markInput(false);
        this.handleKeyDown(event);
      },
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

  // A row picked with the pointer shows its selection alone; the keyboard's focus frame returns with the next key.
  // (With Shift held the browser takes the click for keyboard use and would draw the frame.)
  markInput(pointer) {
    if (this.root?.dataset) this.root.dataset.trackInput = pointer ? 'pointer' : 'keyboard';
  }

  setOrder(paths) {
    this.pathList = paths;
    this.indexByPath = new Map(paths.map((path, index) => [path, index]));
  }

  // Rows appended after construction (progressive rendering) join selection and keyboard order.
  refreshRows() {
    this.rowList = Array.from(this.root?.querySelectorAll?.(this.rowSelector) || []);
    this.rowByPath = new Map(this.rowList.map(row => [this.pathForRow(row), row]).filter(([path]) => path));
    if (!this.rowOrder) this.setOrder([...this.rowByPath.keys()]);
    // A row mounted during a drag was drawn from the selection before it.
    else if (this.gesture?.dragging) this.rowByPath.forEach((_row, path) => this.syncRow(path, this.selectedPaths.has(path)));
    // Written once per row: a long table comes here again for every page it adds.
    this.rowList.forEach((row) => { if (row.getAttribute?.('tabindex') !== '0') row.setAttribute?.('tabindex', '0'); });
  }

  rowFromEvent(event) {
    // What a row holds to press, a disclosure too, answers its own click and never selects the row.
    if (event?.target?.closest?.('button, a, input, textarea, select, summary, [contenteditable=true]')) return null;
    const row = event?.target?.closest?.(this.rowSelector);
    return row && !this.isAtWork(row) && this.root?.querySelectorAll ? row : null;
  }

  // A row at work is not selected until it is done.
  isAtWork(row) {
    return row?.getAttribute?.('aria-busy') === 'true';
  }

  pathForRow(row) {
    return String(row?.dataset?.[this.rowKey] || '').trim();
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
    if (this.rowOrder) this.setOrder(this.rowOrder());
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
    if (this.rowOrder && gesture?.rangeToIndex === null) this.setOrder(this.rowOrder());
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
    const additive = Boolean(event.ctrlKey || event.metaKey);
    const mouse = String(event.pointerType || 'mouse') !== 'touch';
    // A plain mouse press on a row's text starts a text selection (text in the app highlights
    // and copies); a press off the text, or with a modifier, keeps the row gestures and never paints a selection.
    const onText = mouse && !additive && !event.shiftKey && isPointOnSelectableText(row, event.clientX, event.clientY);
    if (mouse && !onText) event.preventDefault?.();
    this.suppressClick = false;
    this.clearHold();
    const startSelected = this.selectedPaths.has(path);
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
      onText,
    };
    // Holding a row selects it while it is held, with a mouse too and without moving (owner 2026-11-21); touch always
    // could. Also beside rows already selected (owner 2026-12-29); one of those waits, as it may be dragged away.
    if (!startSelected && !additive && !this.gesture.shift) {
      this.holdTimer = scheduleBrowserTimeout(() => {
        if (!this.gesture || this.gesture.cancelled) return;
        this.gesture.held = true;
        this.toggle(path);
        this.suppressClick = true;
      }, 550);
    }
  }

  // The selected rows if this one is among them, else this one alone.
  rowsWith(row) {
    return this.selectedPaths.has(this.pathForRow(row)) ? this.getSelectedPaths().map(path => this.rowByPath.get(path)).filter(Boolean) : [row];
  }

  // Rows dragged up or down change the selection; one pulled sideways is picked up at once, with the rows selected
  // beside it (owner 2026-12-29).
  carry(event) {
    const gesture = this.gesture;
    const sideways = Math.abs(Number(event.clientX || 0) - gesture.startX);
    const along = Math.abs(Number(event.clientY || 0) - gesture.startY);
    if (gesture.dragging || sideways < 5 || sideways < along) return false;
    const row = this.rowByPath.get(gesture.path);
    if (this.onCarry(event, this.rowsWith(row), row) === false) return false;
    this.clearHold();
    this.gesture = null;
    this.suppressClick = true;
    return true;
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
    if (this.carry(event)) {
      // A press on text had begun a text selection: the rows are carried instead.
      if (gesture.onText) this.root?.ownerDocument?.getSelection?.()?.removeAllRanges?.();
      return;
    }
    if (gesture.onText) {
      // Moving the press selects text, not the row a hold would select.
      if (!gesture.held && Math.hypot(Number(event.clientX || 0) - gesture.startX, Number(event.clientY || 0) - gesture.startY) > 4) {
        gesture.cancelled = true;
        this.clearHold();
      }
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
    if (gesture.onText && hasTextSelectionIn(this.root)) {
      // The release of a text selection is not a click on its row.
      this.suppressClick = true;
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
    // A row at work keeps the keyboard: Escape clears the selection from it, and Space on it does nothing, where the
    // browser would scroll the page.
    const row = this.isAtWork(event?.target) ? event.target : this.rowFromEvent(event);
    const path = this.pathForRow(row);
    if (!path) return;
    if (event.key === 'Escape' && this.selectedPaths.size) {
      this.clear();
      event.preventDefault?.();
      return;
    }
    if (event.key !== ' ' && event.key !== 'Spacebar') return;
    if (this.isAtWork(row)) {
      event.preventDefault?.();
      return;
    }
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

// A song's small art opens full size, but a double click on it plays the song like one on the row (owner 2026-12-29):
// the viewer waits this long for a second click. Returns whether the press was on such art.
const ALBUM_TRACK_ART_DOUBLE_CLICK_MS = 280;
let pendingAlbumTrackArt = null;
function pressAlbumTrackArt(trigger, event, open) {
  const row = trigger.closest?.('.album-track-table [data-track-row-path]');
  if (!row || !event.detail) return false;
  const pending = pendingAlbumTrackArt;
  pendingAlbumTrackArt = null;
  if (pending) clearBrowserTimeout(pending.timer);
  if (pending?.trigger === trigger) {
    playAlbumTrackRow(row, { restart: typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() });
  } else if (event.detail === 1) {
    prepareFullSizeArt(trigger.getAttribute('data-cover-src'));
    const timer = scheduleBrowserTimeout(() => {
      pendingAlbumTrackArt = null;
      if (trigger.isConnected) open();
    }, ALBUM_TRACK_ART_DOUBLE_CLICK_MS);
    pendingAlbumTrackArt = { trigger, timer };
  }
  return true;
}

const albumTrackRowTaps = new WeakMap();
function handleAlbumTrackRowClick(event) {
  if (event.defaultPrevented || hasTextSelectionIn(event.currentTarget)) return;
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
  event.preventDefault();
  playAlbumTrackRow(event.currentTarget, { restart });
}
function playAlbumTrackRow(row, { restart = false } = {}) {
  const selection = row.ownerDocument.getSelection();
  if (selection && row.contains(selection.anchorNode) && row.contains(selection.focusNode)) selection.removeAllRanges();
  const mobile = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  if (!mobile && row.dataset.trackPlaying === 'true') return;
  const button = row.querySelector('.play-track-button');
  if (restart && button) activateSharedTrackButton(button, { restart: true });
  else button?.click();
}
