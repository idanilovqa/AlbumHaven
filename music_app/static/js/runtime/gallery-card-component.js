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
  const surfaceOpen = config.identity && config.identity === getSurfaceFramedAlbumCardKey();
  return `
    <section class="album-card" data-library-sources="${sourceCategories.join(' ')}" style="--library-source-gradient:${sourceGradient}" data-gallery-display="${displayMode}"${releaseYear ? ` data-gallery-release-year="${escapeHtml(releaseYear)}"` : ''} data-gallery-card-key="${escapeHtml(config.identity || '')}" data-gallery-card-render-key="${escapeHtml(config.renderKey || '')}"${surfaceOpen ? ' data-album-surface-open' : ''}>
      <button class="album-card__artbox-trigger album-open-trigger cover" type="button" ${openAttributes} aria-label="${escapeHtml(config.openLabel || `Open ${config.title || 'album'} tracklist`)}">
        ${String(config.artboxHtml || '')}
      </button>
      ${duplicateAction ? `<div class="gallery-card__source-overlay" data-badges-fixed>${duplicateAction}</div>` : ''}
      ${sourceActions ? `<div class="gallery-card__source-actions gallery-card__source-actions--artwork" data-badges-fixed>${sourceActions}</div>` : ''}
      ${releaseYear ? `<span class="gallery-card__hover-year" aria-hidden="true">${escapeHtml(releaseYear)}</span>` : ''}
      ${displayMode === 'covers'
        ? `<span class="gallery-card__focus-title">${escapeHtml(config.title || '')}</span>`
        : buildGalleryCardInfoHtml({ ...config, openAttributes })}
    </section>
  `;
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
