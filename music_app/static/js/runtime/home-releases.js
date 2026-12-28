/* Home's sections (mobile-home.js owns the page): Recent, New releases, Upcoming releases, Shop editions and Reviews.
   Each section asks the server when it is first shown; a filter or period change asks for that section alone. */
const HOME_RECENT_PERIODS = Object.freeze([['week', 'Last week'], ['month', 'Last month'], ['half_year', 'Last 6 months'], ['year', 'Last year']]);
const HOME_SHOP_SORTS = Object.freeze([['date', 'Release date'], ['artist', 'Artist'], ['shop', 'Shop']]);
const HOME_SHOP_FORMATS = Object.freeze([['all', 'All', null], ['vinyl', 'Vinyl', /LP|vinyl/i], ['cd', 'CD', /CD/i], ['video', 'Blu-ray & DVD', /Blu-?ray|DVD/i]]);
const HOME_SHOP_VISIBLE_EDITIONS = 5;
const HOME_RELEASE_LONG_PRESS_MS = 500;
const HOME_RELEASE_LONG_PRESS_MOVE_PX = 12;

const homeReleasesState = {
  host: null,
  bound: false,
  shown: false,
  section: 'recent',
  recent: { period: 'week', albums: null, status: 'idle', request: 0 },
  new: { releases: null, genres: [], selected: [], status: 'idle', request: 0 },
  upcoming: { releases: null, genres: [], selected: [], status: 'idle', request: 0 },
  shops: { albums: null, status: 'idle', request: 0, sort: 'date', format: 'all', availability: 'all', expanded: new Set() },
  reviews: { reviews: null, status: 'idle', request: 0 },
  details: new Map(),
  detailsLoads: new Map(),
  recentMenuRequest: 0,
  longPress: null,
  swallowClickId: '',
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
      { key: 'shops', label: 'Shop editions', panelId: 'mobile-home-shops' },
      { key: 'reviews', label: 'Reviews', panelId: 'mobile-home-reviews' });
  }
  return tabs;
}

// The shared small dropdown: a readonly combobox whose menu (index.html) opens through openGalleryMainSurface.
function buildHomeDropdownHtml({ id, menuId, label, value }) {
  return `<div class="ui-dropdown-control ui-dropdown-control--small home-section-dropdown"><input id="${escapeHtml(id)}" type="text" value="${escapeHtml(value)}" readonly role="combobox" aria-label="${escapeHtml(label)}" aria-haspopup="menu" aria-controls="${escapeHtml(menuId)}" aria-expanded="false" autocomplete="off" data-home-dropdown="${escapeHtml(menuId)}"></div>`;
}

function homeChoiceLabel(choices, key) {
  return (choices.find(([value]) => value === key) || choices[0])[1];
}

// What Recent shows above the Top lists, and the panels of the release sections.
function buildHomeRecentListHtml() {
  return `<div class="home-section-bar" data-home-recent-bar>${buildHomeDropdownHtml({ id: 'home-recent-period', menuId: 'home-recent-period-menu', label: 'Recent period', value: homeChoiceLabel(HOME_RECENT_PERIODS, homeReleasesState.recent.period) })}</div><div class="home-section-body" data-home-recent-list></div>`;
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

/* Recent: one flat list, the album played last first. */
function homeRecentCardAlbum(item) {
  const rating = Number(item?.rating);
  const { cover_path: _coverPath, ...album } = item || {};
  return { ...album, preview_only: true, album_preference: Number.isInteger(rating) && rating >= 1 && rating <= 10 ? { rating } : null };
}
function buildHomeRecentCardHtml(item, index) {
  const plays = Math.max(0, Number(item?.play_count) || 0);
  const card = albumCardHtml(homeRecentCardAlbum(item), { displayMode: 'cards', coverPriority: index < 12 ? 'visible' : 'near' });
  // The plays line closes the card's information, under its track count and length.
  return card.replace(/<\/div>\s*<\/section>\s*$/, `<p class="home-recent-plays">${plays} play${plays === 1 ? '' : 's'}</p></div></section>`);
}
function renderHomeRecent() {
  const list = homeReleasesState.host?.querySelector('[data-home-recent-list]');
  if (!list) return;
  const { albums, status } = homeReleasesState.recent;
  if (!albums?.length) {
    list.innerHTML = buildHomeStatusHtml(albums ? 'empty' : status, 'Nothing played in this period.');
    return;
  }
  list.innerHTML = `<div class="album-row mobile-home-grid" data-home-recent-grid>${albums.map(buildHomeRecentCardHtml).join('')}</div>`;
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
    const payload = await fetchHomeJson(`/home/recent-albums?period=${encodeURIComponent(recent.period)}`);
    if (request !== recent.request) return;
    recent.albums = Array.isArray(payload.albums) ? payload.albums : [];
    recent.status = 'ready';
  } catch (_error) {
    if (request !== recent.request) return;
    recent.albums = null;
    recent.status = 'failed';
  }
  renderHomeRecent();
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

/* New and Upcoming releases: cards under date headers, filtered by genre. */
function homeReleaseYear(release) {
  return String(release?.date || '').slice(0, 4);
}
function homeReleaseCountsDown(section, release) {
  return section === 'upcoming' && release?.added === true && release.date_precision === 'day'
    && Number.isFinite(releaseDateLocalMidnight(release.date));
}
function buildHomeReleaseCardHtml(section, release, preference) {
  const id = Number(release.id);
  const title = String(release.title || '');
  const trackCount = Number(release.track_count) || 0;
  const thumbnail = String(release.cover_thumbnail_url || release.cover_url || '').trim();
  const artboxHtml = buildAlbumArtboxHtml({
    state: thumbnail ? 'ready' : 'empty',
    label: `Album cover for ${title}`,
    coverHtml: thumbnail ? `<img loading="lazy" decoding="async" src="${escapeHtml(thumbnail)}" alt="" data-cover-visual-state="ready">` : '',
  });
  let card = buildGalleryCardHtml({
    identity: `home-release:${id}`, renderKey: `home-release:${id}`, albumKey: `home-release:${id}`, albumFallback: '',
    openLabel: `Open ${title}`, title, artist: release.artist, year: homeReleaseYear(release), ratingHtml: '',
    trackCount, lengthDisplay: trackCount ? formatAlbumDuration(Number(release.length_seconds) || 0) : '',
    artboxHtml, sourceCategories: [], displayMode: 'cards',
  });
  // A release with no track list yet names its type where the track count would be.
  if (!trackCount) card = card.replace(/<span class="track-count">[^<]*<\/span>/, `<span class="track-count">${escapeHtml(release.type || 'Album')}</span>`);
  const counts = homeReleaseCountsDown(section, release);
  const position = { under: 'rc-under', bottom: 'rc-bottom-bar', over: 'rc-over' }[preference.position];
  card = card.replace('<section class="album-card"', `<section class="album-card home-release-card${counts ? ` has-release-countdown ${position}` : ''}" data-home-release-id="${id}"${release.added === true ? ' data-home-release-added' : ''}`);
  if (!counts) return card;
  const bar = buildReleaseCountdownHtml(preference.style, releaseDateLocalMidnight(release.date));
  return preference.position === 'bottom'
    ? card.replace(/<\/section>\s*$/, `${bar}</section>`)
    : card.replace('</button>', `</button>${bar}`);
}
function buildHomeGenrePillsHtml(sectionState) {
  if (!sectionState.genres.length) return '';
  const pill = (label, selected, genre) => buildFilterPillHtml({ label, selected, dataAttributes: { 'home-release-genre': genre } });
  return `<div class="home-section-bar home-release-genres" role="group" aria-label="Genres">${pill('All', !sectionState.selected.length, '')}${sectionState.genres.map(genre => pill(genre, sectionState.selected.includes(genre), genre)).join('')}</div>`;
}
function renderHomeReleases(section) {
  const panel = homeReleasesState.host?.querySelector(`[data-home-section="${section}"]`);
  const sectionState = homeReleasesState[section];
  if (!panel) return;
  const pills = buildHomeGenrePillsHtml(sectionState);
  if (!sectionState.releases?.length) {
    panel.innerHTML = pills + buildHomeStatusHtml(sectionState.releases ? 'empty' : sectionState.status,
      section === 'upcoming' ? 'No upcoming releases.' : 'No new releases.');
    return;
  }
  const preference = readReleaseCountdownPreference();
  const groups = [];
  for (const release of sectionState.releases) {
    const key = `${release.date}|${release.date_precision || 'day'}`;
    if (groups.at(-1)?.key !== key) groups.push({ key, date: release.date, precision: release.date_precision || 'day', releases: [] });
    groups.at(-1).releases.push(release);
  }
  panel.style.removeProperty('--home-release-card-height');
  panel.innerHTML = pills + groups.map(group => `<section class="home-release-group"><h3 class="home-release-date">${buildReleaseDateHeaderHtml(preference.style, group.date, group.precision) || escapeHtml(group.date)}<span class="gallery-divider__line" aria-hidden="true"></span></h3><div class="album-row mobile-home-grid">${group.releases.map(release => buildHomeReleaseCardHtml(section, release, preference)).join('')}</div></section>`).join('');
  fillReleaseDateHeaders(panel);
  drawReleaseCountdowns(panel);
  // A card that carries a countdown under its cover or at its bottom is taller: every card of the section takes that height.
  let tallest = 0;
  panel.querySelectorAll('.home-release-card').forEach((card) => { tallest = Math.max(tallest, card.offsetHeight || 0); });
  if (tallest && panel.querySelector('.has-release-countdown')) panel.style.setProperty('--home-release-card-height', `${tallest}px`);
}
async function loadHomeReleases(section) {
  const sectionState = homeReleasesState[section];
  const request = ++sectionState.request;
  sectionState.status = 'loading';
  // A filter change keeps the cards already shown until the answer arrives.
  if (!sectionState.releases) renderHomeReleases(section);
  try {
    const genres = sectionState.selected.length ? `&genres=${encodeURIComponent(sectionState.selected.join(','))}` : '';
    const payload = await fetchHomeJson(`/home/releases?tab=${section}${genres}`);
    if (request !== sectionState.request) return;
    sectionState.releases = Array.isArray(payload.releases) ? payload.releases : [];
    // The genre list of an unfiltered answer is the whole list; a filtered answer never shortens it.
    const genreList = Array.isArray(payload.genres) ? payload.genres.map(String) : [];
    sectionState.genres = [...new Set([...(sectionState.selected.length ? sectionState.genres : []), ...genreList])];
    sectionState.status = 'ready';
  } catch (_error) {
    if (request !== sectionState.request) return;
    sectionState.releases = null;
    sectionState.status = 'failed';
  }
  renderHomeReleases(section);
}
function findHomeRelease(id) {
  for (const section of ['upcoming', 'new']) {
    const release = homeReleasesState[section].releases?.find(candidate => Number(candidate.id) === Number(id));
    if (release) return { section, release };
  }
  return null;
}

// A release as the album Album Details draws: its tracks and lengths, nothing to play and no file.
function homeReleaseDetailsAlbum(release) {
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
    remote_release: true, allowed_actions: {},
  };
}
// A second click before the answer waits for the same request.
function loadHomeReleaseDetails(id) {
  const { details, detailsLoads } = homeReleasesState;
  if (!detailsLoads.has(id)) {
    detailsLoads.set(id, fetchHomeJson(`/home/releases/${encodeURIComponent(id)}`).then(({ release }) => {
      if (!release) throw new Error('No release');
      details.set(id, release);
      return release;
    }).finally(() => detailsLoads.delete(id)));
  }
  return detailsLoads.get(id);
}
async function openHomeReleaseDetails(id, { originCardKey = '' } = {}) {
  const known = findHomeRelease(id)?.release;
  try {
    const release = homeReleasesState.details.get(Number(id)) || await loadHomeReleaseDetails(Number(id));
    if (!originCardKey && !homeReleasesState.shown) return;
    openTrackModal(homeReleaseDetailsAlbum({ ...known, ...release }), { originCardKey: originCardKey || `home-release:${Number(id)}` });
  } catch (_error) {
    showToast('Unable to load this release.', 'error', 3200);
  }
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
function showHomeReleaseMenu(x, y, id, release = findHomeRelease(id)?.release) {
  if (!release) return false;
  const item = release.added === true
    ? (release.can_remove === true ? ['remove', 'Remove from Library'] : null)
    : (homeReleasesAllowed('add') ? ['add', 'Add to Library'] : null);
  if (!item) { hideHomeReleaseMenu(); return false; }
  if (typeof hideAlbumCardContextMenu === 'function') hideAlbumCardContextMenu();
  const menu = ensureHomeReleaseMenu();
  menu.dataset.homeReleaseId = String(Number(id));
  menu.innerHTML = `<button type="button" class="album-card-context-menu-item" data-home-release-action="${item[0]}">${item[1]}</button>`;
  menu.hidden = false;
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, hideHomeReleaseMenu);
  recordPointerMenuScrollOrigin(menu, x, y);
  placePointerMenu(menu, x, y);
  return true;
}
async function setHomeReleaseInLibrary(id, add) {
  try {
    const payload = await fetchHomeJson(`/home/releases/${encodeURIComponent(id)}/library`, { method: add ? 'POST' : 'DELETE' });
    for (const section of ['new', 'upcoming']) {
      const release = homeReleasesState[section].releases?.find(candidate => Number(candidate.id) === Number(id));
      if (!release) continue;
      release.added = payload.added === true;
      release.can_remove = release.added && payload.can_remove === true;
      renderHomeReleases(section);
    }
    refreshGalleryAfterReleaseChange();
    showToast(add ? 'Added to your library.' : 'Removed from your library.', 'success', 2600);
  } catch (_error) {
    showToast(add ? 'Unable to add this release.' : 'Unable to remove this release.', 'error', 3200);
  }
}
function homeReleaseCardId(target) {
  const card = target?.closest?.('.home-release-card[data-home-release-id]');
  return card && homeReleasesState.host?.contains(card) ? card.dataset.homeReleaseId : '';
}
function clearHomeReleaseLongPress() {
  if (homeReleasesState.longPress?.timer) clearTimeout(homeReleasesState.longPress.timer);
  homeReleasesState.longPress = null;
}

/* Reviews: gallery cards, newest first, with the reviewer's rating or verdict and a link to the review. */
function buildHomeReviewCardHtml(review) {
  const id = Number(review.id);
  const title = String(review.title || '');
  const image = String(review.image_url || '').trim();
  const artboxHtml = buildAlbumArtboxHtml({
    state: image ? 'ready' : 'empty',
    label: `Album cover for ${title}`,
    coverHtml: image ? `<img loading="lazy" decoding="async" src="${escapeHtml(image)}" alt="" data-cover-visual-state="ready">` : '',
  });
  const posted = new Date(`${review.date}T00:00:00`);
  const day = Number.isFinite(posted.getTime()) ? posted.toLocaleDateString(undefined, { day: 'numeric', month: 'long' }) : '';
  const verdict = String(review.verdict || '').trim();
  const card = buildGalleryCardHtml({
    identity: `home-review:${id}`, renderKey: `home-review:${id}`, albumKey: `home-review:${id}`, albumFallback: '',
    openLabel: `Open the review of ${title}`, title, artist: review.artist, year: '', ratingHtml: '',
    trackCount: 0, lengthDisplay: '', artboxHtml, sourceCategories: [], displayMode: 'cards',
  }).replace(/<span class="track-count">[^<]*<\/span>/, `<span class="track-count">${escapeHtml(day)}</span>`)
    .replace('<section class="album-card"', `<section class="album-card home-review-card" data-home-review-url="${escapeHtml(review.url)}"`);
  const link = `<a class="home-review-link" href="${escapeHtml(review.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(review.site)}${ButtonComponent.renderIconSvg('external', { className: 'home-review-link__icon' })}</a>`;
  return card.replace(/<\/section>\s*$/, `<div class="home-review-foot">${verdict ? `<p class="home-review-verdict">${escapeHtml(verdict)}</p>` : ''}${link}</div></section>`);
}
function renderHomeReviews() {
  const panel = homeReleasesState.host?.querySelector('[data-home-section="reviews"]');
  if (!panel) return;
  const { reviews, status } = homeReleasesState.reviews;
  panel.innerHTML = reviews?.length
    ? `<div class="album-row mobile-home-grid home-review-grid">${reviews.map(buildHomeReviewCardHtml).join('')}</div>`
    : buildHomeStatusHtml(reviews ? 'empty' : status, 'No reviews yet.');
}
async function loadHomeReviews() {
  const section = homeReleasesState.reviews;
  const request = ++section.request;
  section.status = 'loading';
  if (!section.reviews) renderHomeReviews();
  try {
    const payload = await fetchHomeJson('/home/reviews');
    if (request !== section.request) return;
    section.reviews = Array.isArray(payload.reviews) ? payload.reviews : [];
    section.status = 'ready';
  } catch (_error) {
    if (request !== section.request) return;
    section.reviews = null;
    section.status = 'failed';
  }
  renderHomeReviews();
}
// A member added, removed or switched a site (release-sites.js): Reviews and Shop editions follow their sites.
function refreshHomeAfterSiteChange() {
  for (const section of ['reviews', 'shops']) {
    homeReleasesState[section].status = 'idle';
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
function selectHomeShopAlbums(albums, { sort, format, availability }, today = homeShopToday()) {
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
  if (sort === 'artist') {
    return kept.sort((left, right) => homeShopSortName(left.artist).localeCompare(homeShopSortName(right.artist)) || byDate(left, right));
  }
  return kept.sort(byDate);
}
// Under Shop, an album is listed once under every shop that sells one of its editions, with those editions only.
function groupHomeShopAlbums(albums) {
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
  return [...groups].sort(([left], [right]) => homeShopSortName(left).localeCompare(homeShopSortName(right)))
    .map(([shop, listed]) => ({ shop, albums: [...listed.values()] }));
}
function buildHomeShopAlbumHtml(album, scope = '') {
  const key = `${scope}|${homeShopAlbumKey(album)}`;
  const expanded = homeReleasesState.shops.expanded.has(key);
  const image = String(album.image_url || '').trim();
  const cover = buildAlbumArtboxHtml({
    state: image ? 'ready' : 'empty', label: `Album cover for ${album.title || ''}`,
    coverHtml: image ? `<img loading="lazy" decoding="async" src="${escapeHtml(image)}" alt="">` : '',
  });
  const editions = album.editions.map((edition, index) => {
    const links = (Array.isArray(edition.shops) ? edition.shops : []).filter(shop => /^https?:\/\//i.test(String(shop.url || '')))
      .map(shop => `<a class="button ui-button ui-button--secondary ui-button--small" href="${escapeHtml(shop.url)}" target="_blank" rel="noopener noreferrer"><span class="ui-button__content">${escapeHtml(shop.shop || 'Shop')}</span></a>`).join('');
    return `<li class="home-shop-edition"${!expanded && index >= HOME_SHOP_VISIBLE_EDITIONS ? ' hidden' : ''}><span class="home-shop-edition__format">${escapeHtml(edition.format || '')}</span><span class="home-shop-edition__name">${escapeHtml(edition.name || '')}</span><span class="home-shop-edition__shops">${links}</span></li>`;
  }).join('');
  const more = album.editions.length - HOME_SHOP_VISIBLE_EDITIONS;
  const moreButton = more > 0 && !expanded
    ? ButtonComponent.renderButton({ size: 'small', label: `${more} more`, attributes: { 'data-home-shop-more': key } }) : '';
  return `<article class="home-shop-album"><div class="home-shop-album__identity"><div class="home-shop-album__cover">${cover}</div><div class="home-shop-album__text"><strong class="home-shop-album__title">${escapeHtml(album.title || '')}</strong><span class="home-shop-album__artist">${escapeHtml(album.artist || '')}</span><span class="home-shop-album__date">${escapeHtml(homeShopDateLabel(album.date))}</span></div></div><div class="home-shop-album__editions"><ul>${editions}</ul>${moreButton}</div></article>`;
}
function renderHomeShops() {
  const panel = homeReleasesState.host?.querySelector('[data-home-section="shops"]');
  const shops = homeReleasesState.shops;
  if (!panel) return;
  if (!shops.albums) {
    panel.innerHTML = buildHomeStatusHtml(shops.status, '');
    return;
  }
  const pill = (label, selected, name, value) => buildFilterPillHtml({ label, selected, dataAttributes: { [name]: value } });
  const bar = `<div class="home-section-bar home-shop-bar">${buildHomeDropdownHtml({ id: 'home-shop-sort', menuId: 'home-shop-sort-menu', label: 'Sort shop editions', value: homeChoiceLabel(HOME_SHOP_SORTS, shops.sort) })}<div class="home-shop-bar__filters" role="group" aria-label="Format">${HOME_SHOP_FORMATS.map(([key, label]) => pill(label, shops.format === key, 'home-shop-format', key)).join('')}</div><div class="home-shop-bar__filters" role="group" aria-label="Availability">${pill('Pre-order', shops.availability === 'preorder', 'home-shop-availability', 'preorder')}${pill('Out now', shops.availability === 'out', 'home-shop-availability', 'out')}</div></div>`;
  const albums = selectHomeShopAlbums(shops.albums, shops);
  let body;
  if (!albums.length) body = buildHomeStatusHtml('empty', shops.albums.length ? 'No editions match these filters.' : 'No shop editions yet.');
  else if (shops.sort === 'shop') {
    body = groupHomeShopAlbums(albums).map(group => `<section class="home-shop-group"><div class="gallery-divider"><span>${escapeHtml(group.shop)}</span><span class="gallery-divider__line"></span><span>${escapeHtml(galleryMainPlural(group.albums.length, 'album'))}</span></div>${group.albums.map(album => buildHomeShopAlbumHtml(album, group.shop)).join('')}</section>`).join('');
  } else body = albums.map(album => buildHomeShopAlbumHtml(album)).join('');
  panel.innerHTML = `${bar}<div class="home-shop-list">${body}</div>`;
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
  homeReleasesState.section = section;
  if (!homeReleasesState.shown || homeSectionLoaded(section)) return;
  if (section === 'recent') void loadHomeRecent();
  else if (section === 'shops') void loadHomeShops();
  else if (section === 'reviews') void loadHomeReviews();
  else void loadHomeReleases(section);
}
function openHomeDropdown(input) {
  const menu = document.getElementById(input.dataset.homeDropdown);
  if (!menu) return;
  const recent = menu.id === 'home-recent-period-menu';
  const choices = recent ? HOME_RECENT_PERIODS : HOME_SHOP_SORTS;
  const selected = recent ? homeReleasesState.recent.period : homeReleasesState.shops.sort;
  menu.innerHTML = choices.map(([key, label]) => `<button class="gallery-menu-action" type="button" data-home-dropdown-choice="${key}" aria-pressed="${key === selected}">${escapeHtml(label)}</button>`).join('');
  openGalleryMainSurface(menu.id, input, menu, 'left');
}
function chooseHomeDropdown(choice) {
  const menu = choice.closest('.gallery-anchored-menu');
  const key = choice.dataset.homeDropdownChoice;
  closeGalleryMainSurface(true);
  if (menu?.id === 'home-recent-period-menu' && HOME_RECENT_PERIODS.some(([value]) => value === key)) {
    if (homeReleasesState.recent.period === key) return;
    homeReleasesState.recent.period = key;
    const input = document.getElementById('home-recent-period');
    if (input) input.value = homeChoiceLabel(HOME_RECENT_PERIODS, key);
    void loadHomeRecent();
  } else if (menu?.id === 'home-shop-sort-menu' && HOME_SHOP_SORTS.some(([value]) => value === key)) {
    homeReleasesState.shops.sort = key;
    renderHomeShops();
  }
}
function handleHomeReleasesClick(event) {
  const target = event.target;
  const choice = target.closest?.('[data-home-dropdown-choice]');
  if (choice) { event.preventDefault(); chooseHomeDropdown(choice); return; }
  const host = homeReleasesState.host;
  if (!host?.contains(target)) return;
  const tab = target.closest('#mobile-recents-navigation [data-in-page-tab]');
  if (tab && !tab.disabled) { showHomeSection(tab.dataset.inPageTab); return; }
  const dropdown = target.closest('[data-home-dropdown]');
  if (dropdown) { event.preventDefault(); openHomeDropdown(dropdown); return; }
  const genre = target.closest('[data-home-release-genre]');
  if (genre) {
    const section = genre.closest('[data-home-section]')?.dataset.homeSection;
    const sectionState = homeReleasesState[section];
    if (!sectionState) return;
    const name = genre.dataset.homeReleaseGenre;
    sectionState.selected = !name ? [] : sectionState.selected.includes(name)
      ? sectionState.selected.filter(value => value !== name) : [...sectionState.selected, name];
    void loadHomeReleases(section);
    return;
  }
  const format = target.closest('[data-home-shop-format]');
  const availability = target.closest('[data-home-shop-availability]');
  const more = target.closest('[data-home-shop-more]');
  if (format || availability || more) {
    const shops = homeReleasesState.shops;
    if (format) shops.format = format.dataset.homeShopFormat;
    if (availability) shops.availability = shops.availability === availability.dataset.homeShopAvailability ? 'all' : availability.dataset.homeShopAvailability;
    if (more) shops.expanded.add(more.dataset.homeShopMore);
    renderHomeShops();
    return;
  }
  const review = target.closest('.home-review-card[data-home-review-url]');
  if (review) {
    // A review card is not a library album; anywhere on it opens the review on its own site.
    event.stopImmediatePropagation();
    if (target.closest('a[href]')) return;
    event.preventDefault();
    window.open(review.dataset.homeReviewUrl, '_blank', 'noopener');
    return;
  }
  const releaseId = homeReleaseCardId(target);
  if (releaseId) {
    // A release card is not a library album: the gallery's own card handlers never see its clicks.
    event.preventDefault();
    event.stopImmediatePropagation();
    if (homeReleasesState.swallowClickId === releaseId) { homeReleasesState.swallowClickId = ''; return; }
    void openHomeReleaseDetails(releaseId);
  }
}
function bindHomeReleases() {
  if (homeReleasesState.bound) return;
  homeReleasesState.bound = true;
  window.addEventListener('click', handleHomeReleasesClick, true);
  window.addEventListener('contextmenu', (event) => {
    const recentCard = event.target.closest?.('[data-home-recent-grid] .album-card');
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
  // The countdown's style and position, changed in Settings, redraw the release cards and their date headers.
  window.addEventListener('album-haven:release-countdown-change', () => {
    for (const section of ['new', 'upcoming']) if (homeReleasesState[section].releases) renderHomeReleases(section);
  });
}

// Home was shown or hidden (mobile-home.js). Shown, the selected section loads if it has not, and the countdowns
// run on one minute timer; hidden, the timer stops.
function syncHomeReleases(host, show) {
  homeReleasesState.host = host || homeReleasesState.host;
  if (homeReleasesState.shown === Boolean(show)) return;
  homeReleasesState.shown = Boolean(show);
  if (!show) {
    stopReleaseCountdownTimer();
    hideHomeReleaseMenu();
    clearHomeReleaseLongPress();
    syncAddedReleaseCountdowns();
    return;
  }
  bindHomeReleases();
  startReleaseCountdownTimer(homeReleasesState.host);
  showHomeSection(homeReleasesState.section);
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
  const target = html.includes('data-gallery-display="cards"') ? addedReleaseCountdownTarget(album) : 0;
  if (!target) return html;
  const { style, position } = readReleaseCountdownPreference();
  const positionClass = { under: 'rc-under', bottom: 'rc-bottom-bar', over: 'rc-over' }[position];
  const card = html.replace('<section class="album-card"', `<section class="album-card has-release-countdown ${positionClass}"`);
  const bar = buildReleaseCountdownHtml(style, target);
  return position === 'bottom' ? card.replace(/<\/section>\s*$/, `${bar}</section>`) : card.replace('</button>', `</button>${bar}`);
}
// Called after the gallery draws cards. Home, while shown, owns the page's one countdown timer.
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
    // Who may remove it is the server's answer for this account, never a part of the shared gallery.
    const { release } = await fetchHomeJson(`/home/releases/${encodeURIComponent(id)}`);
    if (request === addedReleaseGesture.menuRequest && release?.added === true) showHomeReleaseMenu(x, y, id, release);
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
    void openHomeReleaseDetails(idOf(card), { originCardKey: card.dataset.galleryCardKey });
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
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') bindAddedReleaseCards();
