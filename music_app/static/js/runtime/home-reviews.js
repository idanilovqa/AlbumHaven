/* Home's Reviews: cards of the reviewed albums, filtered by name, site and year on the server, and the same reviews
   under an album's cover in Album Details. A card opens its album; the site's name opens the review. */
const HOME_REVIEW_SORTS = Object.freeze([
  { key: 'newest', label: 'Review date', icon: 'calendar', turns: ['newest first', 'oldest first'] },
  { key: 'rating', label: 'Rated', icon: 'star', turns: ['highest first', 'lowest first'] }]);
// What the server calls each order turned round.
const HOME_REVIEW_TURNED = Object.freeze({ newest: 'oldest', rating: 'lowest' });
const HOME_SEARCH_DELAY_MS = 250;

function homeReviewSiteChoices() {
  return [['', 'All sites'], ...homeReleasesState.reviews.sites.map(site => [site.key, site.name])];
}
function homeReviewYearChoices() {
  return [['', 'All years'], ...homeReleasesState.reviews.years.map(year => [String(year), String(year)])];
}

// The shared search field (partials/search-input.html) at the size of the header's small controls. Empty, it is only its
// looking glass (owner, 2027-01-01): the field itself lies under it, so one press opens it and puts the cursor inside.
// On a phone the search of Recent, New and Upcoming has a row to itself, which a lone icon would leave empty.
function homeSearchFolds(section, query) {
  return !query && !(usesMobilePageLayout() && ['recent', 'new', 'upcoming'].includes(section));
}
function buildHomeSearchHtml(section, label) {
  const icon = path => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false">${path}</svg>`;
  return `<div class="search-field home-section-search${homeSearchFolds(section, homeReleasesState[section].query) ? ' is-folded' : ''}"><div class="search-field-control ui-input-action"><input type="search" id="home-search-${section}" placeholder="Band or album" aria-label="${escapeHtml(label)}" autocomplete="off" value="${escapeHtml(homeReleasesState[section].query)}" data-home-search="${section}"><span class="search-field-action"><button class="search-field-button" type="button" aria-label="Clear search" title="Clear search" data-search-clear hidden>${icon('<path d="m6 6 12 12"></path><path d="m18 6-12 12"></path>')}</button><span class="home-section-search__icon">${icon('<circle cx="10.5" cy="10.5" r="6.5"></circle><path d="m16 16 4.5 4.5"></path>')}</span></span></div></div>`;
}
function buildHomeReviewControlsHtml() {
  return buildHomeSearchHtml('reviews', 'Search reviews') + buildHomeDropdownsHtml('home-review-site', 'home-review-year', 'home-review-order');
}

function homeReviewDay(date, options) {
  const posted = new Date(`${date}T00:00:00`);
  return Number.isFinite(posted.getTime()) ? posted.toLocaleDateString(undefined, options) : '';
}
// The rating as the site writes it. The common scale reviews are sorted by is never shown (owner, 2026-12-30).
function buildReviewVerdictHtml(review) {
  const verdict = String(review.verdict || '').trim();
  return verdict ? `<p class="home-review-verdict"><span>${escapeHtml(verdict)}</span></p>` : '';
}
function buildReviewLinkHtml(review, title = `Read the review at ${review.site}`) {
  if (!/^https?:\/\//i.test(String(review.url || ''))) return '';
  return `<a class="home-review-link" href="${escapeHtml(review.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(title)}">${escapeHtml(review.site)}${ButtonComponent.renderIconSvg('external', { className: 'home-review-link__icon' })}</a>`;
}
// The album's other reviews, as a word after the newest one's site: they are listed in Album Details.
function buildMoreReviewsHtml(review) {
  const more = Number(review.more_sites) || 0;
  const named = `${more} more ${more === 1 ? 'review' : 'reviews'} in Album Details`;
  return more > 0 ? `<button class="home-review-more" type="button" data-home-album-open title="${named}" aria-label="${named}">+${more}</button>` : '';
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
    .replace(/<\/div>\s*<\/section>\s*$/, `${buildReviewVerdictHtml(review)}<div class="home-review-foot"><span class="home-card-separator" aria-hidden="true"></span><span class="home-review-sources">${buildReviewLinkHtml(review)}${buildMoreReviewsHtml(review)}</span></div></div></section>`);
  // An album reviewed before it is out counts down to its day (owner, 2026-12-29).
  return withReleaseCountdown(addHomeCardGenre(card, review.genres?.[0]), addedReleaseCountdownTarget({ release_date: review.release_date }));
}
function renderHomeReviews() {
  const panel = homeReleasesState.host?.querySelector('[data-home-section="reviews"]');
  if (!panel) return;
  const { reviews, status, more, query, site, year } = homeReleasesState.reviews;
  stopReleaseCountdownTimer();
  countHomeAlbums('reviews', reviews);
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
  const asked = new URLSearchParams({ sort: section.turned ? HOME_REVIEW_TURNED[section.sort] : section.sort, offset: String(offset) });
  if (section.query) asked.set('q', section.query);
  if (section.site) asked.set('site', section.site);
  if (section.year) asked.set('year', section.year);
  try {
    const payload = await fetchHomeJson(`/home/reviews?${asked}`);
    if (request !== section.request) return;
    const reviews = Array.isArray(payload.reviews) ? payload.reviews : [];
    section.reviews = more ? [...section.reviews, ...reviews] : reviews;
    section.more = payload.more === true;
    if (Array.isArray(payload.sites)) {
      Object.assign(section, { sites: payload.sites, years: payload.years || [] });
      // A site switched off in Settings, or a year without reviews, is no longer a choice: back to all (owner, 2027-01-01).
      const gone = [['site', 'home-review-site', homeReviewSiteChoices()], ['year', 'home-review-year', homeReviewYearChoices()]]
        .filter(([field, , choices]) => section[field] && !choices.some(([key]) => key === section[field]));
      if (gone.length) {
        for (const [field, name] of gone) { section[field] = ''; refreshExtendedDropdown(name); }
        fitHomeControls();
        void loadHomeReviews();
        return;
      }
    }
    section.status = 'ready';
  } catch (_error) {
    if (request !== section.request) return;
    if (!more) section.reviews = null;
    section.status = 'failed';
  }
  renderHomeReviews();
}

// What is typed is looked for once the typing rests: Recent and Reviews ask the server, the release lists filter what they hold.
function handleHomeSearchFocus(event) {
  const input = event.target?.closest?.('[data-home-search]');
  const field = input?.closest('.home-section-search');
  if (!field) return;
  if (event.type === 'focusin') {
    field.classList.remove('is-folded');
    input.dataset.homeSearchEntered = '1';
    fitHomeControls();
  } else if (event.type === 'focusout') {
    field.classList.toggle('is-folded', homeSearchFolds(input.dataset.homeSearch, input.value));
    fitHomeControls();
  } else if (input.dataset.homeSearchEntered) {
    // The press that entered the field goes on writing after what is there; the next one places the cursor.
    delete input.dataset.homeSearchEntered;
    if (input.selectionStart === input.selectionEnd) input.setSelectionRange(input.value.length, input.value.length);
  }
}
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
    else if (section === 'recent') void loadHomeRecent();
    else if (section === 'shops') renderHomeShops();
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
