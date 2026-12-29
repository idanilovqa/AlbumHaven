/* Home's Reviews: cards of the reviewed albums, filtered by name, site and year on the server, and the same reviews
   under an album's cover in Album Details. A card opens its album; the site's name opens the review. */
const HOME_REVIEW_SORTS = Object.freeze([['newest', 'Newest first'], ['rating', 'Highest rated']]);
const HOME_SEARCH_DELAY_MS = 250;

function homeReviewSiteChoices() {
  return [['', 'All sites'], ...homeReleasesState.reviews.sites.map(site => [site.key, site.name])];
}
function homeReviewYearChoices() {
  return [['', 'All years'], ...homeReleasesState.reviews.years.map(year => [String(year), String(year)])];
}

// The shared search field (partials/search-input.html) at the size of the header's small controls.
function buildHomeSearchHtml(section, label) {
  const icon = path => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false">${path}</svg>`;
  return `<div class="search-field home-section-search"><div class="search-field-control ui-input-action"><input type="search" id="home-search-${section}" placeholder="Band or album" aria-label="${escapeHtml(label)}" autocomplete="off" value="${escapeHtml(homeReleasesState[section].query)}" data-home-search="${section}"><span class="search-field-action"><button class="search-field-button" type="button" aria-label="Clear search" title="Clear search" data-search-clear hidden>${icon('<path d="m6 6 12 12"></path><path d="m18 6-12 12"></path>')}</button><span class="home-section-search__icon">${icon('<circle cx="10.5" cy="10.5" r="6.5"></circle><path d="m16 16 4.5 4.5"></path>')}</span></span></div></div>`;
}
function buildHomeReviewControlsHtml() {
  const { site, year, sort } = homeReleasesState.reviews;
  return buildHomeSearchHtml('reviews', 'Search reviews')
    + buildHomeDropdownHtml({ id: 'home-review-site', menuId: 'home-review-site-menu', label: 'Review site', value: homeChoiceLabel(homeReviewSiteChoices(), site) })
    + buildHomeDropdownHtml({ id: 'home-review-year', menuId: 'home-review-year-menu', label: 'Review year', value: homeChoiceLabel(homeReviewYearChoices(), year) })
    + buildHomeDropdownHtml({ id: 'home-review-sort', menuId: 'home-review-sort-menu', label: 'Sort reviews', value: homeChoiceLabel(HOME_REVIEW_SORTS, sort) });
}

function homeReviewDay(date, options) {
  const posted = new Date(`${date}T00:00:00`);
  return Number.isFinite(posted.getTime()) ? posted.toLocaleDateString(undefined, options) : '';
}
// The rating as the site writes it, and beside it the same on the one scale all sites are sorted by.
function buildReviewVerdictHtml(review) {
  const verdict = String(review.verdict || '').trim();
  const score = Number.isInteger(review.score) ? review.score : null;
  const common = score === null ? '' : `<span class="home-review-score" title="${review.score_by === 'claude' ? 'Estimated by Claude from the text of the review' : 'On the common scale of 0 to 100'}">${score}</span>`;
  return verdict || common ? `<p class="home-review-verdict"><span>${escapeHtml(verdict)}</span>${common}</p>` : '';
}
function buildReviewLinkHtml(review) {
  if (!/^https?:\/\//i.test(String(review.url || ''))) return '';
  return `<a class="home-review-link" href="${escapeHtml(review.url)}" target="_blank" rel="noopener noreferrer" title="Read the review at ${escapeHtml(review.site)}">${escapeHtml(review.site)}${ButtonComponent.renderIconSvg('external', { className: 'home-review-link__icon' })}</a>`;
}
function buildHomeReviewCardHtml(review) {
  const title = String(review.title || '');
  const image = String(review.image_url || '').trim();
  const albumKey = String(review.album_key || '') || (review.release_id ? `home-release:${Number(review.release_id)}` : '');
  const thisYear = String(review.date || '').startsWith(String(new Date().getFullYear()));
  const card = buildGalleryCardHtml({
    identity: `home-review:${Number(review.id)}`, renderKey: `home-review:${Number(review.id)}`, albumKey, albumFallback: '',
    openLabel: `Open ${title}`, title, artist: review.artist, year: '', ratingHtml: '', trackCount: 0, lengthDisplay: '',
    artboxHtml: buildAlbumArtboxHtml({ state: image ? 'ready' : 'empty', label: `Album cover for ${title}`, coverHtml: homeCoverImageHtml(image) }),
    sourceCategories: [], displayMode: 'cards',
  }).replace(/<span class="track-count">[^<]*<\/span>/, `<span class="track-count">${escapeHtml(homeReviewDay(review.date, thisYear ? { day: 'numeric', month: 'long' } : { day: 'numeric', month: 'short', year: 'numeric' }))}</span>`)
    .replace('<section class="album-card"', `<section class="album-card home-review-card" data-home-album-card${review.release_id ? ` data-home-release-id="${Number(review.release_id)}"` : ''}${review.album_key ? ` data-home-local-album="${escapeHtml(review.album_key)}"` : ''}`)
    .replace(/<\/div>\s*<\/section>\s*$/, `<div class="home-review-foot"><span class="home-card-separator" aria-hidden="true"></span>${buildReviewVerdictHtml(review)}${buildReviewLinkHtml(review)}</div></div></section>`);
  // An album reviewed before it is out counts down to its day (owner, 2026-12-29).
  return withReleaseCountdown(card, addedReleaseCountdownTarget({ release_date: review.release_date }));
}
function renderHomeReviews() {
  const panel = homeReleasesState.host?.querySelector('[data-home-section="reviews"]');
  if (!panel) return;
  const { reviews, status, more, query, site, year } = homeReleasesState.reviews;
  stopReleaseCountdownTimer();
  if (!reviews?.length) {
    panel.innerHTML = buildHomeStatusHtml(reviews ? 'empty' : status, query || site || year ? 'No reviews match.' : 'No reviews yet.');
    return;
  }
  const moreButton = more ? `<div class="home-section-more">${ButtonComponent.renderButton({ size: 'small', label: status === 'loading' ? 'Loading…' : 'Show more reviews', attributes: { 'data-home-reviews-more': '1' } })}</div>` : '';
  panel.innerHTML = `<div class="album-row mobile-home-grid home-review-grid">${reviews.map(buildHomeReviewCardHtml).join('')}</div>${moreButton}`;
  if (panel.querySelector('.release-countdown')) {
    drawReleaseCountdowns(panel);
    startReleaseCountdownTimer(panel);
  }
}
async function loadHomeReviews({ more = false } = {}) {
  const section = homeReleasesState.reviews;
  const request = ++section.request;
  section.status = 'loading';
  if (!section.reviews) renderHomeReviews();
  const offset = more ? section.reviews.length : 0;
  const asked = new URLSearchParams({ sort: section.sort, offset: String(offset) });
  if (section.query) asked.set('q', section.query);
  if (section.site) asked.set('site', section.site);
  if (section.year) asked.set('year', section.year);
  try {
    const payload = await fetchHomeJson(`/home/reviews?${asked}`);
    if (request !== section.request) return;
    const reviews = Array.isArray(payload.reviews) ? payload.reviews : [];
    section.reviews = more ? [...section.reviews, ...reviews] : reviews;
    section.more = payload.more === true;
    if (Array.isArray(payload.sites)) Object.assign(section, { sites: payload.sites, years: payload.years || [] });
    section.status = 'ready';
  } catch (_error) {
    if (request !== section.request) return;
    if (!more) section.reviews = null;
    section.status = 'failed';
  }
  renderHomeReviews();
}

// What is typed is looked for once the typing rests: Reviews ask the server, the release lists filter what they hold.
function handleHomeSearchInput(event) {
  const input = event.target?.closest?.('[data-home-search]');
  if (!input) return;
  const section = input.dataset.homeSearch;
  const sectionState = homeReleasesState[section];
  clearTimeout(sectionState.searchTimer);
  sectionState.searchTimer = setTimeout(() => {
    const query = input.value.trim();
    if (query === sectionState.query) return;
    sectionState.query = query;
    if (section === 'reviews') void loadHomeReviews();
    else renderHomeReleases(section);
  }, HOME_SEARCH_DELAY_MS);
}
function homeNameMatches(item, query) {
  if (!query) return true;
  const fold = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const name = fold(`${item.artist} ${item.title}`);
  return fold(query).split(/\s+/).every(word => name.includes(word));
}

/* Album Details: the album's reviews under its cover, above whatever follows in that column. */
const albumDetailsReviews = { key: '', reviews: null, request: 0 };
function buildAlbumDetailsReviewsHtml(reviews) {
  return `<h4 class="album-details-reviews__title">Reviews</h4><ul>${reviews.map(review => `<li>${buildReviewVerdictHtml(review)}${buildReviewLinkHtml(review)}</li>`).join('')}</ul>`;
}
function placeAlbumDetailsReviews() {
  const cover = document.getElementById('track-modal-cover');
  if (!cover) return;
  let section = document.getElementById('album-details-reviews');
  const { reviews } = albumDetailsReviews;
  if (!reviews?.length) { section?.remove(); return; }
  if (!section) {
    section = document.createElement('section');
    section.id = 'album-details-reviews';
    section.className = 'album-details-reviews';
  }
  const html = buildAlbumDetailsReviewsHtml(reviews);
  if (section.dataset.reviewsKey !== albumDetailsReviews.key || section.innerHTML === '') {
    section.dataset.reviewsKey = albumDetailsReviews.key;
    section.innerHTML = html;
  }
  // On a phone the tracks come first.
  const host = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() ? cover.closest('.track-modal-body') : cover;
  if (host && section.parentElement !== host) {
    const covers = host === cover ? cover.querySelectorAll('.track-modal-cover-shell, .track-modal-cover-source-beneath') : [];
    if (covers.length) covers[covers.length - 1].after(section);
    else host.append(section);
  }
}
// Called after every draw of Album Details, which writes the cover column anew: the reviews are asked for once per album.
function syncAlbumDetailsReviews(album) {
  if (!homeReleasesAllowed('read')) return;
  const artist = String(album?.album_artist || '').trim(), title = String(album?.name || '').trim();
  const key = `${artist}|${title}`;
  if (albumDetailsReviews.key !== key) {
    Object.assign(albumDetailsReviews, { key, reviews: null });
    if (artist && title) void loadAlbumDetailsReviews(artist, title);
  }
  placeAlbumDetailsReviews();
}
async function loadAlbumDetailsReviews(artist, title) {
  const request = ++albumDetailsReviews.request;
  try {
    const { reviews } = await fetchHomeJson(`/home/album-reviews?${new URLSearchParams({ artist, title })}`);
    if (request !== albumDetailsReviews.request) return;
    albumDetailsReviews.reviews = Array.isArray(reviews) ? reviews : [];
    placeAlbumDetailsReviews();
  } catch (error) {
    // The album is complete without them; opening it again asks again.
    if (request === albumDetailsReviews.request) albumDetailsReviews.key = '';
    console.warn('[AlbumHaven][Reviews] The reviews of this album could not be read.', error);
  }
}
