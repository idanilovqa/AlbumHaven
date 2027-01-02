function galleryMainPlural(count, singular) {
  const value = Math.max(0, Number(count || 0));
  return `${value} ${singular}${value === 1 ? '' : 's'}`;
}

function buildGallerySwitchHtml(config = {}) {
  return ButtonComponent.renderSwitch(config);
}

function buildGalleryInfoGlyphHtml() {
  return ButtonComponent.renderIconSvg('info', { className: 'gallery-info-button__glyph ui-icon--info' });
}

// MusicBrainz stores ISO 3166-1 codes; show the full English country name.
const galleryCountryNames = typeof Intl !== 'undefined' && typeof Intl.DisplayNames === 'function'
  ? new Intl.DisplayNames(['en'], { type: 'region' })
  : null;

function galleryCountryName(country) {
  const value = String(country || '').trim();
  if (!/^[A-Za-z]{2}$/.test(value) || !galleryCountryNames) return value;
  try { return galleryCountryNames.of(value.toUpperCase()) || value; } catch { return value; }
}

// The first item is the highest-voted genre; the server projection is ranked.
// An artist matched under another name shows its MusicBrainz name. Display only: the
// tag changes only through an approved tag edit.
function galleryArtistDisplayName(artist, artistMusicBrainz = null) {
  const credited = String(artistMusicBrainz?.credited_as || '').trim();
  const canonical = String(artistMusicBrainz?.canonical_name || '').trim();
  return credited && canonical ? canonical : String(artist || '');
}

// The romanized form of an original-script artist name (approved J3); see render-markup-helpers.
function galleryRomanizedArtistName(name) {
  return typeof romanizedArtistName === 'function' ? romanizedArtistName(name) : '';
}

// Whether Settings shows a Latin form from this language (D2 row 21); see render-markup-helpers.
function galleryLatinFormShown(language) {
  return typeof latinFormShown === 'function' ? latinFormShown(language) : true;
}

// The page's Gallery Bar is the server template (partials/gallery-bar.html), which has no
// romanized slot; it gets one right after the name the first time it is needed.
function galleryContextRomanizedElement(bar) {
  const existing = bar?.querySelector?.('[data-gallery-context-romanized]');
  if (existing) return existing;
  const name = bar?.querySelector?.('[data-gallery-context-name]');
  if (typeof name?.insertAdjacentHTML !== 'function') return null;
  name.insertAdjacentHTML('afterend', '<span class="gallery-artist-romanized" data-gallery-context-romanized hidden></span>');
  return bar.querySelector('[data-gallery-context-romanized]');
}

function galleryRomanizedArtistLabel(name) {
  return typeof romanizedArtistLabel === 'function' ? romanizedArtistLabel(name) : '';
}

// The name and its dimmed text ("Twin Name" "(Poland)"; "星門" "(Seimon)"); see render-markup-helpers.
function galleryArtistDisplayParts(name) {
  return typeof artistDisplayParts === 'function'
    ? artistDisplayParts(name)
    : { name: String(name ?? ''), qualifier: '', secondary: galleryRomanizedArtistLabel(name) };
}

function galleryArtistCountryPillHtml(artistMusicBrainz) {
  const country = galleryCountryName(artistMusicBrainz?.country);
  return country ? `<span class="ui-metadata-pill ui-metadata-pill--country">${escapeHtml(country)}</span>` : '';
}

// Every genre label reads in lower case, however its source spells the genre: MusicBrainz in lower case, Discogs with
// capitals. For labels only: a tag's value keeps its own spelling.
function genreLabelNames(genres) {
  return (Array.isArray(genres) ? genres : []).map((genre) => String(genre ?? '').trim().toLowerCase()).filter(Boolean);
}

// No genre shows no pill: the server's "Genre unavailable" placeholder for a matched
// artist without genres is not a genre.
function galleryArtistGenrePillsHtml(artistMusicBrainz) {
  return genreLabelNames(artistMusicBrainz?.genres)
    .filter((genre) => genre !== 'genre unavailable')
    .map((genre) => `<span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">${escapeHtml(genre)}</span>`);
}

// Metadata pill list (cards, Album Details): pills on one line, compact on a card and the size of a header label
// (size: 'label') in Album Details. Album Details shows every one where its line holds them all; else as many whole
// ones as fit, then a "…" pill that opens the rest in a popover anchored to that pill, so nothing around it moves or
// grows. A card (countRest) shows whole pills with no "…", the last one with the number of the others, "folk metal +5"
// (fitGalleryCardGenres). With "reveal" that pill lists every genre on hover, focus or a press; without it (a phone)
// the pill is text and a tap opens the album.
// The most pills a list draws to be measured: no line holds more.
const METADATA_PILL_LIST_MAX = 20;
const metadataPillSize = (size) => (size === 'label' ? 'label' : 'compact');
// rest: the number of the names after this one, "+5"; opens: the pill lists all "total" names; shortened: a name wider
// than its line ends in "…" before its number; named: the name has a box of its own, so a card made narrower before its
// next fit (a pinch) shortens it and never cuts it.
function metadataPillHtml(value, tone, size, { rest = 0, opens = false, total = rest + 1, shortened = false, named = shortened } = {}) {
  const name = escapeHtml(value);
  const count = rest ? ` <span class="ui-metadata-pill__count">+${rest}</span>` : '';
  const label = count || named ? `<span class="ui-metadata-pill__name">${name}</span>${count}` : name;
  const classes = `ui-metadata-pill ui-metadata-pill--${metadataPillSize(size)} ui-metadata-pill--${escapeHtml(tone)} ui-metadata-pill--genre${shortened ? ' ui-metadata-pill--shortened' : ''}`;
  return opens
    ? `<button type="button" data-metadata-pill-counted aria-expanded="false" aria-label="${name}${rest ? ` +${rest}` : ''}, show all ${total} genre${total === 1 ? '' : 's'}" class="${classes}">${label}</button>`
    : `<span class="${classes}">${label}</span>`;
}

function buildMetadataPillListHtml(values, { className = '', countRest = false, reveal = false, size = 'compact' } = {}) {
  const names = genreLabelNames(values);
  if (!names.length) return '';
  const tone = 'gold';
  const listClass = `ui-metadata-pill-list${className ? ` ${escapeHtml(className)}` : ''}`;
  if (countRest) {
    const rest = names.length - 1;
    const opens = reveal && rest > 0;
    return `<div class="${listClass}" data-metadata-pill-list data-metadata-pill-tone="${tone}" data-metadata-pill-fit="count"${reveal ? ' data-metadata-pill-reveal' : ''} data-metadata-pill-values="${escapeHtml(JSON.stringify(names))}">${metadataPillHtml(names[0], tone, 'compact', { rest, opens })}</div>`;
  }
  // Every list has its "…", drawn until the fit has measured it: it stays for values the line leaves out, or for a first
  // name it ellipsizes.
  const more = `<button type="button" class="ui-metadata-pill ui-metadata-pill--${metadataPillSize(size)} ui-metadata-pill--${tone} ui-metadata-pill--more" data-metadata-pill-more aria-expanded="false" aria-label="Show all ${names.length} genre${names.length === 1 ? '' : 's'}">…</button>`;
  return `<div class="${listClass}" data-metadata-pill-list data-metadata-pill-tone="${tone}" data-metadata-pill-size="${metadataPillSize(size)}" data-metadata-pill-values="${escapeHtml(JSON.stringify(names))}">${names.slice(0, METADATA_PILL_LIST_MAX).map((name) => metadataPillHtml(name, tone, size)).join('')}${more}</div>`;
}

// The narrowest ellipsized pill worth drawing: below it a line drops its pills.
const METADATA_PILL_MIN_WIDTH = 28;
// Fits each newly rendered list; from then on its line's own size fits it again (watchMetadataPillLine).
function fitMetadataPillLists(root) {
  if (!root?.querySelectorAll) return;
  if (typeof fitGalleryCardGenres === 'function') fitGalleryCardGenres(root);
  const lists = Array.from(root.querySelectorAll('[data-metadata-pill-list]:not([data-metadata-pill-fit])'));
  fitMetadataPillLines(lists.filter((list) => list.dataset.metadataPillShown === undefined));
  lists.forEach(watchMetadataPillLine);
}

// Shows every pill of a list where its line holds them all, else the largest run of whole pills that fits with its
// "…"; a lone first pill ellipsizes. A list fitted before draws all its pills again first; then every width is read
// before any pill is hidden, so all lists cost one layout. A list whose rest is open stays as it is until it closes.
const metadataPillRefitOnClose = new WeakSet();
function fitMetadataPillLines(lists) {
  const due = lists.filter((list) => {
    if (!list.dataset.metadataPillOpen) return true;
    metadataPillRefitOnClose.add(list);
    return false;
  });
  due.forEach((list) => {
    if (list.dataset.metadataPillShown === undefined) return;
    delete list.dataset.metadataPillShown;
    delete list.dataset.metadataPillTruncated;
    Array.from(list.children).forEach((pill) => { pill.hidden = false; });
  });
  const plans = due.map((list) => {
    metadataPillLineParts(list).forEach((part) => metadataPillLineWidths.set(part, part.clientWidth));
    // Fractional widths: a list sized to its own pills must still fit them all.
    // A list not laid out yet is fitted later; one laid out in a line with no room left drops everything.
    const width = list.getBoundingClientRect().width;
    if (!width && !list.getClientRects().length) return null;
    const drawn = Array.from(list.children);
    const more = drawn.pop();
    return {
      list, pills: drawn, more, width, gap: parseFloat(getComputedStyle(list).columnGap) || 0,
      total: JSON.parse(list.dataset.metadataPillValues).length,
      moreWidth: more.getBoundingClientRect().width,
      widths: drawn.map((pill) => pill.getBoundingClientRect().width),
    };
  }).filter(Boolean);
  plans.forEach(({ list, pills, more, total, gap, moreWidth, widths, width }) => {
    // Where each pill ends, were all of them drawn.
    let end = -gap;
    const ends = widths.map((pillWidth) => { end += gap + pillWidth; return end; });
    const all = total === pills.length && end <= width + 0.5;
    let shown = all ? total : ends.filter((pillEnd) => pillEnd + gap + moreWidth <= width + 0.5).length;
    // A lone first pill wider than the line beside its "…" is ellipsized; "…" then lists its full name too. A line
    // too narrow for a readable piece of it drops the pills (only "…" stays, when it fits): the list never draws
    // past its line.
    const truncated = shown === 0 && width - gap - moreWidth >= METADATA_PILL_MIN_WIDTH;
    if (truncated) shown = 1;
    pills.forEach((pill, index) => { pill.hidden = index >= shown; });
    more.hidden = all || (shown === 0 && moreWidth > width + 0.5);
    if (truncated) list.dataset.metadataPillTruncated = '';
    list.dataset.metadataPillShown = String(shown);
    bindMetadataPillListReveal(list, more);
  });
}

// What decides a list's room: the header it stands in and that header's buttons, or on a phone what holds the genre
// block. Never the list's own box, nor one as wide as its content: those follow the fit.
function metadataPillLineParts(list) {
  const header = list.closest('.album-details-header');
  if (header) return [header, header.querySelector('.album-details-header__actions')].filter(Boolean);
  return [list.closest('[data-album-details-genres]')?.parentElement || list.parentElement].filter(Boolean);
}

// Fits a list again when its line becomes wider or narrower: one observer for all, each part knowing its one list and
// the width it was last fitted for. It runs between layout and paint, so no frame shows the old fit.
let metadataPillLineObserver = null;
const metadataPillLineWidths = new WeakMap();
const metadataPillLineLists = new WeakMap();
function watchMetadataPillLine(list) {
  if (typeof ResizeObserver !== 'function') return;
  metadataPillLineObserver ??= new ResizeObserver((entries) => {
    const lists = new Set();
    entries.forEach(({ target }) => {
      const width = target.clientWidth;
      if (!width || metadataPillLineWidths.get(target) === width) return;
      metadataPillLineWidths.set(target, width);
      lists.add(metadataPillLineLists.get(target));
    });
    if (lists.size) fitMetadataPillLines([...lists]);
  });
  metadataPillLineParts(list).forEach((part) => {
    if (!metadataPillLineLists.has(part)) metadataPillLineObserver.observe(part);
    metadataPillLineLists.set(part, list);
  });
}

// The open list's own dismissal, on the window while it is open so it comes before every page and dialog handler:
// a press outside the list closes it at once and still acts where it landed; Escape closes it and nothing else, so
// the dialog under it stays open for the next Escape.
let metadataPillDismissal = null;
const METADATA_PILL_OPENER = '[data-metadata-pill-more], [data-metadata-pill-counted]';
function closeMetadataPillPopover(list) {
  const popover = list?.querySelector?.(':scope > .ui-metadata-pill-popover');
  if (!popover) return;
  popover.remove();
  delete list.dataset.metadataPillOpen;
  delete list.dataset.metadataPillSide;
  Array.from(list.children).find((child) => child.matches(METADATA_PILL_OPENER))?.setAttribute('aria-expanded', 'false');
  if (metadataPillDismissal?.list === list) {
    window.removeEventListener('pointerdown', metadataPillDismissal.press, true);
    window.removeEventListener('keydown', metadataPillDismissal.key, true);
    metadataPillDismissal = null;
  }
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(popover);
  if (metadataPillRefitOnClose.delete(list)) fitMetadataPillLines([list]);
}

// The rest opens under its "…", inside whatever clips the list: its left edge at the pill's, or its right edge at
// the pill's where it would otherwise leave that box; never taller than the room below, scrolling when it holds more.
// A card's list is drawn in the top layer (placeMetadataPillLayer). Where the browser has no such layer it opens
// above its pill (button-component.css), since the pill is on the card's last line and the card clips: it is never
// wider than the card nor taller than the room above.
function fitMetadataPillPopover(list, popover, button) {
  if (popover.hasAttribute('popover')) { placeMetadataPillLayer(list, popover, button); return; }
  let clip = list.parentElement;
  while (clip && clip !== document.body && getComputedStyle(clip).overflowY === 'visible') clip = clip.parentElement;
  const edge = clip && clip !== document.body ? clip.getBoundingClientRect()
    : { left: 0, right: document.documentElement.clientWidth, bottom: window.innerHeight };
  const origin = (popover.offsetParent || list).getBoundingClientRect();
  const anchor = button.getBoundingClientRect();
  const above = list.dataset.metadataPillFit === 'count';
  if (above) {
    popover.style.maxWidth = `${Math.floor(edge.right - edge.left - 16)}px`;
    list.dataset.metadataPillSide = 'above';
  }
  const width = popover.getBoundingClientRect().width;
  const left = anchor.left + width <= edge.right - 8 ? anchor.left : Math.max(edge.left + 8, anchor.right - width);
  popover.style.left = `${left - origin.left}px`;
  const room = Math.floor(above ? origin.top - edge.top - 8 : edge.bottom - origin.bottom - 8);
  if (popover.getBoundingClientRect().height > room) popover.style.maxHeight = `${Math.max(room, 24)}px`;
}

// A card's list in the top layer: under its pill, so it covers none of its own card's details, its left edge at the
// pill's, or its right edge at the pill's where it would otherwise leave the window. Above the pill only where it does
// not fit below and has more room above. The room below ends at a visible player, which the list never covers, by the
// gallery's own reading of it. Never taller than its room, scrolling when it holds more.
function placeMetadataPillLayer(list, popover, button) {
  const anchor = button.getBoundingClientRect();
  popover.style.maxHeight = '';
  const { width, height } = popover.getBoundingClientRect();
  const left = anchor.left + width <= document.documentElement.clientWidth - 8 ? anchor.left : Math.max(8, anchor.right - width);
  const floor = typeof getGalleryArtistInfoViewportBottom === 'function' ? getGalleryArtistInfoViewportBottom() : window.innerHeight;
  const below = Math.floor(floor - anchor.bottom - 12);
  const above = Math.floor(anchor.top - 12);
  const side = height <= below || below >= above ? 'below' : 'above';
  const room = Math.max(side === 'below' ? below : above, 24);
  if (height > room) popover.style.maxHeight = `${room}px`;
  popover.style.left = `${left}px`;
  popover.style.top = `${side === 'below' ? anchor.bottom + 4 : anchor.top - 4 - Math.min(height, room)}px`;
  list.dataset.metadataPillSide = side;
}

// how: 'pinned' (a press on "…": stays until dismissed) or 'reveal' (hover or keyboard focus: also closes on leave).
// "…" opens the genres its line leaves out, a card's counted pill all of them.
function openMetadataPillPopover(button, how) {
  const list = button?.closest?.('[data-metadata-pill-list]');
  if (!list || list.querySelector(':scope > .ui-metadata-pill-popover')) return;
  const values = JSON.parse(list.dataset.metadataPillValues || '[]');
  const counted = button.hasAttribute('data-metadata-pill-counted');
  const shown = counted ? 0 : list.querySelectorAll(':scope > .ui-metadata-pill:not([data-metadata-pill-more]):not([hidden])').length
    - (list.hasAttribute('data-metadata-pill-truncated') ? 1 : 0);
  const popover = document.createElement('div');
  popover.className = 'ui-metadata-pill-popover';
  popover.setAttribute('role', 'group');
  popover.setAttribute('aria-label', counted ? 'All genres' : 'More genres');
  popover.innerHTML = values.slice(shown)
    .map((value) => metadataPillHtml(value, list.dataset.metadataPillTone || 'gold', list.dataset.metadataPillSize)).join('');
  list.append(popover);
  // A card clips what leaves it and the next row's cards cover what is below it: its list stays the list's child and
  // is drawn in the top layer, over both. Only the open list is there; a closed card holds nothing for it.
  if (counted && typeof popover.showPopover === 'function') {
    popover.setAttribute('popover', 'manual');
    popover.showPopover();
  }
  list.dataset.metadataPillOpen = how;
  button.setAttribute('aria-expanded', 'true');
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(popover, () => closeMetadataPillPopover(list), { anchor: button });
  const place = () => fitMetadataPillPopover(list, popover, button);
  if (typeof followTrigger === 'function') followTrigger(popover, button, place);
  else place();
  if (metadataPillDismissal) closeMetadataPillPopover(metadataPillDismissal.list);
  metadataPillDismissal = {
    list,
    press: (event) => { if (!list.contains(event.target)) closeMetadataPillPopover(list); },
    key: (event) => {
      if (event.key !== 'Escape') return;
      // A list that left the page with its dialog takes no key from what is on screen now.
      if (list.isConnected) { event.preventDefault(); event.stopImmediatePropagation(); }
      closeMetadataPillPopover(list);
    },
  };
  window.addEventListener('pointerdown', metadataPillDismissal.press, true);
  window.addEventListener('keydown', metadataPillDismissal.key, true);
}

// A press on "…" keeps open what hover or focus revealed; a press on a kept-open list closes it.
function toggleMetadataPillPopover(button) {
  const list = button?.closest?.('[data-metadata-pill-list]');
  if (!list) return;
  if (!list.dataset.metadataPillOpen) openMetadataPillPopover(button, 'pinned');
  else if (list.dataset.metadataPillOpen === 'pinned') closeMetadataPillPopover(list);
  else list.dataset.metadataPillOpen = 'pinned';
}

// Hover over "…" and keyboard focus on it reveal the rest; leaving the list (its "…", pills and open rest) with the
// pointer, or with the focus, closes what was only revealed, at once. Bound once per list and per opener, when it
// is fitted: a card that is fitted again keeps its list and draws new pills.
const metadataPillRevealBound = new WeakSet();
function bindMetadataPillListReveal(list, more) {
  if (!more || metadataPillRevealBound.has(more)) return;
  metadataPillRevealBound.add(more);
  more.addEventListener('mouseenter', () => openMetadataPillPopover(more, 'reveal'));
  more.addEventListener('focus', () => { if (more.matches(':focus-visible')) openMetadataPillPopover(more, 'reveal'); });
  if (metadataPillRevealBound.has(list)) return;
  metadataPillRevealBound.add(list);
  const closeRevealed = () => { if (list.dataset.metadataPillOpen === 'reveal') closeMetadataPillPopover(list); };
  list.addEventListener('mouseleave', closeRevealed);
  list.addEventListener('focusout', (event) => { if (!list.contains(event.relatedTarget)) closeRevealed(); });
}

function openMetadataPillList(root) {
  return root.querySelector?.('[data-metadata-pill-list] > .ui-metadata-pill-popover')?.parentElement || null;
}

// Replaces a header's markup. A list the user opened goes on in the new header while its genres are the same, with
// its focus and scroll; with other genres it closes. `write` puts the markup on the page.
function replaceHtmlKeepingOpenMetadataPillList(root, html, write) {
  const open = openMetadataPillList(root);
  const popover = open?.lastElementChild;
  const scrollTop = popover?.scrollTop;
  const focused = open?.contains(document.activeElement) ? document.activeElement : null;
  write(root, html);
  if (!open) return;
  const redrawn = root.querySelector('[data-metadata-pill-list]');
  if (redrawn?.dataset.metadataPillValues !== open.dataset.metadataPillValues) {
    closeMetadataPillPopover(open);
    return;
  }
  redrawn.replaceWith(open);
  popover.scrollTop = scrollTop;
  focused?.focus({ preventScroll: true });
}

// A header as written, in two pieces: before and after its genre list, which changes in place as it is fitted and
// opened. Its own state then never reads as an edit of the header, and checking reads the header once.
function htmlAroundMetadataPillList(root) {
  const html = root.innerHTML;
  const list = root.querySelector?.('[data-metadata-pill-list]');
  if (!list) return [html];
  const own = list.outerHTML;
  const at = html.indexOf(own);
  return [html.slice(0, at), html.slice(at + own.length)];
}

function isHtmlAroundMetadataPillList(root, [before, after]) {
  const html = root.innerHTML;
  const list = root.querySelector?.('[data-metadata-pill-list]');
  if (!list || after === undefined) return !list && after === undefined && html === before;
  return html.length === before.length + list.outerHTML.length + after.length
    && html.startsWith(before) && html.endsWith(after);
}

// The gallery bar wraps each pill for its header fit.
function buildGalleryArtistMetadataHtml(artistMusicBrainz = null) {
  const pill = galleryArtistCountryPillHtml(artistMusicBrainz);
  return pill ? `<span class="gallery-bar__artist-country">${pill}</span>` : '';
}

// The Artist info panel shows bare pills: the country, then at most three genres.
function buildGalleryArtistInfoMetadataHtml(artistMusicBrainz = null) {
  return galleryArtistCountryPillHtml(artistMusicBrainz)
    + galleryArtistGenrePillsHtml(artistMusicBrainz).slice(0, 3).join('');
}

// An artist header's second line, on web and phone alike: the count and only the highest-ranked genre (the country
// sits on the name's line). Cards and Album Details list more genres; the header never does.
function buildGalleryArtistSummaryHtml(albumCount, artistMusicBrainz = null) {
  const [topGenre = ''] = galleryArtistGenrePillsHtml(artistMusicBrainz);
  return `<span class="gallery-bar__summary-count">${escapeHtml(galleryMainPlural(albumCount, 'album'))}</span><span class="gallery-bar__artist-genres">${topGenre ? `<span class="gallery-bar__artist-genre">${topGenre}</span>` : ''}</span>`;
}

const GALLERY_ARTIST_MUSICBRAINZ_SELECTED_REFRESH_MS = 5000;
const GALLERY_ARTIST_MUSICBRAINZ_REFRESH_MS = 30000;
const GALLERY_ARTIST_MUSICBRAINZ_IDLE_REFRESH_MS = 300000;
// RFC 3229: with its held revision the poll asks for only the artists whose status changed (226).
const GALLERY_ARTIST_MUSICBRAINZ_STATUS_DELTA = 'artist-status-delta';
const galleryArtistMusicBrainzStatus = {
  byArtist: new Map(), rows: new Map(), pending: false, signature: '[]', revision: '', loadedAt: 0, promise: null,
};

function galleryArtistMusicBrainzStatusKey(artist) {
  return String(artist || '').normalize('NFKD').replace(/[̀-ͯ]/g, '')
    .replace(/\s+/g, ' ').trim().toLocaleLowerCase();
}

// Owner-only repair status from the stored review projection; the shared,
// cached Gallery payload never carries it.
function getGalleryArtistMusicBrainzStatus(group = {}) {
  if (group?.artist_musicbrainz_problem || group?.artist_musicbrainz_state) {
    return { problem: group.artist_musicbrainz_problem || null, state: group.artist_musicbrainz_state || '' };
  }
  return galleryArtistMusicBrainzStatus.byArtist.get(galleryArtistMusicBrainzStatusKey(group?.artist)) || { problem: null, state: '' };
}

// Every page of one status answer. The held revision lets the server answer an unchanged status with a
// bodiless 304 (null here), or a changed one with only the changed artists.
async function readGalleryArtistMusicBrainzStatusPages(revision) {
  const artists = [];
  let first = null;
  let cursor = '';
  do {
    const response = await fetch(
      `/api/musicbrainz/artists/status${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
      { headers: { Accept: 'application/json', ...(revision && !cursor ? { 'If-None-Match': revision, 'A-IM': GALLERY_ARTIST_MUSICBRAINZ_STATUS_DELTA } : {}) } },
    );
    if (!response.ok) return null;
    const payload = await response.json();
    if (!Array.isArray(payload?.artists)) return null;
    if (!first) first = { revision: response.headers?.get?.('ETag') || '', changes: response.status === 226 };
    artists.push(...payload.artists);
    cursor = typeof payload.next_cursor === 'string' ? payload.next_cursor : '';
  } while (cursor);
  return { ...first, artists };
}

function refreshGalleryArtistMusicBrainzStatus({ force = false } = {}) {
  if (state.status?.allowed_actions?.['catalogue.enrichment.request'] !== true) {
    galleryArtistMusicBrainzStatus.byArtist.clear();
    galleryArtistMusicBrainzStatus.rows.clear();
    galleryArtistMusicBrainzStatus.pending = false;
    galleryArtistMusicBrainzStatus.signature = '[]';
    galleryArtistMusicBrainzStatus.revision = '';
    return Promise.resolve(false);
  }
  if (galleryArtistMusicBrainzStatus.promise) return galleryArtistMusicBrainzStatus.promise;
  // Poll quickly only while a lookup is pending, fastest for the artist whose gallery is open; otherwise back off.
  const selectedPending = galleryArtistMusicBrainzStatus.pending
    && getGalleryArtistMusicBrainzStatus({ artist: state.view?.selected_artist }).state === 'pending';
  const interval = selectedPending ? GALLERY_ARTIST_MUSICBRAINZ_SELECTED_REFRESH_MS
    : galleryArtistMusicBrainzStatus.pending
      ? GALLERY_ARTIST_MUSICBRAINZ_REFRESH_MS
      : GALLERY_ARTIST_MUSICBRAINZ_IDLE_REFRESH_MS;
  if (!force && Date.now() - galleryArtistMusicBrainzStatus.loadedAt < interval) {
    return Promise.resolve(false);
  }
  galleryArtistMusicBrainzStatus.promise = readGalleryArtistMusicBrainzStatusPages(galleryArtistMusicBrainzStatus.revision)
    .then((answer) => {
      if (!answer) return false;
      galleryArtistMusicBrainzStatus.revision = answer.revision;
      // A change answer names only the artists whose status changed; any other answer is the whole list.
      const rows = answer.changes ? galleryArtistMusicBrainzStatus.rows : new Map();
      for (const row of answer.artists) {
        const rowKey = row?.local_artist_id ?? `name:${row?.gallery_artist || row?.local_artist_name || ''}`;
        rows.delete(rowKey);
        if ((row?.unresolved_reason && row.problem_occurrence_id != null) || row?.match_state === 'pending') {
          rows.set(rowKey, row);
        }
      }
      galleryArtistMusicBrainzStatus.rows = rows;
      const next = new Map();
      for (const row of rows.values()) {
        // Keyed by the canonical Gallery artist, so alias-combined groups match.
        const key = galleryArtistMusicBrainzStatusKey(row?.gallery_artist || row?.local_artist_name);
        if (!key || next.get(key)?.problem) continue;
        if (row.unresolved_reason && row.problem_occurrence_id != null) {
          next.set(key, { problem: { occurrence_id: String(row.problem_occurrence_id), label: row.unresolved_reason }, state: '' });
        } else if (row.match_state === 'pending') {
          next.set(key, { problem: null, state: 'pending' });
        }
      }
      const signature = JSON.stringify([...next]);
      if (signature === galleryArtistMusicBrainzStatus.signature) return false;
      const previous = galleryArtistMusicBrainzStatus.byArtist;
      const changed = galleryArtistMusicBrainzStatus.loadedAt > 0
        ? new Set([...previous.keys(), ...next.keys()].filter((key) => (
          JSON.stringify(previous.get(key) || null) !== JSON.stringify(next.get(key) || null)
        )))
        : new Set();
      galleryArtistMusicBrainzStatus.signature = signature;
      galleryArtistMusicBrainzStatus.byArtist = next;
      galleryArtistMusicBrainzStatus.pending = [...next.values()].some((value) => value.state === 'pending');
      if (typeof virtualGrid !== 'undefined') virtualGrid?.render?.(true);
      // A finished lookup, re-check or manual match changes the shared Gallery
      // projection (links, pills). Reload the view when it shows such an artist,
      // and only then: a library-wide sync changes many artists every poll.
      const shown = typeof getGalleryMainGroups === 'function' ? getGalleryMainGroups() : [];
      if (changed.size && typeof refreshCurrentViewAfterBackgroundCompletion === 'function'
          && shown.some((group) => changed.has(galleryArtistMusicBrainzStatusKey(group?.artist)))) {
        void refreshCurrentViewAfterBackgroundCompletion().catch(() => {});
      }
      return true;
    })
    .catch(() => false)
    .finally(() => {
      galleryArtistMusicBrainzStatus.loadedAt = Date.now();
      galleryArtistMusicBrainzStatus.promise = null;
    });
  return galleryArtistMusicBrainzStatus.promise;
}

function buildGalleryArtistStatusHtml(config = {}) {
  const problem = config.artistMusicBrainzProblem;
  if (problem?.occurrence_id && problem?.label) {
    return buildSmallAlertHtml({
      severity: 'warning',
      message: problem.label,
      interactive: true,
      attributes: {
        'data-open-musicbrainz-artist-problem': problem.occurrence_id,
        'aria-label': `Open ${problem.label} for ${config.artist || 'artist'}`,
      },
    });
  }
  if (String(config.artistMusicBrainzState || '').trim().toLowerCase() === 'pending') {
    return '<span class="artist-musicbrainz-pending" role="status" aria-label="Metadata pending">Metadata pending<span aria-hidden="true"><span data-pending-dot>.</span><span data-pending-dot>.</span><span data-pending-dot>.</span></span></span>';
  }
  return '';
}

const LIBRARY_SOURCE_MARKERS = Object.freeze({
  hoard: Object.freeze({
    label: 'Hoard',
    drawing: '<path d="M6 23v-7A10 10 0 0 1 16 6h16a10 10 0 0 1 10 10v7M6 23v18h36V23M6 23h15m6 0h15"/><rect x="21" y="19" width="6" height="11" rx="1"/>',
  }),
  new_arrivals: Object.freeze({
    label: 'New Arrivals',
    drawing: '<path d="M8 30V18A10 10 0 0 1 18 8h16a10 10 0 0 1 10 10v12H8ZM18 8a10 10 0 0 1 10 10v12M8 30 3 40h20l5-10M34 30v14M36 18V3h8v8h-8"/>',
  }),
});

function normalizeLibrarySourceCategories(categories = []) {
  const values = Array.isArray(categories) ? categories : [];
  const normalized = new Set(values.map((value) => {
    const category = String(value || '').trim().toLowerCase();
    return category === 'main_library' ? 'main' : category;
  }));
  return ['main', 'hoard', 'new_arrivals'].filter((category) => normalized.has(category));
}

function resolveAlbumSourceMarkerCategories(album = {}) {
  const provenance = Array.isArray(album?.root_provenance?.categories)
    ? album.root_provenance.categories
    : [];
  return normalizeLibrarySourceCategories(provenance.length
    ? provenance
    : [album?.library_root_category || album?.source || 'main_library']);
}

function buildLibrarySourceGlyphHtml(category) {
  const marker = LIBRARY_SOURCE_MARKERS[String(category || '')];
  return marker
    ? `<svg viewBox="0 0 48 48" aria-hidden="true" focusable="false">${marker.drawing}</svg>`
    : '';
}

function buildAlbumSourceMarkerItemsHtml(categories = []) {
  // INT-040: on mobile the sources are icons on the album art, never printed names: the phone card's bare glyph
  // (D2 rows 38/39), which a tap still widens to its name.
  const presentation = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() ? 'glyph' : '';
  return normalizeLibrarySourceCategories(categories)
    .filter((category) => LIBRARY_SOURCE_MARKERS[category])
    .map((category) => {
      const marker = LIBRARY_SOURCE_MARKERS[category];
      return buildSmallAlertHtml({
        severity: 'info',
        tone: category,
        message: marker.label,
        iconHtml: buildLibrarySourceGlyphHtml(category),
        className: `album-details-source-marker album-details-source-marker--${category}`,
        focusable: true,
        presentation,
      });
    })
    .join('');
}

function buildAlbumCoverSourceMarkersHtml(album = {}) {
  const items = buildAlbumSourceMarkerItemsHtml(resolveAlbumSourceMarkerCategories(album));
  return items
    ? `<div class="album-details-source-markers album-details-cover-source-markers">${items}</div>`
    : '';
}

function buildFilterPillHtml(config = {}) {
  const label = String(config.label || '');
  const selected = Boolean(config.selected);
  const partClass = (part) => {
    const extra = String(config.partClasses?.[part] || '').trim();
    return `ui-filter-pill__${part}${extra ? ` ${escapeHtml(extra)}` : ''}`;
  };
  const dataAttributes = Object.entries(config.dataAttributes || {})
    .filter(([name]) => /^[a-z][a-z0-9-]*$/u.test(name))
    .map(([name, value]) => ` data-${name}="${escapeHtml(value)}"`)
    .join('');
  const artwork = String(config.artworkHtml || '');
  const count = config.count === undefined || config.count === null
    ? '' : `<span class="${partClass('count')}">${escapeHtml(config.count)}</span>`;
  return `<button class="ui-filter-pill${config.className ? ` ${escapeHtml(config.className)}` : ''}${selected ? ' is-active' : ''}${config.modifierClassName ? ` ${escapeHtml(config.modifierClassName)}` : ''}" type="button" title="${escapeHtml(config.title || label)}" aria-label="${escapeHtml(config.ariaLabel || label)}" aria-pressed="${selected ? 'true' : 'false'}"${dataAttributes}${config.draggable === false ? ' draggable="false"' : ''}><span class="${partClass('marker')}" aria-hidden="true"></span>${artwork ? `<span class="${partClass('artwork')}" aria-hidden="true">${artwork}</span>` : ''}<span class="${partClass('label')}">${escapeHtml(label)}</span>${count}</button>`;
}

function buildGalleryBarContentsHtml(config = {}) {
  const pageHeading = config.pageHeading === true;
  const titleHtml = Object.hasOwn(config, 'titleHtml')
    ? String(config.titleHtml || '')
    : escapeHtml(config.title || '');
  const summaryHtml = Object.hasOwn(config, 'summaryHtml')
    ? String(config.summaryHtml || '')
    : escapeHtml(config.summary || '');
  const titleId = config.titleId ? ` id="${escapeHtml(config.titleId)}"` : '';
  const summaryId = config.summaryId ? ` id="${escapeHtml(config.summaryId)}"` : '';
  const summaryLive = config.summaryLive ? ` aria-live="${escapeHtml(config.summaryLive)}"` : '';
  const title = pageHeading
    ? `<h1 class="gallery-bar__title"${titleId}>${titleHtml}</h1>`
    : `<div class="gallery-bar__title"${titleId}>${titleHtml}</div>`;
  const summary = config.showSummary === false
    ? ''
    : `${pageHeading ? '<p' : '<span'} class="gallery-bar__summary"${summaryId}${summaryLive}${config.dynamicContext ? ' data-gallery-context-summary' : ''}>${summaryHtml}${pageHeading ? '</p>' : '</span>'}`;
  const mobileSummary = config.dynamicContext
    ? `<span class="gallery-bar__artist-mobile-summary" data-gallery-context-mobile-summary${config.mobileSummaryHidden ? ' hidden' : ''}>${String(config.mobileSummaryHtml || '')}</span>`
    : '';
  const actionClasses = ['gallery-bar__actions', String(config.actionsClassName || '').trim()].filter(Boolean).join(' ');
  const actionId = config.actionsId ? ` id="${escapeHtml(config.actionsId)}"` : '';
  const actionHidden = config.actionsHidden ? ' hidden' : '';
  return `${String(config.leadingHtml || '')}<div class="gallery-bar__context">${title}${mobileSummary}${summary}</div><div class="${actionClasses}"${actionId}${actionHidden}>${String(config.actionsHtml || '')}</div>`;
}

function buildGalleryBarHtml(config = {}) {
  const isSingleArtist = config.contextKind === 'single-artist';
  const isArtist = config.contextKind === 'artist' || isSingleArtist;
  const isFamily = config.contextKind === 'family';
  const title = isArtist
    ? galleryArtistDisplayName(config.artist, config.artist_musicbrainz)
    : (isFamily ? `${config.primaryArtist} family` : 'Gallery');
  const summary = isArtist
    ? galleryMainPlural(config.albumCount, 'album')
    : `${galleryMainPlural(config.artistCount, 'artist')} · ${galleryMainPlural(config.albumCount, 'album')}`;
  const display = isArtist ? galleryArtistDisplayParts(title) : { name: title, secondary: '' };
  const romanized = display.secondary;
  const romanizedHtml = `<span class="gallery-artist-romanized" data-gallery-context-romanized${romanized ? '' : ' hidden'}>${escapeHtml(romanized)}</span>`;
  const info = isArtist ? `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(config.artist || '')}" aria-label="Information about ${escapeHtml(config.artist || '')}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>` : '';
  const pills = isArtist ? buildGalleryArtistMetadataHtml(config.artist_musicbrainz) : '';
  const summaryHtml = isArtist ? buildGalleryArtistSummaryHtml(config.albumCount, config.artist_musicbrainz) : escapeHtml(summary);
  const mobileSummaryHtml = isArtist ? summaryHtml : '';
  const actionsHtml = `
      <button class="gallery-action-button" type="button" data-gallery-bar-action="artist-family" aria-label="Artist Family" aria-controls="artist-family-panel" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="8" cy="8" r="3"/><circle cx="17" cy="9" r="2.5"/><path d="M3 19c.5-3.5 2.2-5.2 5-5.2s4.5 1.7 5 5.2M14 14.5c3.5-.8 5.8.8 6.5 4.5"/></svg></button>
      <div class="gallery-view-cluster unfolding-action-button" id="gallery-view-cluster-options" data-gallery-view-cluster><button class="gallery-view-choice action-button unfolding-action-button__action" type="button" tabindex="-1" data-gallery-view-choice="list" aria-label="Rows" title="Rows"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M9 3v7M9 14v7"/></svg></button><button class="gallery-view-choice action-button unfolding-action-button__action" type="button" tabindex="-1" data-gallery-view-choice="covers" aria-label="No info" title="No info"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="m5 17 5-5 3 3 2-2 4 4"/></svg></button><button class="gallery-view-choice action-button unfolding-action-button__action is-active" type="button" data-gallery-bar-action="view" data-gallery-view-choice="cards" aria-label="Cards" title="Cards" aria-controls="gallery-view-cluster-options" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 15h18M7 18h6"/></svg></button></div>
      <button class="gallery-action-button" type="button" data-gallery-bar-action="album-types" aria-label="Album types" aria-controls="gallery-album-types-menu" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true" stroke-linecap="round" stroke-linejoin="round"><path d="M5 17H4a2 2 0 0 1-2-2V6a2 2 0 0 1 1.5-1.94l8-2A2 2 0 0 1 14 4v1"/><path d="M8 20H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v1"/><rect x="8" y="8" width="14" height="14" rx="2"/><path fill="currentColor" fill-rule="evenodd" stroke="none" d="M19 15a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm-3 0a1 1 0 1 0-2 0 1 1 0 0 0 2 0Z"/></svg></button>`;
  return buildGalleryBarContentsHtml({
    titleHtml: `<span data-gallery-context-name>${escapeHtml(display.name)}</span>${romanizedHtml}${info}<span class="gallery-bar__artist-metadata" data-gallery-context-metadata${isArtist ? '' : ' hidden'}>${pills}</span><span class="gallery-bar__artist-divider gallery-divider__line" data-gallery-context-artist-divider hidden></span><span class="gallery-bar__artist-total" data-gallery-context-inline-total hidden></span>`,
    summaryHtml,
    mobileSummaryHtml,
    mobileSummaryHidden: !isArtist,
    dynamicContext: true,
    actionsHtml,
  });
}

// The Series view's Gallery Bar (approved 2 and 4B). One series: its name and i, then
// "Album series • N albums" under it; a phone keeps the band header's "• N albums" and no
// subheader. A series with no albums here is "Series" with its totals.
// The series' edit icon, on the name line after its i, opens the Series or Featured In
// menu, for whoever may change a series' type.
function resolveSeriesGalleryBarContent({ series = null, seriesCount = 0, albumCount = 0, mobile = false, canEditKind = false } = {}) {
  if (!series) {
    return { name: 'Series', inlineTotal: '', metadataHtml: '', summary: `${Math.max(0, Number(seriesCount || 0))} series · ${galleryMainPlural(albumCount, 'album')}`, kindEditHtml: '' };
  }
  const total = galleryMainPlural(albumCount, 'album');
  const kindEditHtml = canEditKind && series.mbid ? ButtonComponent.renderActionButton({
    icon: 'edit', size: 'small', presentation: 'bare', className: 'series-kind-edit',
    ariaLabel: `Change the type of ${series.name || 'this series'}`, title: 'Series or Featured In',
    attributes: { 'data-series-kind-edit': series.mbid },
  }) : '';
  return mobile
    ? { name: series.name || '', inlineTotal: '', metadataHtml: '', summary: total, kindEditHtml }
    : { name: series.name || '', inlineTotal: '', summary: '', kindEditHtml,
      metadataHtml: `<span class="gallery-bar__summary">${escapeHtml(series.type_label || 'Series')}</span><span class="gallery-bar__artist-total">${escapeHtml(total)}</span>` };
}

function buildArtistFamilyPanelHtml(config = {}) {
  const combineSwitch = buildGallerySwitchHtml({
    id: 'artist-family-combine-similar',
    label: 'Combine similar artists',
    checked: Boolean(config.combineSimilarArtists),
  }).replace('<button ', '<button data-toggle-combine-similar-artists="1" ');
  return `<aside class="artist-family-panel" data-artist-family-panel aria-label="${escapeHtml(config.title || 'Artist Family')}" aria-hidden="true" hidden><header><div class="artist-family-panel__heading"><div class="artist-family-panel__title-row"><h2 data-gallery-family-panel-title title="${escapeHtml(config.title || 'Artist Family')}">${escapeHtml(config.title || 'Artist Family')}</h2><span aria-hidden="true">•</span><span data-gallery-family-panel-total>${escapeHtml(config.albumTotal || '')}</span></div><p>Select or unselect an artist to update Gallery.</p></div></header><div class="artist-family-panel__combine-row">${combineSwitch}</div><div class="artist-family-panel__body gallery-scrollbar">${String(config.bodyHtml || '')}</div></aside>`;
}

function buildGalleryEmptySelectionHtml(message = 'Select at least one artist in Artist Family.') {
  return `<div class="gallery-empty-selection" data-gallery-empty-selection role="status">${escapeHtml(message)}</div>`;
}

// An artist shown with no albums in the selected sources (owner, 2026-12-01): Show all sources
// turns every source back on.
function buildGallerySourceFilterEmptyHtml() {
  const showAll = ButtonComponent.renderButton({ label: 'Show all sources', attributes: { 'data-gallery-show-all-sources': '1' } });
  return `<div class="gallery-empty-selection" data-gallery-source-filter-empty><p role="status">No albums in the selected sources</p>${showAll}</div>`;
}

// A view the server could not be reached for: the centered OfflineNotice message in place of its
// albums, [detail] under the "Offline" or "Server unavailable" title.
function buildGalleryUnreachableHtml(detail) {
  return `<div class="gallery-unreachable" data-gallery-unreachable>${buildOfflineNoticeHtml({ variant: 'message', title: serverUnreachableTitle(), message: detail })}</div>`;
}

function buildGalleryDividerHtml(config = {}) {
  return `<div class="gallery-divider"><span>${escapeHtml(config.label || 'Family')}</span><span class="gallery-divider__line"></span><span>${escapeHtml(galleryMainPlural(config.albumCount, 'album'))}</span></div>`;
}

// Every series has an i, as every artist does: its MusicBrainz facts, and its Wikipedia
// introduction when one is stored.
function gallerySeriesHasInfo(series) {
  return Boolean(series);
}

// The names a group's cards show, in card order, for the heading over them. Read once per group's album list.
// - A group artist with a MusicBrainz artist: the names (each album's credited or corrected name, else its tag) of the
//   albums that resolve to that MBID (album_artist_mbid), never a guest, family member, joint credit or compilation
//   of another artist.
// - A group artist without one: the one name all of its albums show in place of their tag (display_artist). A joint
//   tag artist whose release credits another name is such a group. One album that shows its tag, or another name,
//   and the heading keeps the artist's own.
// No name: the heading reads the artist.
const galleryGroupCardArtistNamesCache = new WeakMap();
function galleryGroupCardArtistNameList(group = {}) {
  // A series section names the series, not the artists of its albums.
  if (group?.series) return [];
  const mbid = String(group?.artist_musicbrainz?.artist_mbid || '').trim();
  const albums = Array.isArray(group?.albums) ? group.albums : [];
  const cached = galleryGroupCardArtistNamesCache.get(albums);
  if (cached?.mbid === mbid) return cached.names;
  let names;
  if (mbid) {
    names = [...new Set(albums
      .filter((album) => String(album?.album_artist_mbid || '').trim() === mbid)
      .map((album) => String(album?.display_artist || album?.album_artist || '').trim()).filter(Boolean))];
  } else {
    // Only the artist's own albums can rename it: an album of another album artist standing in the group (a
    // soundtrack or a joint release the artist plays on) shows that artist's name, which is no name of this one.
    const own = String(group?.artist || '').trim();
    const shown = new Set(albums.map((album) => (
      String(album?.album_artist || '').trim() === own ? String(album?.display_artist || '').trim() : '')));
    names = own && shown.size === 1 && !shown.has('') ? [...shown] : [];
  }
  galleryGroupCardArtistNamesCache.set(albums, { mbid, names });
  return names;
}

// A section heading: one name, or every name of one MusicBrainz artist as "A / B".
function galleryGroupCardArtistNames(group = {}) {
  return galleryGroupCardArtistNameList(group).join(' / ');
}

// The gallery header over several groups (a family) or one, none of them a MusicBrainz artist: the one name every
// album under it shows, else none.
function galleryGroupsCardArtistName(groups = []) {
  let name = '';
  for (const group of groups) {
    // An artist with a MusicBrainz id keeps its main name in the header.
    if (String(group?.artist_musicbrainz?.artist_mbid || '').trim()) return '';
    const names = galleryGroupCardArtistNameList(group);
    if (names.length !== 1 || (name && names[0] !== name)) return '';
    [name] = names;
  }
  return name;
}

function buildFamilyArtistHeaderHtml(config = {}) {
  // The header reads the names its cards show (displayName); it still scrolls to and opens information for the
  // tagged artist.
  const display = galleryArtistDisplayParts(config.displayName || config.artist || '');
  const romanized = display.secondary;
  const status = buildGalleryArtistStatusHtml(config);
  const info = config.series && !gallerySeriesHasInfo(config.series) ? '' : `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(config.infoArtist || config.artist || '')}" aria-label="Information about ${escapeHtml(config.infoArtist || config.artist || '')}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>`;
  return `<div class="family-artist-header" data-scroll-artist="${escapeHtml(config.artist || '')}" data-gallery-album-count="${Math.max(0, Number(config.albumCount || 0))}"><h2 class="artist-name">${escapeHtml(display.name)}${romanized ? ` <span class="gallery-artist-romanized">${escapeHtml(romanized)}</span>` : ''}</h2>${info}<span class="artist-musicbrainz-status">${status}</span><span class="gallery-divider__line"></span><span>${escapeHtml(galleryMainPlural(config.albumCount, 'album'))}</span></div>`;
}

function buildGalleryRatingHtml(config = {}) {
  const maximum = Math.max(1, Number(config.maximum || 10));
  const value = Math.max(0, Math.min(maximum, Number(config.value || 0)));
  const dataAttributes = Object.entries(config.dataAttributes || {})
    .filter(([name]) => /^[a-z0-9-]+$/.test(name))
    .map(([name, attributeValue]) => ` data-${name}="${escapeHtml(attributeValue)}"`)
    .join('');
  const points = Array.from({ length: maximum }, (_unused, index) => {
    const rating = index + 1;
    const filled = index < value;
    if (config.interactive) {
      return `<button class="star-button star${filled ? ' filled' : ''}" type="button" data-rating-choice="${rating}" aria-label="Rate ${rating} out of ${maximum}" aria-pressed="${filled ? 'true' : 'false'}"${dataAttributes}>${filled ? '&#9733;' : '&#9734;'}</button>`;
    }
    return filled
      ? '<span class="star filled">&#9733;</span>'
      : '<span class="star">&#9734;</span>';
  }).join('');
  const className = ['rating-row', config.className].filter(Boolean).join(' ');
  const ratingRole = config.interactive ? 'group' : 'img';
  return `<div class="${escapeHtml(className)}" data-rating-value="${value}" data-rating-maximum="${maximum}"><div class="stars" role="${ratingRole}" aria-label="${escapeHtml(config.label || `Rated ${value} out of ${maximum}`)}">${points}</div>${value ? `<div class="rating-text">${value}/${maximum}</div>` : ''}</div>`;
}

// Credited names: each one with a gallery in the library is a text link to it, its tooltip that artist's name
// alone (the name as the library spells it, where the credit spells it another way), a name not in
// the library is text with a tooltip; the text around them ("feat. ", the joins) stays text. tabStop: false keeps
// the links out of the Tab order (a card's artbox trigger is its only stop, like its title button); underlinedTight
// gives the links the text link's underlined-tight variant (a track's featured artists).
function buildCreditPartsHtml(parts, { tabStop = true, underlinedTight = false } = {}) {
  return parts.map((part) => `${escapeHtml(part.lead || '')}${part.artist
    ? ButtonComponent.renderButton({ label: part.name, className: underlinedTight ? 'ui-text-link ui-text-link--underlined-tight' : 'ui-text-link', title: part.artist,
      attributes: { 'data-open-artist': part.artist, ...(tabStop ? {} : { tabindex: '-1' }) } })
    : `<span title="Not in your library">${escapeHtml(part.name)}</span>`}${escapeHtml(part.join || '')}`).join('');
}

// A credit naming several artists links each one. Cards on phones pass links: false (a tap opens the album;
// Album Details has the links).
function buildArtistCreditHtml(artist, credit, { links = true, tabStop = true } = {}) {
  const parts = Array.isArray(credit) ? credit.filter((part) => part?.name) : [];
  if (parts.length < 2 || !links || typeof ButtonComponent === 'undefined') return escapeHtml(artist);
  return buildCreditPartsHtml(parts, { tabStop });
}

function buildGalleryCardInfoHtml(config = {}) {
  const count = Math.max(0, Number(config.trackCount || 0));
  // J3: the artist's romanized name reads "星門 (Seimon) · 2007", dimmed in parentheses right after the artist, so the
  // row keeps its height, on phones and desktop alike. A cut-off artist shows the HoverLabel.
  const romanized = String(config.artistRomanized || '').trim();
  const artist = String(config.artist ?? '').trim();
  const year = String(config.year ?? '').trim();
  const romanizedHtml = romanized && artist ? `<span class="gallery-artist-romanized gallery-card__romanized"> (${escapeHtml(romanized)})</span>` : '';
  const metadata = `${artist ? `<span class="gallery-card__artist" data-hover-label><span data-gallery-metadata-text>${buildArtistCreditHtml(artist, config.artistCredit, { links: !(typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()), tabStop: false })}${romanizedHtml}</span></span>` : ''}${year ? `<span class="gallery-card__year">${artist ? '· ' : ''}${escapeHtml(year)}</span>` : ''}`;
  // The album's MusicBrainz genres (approved A2), where they cut neither the title nor artist and year short: on the
  // tracks line, or below it on a line of their own (fitGalleryCardGenres). Never a number alone.
  const genresHtml = buildMetadataPillListHtml(config.genres, { countRest: true,
    reveal: !(typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) });
  // An album title's Latin form (0256): on phones a small dimmed line in parentheses under
  // the title, inside the same row height; on desktop dimmed in parentheses after the title, which
  // shows the HoverLabel when it is cut off. Its language lets Settings "Exclude languages" hide either.
  const titleLatin = String(config.titleLatin || '').trim();
  const latinLanguage = escapeHtml(config.titleLatinLanguage || '');
  const titleLatinInline = titleLatin ? `<span class="gallery-artist-romanized gallery-card__title-latin-inline" data-latin-language="${latinLanguage}"> (${escapeHtml(titleLatin)})</span>` : '';
  // Beside another edition of the same album, dimmed after the title; a phone's list shortens the title first.
  const edition = String(config.edition || '').trim();
  const named = [config.title || '', edition ? `(${edition})` : ''].filter(Boolean).join(' ');
  const nameHtml = edition
    ? `<span class="gallery-card__title-name">${escapeHtml(config.title || '')}</span> <span class="gallery-artist-romanized gallery-card__edition">(${escapeHtml(edition)})</span>`
    : escapeHtml(config.title || '');
  const statusHtml = String(config.ratingHtml || '');
  // What the card holds, as classes: a ":has()" rule restyles this part of every card whenever the page changes.
  const infoClass = `album-body gallery-card-info${genresHtml ? ' gallery-card-info--genres' : ''}${titleLatin ? ' gallery-card-info--latin' : ''}${edition ? ' gallery-card-info--edition' : ''}`;
  const title = config.openAttributes
    ? `<button class="album-open-trigger album-title-button" type="button" tabindex="-1" aria-label="${escapeHtml(named)}" data-hover-label ${config.openAttributes}><span data-gallery-metadata-text>${nameHtml}${titleLatinInline}</span></button>`
    : `${nameHtml}${titleLatinInline}`;
  return `<div class="${infoClass}"><h3 class="album-title">${title}</h3><div class="album-meta-row">${titleLatin ? `<div class="album-subtitle gallery-card__title-latin" data-latin-language="${latinLanguage}"><span class="gallery-artist-romanized">(${escapeHtml(titleLatin)})</span></div>` : ''}<div class="album-subtitle gallery-card__metadata">${metadata}</div></div>${statusHtml ? `<div class="gallery-card__status-group">${statusHtml}</div>` : ''}<div class="chip-row${genresHtml ? ' chip-row--genres' : ''}"><span class="track-count">${count} track${count === 1 ? '' : 's'}</span>${genresHtml ? `<div class="gallery-card__genre">${genresHtml}</div>` : ''}<span class="album-length">${escapeHtml(config.lengthDisplay || '')}</span></div></div>`;
}
