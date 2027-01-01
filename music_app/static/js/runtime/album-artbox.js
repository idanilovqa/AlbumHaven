function buildMissingAlbumMarkHtml() {
  return `<span class="album-artbox__missing-mark" aria-hidden="true">
    <svg viewBox="0 0 96 96">
      <circle class="album-artbox__missing-disc" cx="48" cy="48" r="31"></circle>
      <circle class="album-artbox__missing-groove" cx="48" cy="48" r="23"></circle>
      <circle class="album-artbox__missing-groove" cx="48" cy="48" r="17"></circle>
      <circle class="album-artbox__missing-label" cx="48" cy="48" r="10"></circle>
      <circle class="album-artbox__missing-hub" cx="48" cy="48" r="3"></circle>
      <path class="album-artbox__missing-slash" d="M22 22 74 74"></path>
    </svg>
  </span>`;
}

function buildAlbumArtboxHtml(config = {}) {
  const requestedState = String(config.state || '').trim().toLowerCase();
  const state = ['ready', 'loading', 'empty', 'missing', 'add', 'offline'].includes(requestedState)
    ? requestedState
    : 'empty';
  // compact: a small decorative missing artbox repeated down a long list (notification cards). Its crossed disc
  // is drawn by the stylesheet, so each one is one short element; className places it in its host's slot.
  if (config.compact && (state === 'missing' || state === 'empty')) {
    const className = String(config.className || '').trim();
    return `<span class="album-artbox-compact${className ? ` ${escapeHtml(className)}` : ''}"></span>`;
  }
  const label = String(config.label || 'Album artwork').trim();
  const coverHtml = String(config.coverHtml || '');
  const emptyHtml = String(config.emptyHtml || '');
  const overlayHtml = String(config.overlayHtml || '');
  const actionHtml = String(config.actionHtml || '');
  // "add" invites the user to fill an empty artbox; it is the artbox's own action, not a page control.
  const addAttributes = Object.entries(config.addAttributes || {})
    .filter(([name]) => /^data-[a-z0-9-]+$/.test(name))
    .map(([name, value]) => ` ${name}="${escapeHtml(value)}"`)
    .join('');
  // offline: the OfflineNotice cloud, for art the server could not be reached for.
  const content = state === 'offline'
    ? `<span class="album-artbox__offline-mark">${buildOfflineCloudHtml()}</span>`
    : state === 'add'
    ? `<button type="button" class="album-artbox__add"${addAttributes}><span class="album-artbox__add-plus" aria-hidden="true">+</span><span>${escapeHtml(config.addLabel || 'Add art')}</span></button>`
    : state === 'missing' || state === 'empty'
    ? (state === 'empty' && emptyHtml ? emptyHtml : buildMissingAlbumMarkHtml())
    : (coverHtml || (state === 'loading'
      ? '<span class="album-artbox__placeholder" role="status">Loading cover art...</span>'
      : '<span class="album-artbox__placeholder">No cover art</span>'));
  return `<span class="album-artbox album-artbox--${state}" data-album-artbox-state="${state}" aria-label="${escapeHtml(label)}">${content}${overlayHtml ? `<span class="album-artbox__overlay">${overlayHtml}</span>` : ''}${actionHtml ? `<span class="album-artbox__action">${actionHtml}</span>` : ''}</span>`;
}

function buildUtilityAlbumArtbox(album, {
  label = 'Album artwork', interactive = false, source = '', deferPreview = false, loading = interactive ? 'eager' : 'lazy',
} = {}) {
  const preview = source || buildAlbumDisplayCoverUrl(album);
  const fullSource = buildAlbumLightboxCoverUrl(album) || preview;
  const previewSourceAttributes = deferPreview
    ? `data-gallery-cover-src="${escapeHtml(preview)}" data-production-cover-src="${escapeHtml(preview)}"`
    : `src="${escapeHtml(preview)}"`;
  const artbox = buildAlbumArtboxHtml({
    state: preview ? 'ready' : 'missing', label,
    coverHtml: preview ? `<img class="utility-detail-cover-image" ${previewSourceAttributes} alt="${escapeHtml(label)}" loading="${loading}" decoding="async" data-cover-ref="${escapeHtml(album?.cover_ref || '')}" data-remote-cover-url="${escapeHtml(album?.remote_cover_url || album?.remote_cover_thumbnail_url || '')}" onerror="handleUtilityAlbumArtboxError(this)">` : '',
  });
  return interactive && preview
    ? `<button type="button" class="utility-artbox-trigger" data-open-lightbox="1" data-cover-src="${escapeHtml(fullSource)}" data-cover-alt="${escapeHtml(label)}" aria-label="${escapeHtml(`Enlarge ${label}`)}">${artbox}</button>`
    : artbox;
}

function handleUtilityAlbumArtboxError(image) {
  if (!image) return;
  const remoteUrl = String(image.getAttribute('data-remote-cover-url') || '').trim();
  if (remoteUrl && image.dataset.remoteCoverTried !== '1') {
    image.dataset.remoteCoverTried = '1';
    // Through the app's remote-image proxy: the page never requests a provider's host itself.
    image.src = buildRemoteCoverLookupImageUrl(remoteUrl, '', { preview: true });
    const trigger = image.closest('[data-open-lightbox]');
    trigger?.setAttribute('data-cover-src', buildRemoteCoverLookupImageUrl(remoteUrl));
    return;
  }
  const artbox = image.closest('.album-artbox');
  if (!artbox) return;
  const label = artbox.getAttribute('aria-label') || 'Album artwork';
  const trigger = artbox.closest('.utility-artbox-trigger');
  const target = trigger || artbox;
  target.outerHTML = buildAlbumArtboxHtml({ state: 'missing', label });
}
