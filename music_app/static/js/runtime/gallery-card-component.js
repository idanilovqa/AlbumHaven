// A card keeps its hover frame while a surface acting on its album is open: its context menu, or
// Album Details or Edit Tags opened from it (owner, 2026-12-07). Each surface records its card's key;
// the latest one still open frames that key, so one album is framed at a time. A card rendered
// meanwhile is framed by its key; a change looks up only the framed cards and the new key's cards.
const albumCardSurfaceKeys = new Map();

function getSurfaceFramedAlbumCardKey() {
  return Array.from(albumCardSurfaceKeys.values()).at(-1) || '';
}

function setAlbumCardSurface(surface, cardKey = '') {
  const previous = getSurfaceFramedAlbumCardKey();
  albumCardSurfaceKeys.delete(surface);
  const key = String(cardKey || '').trim();
  if (key) albumCardSurfaceKeys.set(surface, key);
  const next = getSurfaceFramedAlbumCardKey();
  if (next === previous || typeof document === 'undefined') return;
  document.querySelectorAll('.album-card[data-album-surface-open]')
    .forEach((card) => card.removeAttribute('data-album-surface-open'));
  if (!next) return;
  document.querySelectorAll(`.album-card[data-gallery-card-key="${next.replace(/["\\]/g, '\\$&')}"]`)
    .forEach((card) => card.setAttribute('data-album-surface-open', ''));
}

// The year an album shows: its original year (a MusicBrainz correction, else the tag), then a
// remix's own year in parentheses, "1976 (2001)". Display only; cards and Album Details.
function albumShownYear(album) {
  const year = String(album?.display_year || album?.year || '');
  return year && album?.display_edition_year ? `${year} (${album.display_edition_year})` : year;
}

// The edition Album Details names in its header: the one a corrected title lost, else the tag. None where the
// heading over the edition's own songs names it.
function albumShownEdition(album) {
  return album?.edition_on_tracks ? '' : String(album?.display_edition || album?.edition || '').trim();
}

// The edition shown after an album's title, none while the title itself still ends with it. A card passes its
// own (`card_edition`, sent only while the library holds another edition of the album).
function albumTitleEdition(album, shown = albumShownEdition(album)) {
  const edition = String(shown || '').trim();
  const title = String(album?.display_title || album?.display_name || album?.name || '').replace(/[)\]}\s]+$/, '').toLowerCase();
  const named = title.endsWith(edition.toLowerCase()) && !/[\p{L}\p{N}]$/u.test(title.slice(0, title.length - edition.length));
  return named ? '' : edition;
}

function buildGalleryCardHtml(config = {}) {
  const displayMode = ['list', 'cards', 'covers'].includes(config.displayMode) ? config.displayMode : 'cards';
  const releaseYear = displayMode === 'covers' ? String(config.year ?? '').trim() : '';
  const openAttributes = `data-open-tracklist="1" data-album-key="${escapeHtml(config.albumKey || '')}" data-album-version-key="${escapeHtml(config.albumVersionKey || '')}" data-album="${escapeHtml(config.albumFallback || '')}"`;
  const sourceCategories = normalizeLibrarySourceCategories(config.sourceCategories);
  const sourceColors = { main: 'var(--gallery-artbox-hover-frame, #fff)', hoard: 'var(--library-source-hoard)', new_arrivals: 'var(--library-source-arrivals)' };
  const sourceGradient = sourceCategories.length
    ? `conic-gradient(${sourceCategories.map((category, index) => `${sourceColors[category]} ${index * 100 / sourceCategories.length}% ${(index + 1) * 100 / sourceCategories.length}%`).join(', ')})`
    : 'none';
  // The artbox trigger is the card's only Tab stop; these hover controls repeat its open action. Owner (round 12):
  // they are the shared SmallAlert. On a phone each is its glyph alone over the cover (D2 rows 38/39): the source at
  // the top-left, the warning's triangle at the bottom-right. The warning is that glyph on the web too; its end
  // anchors it, so under a pointer its name opens toward the start.
  const badgePresentation = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() ? 'glyph' : '';
  const sourceAction = (category, label, glyphHtml) => buildSmallAlertHtml({
    severity: category === 'duplicate' ? 'warning' : 'info',
    tone: category,
    message: label,
    iconHtml: glyphHtml,
    className: `gallery-source-action gallery-source-action--${category}`,
    interactive: true,
    presentation: category === 'duplicate' ? 'glyph' : badgePresentation,
    hoverOpens: category === 'duplicate' ? 'start' : '',
    attributes: {
      'aria-label': label,
      tabindex: '-1',
      'data-open-tracklist': '1',
      'data-album-key': config.albumKey || '',
      'data-album-version-key': config.albumVersionKey || '',
      'data-album': config.albumFallback || '',
    },
  });
  const sourceActions = [
    sourceCategories.includes('hoard') ? sourceAction('hoard', 'Hoard', buildLibrarySourceGlyphHtml('hoard')) : '',
    sourceCategories.includes('new_arrivals') ? sourceAction('new_arrivals', 'New Arrivals', buildLibrarySourceGlyphHtml('new_arrivals')) : '',
  ].join('');
  const duplicateAction = config.hasDuplicateFiles
    ? sourceAction('duplicate', 'Duplicate files', '<svg viewBox="0 0 48 48" aria-hidden="true" focusable="false"><path d="M24 6 45 42H3Z"/><path d="M24 18v11m0 6v1"/></svg>')
    : '';
  // An Album Top's album carries its place in the top.
  const position = Number(config.position) || 0;
  const positionHtml = position ? `<span class="album-position${config.positionShaded === false ? ' album-position--outlined' : ''}">${position}</span>` : '';
  const onCover = config.positionOnCover === true && displayMode !== 'covers';
  const surfaceOpen = config.identity && config.identity === getSurfaceFramedAlbumCardKey();
  return `
    <section class="album-card" data-library-sources="${sourceCategories.join(' ')}" style="--library-source-gradient:${sourceGradient}${position ? `;--album-position-digits:${String(position).length}` : ''}"${position ? ` data-album-position="${onCover ? 'cover' : ''}"` : ''} data-gallery-display="${displayMode}"${releaseYear ? ` data-gallery-release-year="${escapeHtml(releaseYear)}"` : ''} data-gallery-card-key="${escapeHtml(config.identity || '')}" data-gallery-card-render-key="${escapeHtml(config.renderKey || '')}"${surfaceOpen ? ' data-album-surface-open' : ''}>
      <button class="album-card__artbox-trigger album-open-trigger cover" type="button" ${openAttributes} aria-label="${escapeHtml(config.openLabel || `Open ${config.title || 'album'} tracklist`)}">
        ${String(config.artboxHtml || '')}${onCover ? positionHtml : ''}
      </button>
      ${duplicateAction ? `<div class="gallery-card__source-overlay" data-badges-fixed>${duplicateAction}</div>` : ''}
      ${sourceActions ? `<div class="gallery-card__source-actions gallery-card__source-actions--artwork" data-badges-fixed>${sourceActions}</div>` : ''}
      ${releaseYear ? `<span class="gallery-card__hover-year" aria-hidden="true">${escapeHtml(releaseYear)}</span>` : ''}
      ${displayMode === 'covers'
        ? `${positionHtml}<span class="gallery-card__focus-title">${escapeHtml(config.title || '')}</span>`
        : buildGalleryCardInfoHtml({ ...config, openAttributes, positionHtml: onCover ? '' : positionHtml })}
    </section>
  `;
}

// A small card that is picked, not opened: the section editor's albums. One button; `attributes` is its owner's own,
// already escaped. `artist` is given only where the card's list holds more than one artist's albums.
function buildGalleryPickCardHtml(config = {}) {
  return `<button class="gallery-pick-card" type="button" ${config.attributes || ''}>${config.artboxHtml || ''}<span class="gallery-pick-card__title" data-hover-label>${
    escapeHtml(config.title || '')}</span><span class="gallery-pick-card__meta">${escapeHtml(config.year || '')}${
    config.artist ? `<span class="gallery-pick-card__artist">${escapeHtml(config.artist)}</span>` : ''}</span></button>`;
}

let galleryCardMetadataMotion = null;
// A cards-mode title cut at its two lines breaks inside words so both lines fill (D2 U2); a title that fits keeps
// whole words. Measured with word wrapping for the dirty titles only: all writes, then all reads, then all writes.
const CLAMPED_TITLE_SELECTOR = '.album-card[data-gallery-display="cards"] .album-title-button';
function syncClampedTitles(titles) {
  if (!titles.length) return;
  titles.forEach((title) => title.classList.remove('gallery-card__title--clamped'));
  // A title whose edition stands below it (fitGalleryCardEditions) is cut inside its name, not at the button.
  const clamped = titles.map((title) => {
    const box = title.dataset?.galleryEditionLine === 'below' ? title.querySelector('.gallery-card__title-name') : title;
    return box.scrollHeight > box.clientHeight + 1;
  });
  titles.forEach((title, index) => title.classList.toggle('gallery-card__title--clamped', clamped[index]));
}
// A card's edition follows its title within the title's two lines. Where it would fall on a third line, and be cut
// off, the title keeps its two lines and the edition takes that third line (the card's stylesheet draws it). Decided
// as the cards are rendered, before the gallery measures its rows, and again only for a title whose width changed:
// every width is read, then every placement, then every mark is written.
const GALLERY_CARD_EDITION_TITLE_SELECTOR = '.album-card[data-gallery-display="cards"] .gallery-card-info--edition .album-title-button';
function fitGalleryCardEditions(root) {
  if (!root?.querySelectorAll) return;
  const stale = Array.from(root.querySelectorAll(GALLERY_CARD_EDITION_TITLE_SELECTOR))
    .map((title) => ({ title, width: title.clientWidth }))
    .filter(({ title, width }) => width && title.dataset.galleryEditionWidth !== String(width));
  if (!stale.length) return;
  stale.forEach(({ title }) => title.removeAttribute('data-gallery-edition-line'));
  const lines = stale.map(({ title }) => {
    const edition = title.querySelector('.gallery-card__edition');
    return edition && edition.getBoundingClientRect().top >= title.getBoundingClientRect().bottom - 1 ? 'below' : 'after';
  });
  stale.forEach(({ title, width }, index) => {
    title.dataset.galleryEditionLine = lines[index];
    title.dataset.galleryEditionWidth = String(width);
  });
}

// A card's genres, decided for a whole row of cards before the gallery measures it. Where the first genre with the
// number of the others fits beside the tracks and the length on every card of the row, it stands there. Where one card
// cannot hold it, every card of the row shows its genres on a line of their own below: as many whole pills as fit, the
// last with the number of the rest. That line is the only height genres add; a card shorter than its row (another has
// a longer title) fills the height it has left with further lines. A name wider than its card ends in "…".
// A phone's cards follow the same rule with one line of pills, on the length's line or below it, so the genres of a row
// stand at one level. A phone's list row keeps its height: the pills that fit the line it has, or none.
// A row is fitted again when its width, its cards or their contents change: every stale row is put back to its first
// form, everything is read in one layout, then everything is written.
const GALLERY_CARD_GENRE_LIST_SELECTOR = '.gallery-card__genre > [data-metadata-pill-fit="count"]';
const galleryCardGenreFits = new WeakMap();
// The width of each genre's pill and of each number, for the font they were measured in: a scroll measures new names only.
let galleryGenrePillSizes = { font: '', height: 0, gap: 0, names: new Map(), counts: new Map() };

// Empty when no list draws a pill to read the font from: the sizes are then measured again.
function galleryGenrePillFont(lists) {
  const pill = lists.map(({ list }) => list.querySelector('.ui-metadata-pill')).find(Boolean);
  if (!pill) return '';
  const style = getComputedStyle(pill);
  return [style.fontSize, style.fontWeight, style.fontFamily, style.letterSpacing, style.padding, window.devicePixelRatio].join('|');
}

// A gallery drawn through a transform (a pinch, the side bar's fold) shows its cards smaller or larger than their
// layout: how much, 1 outside it. A layout width is whole pixels, so a difference below a pixel or two is none.
function galleryCardDrawnScale(card) {
  const scale = card.getBoundingClientRect().width / card.offsetWidth;
  return Math.abs(scale - 1) < 0.015 ? 1 : scale;
}

// Draws the pills not measured yet beside a list, out of sight; the caller reads them with everything else.
function probeGalleryGenrePills(list, lists) {
  const sizes = galleryGenrePillSizes;
  const names = new Set(), counts = new Set();
  lists.forEach(({ values }) => values.forEach((name, index) => {
    if (!sizes.names.has(name)) names.add(name);
    const rest = values.length - index - 1;
    if (rest && !sizes.counts.has(rest)) counts.add(rest);
  }));
  if (!names.size && !counts.size && sizes.height) return () => {};
  const probe = document.createElement('div');
  probe.className = 'ui-metadata-pill-list';
  probe.setAttribute('aria-hidden', 'true');
  probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content;max-width:none';
  probe.innerHTML = [...[...names].map((name) => metadataPillHtml(name, 'gold', 'compact')),
    ...[...counts].map((rest) => metadataPillHtml('x', 'gold', 'compact', { rest }))].join('');
  list.parentElement.append(probe);
  return () => {
    const scale = galleryCardDrawnScale(list.closest('.album-card'));
    const pills = Array.from(probe.children);
    [...names].forEach((name, index) => sizes.names.set(name, pills[index].getBoundingClientRect().width / scale));
    [...counts].forEach((rest, index) => {
      const [name, count] = pills[names.size + index].children;
      sizes.counts.set(rest, (count.getBoundingClientRect().right - name.getBoundingClientRect().right) / scale);
    });
    sizes.height = pills[0].getBoundingClientRect().height / scale;
    sizes.gap = parseFloat(getComputedStyle(probe).columnGap) || 0;
    return probe;
  };
}

// How many leading genres, the last with the number of the rest, stand whole on so many lines of this width. Only a
// name wider than the line itself may be shortened, and only on a genre line of its own. 0: not even the first one.
function countGalleryGenrePills(values, width, lines, shortens) {
  const { names, counts, gap } = galleryGenrePillSizes;
  const room = width - 0.1;
  let line = 1, used = 0, shown = 0;
  for (let index = 0; index < values.length; index += 1) {
    const name = names.get(values[index]);
    if (name > room && !shortens) break;
    const rest = values.length - index - 1;
    const counted = name + (rest ? counts.get(rest) : 0);
    const place = (pill) => (used && used + gap + pill > room ? { line: line + 1, used: pill } : { line, used: used ? used + gap + pill : pill });
    if (place(Math.min(counted, room)).line <= lines && (counted <= room || name > room)) shown = index + 1;
    ({ line, used } = place(Math.min(name, room)));
    if (line > lines) break;
  }
  return shown;
}

function galleryCardGenrePillsHtml(values, shown, { width, shortens, reveal }) {
  const { names } = galleryGenrePillSizes;
  // No line holds the first name with its number: the name alone, which still lists the others.
  const alone = !shown;
  return values.slice(0, shown || 1).map((name, index) => {
    const last = index === (shown || 1) - 1;
    const rest = last && !alone ? values.length - shown : 0;
    const shortened = shortens && names.get(name) > width;
    return metadataPillHtml(name, 'gold', 'compact', {
      rest, shortened, named: true, total: values.length, opens: reveal && last && (rest > 0 || shortened || (alone && values.length > 1)),
    });
  }).join('');
}

// The width a card's tracks line leaves its genres. A phone list row draws them at the right of the track count's own
// column, so there the count's text takes its part first.
function galleryGenreLineWidth({ card, list, chips }, phone) {
  const { right, width } = list.getBoundingClientRect();
  const tracks = phone && card.dataset.galleryDisplay === 'list' && chips.querySelector('.track-count');
  if (!tracks) return width;
  const text = document.createRange();
  text.selectNodeContents(tracks);
  return Math.max(0, Math.min(width, right - text.getBoundingClientRect().right - 6));
}

function fitGalleryCardGenres(root) {
  if (!root?.querySelectorAll) return;
  const phone = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const rowOf = (list) => list.closest('.album-row') || list.closest('.album-card')?.parentElement;
  const text = (node, selector) => node.querySelector(selector)?.textContent || '';
  const stale = [...new Set(Array.from(root.querySelectorAll(GALLERY_CARD_GENRE_LIST_SELECTOR), rowOf))].filter(Boolean).map((row) => {
    const cards = Array.from(row.querySelectorAll('.album-card'), (card) => {
      const list = card.querySelector(GALLERY_CARD_GENRE_LIST_SELECTOR);
      return { card, list, chips: card.querySelector('.chip-row') };
    }).filter(({ chips }) => chips);
    const width = cards[0]?.card.clientWidth;
    const fit = JSON.stringify([width, phone, window.devicePixelRatio, cards.map(({ card, list, chips }) => [
      text(card, '.album-title'), text(chips, '.track-count'), text(chips, '.album-length'),
      list?.dataset.metadataPillValues, chips.parentElement.childElementCount])]);
    return { cards, width, fit };
  }).filter(({ cards, width, fit }) => width && cards.some(({ card, list }) => (
    galleryCardGenreFits.get(card) !== fit || (list && !list.dataset.metadataPillShown))));
  const lists = stale.flatMap(({ cards }) => cards.filter(({ list }) => list));
  if (!lists.length) return;
  lists.forEach((entry) => { entry.values = JSON.parse(entry.list.dataset.metadataPillValues); });
  const font = galleryGenrePillFont(lists);
  if (!font || galleryGenrePillSizes.font !== font) galleryGenrePillSizes = { font, height: 0, gap: 0, names: new Map(), counts: new Map() };

  lists.forEach(({ list, chips }) => {
    if (list.dataset.metadataPillOpen) closeMetadataPillPopover(list);
    chips.removeAttribute('data-gallery-genre-line');
    // A phone list row's genre box is as wide as its pills: one wider than any line shows the room there is.
    if (phone) list.innerHTML = '<span style="flex:none;width:100vw"></span>';
  });
  const probe = probeGalleryGenrePills(lists[0].list, lists)();
  const { names, height, gap } = galleryGenrePillSizes;
  const lineGap = parseFloat(getComputedStyle(lists[0].chips).getPropertyValue('--gallery-genre-line-gap')) || 0;
  stale.forEach((row) => {
    row.cards.forEach((entry) => {
      const scale = galleryCardDrawnScale(entry.card);
      const chips = entry.chips.getBoundingClientRect();
      entry.lineWidth = entry.list ? galleryGenreLineWidth(entry, phone) / scale : 0;
      // A phone card's title is as wide as its lines; its tracks line has no box of its own.
      entry.cardWidth = (phone ? entry.card.querySelector('.album-title').getBoundingClientRect() : chips).width / scale;
      entry.bottom = (chips.bottom - entry.card.getBoundingClientRect().top) / scale;
    });
    row.own = !(phone && row.cards[0].card.dataset.galleryDisplay === 'list') && row.cards.some(({ list, values, lineWidth }) => (
      list && !countGalleryGenrePills(values, lineWidth, 1, false)));
    row.bottom = Math.max(...row.cards.map(({ list, bottom }) => bottom + (row.own && list ? lineGap + height : 0)));
  });

  probe?.remove();
  stale.forEach(({ cards, own, bottom, fit }) => cards.forEach((entry) => {
    const { card, list, values, chips, lineWidth, cardWidth } = entry;
    galleryCardGenreFits.set(card, fit);
    if (!list) return;
    const reveal = list.hasAttribute('data-metadata-pill-reveal');
    const width = own ? cardWidth : lineWidth;
    const lines = own && !phone ? 1 + Math.max(0, Math.floor((bottom - entry.bottom - lineGap - height + 0.5) / (height + gap))) : 1;
    const shown = own || phone ? countGalleryGenrePills(values, width, lines, own) : 1;
    if (own) chips.setAttribute('data-gallery-genre-line', '');
    // A phone list row's line too narrow for the first name shows no genre.
    list.innerHTML = !shown && phone && !own && names.get(values[0]) > width + 0.5 ? '' : galleryCardGenrePillsHtml(values, shown, { width, shortens: own, reveal });
    list.dataset.metadataPillShown = String(list.children.length);
    bindMetadataPillListReveal(list, list.querySelector('[data-metadata-pill-counted]'));
  }));
}

function syncGalleryCardMetadataMotion(root) {
  const mobile = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  if (!mobile) { galleryCardMetadataMotion?.dispose(); galleryCardMetadataMotion = null; return; }
  if (!root?.querySelectorAll || typeof ResizeObserver !== 'function') return;
  if (!galleryCardMetadataMotion) {
    // rows maps each metadata row to its text; texts maps the text back. A frame
    // refreshes only the rows whose row or text resized (removal resizes to zero).
    const rows = new Map(), texts = new Map(), dirty = new Set();
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let frame = 0, disposed = false;
    const refresh = () => {
      frame = 0;
      for (const row of dirty) {
        const text = rows.get(row);
        if (!text) continue;
        if (!row.isConnected) { observer.unobserve(row); observer.unobserve(text); rows.delete(row); texts.delete(text); continue; }
        const motion = !reduced.matches ? resolveRunningLineMotion({ clientWidth: row.clientWidth, scrollWidth: text.scrollWidth }) : { overflowing: false, distance: 0, durationMs: 0 };
        row.classList.toggle('is-card-text-overflowing', motion.overflowing);
        applyRunningLineMotion(row, motion);
      }
      syncClampedTitles([...dirty].filter((row) => row.isConnected && row.matches(CLAMPED_TITLE_SELECTOR)));
      dirty.clear();
    };
    const schedule = () => { if (!disposed && !frame) frame = requestAnimationFrame(refresh); };
    const scheduleAll = () => { rows.forEach((_text, row) => dirty.add(row)); schedule(); };
    const observer = new ResizeObserver((entries) => {
      for (const { target } of entries) dirty.add(texts.get(target) || target);
      schedule();
    });
    reduced.addEventListener('change', scheduleAll);
    document.fonts?.ready.then(scheduleAll);
    galleryCardMetadataMotion = {
      update(root) {
        root.querySelectorAll('.album-card [data-gallery-metadata-text]').forEach(text => {
          const row = text.parentElement, previous = rows.get(row);
          if (previous === text) return;
          if (previous) { observer.unobserve(previous); texts.delete(previous); }
          rows.set(row, text); texts.set(text, row); dirty.add(row);
          observer.observe(row); observer.observe(text);
        });
        schedule();
      },
      dispose() {
        disposed = true;
        if (frame) cancelAnimationFrame(frame);
        observer.disconnect(); reduced.removeEventListener('change', scheduleAll);
        for (const row of rows.keys()) row.classList.remove('is-card-text-overflowing');
        rows.clear(); texts.clear(); dirty.clear();
      },
    };
  }
  galleryCardMetadataMotion.update(root);
}
