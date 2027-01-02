/* Owner (2026-12-29): when an album added with Add to Library comes out, the notification panel says "Album released".
   The card opens the album; its cross dismisses it. Asked at start and again after each midnight.

   Owner (2027-01-01): the reviews of an older year are found in the background when a member asks for them. The year
   has a card here while it is read and once it is there; the card opens Reviews on that year. Asked at start and
   once a minute while a year is still being read. */
const releasedAlbumsNotice = { albums: [], timer: 0, started: false };
const REVIEW_YEARS_POLL_MS = 60000;

function getReviewYearsCount() {
  return reviewYearsNotice.years.length;
}
function reviewYearStateText(asked) {
  return asked.ready ? 'Reviews found' : `Reading: ${Number(asked.sites_read)} of ${Number(asked.sites)} sites`;
}
function buildReviewYearNoticeHtml(asked) {
  const year = Number(asked.year), state = asked.ready ? 'is-completed' : 'is-running';
  return `<div class="cover-lookup-task-card ${state}">
    <div class="cover-lookup-task-open" role="button" tabindex="0" data-review-year="${year}" aria-label="${escapeHtml(`Reviews of ${year}: ${reviewYearStateText(asked)}`)}">
      <span class="cover-lookup-task-cover review-year-notice__year" aria-hidden="true">${year}</span>
      <span class="cover-lookup-task-copy">
        <span class="cover-lookup-task-title">Reviews of ${year}</span>
        <span class="cover-lookup-task-byline">${asked.ready ? 'Open them in Home' : 'Older pages of the review sites'}</span>
        <span class="cover-lookup-task-meta"><span class="cover-lookup-task-status-label ${state}">${escapeHtml(reviewYearStateText(asked))}</span></span>
      </span>
    </div>
    <div class="cover-lookup-task-actions">${ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: 'Dismiss notification', title: 'Dismiss notification', className: 'cover-lookup-task-clear', attributes: { 'data-dismiss-review-year': String(year) } })}</div>
  </div>`;
}
function keepReviewYears(payload) {
  reviewYearsNotice.years = Array.isArray(payload.years) ? payload.years : [];
  if (Number(payload.first)) reviewYearsNotice.first = Number(payload.first);
  if (Number(payload.complete_from)) reviewYearsNotice.completeFrom = Number(payload.complete_from);
  renderReleasedAlbumsNotice();
  if (typeof renderOlderReviewYear === 'function') renderOlderReviewYear();
}
async function refreshReviewYearsNotice() {
  clearTimeout(reviewYearsNotice.timer);
  reviewYearsNotice.timer = 0;
  try {
    keepReviewYears(await fetchHomeJson('/home/review-years'));
  } catch (error) {
    console.warn('[AlbumHaven][Releases] The review years could not be read.', error);
  }
  // Asked again only while a year is still being read.
  if (reviewYearsNotice.years.some(asked => !asked.ready)) reviewYearsNotice.timer = setTimeout(refreshReviewYearsNotice, REVIEW_YEARS_POLL_MS);
}
async function askForReviewYear(year) {
  try {
    await fetchHomeJson('/home/review-years', { method: 'POST', headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify({ year: Number(year) }) });
    await refreshReviewYearsNotice();
  } catch (_error) {
    showToast(`The reviews of ${Number(year)} could not be asked for.`, 'error', 2800);
  }
}
async function dismissReviewYear(year) {
  const before = reviewYearsNotice.years;
  reviewYearsNotice.years = before.filter(asked => Number(asked.year) !== year);
  renderReleasedAlbumsNotice();
  try {
    await fetchHomeJson(`/home/review-years/${year}`, { method: 'DELETE' });
  } catch (_error) {
    reviewYearsNotice.years = before;
    renderReleasedAlbumsNotice();
    showToast('The notification could not be dismissed.', 'error', 2800);
  }
}

function getReleasedAlbumsCount() {
  return releasedAlbumsNotice.albums.length;
}

function buildReleasedAlbumNoticeHtml(album) {
  const id = Number(album.id), image = String(album.image_url || '');
  const day = new Date(`${album.date}T00:00:00`);
  const noPicture = buildAlbumArtboxHtml({ state: 'missing', compact: true, className: 'cover-lookup-task-cover' });
  const cover = image
    ? `<img class="cover-lookup-task-cover" src="${escapeHtml(image)}" alt="" loading="lazy" onerror="this.outerHTML=this.dataset.noPicture" data-no-picture="${escapeHtml(noPicture)}">`
    : noPicture;
  return `<div class="cover-lookup-task-card is-completed">
    <div class="cover-lookup-task-open" role="button" tabindex="0" data-released-album="${id}" aria-label="${escapeHtml(`Album released: ${album.title} — ${album.artist}`)}">
      ${cover}
      <span class="cover-lookup-task-copy">
        <span class="cover-lookup-task-title">${escapeHtml(album.title)}</span>
        <span class="cover-lookup-task-byline">${escapeHtml(album.artist)}</span>
        <span class="cover-lookup-task-meta"><span class="cover-lookup-task-status-label is-completed">Album released</span><span class="cover-lookup-task-elapsed is-completed">${escapeHtml(Number.isFinite(day.getTime()) ? day.toLocaleDateString(undefined, { day: 'numeric', month: 'long' }) : '')}</span></span>
      </span>
    </div>
    ${homeReleasesAllowed('add') ? `<div class="cover-lookup-task-actions">${ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: 'Dismiss notification', title: 'Dismiss notification', className: 'cover-lookup-task-clear', attributes: { 'data-dismiss-released-album': String(id) } })}</div>` : ''}
  </div>`;
}

function renderReleasedAlbumsNotice() {
  const slot = document.getElementById('released-albums-notice');
  if (!slot) return;
  slot.innerHTML = reviewYearsNotice.years.map(buildReviewYearNoticeHtml).join('') + releasedAlbumsNotice.albums.map(buildReleasedAlbumNoticeHtml).join('');
  slot.hidden = !releasedAlbumsNotice.albums.length && !reviewYearsNotice.years.length;
  if (typeof renderCoverLookupDrawer === 'function') renderCoverLookupDrawer();
}

function millisecondsToNextDay(now = new Date()) {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 0, 1).getTime() - now.getTime();
}

async function refreshReleasedAlbumsNotice() {
  try {
    const { albums } = await fetchHomeJson('/home/released-albums');
    releasedAlbumsNotice.albums = Array.isArray(albums) ? albums : [];
    renderReleasedAlbumsNotice();
  } catch (error) {
    console.warn('[AlbumHaven][Releases] The released albums could not be read.', error);
  }
  releasedAlbumsNotice.timer = setTimeout(refreshReleasedAlbumsNotice, millisecondsToNextDay());
}

async function dismissReleasedAlbum(id) {
  const before = releasedAlbumsNotice.albums;
  releasedAlbumsNotice.albums = before.filter(album => Number(album.id) !== id);
  renderReleasedAlbumsNotice();
  try {
    await fetchHomeJson(`/home/released-albums/${id}`, { method: 'DELETE' });
  } catch (_error) {
    releasedAlbumsNotice.albums = before;
    renderReleasedAlbumsNotice();
    showToast('The notification could not be dismissed.', 'error', 2800);
  }
}

function handleReleasedAlbumsClick(event) {
  const dismiss = event.target?.closest?.('[data-dismiss-released-album]');
  if (dismiss) { void dismissReleasedAlbum(Number(dismiss.dataset.dismissReleasedAlbum)); return; }
  const dismissYear = event.target?.closest?.('[data-dismiss-review-year]');
  if (dismissYear) { void dismissReviewYear(Number(dismissYear.dataset.dismissReviewYear)); return; }
  const year = event.target?.closest?.('[data-review-year]');
  if (year) { openHomeReviewsOfYear(Number(year.dataset.reviewYear)); return; }
  const open = event.target?.closest?.('[data-released-album]');
  const album = open && releasedAlbumsNotice.albums.find(candidate => Number(candidate.id) === Number(open.dataset.releasedAlbum));
  if (!album) return;
  openTrackModal({
    ...homeReleaseDetailsAlbum({ ...album, cover_thumbnail_url: album.image_url, added: true }), tracks: [], preview_only: true,
  }, {});
}

// Only an account that may read releases has the slot (index.html).
function startReleasedAlbumsNotice() {
  const slot = document.getElementById('released-albums-notice');
  if (releasedAlbumsNotice.started || !slot) return;
  releasedAlbumsNotice.started = true;
  slot.addEventListener('click', handleReleasedAlbumsClick);
  slot.addEventListener('keydown', (event) => {
    if ((event.key !== 'Enter' && event.key !== ' ') || !event.target.matches?.('[data-released-album], [data-review-year]')) return;
    event.preventDefault();
    handleReleasedAlbumsClick(event);
  });
  void refreshReleasedAlbumsNotice();
  void refreshReviewYearsNotice();
}
