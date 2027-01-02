/* Home's sections (mobile-home.js owns the page): Recent, New releases, Upcoming releases, Reviews and Shop editions.
   Each section asks the server when it is first shown; a filter or period change asks for that section alone. */
const HOME_RECENT_PERIODS = Object.freeze([['week', 'Last 7 days'], ['month', 'Last month'], ['half_year', 'Last 6 months'], ['year', 'Last year']]);
// The orders of Recent, Reviews and Shop editions; each can be turned round (owner, 2027-01-01).
const HOME_RECENT_ORDERS = Object.freeze([
  { key: 'plays', label: 'Plays', icon: 'plays', turns: ['most first', 'fewest first'] },
  { key: 'last', label: 'Last played', icon: 'clock', turns: ['latest first', 'longest ago first'] },
  { key: 'time', label: 'Time spent', icon: 'hourglass', turns: ['most first', 'least first'] },
  { key: 'artist', label: 'Artist', icon: 'person', turns: ['A to Z', 'Z to A'] },
  { key: 'year', label: 'Album year', icon: 'calendar', turns: ['newest first', 'oldest first'] }]);
const HOME_SHOP_SORTS = Object.freeze([
  { key: 'date', label: 'Release date', icon: 'calendar', turns: ['coming soonest first', 'oldest first'] },
  { key: 'artist', label: 'Artist', icon: 'person', turns: ['A to Z', 'Z to A'] },
  { key: 'shop', label: 'Shop', icon: 'shop', turns: ['A to Z', 'Z to A'] }]);
const HOME_SHOP_FORMATS = Object.freeze([['all', 'All formats', null], ['vinyl', 'Vinyl', /LP|vinyl/i], ['cd', 'CD', /CD/i], ['video', 'Blu-ray & DVD', /Blu-?ray|DVD/i]]);
const HOME_SHOP_AVAILABILITY = Object.freeze([['all', 'Any availability'], ['preorder', 'Pre-order'], ['out', 'Out now']]);
const HOME_SHOP_VISIBLE_EDITIONS = 5;
const HOME_RELEASE_LONG_PRESS_MS = 500;
const HOME_RELEASE_LONG_PRESS_MOVE_PX = 12;

// `selected` is null until a tab first opens: the server then answers with the genres the member is interested in.
const homeReleasesState = {
  host: null,
  bound: false,
  shown: false,
  section: 'recent',
  recent: { period: 'week', order: 'plays', turned: false, query: '', albums: null, playsFrom: '', status: 'idle', request: 0 },
  new: { releases: null, genres: [], selected: null, status: 'idle', request: 0, query: '' },
  upcoming: { releases: null, genres: [], selected: null, status: 'idle', request: 0, query: '' },
  shops: { albums: null, status: 'idle', request: 0, query: '', sort: 'date', turned: false, format: 'all', availability: 'all', expanded: new Set() },
  reviews: { reviews: null, status: 'idle', request: 0, more: false, query: '', site: '', year: '', sort: 'newest', turned: false, sites: [], years: [] },
  recentMenuRequest: 0,
  longPress: null,
  swallowClickId: '',
  // Whether each release opened here is in the library: the shelf beside its name.
  inLibrary: new Map(),
};

function homeReleasesAllowed(action) {
  return typeof window !== 'undefined' && window.AlbumHavenCapabilities?.allows?.(`library.releases.${action}`) === true;
}

// The Home sections this account may open, in the order of their tabs.
function homeSectionTabs() {
  const tabs = [{ key: 'recent', label: 'Recent', panelId: 'mobile-home-recent' }];
  if (homeReleasesAllowed('read')) {
    tabs.push({ key: 'new', label: 'New releases', panelId: 'mobile-home-new' },
      { key: 'upcoming', label: 'Upcoming releases', panelId: 'mobile-home-upcoming' },
      { key: 'reviews', label: 'Reviews', panelId: 'mobile-home-reviews' },
      { key: 'shops', label: 'Shop editions', panelId: 'mobile-home-shops' });
  }
  return tabs;
}

// A dropdown of Home's header (extended-dropdown.js): the section and the field it sets, and how the section follows.
function defineHomeDropdown(name, { section, field, options, load, ...drawn }) {
  const sectionState = () => homeReleasesState[section];
  const follow = () => { fitHomeControls(); void load(); };
  defineExtendedDropdown(name, {
    ...drawn,
    options: () => options().map(option => (Array.isArray(option) ? { key: option[0], label: option[1] } : option)),
    value: () => sectionState()[field],
    turned: () => sectionState().turned === true,
    choose(key) { Object.assign(sectionState(), { [field]: key }, drawn.orders ? { turned: false } : {}); refreshExtendedDropdown(name); follow(); },
    turn() { sectionState().turned = !sectionState().turned; refreshExtendedDropdown(name); follow(); },
  });
}
function buildHomeDropdownsHtml(...names) {
  if (!homeReleasesState.dropdownsDefined) defineHomeDropdowns();
  return names.map(buildExtendedDropdownHtml).join('');
}
function defineHomeDropdowns() {
  homeReleasesState.dropdownsDefined = true;
  defineHomeDropdown('home-recent-order', { section: 'recent', field: 'order', label: 'Sort albums', orders: true, options: () => HOME_RECENT_ORDERS, load: () => loadHomeRecent() });
  defineHomeDropdown('home-recent-period', { section: 'recent', field: 'period', label: 'Recent period', icon: 'clock', options: () => HOME_RECENT_PERIODS, load: () => loadHomeRecent() });
  defineHomeDropdown('home-shop-format', { section: 'shops', field: 'format', label: 'Format', icon: 'disc', options: () => HOME_SHOP_FORMATS, load: () => renderHomeShops() });
  defineHomeDropdown('home-shop-availability', { section: 'shops', field: 'availability', label: 'Availability', icon: 'parcel', options: () => HOME_SHOP_AVAILABILITY, load: () => renderHomeShops() });
  defineHomeDropdown('home-shop-order', { section: 'shops', field: 'sort', label: 'Sort shop editions', orders: true, options: () => HOME_SHOP_SORTS, load: () => renderHomeShops() });
  defineHomeDropdown('home-review-site', { section: 'reviews', field: 'site', label: 'Review site', icon: 'paper', options: () => homeReviewSiteChoices(), load: () => loadHomeReviews() });
  defineHomeDropdown('home-review-year', { section: 'reviews', field: 'year', label: 'Review year', icon: 'calendar', options: () => homeReviewYearChoices(), load: () => loadHomeReviews() });
  defineHomeDropdown('home-review-order', { section: 'reviews', field: 'sort', label: 'Sort reviews', orders: true, options: () => HOME_REVIEW_SORTS, load: () => loadHomeReviews() });
}

// Recent's order and period, in Home's header (mobile-home.js), its list, and the panels of the release sections.
function buildHomeRecentPeriodHtml() {
  return buildHomeDropdownsHtml('home-recent-order', 'home-recent-period');
}
function buildHomeRecentListHtml() {
  return '<div class="home-section-body" data-home-recent-list></div>';
}
function buildHomeReleasePanelsHtml() {
  return homeSectionTabs().filter(tab => tab.key !== 'recent').map(tab => `<section class="home-section" id="${tab.panelId}" role="tabpanel" aria-labelledby="mobile-recents-navigation-${tab.key}" data-home-section="${tab.key}" hidden></section>`).join('');
}

function buildHomeStatusHtml(status, emptyText) {
  if (status === 'failed') {
    return typeof buildOnPageAlertHtml === 'function'
      ? buildOnPageAlertHtml({ severity: 'error', title: 'This could not be loaded', message: 'Album Haven did not get an answer. Open the tab again to retry.' })
      : '<p class="utility-empty-state">This could not be loaded.</p>';
  }
  return `<p class="utility-empty-state"${status === 'loading' ? ' role="status"' : ''}>${escapeHtml(status === 'loading' ? 'Loading…' : emptyText)}</p>`;
}

async function fetchHomeJson(url, options) {
  const response = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' }, ...options });
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload || payload.ok === false) throw new Error(String(payload?.error || `Request failed (${response.status})`));
  return payload;
}

// Under the account's name, as in the gallery: how many artists and albums the shown section lists (owner, 2027-01-01).
function syncHomeSummary() {
  const summary = homeReleasesState.host?.querySelector('[data-gallery-context-summary]');
  if (!summary) return;
  const { counts } = homeReleasesState[homeReleasesState.section];
  summary.innerHTML = counts ? `<span class="gallery-bar__summary-count">${escapeHtml(galleryMainPlural(counts.artists, 'artist'))} • ${escapeHtml(galleryMainPlural(counts.albums, 'album'))}</span>` : '';
}
function countHomeAlbums(section, listed) {
  const fold = value => String(value || '').trim().toLowerCase();
  homeReleasesState[section].counts = listed && {
    artists: new Set(listed.map(item => fold(item.artist))).size,
    albums: new Set(listed.map(item => `${fold(item.artist)}|${fold(item.title)}`)).size,
  };
  if (section === homeReleasesState.section) syncHomeSummary();
}

/* Recent: one flat list in the chosen order. */
function homeRecentCardAlbum(item) {
  const rating = Number(item?.rating);
  const { cover_path: _coverPath, ...album } = item || {};
  return { ...album, preview_only: true, album_preference: Number.isInteger(rating) && rating >= 1 && rating <= 10 ? { rating } : null };
}
function buildHomeRecentCardHtml(item, index) {
  const plays = Math.max(0, Number(item?.play_count) || 0);
  // An order by something the card does not say yet says it beside the plays.
  const beside = { time: () => formatAlbumDuration(Number(item?.play_seconds) || 0), last: () => homeReviewDay(String(item?.last_played_at || '').slice(0, 10), { day: 'numeric', month: 'short' }) }[homeReleasesState.recent.order]?.() || '';
  const card = albumCardHtml(homeRecentCardAlbum(item), { displayMode: 'cards', coverPriority: index < 12 ? 'visible' : 'near' });
  // The plays close the card's information, under a separator of their own (owner, 2026-12-29).
  return card.replace(/<\/div>\s*<\/section>\s*$/, `<div class="home-recent-plays"><span class="home-card-separator" aria-hidden="true"></span><span class="home-recent-plays__facts"><span>${plays} play${plays === 1 ? '' : 's'}</span>${beside ? `<span>${escapeHtml(beside)}</span>` : ''}</span></div></div></section>`);
}
function renderHomeRecent() {
  const list = homeReleasesState.host?.querySelector('[data-home-recent-list]');
  if (!list) return;
  const { albums, status, query, playsFrom } = homeReleasesState.recent;
  syncHomeSummary();
  const from = homeReviewDay(playsFrom, { day: 'numeric', month: 'long', year: 'numeric' });
  const note = albums && from ? `<p class="home-recent-note" role="status">Older plays are still being read from Last.fm. This list goes back to ${escapeHtml(from)} so far.</p>` : '';
  if (!albums?.length) {
    list.innerHTML = note + buildHomeStatusHtml(albums ? 'empty' : status, query ? 'No albums match.' : 'Nothing played in this period.');
    return;
  }
  list.innerHTML = `${note}<div class="album-row mobile-home-grid" data-home-recent-grid>${albums.map(buildHomeRecentCardHtml).join('')}</div>`;
  list.querySelectorAll('img[data-gallery-cover-src]').forEach((image) => {
    const source = image.getAttribute('data-gallery-cover-src');
    if (!source) return;
    if (typeof loadGalleryCoverPreviewImage === 'function') void loadGalleryCoverPreviewImage(image, source);
    else image.src = source;
  });
}
async function loadHomeRecent() {
  const recent = homeReleasesState.recent;
  const request = ++recent.request;
  recent.status = 'loading';
  if (!recent.albums) renderHomeRecent();
  try {
    const asked = new URLSearchParams({ period: recent.period, order: recent.order, ...(recent.turned ? { turned: '1' } : {}) });
    if (recent.query) asked.set('q', recent.query);
    const payload = await fetchHomeJson(`/home/recent-albums?${asked}`);
    if (request !== recent.request) return;
    recent.albums = Array.isArray(payload.albums) ? payload.albums : [];
    recent.counts = { artists: Number(payload.artist_count) || 0, albums: Number(payload.album_count) || 0 };
    recent.playsFrom = String(payload.plays_from || '');
    recent.status = 'ready';
  } catch (_error) {
    if (request !== recent.request) return;
    recent.albums = null;
    recent.counts = null;
    recent.status = 'failed';
  }
  renderHomeRecent();
}

// What was played in another player since the last look: the list shows at once, and is read again only when Last.fm
// has something new for it (owner, 2026-12-29).
async function refreshHomeRecentFromLastfm() {
  try {
    const { new_plays: newPlays } = await fetchHomeJson('/home/recent-albums/lastfm', { method: 'POST' });
    if (newPlays > 0) await loadHomeRecent();
  } catch (error) {
    console.warn('[AlbumHaven][Home] Last.fm was not read; Recent shows the plays already known.', error);
  }
}

// A Recent card opens the gallery card's own menu. Its row holds only what the card shows, and the menu's actions
// need the album's files and permissions, so the full album is read first.
async function showHomeRecentMenu(x, y, card) {
  const key = card.querySelector('[data-album-key]')?.getAttribute('data-album-key') || '';
  const request = ++homeReleasesState.recentMenuRequest;
  try {
    const album = key ? trackModalAlbumDetailsAtOnce(key) || await loadTrackModalAlbumDetails(key) : null;
    if (request !== homeReleasesState.recentMenuRequest || !homeReleasesState.shown || !card.isConnected) return;
    if (!album) throw new Error('No album');
    showAlbumCardContextMenu(x, y, album, card);
  } catch (_error) {
    if (request === homeReleasesState.recentMenuRequest) showToast('Unable to load this album.', 'error', 3200);
  }
}

// A picture from a site; one that does not arrive gives its place to the artbox's own no-picture mark.
function homeCoverImageHtml(url) {
  return url ? `<img loading="lazy" decoding="async" src="${escapeHtml(url)}" alt="" data-cover-visual-state="ready" onerror="showHomeNoPicture(this)">` : '';
}
function showHomeNoPicture(image) {
  const artbox = image.closest('[data-album-artbox-state]');
  if (!artbox) return;
  artbox.classList.replace('album-artbox--ready', 'album-artbox--empty');
  artbox.dataset.albumArtboxState = 'empty';
  image.outerHTML = buildMissingAlbumMarkHtml();
}
function buildHomeFilterPillHtml(label, selected, dataAttributes) {
  return buildFilterPillHtml({ label, selected, className: 'ui-filter-pill--glow', dataAttributes });
}
function formatHomePrice(price, currency) {
  if (!(Number(price) > 0) || !/^[A-Z]{3}$/.test(String(currency || ''))) return '';
  return new Intl.NumberFormat('en-US', { style: 'currency', currency }).format(Number(price));
}
// Prices are printed in US dollars (owner, 2026-12-30), by the day's rate where the shop asks another currency; the
// tag's tooltip then says what the shop itself asks. Without a rate the shop's own price is printed.
function homeShopPrice({ price, currency, price_usd: dollars }) {
  const asked = formatHomePrice(price, currency);
  const converted = currency === 'USD' ? '' : formatHomePrice(dollars, 'USD');
  return { shown: converted ? `≈ ${converted}` : asked, asked: converted ? asked : '' };
}
function buildHomeShopTagHtml(shop) {
  const { shown, asked } = homeShopPrice(shop);
  const name = String(shop.shop || '') || 'the shop';
  return `<a class="home-shop-tag" href="${escapeHtml(shop.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(asked ? `Open at ${name}, which asks ${asked}` : `Open at ${name}`)}">${shown ? `<b class="home-shop-tag__price">${escapeHtml(shown)}</b>` : ''}${escapeHtml(shop.shop || 'Shop')}</a>`;
}
// The gallery card's own genre label (MusicBrainz deliveries), on the tracks line between the track count and the length.
function addHomeCardGenre(cardHtml, genre) {
  if (!genre) return cardHtml;
  const label = `<div class="gallery-card__genre"><div class="ui-metadata-pill-list"><span class="ui-metadata-pill ui-metadata-pill--compact ui-metadata-pill--gold ui-metadata-pill--genre">${escapeHtml(genre)}</span></div></div>`;
  return cardHtml.replace('gallery-card-info"', 'gallery-card-info gallery-card-info--genres"')
    .replace('<div class="chip-row">', '<div class="chip-row chip-row--genres">')
    .replace('<span class="album-length">', () => `${label}<span class="album-length">`);
}
function buildHomeSourceFootHtml(release) {
  if (!release.source) return '';
  const link = buildReviewLinkHtml({ url: release.source_url, site: release.source }, `Open the album at ${release.source}`);
  return `<div class="home-review-foot"><span class="home-card-separator" aria-hidden="true"></span>${link || `<span class="home-review-link">${escapeHtml(release.source)}</span>`}</div>`;
}

/* New and Upcoming releases: cards under date headers, filtered by genre. */
function homeReleaseYear(release) {
  return String(release?.date || '').slice(0, 4);
}
// No countdown here, added or not (owner, 2026-12-29): the card stands under its date; the library's own card counts down.
function buildHomeReleaseCardHtml(release) {
  const id = Number(release.id);
  const title = String(release.title || '');
  const trackCount = Number(release.track_count) || 0;
  const thumbnail = String(release.cover_thumbnail_url || release.cover_url || '').trim();
  const artboxHtml = buildAlbumArtboxHtml({
    state: thumbnail ? 'ready' : 'empty',
    label: `Album cover for ${title}`,
    coverHtml: homeCoverImageHtml(thumbnail),
  });
  let card = buildGalleryCardHtml({
    identity: `home-release:${id}`, renderKey: `home-release:${id}`, albumKey: `home-release:${id}`, albumFallback: '',
    openLabel: `Open ${title}`, title, artist: release.artist, year: homeReleaseYear(release), ratingHtml: '',
    trackCount, lengthDisplay: trackCount ? formatAlbumDuration(Number(release.length_seconds) || 0) : '',
    artboxHtml, sourceCategories: [], displayMode: 'cards',
  });
  // A release with no track list yet names its type where the track count would be.
  if (!trackCount) card = card.replace(/<span class="track-count">[^<]*<\/span>/, `<span class="track-count">${escapeHtml(release.type || 'Album')}</span>`);
  return addHomeCardGenre(card, release.genres?.[0]).replace(/<\/div>\s*<\/section>\s*$/, () => `${buildHomeSourceFootHtml(release)}</div></section>`)
    .replace('<section class="album-card"', `<section class="album-card home-release-card" data-home-release-id="${id}"${release.added === true ? ' data-home-release-added' : ''}`);
}
function buildHomeGenrePillsHtml(sectionState) {
  if (!sectionState.genres.length) return '';
  const chosen = sectionState.selected || [];
  const pill = (label, selected, genre) => buildHomeFilterPillHtml(label, selected, { 'home-release-genre': genre });
  return `<div class="home-section-bar home-labels home-release-genres" role="group" aria-label="Genres">${pill('All', !chosen.length, '')}${sectionState.genres.map(genre => pill(genre, chosen.includes(genre), genre)).join('')}</div>`;
}
function renderHomeReleases(section) {
  const panel = homeReleasesState.host?.querySelector(`[data-home-section="${section}"]`);
  const sectionState = homeReleasesState[section];
  if (!panel) return;
  const pills = buildHomeGenrePillsHtml(sectionState);
  const releases = sectionState.releases?.filter(release => homeNameMatches(release, sectionState.query));
  countHomeAlbums(section, releases);
  if (!releases?.length) {
    panel.innerHTML = pills + buildHomeStatusHtml(releases ? 'empty' : sectionState.status,
      sectionState.query ? 'No releases match.' : section === 'upcoming' ? 'No upcoming releases.' : 'No new releases.');
    return;
  }
  const preference = readReleaseCountdownPreference();
  const groups = [];
  for (const release of releases) {
    const key = `${release.date}|${release.date_precision || 'day'}`;
    if (groups.at(-1)?.key !== key) groups.push({ key, date: release.date, precision: release.date_precision || 'day', releases: [] });
    groups.at(-1).releases.push(release);
  }
  panel.innerHTML = pills + groups.map(group => `<section class="home-release-group"><h3 class="home-release-date">${buildReleaseDateHeaderHtml(preference.style, group.date, group.precision) || escapeHtml(group.date)}<span class="gallery-divider__line" aria-hidden="true"></span></h3><div class="album-row mobile-home-grid">${group.releases.map(buildHomeReleaseCardHtml).join('')}</div></section>`).join('');
  fillReleaseDateHeaders(panel);
}
async function loadHomeReleases(section) {
  const sectionState = homeReleasesState[section];
  const request = ++sectionState.request;
  sectionState.status = 'loading';
  // A filter change keeps the cards already shown until the answer arrives.
  if (!sectionState.releases) renderHomeReleases(section);
  try {
    const asked = sectionState.selected ? sectionState.selected.join(',') : 'mine';
    const genres = asked ? `&genres=${encodeURIComponent(asked)}` : '';
    const payload = await fetchHomeJson(`/home/releases?tab=${section}${genres}`);
    if (request !== sectionState.request) return;
    sectionState.releases = Array.isArray(payload.releases) ? payload.releases : [];
    sectionState.genres = Array.isArray(payload.genres) ? payload.genres.map(String) : [];
    sectionState.selected ||= Array.isArray(payload.selected) ? payload.selected.map(String) : [];
    sectionState.status = 'ready';
  } catch (_error) {
    if (request !== sectionState.request) return;
    sectionState.releases = null;
    sectionState.status = 'failed';
  }
  renderHomeReleases(section);
}
// What Home already shows about a release, whichever section lists it.
function findHomeRelease(id) {
  const wanted = Number(id);
  for (const section of ['upcoming', 'new']) {
    const release = homeReleasesState[section].releases?.find(candidate => Number(candidate.id) === wanted);
    if (release) return release;
  }
  const listed = homeReleasesState.reviews.reviews?.find(review => Number(review.release_id) === wanted)
    || homeReleasesState.shops.albums?.find(album => Number(album.release_id) === wanted);
  return listed ? {
    id: wanted, artist: listed.artist, title: listed.title, date: listed.release_date || '',
    cover_thumbnail_url: String(listed.image_url || ''), added: listed.added === true, can_remove: listed.can_remove === true,
  } : null;
}
// A review or a shop's album opens as what it is: the library's own album, or the release's page.
function openHomeAlbum(card) {
  const localKey = card.dataset.homeLocalAlbum;
  if (!localKey) { openHomeReleaseDetails(card.dataset.homeReleaseId); return; }
  const listed = homeReleasesState.reviews.reviews?.find(review => review.album_key === localKey)
    || homeReleasesState.shops.albums?.find(album => album.album_key === localKey);
  openTrackModal(trackModalAlbumDetailsAtOnce(localKey) || {
    key: localKey, name: String(listed?.title || ''), album_artist: String(listed?.artist || ''), tracks: [], preview_only: true,
  }, { originCardKey: localKey });
}

// A release as the album Album Details draws: its tracks and lengths, nothing to play and no file.
function homeReleaseDetailsAlbum(release) {
  if (typeof release.added === 'boolean') homeReleasesState.inLibrary.set(Number(release.id), release.added);
  const tracks = (Array.isArray(release.tracks) ? release.tracks : []).map((track, index) => {
    const seconds = Number(track?.length_seconds) || 0;
    return {
      title: String(track?.title || ''), track_number: Number(track?.position) || index + 1, disc_number: Number(track?.disc) || 1,
      duration_seconds: seconds, duration_display: seconds ? formatAlbumDuration(seconds) : '', path: '',
      artist: String(release.artist || ''), album_artist: String(release.artist || ''), album: String(release.title || ''),
    };
  });
  const total = Number(release.length_seconds) || tracks.reduce((sum, track) => sum + track.duration_seconds, 0);
  return {
    key: `home-release:${Number(release.id)}`, name: String(release.title || ''), album_artist: String(release.artist || ''),
    year: homeReleaseYear(release), release_type: String(release.type || 'Album').toUpperCase(), tracks, track_count: tracks.length,
    total_duration_seconds: total, total_duration_display: total ? formatAlbumDuration(total) : '',
    cover_preview_url: String(release.cover_thumbnail_url || release.cover_url || ''),
    remote_release_cover_url: String(release.cover_url || release.cover_thumbnail_url || ''),
    remote_release: true, allowed_actions: {}, musicbrainz_genres: Array.isArray(release.genres) ? release.genres : [],
    external_links: Array.isArray(release.external_links) ? release.external_links : [],
    listen_links: release.listen_links || null,
  };
}
// Album Details' own loader (track-modal-lightbox-helpers.js) reads a release here: it shares one request between
// clicks and keeps what it loaded.
const HOME_RELEASE_KEY = /^(?:home-release:|added-release::)(\d+)$/;
async function loadHomeReleaseDetails(id) {
  const { release } = await fetchHomeJson(`/home/releases/${encodeURIComponent(id)}`);
  if (!release) throw new Error('No release');
  return homeReleaseDetailsAlbum(release);
}
// Owner (2026-12-29): the page opens at the click with all the card knows; only the track list may follow.
function openHomeReleaseDetails(id, { card = null } = {}) {
  const release = findHomeRelease(id);
  const added = card ? getIndexedAlbum(card.dataset.galleryCardKey) : null;
  if (added) homeReleasesState.inLibrary.set(Number(id), true);
  const album = release ? homeReleaseDetailsAlbum(release) : {
    // Only what the card shows: the gallery's album also carries its own library address, which has no track list.
    key: `home-release:${Number(id)}`, name: String(added?.name || ''), album_artist: String(added?.album_artist || ''),
    year: added?.year || '', release_type: added?.release_type || '', cover_preview_url: String(added?.cover_preview_url || ''),
    remote_release_cover_url: String(added?.cover_preview_url || ''), remote_release: true, allowed_actions: {},
  };
  openTrackModal({ ...album, tracks: [], preview_only: true }, { originCardKey: card?.dataset.galleryCardKey || album.key });
}
// A pointer resting on a release's card, or a finger landing on it, reads its track list before the click: two at a
// time, and only the last card of a quick move over many.
const HOME_RELEASE_WARM_LOADS = 2;
const homeReleaseWarm = { card: null, active: 0, next: '' };
function warmHomeRelease(id) {
  if (homeReleaseWarm.active >= HOME_RELEASE_WARM_LOADS) { homeReleaseWarm.next = id; return; }
  homeReleaseWarm.active += 1;
  // A failure is shown when the album is opened.
  loadTrackModalAlbumDetails(`home-release:${Number(id)}`).catch(() => {}).finally(() => {
    homeReleaseWarm.active -= 1;
    const next = homeReleaseWarm.next;
    homeReleaseWarm.next = '';
    if (next) warmHomeRelease(next);
  });
}
function bindHomeReleaseWarmth() {
  window.addEventListener('pointerover', (event) => {
    const card = event.target?.closest?.('.album-card, [data-home-album-card]');
    if (!card || card === homeReleaseWarm.card) return;
    homeReleaseWarm.card = card;
    if (card.dataset.homeLocalAlbum) return;
    const id = card.dataset.homeReleaseId || ADDED_RELEASE_KEY.exec(card.dataset.galleryCardKey || '')?.[1];
    if (id) warmHomeRelease(id);
  }, { capture: true, passive: true });
}

/* Add to Library and Remove from Library: a release card's own menu, on right-click and on a long press. */
function ensureHomeReleaseMenu() {
  let menu = document.getElementById('home-release-context-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  menu.id = 'home-release-context-menu';
  menu.className = 'album-card-context-menu';
  menu.hidden = true;
  document.body.appendChild(menu);
  menu.addEventListener('click', (event) => {
    const action = event.target.closest?.('[data-home-release-action]');
    if (!action || action.disabled) return;
    const id = Number(menu.dataset.homeReleaseId);
    hideHomeReleaseMenu();
    void setHomeReleaseInLibrary(id, action.dataset.homeReleaseAction === 'add');
  });
  return menu;
}
function hideHomeReleaseMenu() {
  const menu = document.getElementById('home-release-context-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  menu.scrollOrigin = null;
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
}
// The want list also holds albums whose files the library has; taking one off it leaves those files alone.
function releaseListName() {
  const query = typeof state === 'undefined' ? '' : String(state?.view?.query || '');
  return query.trim().toLowerCase() === ':want' ? 'want list' : 'Library';
}
function showHomeReleaseMenu(x, y, id, release = findHomeRelease(id)) {
  if (!release) return false;
  // An album only others want can be added to your own list, and taken out by whoever may remove for everyone.
  const items = [
    release.added !== true && homeReleasesAllowed('add') ? ['add', 'Add to Library'] : null,
    release.can_remove === true ? ['remove', `Remove from ${releaseListName()}`] : null,
  ].filter(Boolean);
  if (!items.length) { hideHomeReleaseMenu(); return false; }
  if (typeof hideAlbumCardContextMenu === 'function') hideAlbumCardContextMenu();
  const menu = ensureHomeReleaseMenu();
  menu.dataset.homeReleaseId = String(Number(id));
  menu.innerHTML = items.map(([action, label]) => `<button type="button" class="album-card-context-menu-item" data-home-release-action="${action}">${label}</button>`).join('');
  menu.hidden = false;
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, hideHomeReleaseMenu);
  recordPointerMenuScrollOrigin(menu, x, y);
  placePointerMenu(menu, x, y);
  return true;
}
// Beside the name of an album no file of the library holds (Album Details, desktop and phone; owner, 2026-12-30).
function homeReleaseShelfHtml(albumKey) {
  const id = Number(HOME_RELEASE_KEY.exec(String(albumKey || ''))?.[1]);
  const inLibrary = homeReleasesState.inLibrary.get(id);
  if (inLibrary !== true && (inLibrary !== false || !homeReleasesAllowed('add'))) return '';
  return ButtonComponent.renderShelf({ inLibrary, removable: homeReleasesAllowed('remove'), attributes: { 'data-home-release-shelf': String(id) } });
}
// A press puts the album on the shelf, and the next one takes it off again (owner, 2027-01-01).
async function toggleHomeReleaseOnShelf(button) {
  const id = Number(button.dataset.homeReleaseShelf);
  const add = homeReleasesState.inLibrary.get(id) !== true;
  if (button.getAttribute('aria-busy') === 'true' || !homeReleasesAllowed(add ? 'add' : 'remove')) return;
  const show = inLibrary => ButtonComponent.markShelf(button, { inLibrary, removable: homeReleasesAllowed('remove') });
  button.setAttribute('aria-busy', 'true');
  homeReleasesState.inLibrary.set(id, add);
  show(add);
  show(await setHomeReleaseInLibrary(id, add) ? add : !add);
  button.removeAttribute('aria-busy');
}
async function setHomeReleaseInLibrary(id, add) {
  try {
    const payload = await fetchHomeJson(`/home/releases/${encodeURIComponent(id)}/library`, { method: add ? 'POST' : 'DELETE' });
    const known = { added: payload.added === true, can_remove: payload.added === true && payload.can_remove === true };
    homeReleasesState.inLibrary.set(Number(id), known.added);
    for (const section of ['new', 'upcoming']) {
      const release = homeReleasesState[section].releases?.find(candidate => Number(candidate.id) === Number(id));
      if (!release) continue;
      Object.assign(release, known);
      renderHomeReleases(section);
    }
    for (const listed of [...(homeReleasesState.reviews.reviews || []), ...(homeReleasesState.shops.albums || [])]) {
      if (Number(listed.release_id) === Number(id)) Object.assign(listed, known);
    }
    refreshGalleryAfterReleaseChange();
    showToast(add ? 'Added to your library.' : `Removed from your ${releaseListName().toLowerCase()}.`, 'success', 2600);
    return true;
  } catch (_error) {
    homeReleasesState.inLibrary.set(Number(id), !add);
    showToast(add ? 'Unable to add this release.' : 'Unable to remove this release.', 'error', 3200);
    return false;
  }
}
function homeReleaseCardId(target) {
  const card = target?.closest?.('.home-release-card[data-home-release-id], [data-home-album-card][data-home-release-id]:not([data-home-local-album])');
  return card && homeReleasesState.host?.contains(card) ? card.dataset.homeReleaseId : '';
}
function clearHomeReleaseLongPress() {
  if (homeReleasesState.longPress?.timer) clearTimeout(homeReleasesState.longPress.timer);
  homeReleasesState.longPress = null;
}

// A member added, removed or switched a site (release-sites.js): Reviews and Shop editions follow their sites.
function refreshHomeAfterSiteChange() {
  // The next album opened asks for its reviews again: another site may be among them now.
  albumDetailsReviews.key = '';
  for (const section of ['reviews', 'shops']) {
    homeReleasesState[section].status = 'idle';
    if (homeReleasesState.shown && homeReleasesState.section === section) showHomeSection(section);
  }
}

// New and Upcoming open again with the genres the member is interested in now.
function refreshHomeAfterGenreChange() {
  for (const section of ['new', 'upcoming']) {
    Object.assign(homeReleasesState[section], { status: 'idle', selected: null });
    if (homeReleasesState.shown && homeReleasesState.section === section) showHomeSection(section);
  }
}

/* Shop editions: one framed block per album, sorted and filtered here. */
function homeShopAlbumKey(album) {
  return `${album.artist}|${album.title}|${album.date}`;
}
function homeShopSortName(value) {
  return String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/^(the|a)\s+/i, '').toLowerCase();
}
function homeShopDateLabel(value) {
  const parts = releaseDateHeaderParts(value, /^\d{4}-\d{2}-\d{2}$/.test(String(value || '')) ? 'day' : /^\d{4}-\d{2}$/.test(String(value || '')) ? 'month' : 'year');
  return parts ? parts.label : String(value || '');
}
function homeShopToday() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
}
// The albums the filters keep, each with the editions the format filter keeps, in the chosen order.
function selectHomeShopAlbums(albums, { sort, turned, format, availability }, today = homeShopToday()) {
  const pattern = (HOME_SHOP_FORMATS.find(([key]) => key === format) || HOME_SHOP_FORMATS[0])[2];
  const upcoming = album => String(album.date || '') > today;
  const kept = (Array.isArray(albums) ? albums : []).map(album => ({
    ...album,
    editions: (Array.isArray(album.editions) ? album.editions : []).filter(edition => !pattern || pattern.test(String(edition.format || ''))),
  })).filter(album => album.editions.length
    && (availability === 'all' || (availability === 'preorder') === upcoming(album)));
  const byDate = (left, right) => {
    // Pre-orders first, the soonest first; then what is out, the newest first.
    const leftUpcoming = upcoming(left), rightUpcoming = upcoming(right);
    if (leftUpcoming !== rightUpcoming) return leftUpcoming ? -1 : 1;
    const order = String(left.date || '').localeCompare(String(right.date || ''));
    return (leftUpcoming ? order : -order) || homeShopSortName(left.artist).localeCompare(homeShopSortName(right.artist));
  };
  const order = sort === 'artist' ? (left, right) => homeShopSortName(left.artist).localeCompare(homeShopSortName(right.artist)) || byDate(left, right) : byDate;
  kept.sort(order);
  // Under Shop it is the shops that are turned round (groupHomeShopAlbums).
  return turned && sort !== 'shop' ? kept.reverse() : kept;
}
// Under Shop, an album is listed once under every shop that sells one of its editions, with those editions only.
function groupHomeShopAlbums(albums, turned = false) {
  const groups = new Map();
  for (const album of albums) {
    for (const edition of album.editions) {
      for (const shop of Array.isArray(edition.shops) ? edition.shops : []) {
        const name = String(shop.shop || '').trim() || 'Shop';
        if (!groups.has(name)) groups.set(name, new Map());
        const listed = groups.get(name);
        const key = homeShopAlbumKey(album);
        if (!listed.has(key)) listed.set(key, { ...album, editions: [] });
        listed.get(key).editions.push({ ...edition, shops: [shop] });
      }
    }
  }
  return [...groups].sort(([left], [right]) => homeShopSortName(left).localeCompare(homeShopSortName(right)) * (turned ? -1 : 1))
    .map(([shop, listed]) => ({ shop, albums: [...listed.values()] }));
}
function buildHomeShopAlbumHtml(album, scope = '') {
  const key = `${scope}|${homeShopAlbumKey(album)}`;
  const expanded = homeReleasesState.shops.expanded.has(key);
  const image = String(album.image_url || '').trim();
  const cover = buildAlbumArtboxHtml({
    state: image ? 'ready' : 'empty', label: `Album cover for ${album.title || ''}`,
    coverHtml: homeCoverImageHtml(image),
  });
  // Many shops name an edition by its format alone ("CD", "CD"): the format then says it once.
  const plain = value => String(value || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  const editions = album.editions.map((edition, index) => {
    const name = plain(edition.name) === plain(edition.format) ? '' : edition.name;
    const links = (Array.isArray(edition.shops) ? edition.shops : []).filter(shop => /^https?:\/\//i.test(String(shop.url || '')))
      .map(buildHomeShopTagHtml).join('');
    return `<li class="home-shop-edition"${!expanded && index >= HOME_SHOP_VISIBLE_EDITIONS ? ' hidden' : ''}><span class="home-shop-edition__format">${escapeHtml(edition.format || '')}</span><span class="home-shop-edition__name">${escapeHtml(name || '')}</span><span class="home-shop-edition__shops">${links}</span></li>`;
  }).join('');
  const more = album.editions.length - HOME_SHOP_VISIBLE_EDITIONS;
  const moreButton = more > 0 && !expanded
    ? ButtonComponent.renderButton({ size: 'small', label: `${more} more`, attributes: { 'data-home-shop-more': key } }) : '';
  const opens = Boolean(album.album_key || album.release_id);
  const openAttributes = `${album.release_id ? ` data-home-release-id="${Number(album.release_id)}"` : ''}${album.album_key ? ` data-home-local-album="${escapeHtml(album.album_key)}"` : ''}`;
  const openButton = opens ? ButtonComponent.renderButton({ size: 'small', label: 'Album page', className: 'ui-button--sleeve home-shop-album__open', attributes: { 'data-home-album-open': '1' } }) : '';
  return `<article class="home-shop-album"${opens ? ` data-home-album-card${openAttributes}` : ''}><div class="home-shop-album__identity"><div class="home-shop-album__cover"${opens ? ' data-home-album-open' : ''}>${cover}</div><div class="home-shop-album__text"><strong class="home-shop-album__title">${escapeHtml(album.title || '')}</strong><span class="home-shop-album__artist">${escapeHtml(album.artist || '')}</span><span class="home-shop-album__date">${escapeHtml(homeShopDateLabel(album.date))}</span>${openButton}</div></div><div class="home-shop-album__editions"><ul>${editions}</ul>${moreButton}</div></article>`;
}
// Owner (2026-12-29): a section's search, sort and filters stand in the header, to the right of the tabs.
function buildHomeSectionControlsHtml() {
  const controls = { recent: () => buildHomeSearchHtml('recent', 'Search recent albums'), new: () => buildHomeSearchHtml('new', 'Search new releases'), upcoming: () => buildHomeSearchHtml('upcoming', 'Search upcoming releases'), shops: buildHomeShopControlsHtml, reviews: buildHomeReviewControlsHtml };
  const tabs = homeSectionTabs().map(tab => tab.key);
  return Object.entries(controls).filter(([section]) => tabs.includes(section)).map(([section, build]) => `<div class="home-section-controls" data-home-controls="${section}"${section === homeReleasesState.section ? '' : ' hidden'}>${build()}</div>`).join('');
}
function buildHomeShopControlsHtml() {
  return buildHomeSearchHtml('shops', 'Search shop editions') + buildHomeDropdownsHtml('home-shop-format', 'home-shop-availability', 'home-shop-order');
}
function renderHomeShops() {
  const panel = homeReleasesState.host?.querySelector('[data-home-section="shops"]');
  const shops = homeReleasesState.shops;
  if (!panel) return;
  if (!shops.albums) {
    panel.innerHTML = buildHomeStatusHtml(shops.status, '');
    return;
  }
  const albums = selectHomeShopAlbums(shops.albums.filter(album => homeNameMatches(album, shops.query)), shops);
  countHomeAlbums('shops', albums);
  let body;
  if (!albums.length) body = buildHomeStatusHtml('empty', shops.albums.length ? 'No editions match.' : 'No shop editions yet.');
  else if (shops.sort === 'shop') {
    body = groupHomeShopAlbums(albums, shops.turned).map(group => `<section class="home-shop-group"><div class="gallery-divider"><span>${escapeHtml(group.shop)}</span><span class="gallery-divider__line"></span><span>${escapeHtml(galleryMainPlural(group.albums.length, 'album'))}</span></div>${group.albums.map(album => buildHomeShopAlbumHtml(album, group.shop)).join('')}</section>`).join('');
  } else body = albums.map(album => buildHomeShopAlbumHtml(album)).join('');
  panel.innerHTML = `<div class="home-shop-list">${body}</div>`;
}
async function loadHomeShops() {
  const shops = homeReleasesState.shops;
  const request = ++shops.request;
  shops.status = 'loading';
  renderHomeShops();
  try {
    const payload = await fetchHomeJson('/home/shop-editions');
    if (request !== shops.request) return;
    shops.albums = Array.isArray(payload.albums) ? payload.albums : [];
    shops.status = 'ready';
  } catch (_error) {
    if (request !== shops.request) return;
    shops.albums = null;
    shops.status = 'failed';
  }
  renderHomeShops();
}

/* The page: one section shown at a time, loaded when first shown. */
function homeSectionLoaded(section) {
  const sectionState = homeReleasesState[section];
  return sectionState.status === 'loading' || sectionState.status === 'ready';
}
function showHomeSection(section) {
  if (!homeSectionTabs().some(tab => tab.key === section)) return;
  closeExtendedDropdown();
  homeReleasesState.section = section;
  homeReleasesState.host?.querySelectorAll('[data-home-controls]').forEach((controls) => { controls.hidden = controls.dataset.homeControls !== section; });
  keepHomeSearchInView();
  syncHomeSummary();
  if (!homeReleasesState.shown || homeSectionLoaded(section)) return;
  if (section === 'recent') void loadHomeRecent();
  else if (section === 'shops') void loadHomeShops();
  else if (section === 'reviews') void loadHomeReviews();
  else void loadHomeReleases(section);
}
// The header scrolls away down to the row of the section's search, which stays (owner, 2026-12-30): on web that is the
// whole one-row header, on a phone only its last row.
function keepHomeSearchInView() {
  const bar = homeReleasesState.host?.querySelector('[data-gallery-bar-instance="gallery"]');
  const controls = bar?.querySelector('.home-section-controls:not([hidden])');
  if (!bar) return;
  fitHomeControls();
  // The header takes its final rows after the section is shown, and others with the window's width.
  if (!bar.homeSearchObserver && typeof ResizeObserver === 'function') {
    bar.homeSearchObserver = new ResizeObserver(keepHomeSearchInView);
    bar.homeSearchObserver.observe(bar);
  }
  bar.classList.toggle('home-bar-stays', Boolean(controls));
  if (controls) bar.style.setProperty('--home-bar-gone', `${Math.round(bar.getBoundingClientRect().top - controls.getBoundingClientRect().top) + 6}px`);
}
// The section's controls stand beside the tabs. Too narrow, they give up their words one by one before the tabs are cut;
// where that is not enough, and on a phone, they take a row of their own. An empty search counts as open on web, so
// opening it moves nothing; beside dropdowns without words it opens less wide (is-tight).
const HOME_SEARCH_WIDTH = 210;
const HOME_TIGHT_SEARCH_WIDTH = 150;
function fitHomeControls() {
  const bar = homeReleasesState.host?.querySelector('[data-gallery-bar-instance="gallery"]');
  const tabs = bar?.querySelector('.gallery-bar__home-tabs > .in-page-tabs');
  if (!tabs) return;
  const controls = bar.querySelector('.home-section-controls:not([hidden])');
  const phone = usesMobilePageLayout();
  const dropdowns = [...(controls?.querySelectorAll('.extended-dropdown') || [])];
  const beside = homeReleasesState.section === 'recent' ? [...bar.querySelectorAll('.gallery-bar__home-period .extended-dropdown')] : [];
  const tighten = tight => controls?.classList.toggle('is-tight', tight);
  const spare = () => {
    const search = controls?.querySelector('.home-section-search')?.offsetWidth;
    return search ? Math.max(0, (controls.classList.contains('is-tight') ? HOME_TIGHT_SEARCH_WIDTH : HOME_SEARCH_WIDTH) - search) : 0;
  };
  const besideTabs = () => [...tabs.children].reduce((right, tab) => Math.max(right, tab.offsetLeft + tab.offsetWidth), 0) - tabs.offsetLeft + spare() <= tabs.clientWidth;
  controls?.classList.toggle('takes-row', phone);
  tighten(phone);
  // On a phone Recent's two stand on the name's line: the order is its drawing alone.
  if (phone) fitExtendedDropdowns(beside, () => beside.some(dropdown => dropdown.classList.contains('is-compact')));
  else {
    for (const dropdown of [...beside, ...dropdowns]) dropdown.classList.remove('is-compact');
    if (!besideTabs()) {
      tighten(true);
      if (!fitExtendedDropdowns([...beside, ...dropdowns], besideTabs)) {
        controls?.classList.add('takes-row');
        tighten(false);
      }
    }
  }
  if (controls?.classList.contains('takes-row')) fitExtendedDropdowns(dropdowns, () => controls.scrollWidth <= controls.clientWidth);
}
function handleHomeReleasesClick(event) {
  const target = event.target;
  const shelf = target.closest?.('[data-home-release-shelf]');
  if (shelf) { event.preventDefault(); void toggleHomeReleaseOnShelf(shelf); return; }
  const host = homeReleasesState.host;
  if (!host?.contains(target)) return;
  const tab = target.closest('#mobile-recents-navigation [data-in-page-tab]');
  if (tab && !tab.disabled) { showHomeSection(tab.dataset.inPageTab); return; }
  const genre = target.closest('[data-home-release-genre]');
  if (genre) {
    const section = genre.closest('[data-home-section]')?.dataset.homeSection;
    const sectionState = homeReleasesState[section];
    if (!sectionState) return;
    const name = genre.dataset.homeReleaseGenre;
    const chosen = sectionState.selected || [];
    sectionState.selected = !name ? [] : chosen.includes(name) ? chosen.filter(value => value !== name) : [...chosen, name];
    void loadHomeReleases(section);
    return;
  }
  const more = target.closest('[data-home-shop-more]');
  if (more) {
    homeReleasesState.shops.expanded.add(more.dataset.homeShopMore);
    renderHomeShops();
    return;
  }
  if (target.closest('[data-home-reviews-more]')) { void loadHomeReviews({ more: true }); return; }
  if (target.closest('.home-review-older') && handleOlderReviewYearClick(target)) return;
  const album = target.closest('[data-home-album-card]');
  if (album) {
    // A review's or a shop's album: a link keeps its own address, a review card opens from anywhere, a shop's row
    // from its cover and its button.
    if (target.closest('a[href]')) { event.stopImmediatePropagation(); return; }
    if (album.matches('.home-shop-album') && !target.closest('[data-home-album-open]')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (homeReleasesState.swallowClickId && homeReleasesState.swallowClickId === album.dataset.homeReleaseId) { homeReleasesState.swallowClickId = ''; return; }
    openHomeAlbum(album);
    return;
  }
  const releaseId = homeReleaseCardId(target);
  if (releaseId) {
    // A release card is not a library album: the gallery's own card handlers never see its clicks.
    event.preventDefault();
    event.stopImmediatePropagation();
    if (homeReleasesState.swallowClickId === releaseId) { homeReleasesState.swallowClickId = ''; return; }
    openHomeReleaseDetails(releaseId);
  }
}
function bindHomeReleases() {
  if (homeReleasesState.bound) return;
  homeReleasesState.bound = true;
  window.addEventListener('click', handleHomeReleasesClick, true);
  window.addEventListener('input', handleHomeSearchInput, true);
  window.addEventListener('focusin', handleHomeSearchFocus, true);
  window.addEventListener('focusout', handleHomeSearchFocus, true);
  window.addEventListener('click', handleHomeSearchFocus, true);
  window.addEventListener('contextmenu', (event) => {
    const recentCard = event.target.closest?.('[data-home-recent-grid] .album-card, .home-review-card[data-home-local-album]');
    if (recentCard) {
      hideHomeReleaseMenu();
      event.preventDefault();
      event.stopImmediatePropagation();
      void showHomeRecentMenu(event.clientX, event.clientY, recentCard);
      return;
    }
    const id = homeReleaseCardId(event.target);
    if (!id) { hideHomeReleaseMenu(); return; }
    event.preventDefault();
    event.stopImmediatePropagation();
    // A long press that already opened the menu is the same request.
    if (homeReleasesState.longPress?.opened) return;
    showHomeReleaseMenu(event.clientX, event.clientY, id);
  }, true);
  window.addEventListener('pointerdown', (event) => {
    homeReleasesState.recentMenuRequest += 1;
    const menu = document.getElementById('home-release-context-menu');
    if (menu && !menu.hidden && !menu.contains(event.target)) hideHomeReleaseMenu();
    clearHomeReleaseLongPress();
    const id = String(event.pointerType || '').toLowerCase() === 'touch' && event.isPrimary !== false ? homeReleaseCardId(event.target) : '';
    if (!id) return;
    const gesture = { id, pointerId: event.pointerId, x: Number(event.clientX) || 0, y: Number(event.clientY) || 0, opened: false, timer: 0 };
    gesture.timer = setTimeout(() => {
      if (homeReleasesState.longPress !== gesture) return;
      gesture.timer = 0;
      gesture.opened = showHomeReleaseMenu(gesture.x, gesture.y, gesture.id);
      // The finger lifting after the menu opened is not a tap on the card.
      if (gesture.opened) homeReleasesState.swallowClickId = gesture.id;
    }, HOME_RELEASE_LONG_PRESS_MS);
    homeReleasesState.longPress = gesture;
  }, true);
  window.addEventListener('pointermove', (event) => {
    const gesture = homeReleasesState.longPress;
    if (!gesture || gesture.pointerId !== event.pointerId || gesture.opened) return;
    if (Math.hypot((Number(event.clientX) || 0) - gesture.x, (Number(event.clientY) || 0) - gesture.y) > HOME_RELEASE_LONG_PRESS_MOVE_PX) clearHomeReleaseLongPress();
  }, true);
  for (const type of ['pointerup', 'pointercancel']) {
    window.addEventListener(type, (event) => {
      const gesture = homeReleasesState.longPress;
      if (!gesture || gesture.pointerId !== event.pointerId) return;
      const opened = gesture.opened;
      clearHomeReleaseLongPress();
      if (opened) setTimeout(() => { homeReleasesState.swallowClickId = ''; }, 400);
    }, true);
  }
  window.addEventListener('keydown', (event) => { if (event.key === 'Escape') hideHomeReleaseMenu(); }, true);
  window.addEventListener('scroll', (event) => {
    const menu = document.getElementById('home-release-context-menu');
    if (menu && !menu.hidden && pointerMenuScrolledSinceOpen(menu, event)) hideHomeReleaseMenu();
  }, true);
  // The countdown's style, changed in Settings, redraws the date headers.
  window.addEventListener('album-haven:release-countdown-change', () => {
    for (const section of ['new', 'upcoming']) if (homeReleasesState[section].releases) renderHomeReleases(section);
  });
}

// Home was shown or hidden (mobile-home.js). Shown, the selected section loads if it has not, and the
// gallery's countdowns rest; hidden, they run again.
function syncHomeReleases(host, show) {
  homeReleasesState.host = host || homeReleasesState.host;
  if (homeReleasesState.shown === Boolean(show)) return;
  homeReleasesState.shown = Boolean(show);
  if (!show) {
    hideHomeReleaseMenu();
    clearHomeReleaseLongPress();
    syncAddedReleaseCountdowns();
    return;
  }
  bindHomeReleases();
  stopReleaseCountdownTimer();
  showHomeSection(homeReleasesState.section);
  void refreshHomeRecentFromLastfm();
}

/* Added albums in the gallery: a card whose album is `added-release::<id>` (added_release_gallery.py). It has no
   files, so the gallery's own open, menu and long press never see it: it opens the release's details and offers
   the release's own menu. */
const ADDED_RELEASE_KEY = /^added-release::(\d+)$/;
function addedReleaseId(album) {
  return album?.inventory_status === 'added' ? ADDED_RELEASE_KEY.exec(String(album.key || ''))?.[1] || '' : '';
}
// Only a date known to the day counts down, until the album is out.
function addedReleaseCountdownTarget(album) {
  const date = String(album?.release_date || '');
  const target = /^\d{4}-\d{2}-\d{2}$/.test(date) ? releaseDateLocalMidnight(date) : NaN;
  return target > Date.now() ? target : 0;
}
function addedReleaseCardRenderKey(album) {
  if (!addedReleaseId(album)) return [];
  const target = addedReleaseCountdownTarget(album);
  const preference = target ? readReleaseCountdownPreference() : null;
  return [target, preference?.style || '', preference?.position || ''];
}
function decorateAddedReleaseCardHtml(html, album) {
  // With no track list yet, the type stands where the track count would be, as on Home.
  if (!Number(album.track_count_preview)) {
    const type = String(album.release_type || 'Album');
    html = html.replace(/<span class="track-count">[^<]*<\/span>/, `<span class="track-count">${escapeHtml(type.length > 2 ? type[0].toUpperCase() + type.slice(1).toLowerCase() : type)}</span>`);
  }
  return withReleaseCountdown(html, html.includes('data-gallery-display="cards"') ? addedReleaseCountdownTarget(album) : 0);
}
// A card with the countdown to its album's day, where Settings place it; without a day to come, the card as it is.
function withReleaseCountdown(html, target, preference = null) {
  if (!target) return html;
  const { style, position } = preference || readReleaseCountdownPreference();
  const positionClass = { under: 'rc-under', bottom: 'rc-bottom-bar', over: 'rc-over' }[position];
  const card = html.replace('<section class="album-card', `<section class="album-card has-release-countdown ${positionClass}`);
  const bar = buildReleaseCountdownHtml(style, target);
  return position === 'bottom' ? card.replace(/<\/section>\s*$/, `${bar}</section>`) : card.replace('</button>', `</button>${bar}`);
}
// Called after the gallery draws cards. While Home is shown the gallery is not, so its countdowns rest.
function syncAddedReleaseCountdowns(root = document.getElementById('artist-groups')) {
  if (homeReleasesState.shown || !root?.querySelector?.('.release-countdown[data-release-countdown]')) return;
  drawReleaseCountdowns(root);
  const gallery = document.getElementById('artist-groups') || root;
  if (releaseCountdownTimerRoot !== gallery) startReleaseCountdownTimer(gallery);
}
// The gallery and its artist tree already hold the change on the server; the page asks for them again.
function refreshGalleryAfterReleaseChange() {
  if (typeof refreshCurrentViewAfterBackgroundCompletion !== 'function') return;
  void Promise.resolve(refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true })).catch(() => {});
}
const addedReleaseGesture = { timer: 0, pointerId: null, x: 0, y: 0, opened: false, menuRequest: 0 };
async function showAddedReleaseMenu(x, y, id) {
  const request = ++addedReleaseGesture.menuRequest;
  try {
    // Whose want it is, and who may remove it, is the server's answer for this account, never a part of the shared gallery.
    const { release } = await fetchHomeJson(`/home/releases/${encodeURIComponent(id)}`);
    if (request === addedReleaseGesture.menuRequest && release) showHomeReleaseMenu(x, y, id, release);
  } catch (_error) {
    if (request === addedReleaseGesture.menuRequest) showToast('Unable to load this release.', 'error', 3200);
  }
}
function clearAddedReleaseLongPress() {
  if (addedReleaseGesture.timer) clearTimeout(addedReleaseGesture.timer);
  addedReleaseGesture.timer = 0;
  addedReleaseGesture.pointerId = null;
}
function bindAddedReleaseCards() {
  const cardOf = event => event.target?.closest?.('.album-card[data-gallery-card-key^="added-release::"]') || null;
  const idOf = card => ADDED_RELEASE_KEY.exec(card.dataset.galleryCardKey)?.[1] || '';
  const claim = (event) => { event.preventDefault(); event.stopImmediatePropagation(); };
  window.addEventListener('click', (event) => {
    const card = cardOf(event);
    if (!card) return;
    claim(event);
    if (addedReleaseGesture.opened) { addedReleaseGesture.opened = false; return; }
    openHomeReleaseDetails(idOf(card), { card });
  }, true);
  window.addEventListener('contextmenu', (event) => {
    const card = cardOf(event);
    if (!card) return;
    claim(event);
    // A long press that already opened the menu is the same request.
    if (!addedReleaseGesture.opened) void showAddedReleaseMenu(event.clientX, event.clientY, idOf(card));
  }, true);
  window.addEventListener('pointerdown', (event) => {
    const menu = document.getElementById('home-release-context-menu');
    if (menu && !menu.hidden && !menu.contains(event.target)) hideHomeReleaseMenu();
    clearAddedReleaseLongPress();
    addedReleaseGesture.opened = false;
    addedReleaseGesture.menuRequest += 1;
    const card = cardOf(event);
    if (!card || String(event.pointerType || '').toLowerCase() !== 'touch' || event.isPrimary === false) return;
    Object.assign(addedReleaseGesture, { pointerId: event.pointerId, x: Number(event.clientX) || 0, y: Number(event.clientY) || 0 });
    addedReleaseGesture.timer = setTimeout(() => {
      addedReleaseGesture.timer = 0;
      addedReleaseGesture.opened = true;
      void showAddedReleaseMenu(addedReleaseGesture.x, addedReleaseGesture.y, idOf(card));
    }, HOME_RELEASE_LONG_PRESS_MS);
  }, true);
  window.addEventListener('pointermove', (event) => {
    if (addedReleaseGesture.pointerId !== event.pointerId || !addedReleaseGesture.timer) return;
    if (Math.hypot((Number(event.clientX) || 0) - addedReleaseGesture.x, (Number(event.clientY) || 0) - addedReleaseGesture.y) > HOME_RELEASE_LONG_PRESS_MOVE_PX) clearAddedReleaseLongPress();
  }, true);
  for (const type of ['pointerup', 'pointercancel']) window.addEventListener(type, clearAddedReleaseLongPress, true);
  window.addEventListener('keydown', (event) => { if (event.key === 'Escape') hideHomeReleaseMenu(); }, true);
  window.addEventListener('scroll', (event) => {
    const menu = document.getElementById('home-release-context-menu');
    if (menu && !menu.hidden && pointerMenuScrolledSinceOpen(menu, event)) hideHomeReleaseMenu();
  }, true);
  // A changed countdown style or position is part of the card's render key, so the cards are drawn again.
  window.addEventListener('album-haven:release-countdown-change', () => {
    if (!homeReleasesState.shown && document.querySelector('#artist-groups .has-release-countdown') && typeof renderArtistGroups === 'function') renderArtistGroups({ preserveScroll: true });
  });
}
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  bindAddedReleaseCards();
  bindHomeReleaseWarmth();
}
