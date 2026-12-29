/* Owner (2026-12-29): when an album added with Add to Library comes out, the notification panel says "Album released".
   The card opens the album; its cross dismisses it. Asked at start and again after each midnight. */
const releasedAlbumsNotice = { albums: [], timer: 0, started: false };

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
  slot.innerHTML = releasedAlbumsNotice.albums.map(buildReleasedAlbumNoticeHtml).join('');
  slot.hidden = !releasedAlbumsNotice.albums.length;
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
    if ((event.key !== 'Enter' && event.key !== ' ') || !event.target.matches?.('[data-released-album]')) return;
    event.preventDefault();
    handleReleasedAlbumsClick(event);
  });
  void refreshReleasedAlbumsNotice();
}
