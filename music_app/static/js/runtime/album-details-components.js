function normalizeAlbumDetailsLayout(value) {
  const layout = String(value || '').trim().toLowerCase();
  return ['classic_bar', 'stacked_bar', 'editorial_canvas'].includes(layout)
    ? layout
    : 'classic_bar';
}

// The MusicBrainz artist an album certainly belongs to replaces a tag that names someone
// else, unless the album's release credits another name (display_artist wins, below).
// Display only: the tag itself changes only through an approved tag edit.
function albumIdentityArtist(album) {
  const tagged = album?.album_artist || album?.artist || '';
  const identity = album?.musicbrainz_artist;
  return identity?.tag_differs && identity.canonical_name ? identity.canonical_name : tagged;
}

// An applied MusicBrainz data correction (S4), else the name the album's release credits
// shows in place of the album artist tag; a split
// same-name artist's album shows its group, "Twin Name (Poland)" (D2 S2).
function albumDisplayArtist(album) {
  return album?.display_artist || album?.musicbrainz_artist?.group_label || albumIdentityArtist(album);
}

// The romanized form of the album's original-script artist name (J3), or empty.
function albumDetailsRomanizedArtist(album) {
  return typeof romanizedArtistName === 'function' ? romanizedArtistName(albumDisplayArtist(album)) : '';
}

// J3: hover text on desktop; on phones its own line, shown by mobile-layout.css.
function buildAlbumDetailsRomanizedArtistHtml(romanized) {
  const latin = String(romanized || '').trim();
  return latin ? `<div class="album-details-header__romanized">(${escapeHtml(latin)})</div>` : '';
}

// MusicBrainz's release type ("Live", "EP • Live") wins over the local tag.
function albumDetailsReleaseType(album) {
  return album?.musicbrainz_release?.type_label || album?.release_type || 'ALBUM';
}

function buildAlbumDetailsHeaderHtml(config = {}) {
  const layout = normalizeAlbumDetailsLayout(config.layout);
  const variant = config.variant === 'copy' ? 'copy' : 'album';
  const titleId = escapeHtml(config.titleId || 'track-modal-title');
  const subtitleId = escapeHtml(config.subtitleId || 'track-modal-subtitle');
  const actionHtml = String(config.actionsHtml || '');
  const leadingHtml = String(config.leadingHtml || '');
  if (variant === 'copy') {
    const title = escapeHtml(config.title || '');
    const subtitle = escapeHtml(config.subtitle || '');
    const eyebrow = escapeHtml(config.eyebrow || '');
    return `<header class="album-details-header" data-album-details-layout="classic_bar" data-album-details-variant="copy"><div class="album-details-header__identity"><div class="album-details-header__copy">${eyebrow ? `<div class="album-details-header__eyebrow">${eyebrow}</div>${buildAlbumDetailsRomanizedArtistHtml(config.eyebrowRomanized)}` : ''}<div class="album-details-header__primary-row">${leadingHtml}<h3 class="album-details-header__primary" id="${titleId}">${title}</h3></div><div class="album-details-header__secondary" id="${subtitleId}">${subtitle}</div></div></div>${actionHtml ? `<div class="album-details-header__actions">${actionHtml}</div>` : ''}</header>`;
  }
  const artistRomanized = String(config.artistRomanized || '').trim();
  // A split group's qualifier is dimmed after the name: "Twin Name (Poland)".
  const artistParts = typeof artistDisplayParts === 'function' ? artistDisplayParts(config.artist || '') : { name: config.artist || '', qualifier: '' };
  const artistName = artistRomanized && config.artist
    ? `<span title="${escapeHtml(artistRomanized)}">${escapeHtml(artistParts.name)}</span>`
    : escapeHtml(artistParts.name);
  const artist = artistParts.qualifier
    ? `${artistName} <span class="album-details-header__aka">${escapeHtml(artistParts.qualifier)}</span>`
    : artistName;
  // "Title (a.k.a. Other title)", dimmed, after the title and before the year.
  const alternatives = Array.isArray(config.alternativeTitles) ? config.alternativeTitles.filter(Boolean) : [];
  const album = `${escapeHtml(config.album || 'Album')}${alternatives.length
    ? ` <span class="album-details-header__aka">(a.k.a. ${escapeHtml(alternatives.join(', '))})</span>` : ''}`;
  const year = escapeHtml(config.year || '');
  const releaseType = escapeHtml(config.releaseType || 'ALBUM');
  const tags = Array.isArray(config.tags) ? config.tags.filter(Boolean) : [];
  const tagParts = tags.map((tag) => {
    const label = String(tag).trim();
    const missingClass = label.toLowerCase() === 'missing' ? ' album-details-header__tag--missing' : '';
    return `<span class="album-details-header__tag${missingClass}">${escapeHtml(label)}</span>`;
  });
  const sourceMarkersHtml = String(config.sourceMarkersHtml || '');
  const tagHtml = sourceMarkersHtml + tagParts.join('');
  const compactIdentity = [artist, album, year].filter(Boolean).join(' <span aria-hidden="true">•</span> ');
  const stackedPrimary = [artist, album].filter(Boolean).join(' <span aria-hidden="true">•</span> ');
  const secondaryValues = layout === 'editorial_canvas'
    ? [{ value: artist }, { value: year }, { value: releaseType, releaseType: true }]
    : [{ value: year }, { value: releaseType, releaseType: true }];
  const secondaryParts = secondaryValues
    .filter((part) => part.value)
    .map((part) => `<span${part.releaseType ? ' class="album-details-header__release-type"' : ''}>${part.value}</span>`);
  const secondaryHtml = [...secondaryParts, sourceMarkersHtml, ...tagParts].join('');
  const primary = layout === 'classic_bar' ? compactIdentity : (layout === 'editorial_canvas' ? album : stackedPrimary);
  return `<header class="album-details-header" data-album-details-layout="${layout}"><div class="album-details-header__identity"><div class="album-details-header__primary-row"><h3 class="album-details-header__primary" id="${titleId}">${primary}</h3></div>${buildAlbumDetailsRomanizedArtistHtml(artistRomanized)}${layout === 'classic_bar' ? `<div class="album-details-header__tags">${releaseType ? `<span class="album-details-header__release-type">${releaseType}</span>` : ''}${tagHtml}</div>` : `<div class="album-details-header__secondary" id="${subtitleId}">${secondaryHtml}</div>`}</div>${actionHtml ? `<div class="album-details-header__actions">${actionHtml}</div>` : ''}${layout === 'classic_bar' ? `<div class="track-modal-subtitle" id="${subtitleId}"></div>` : ''}</header>`;
}

// UI-ARTQ: the poor-art warning sits on the album art's top-right corner (desktop) or the album page
// body's top-right corner (mobile), never in the header. Collapsed it is the icon; hover or focus
// expands it leftward to its full text. The Album page setting hides it (data-album-art-quality-alert).
function renderAlbumArtQualityAlert(coverElement, album) {
  const page = coverElement?.closest?.('#track-modal');
  page?.querySelectorAll?.('.album-details-art-quality-alert').forEach((node) => node.remove());
  // Owner (11-17): an album opened from Problematic Files carries its reasons, not the Album Details flag.
  const poorArt = album?.poor_art_quality === true
    || (Array.isArray(album?.problem_reasons) && album.problem_reasons.includes('Poor art quality'));
  if (!poorArt || !coverElement) return;
  const mobile = Boolean(page?.classList?.contains('is-mobile-page'))
    && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const host = mobile ? coverElement.closest('.track-modal-body') : coverElement.querySelector('.track-modal-cover-shell');
  host?.insertAdjacentHTML('beforeend', buildSmallAlertHtml({
    severity: 'warning',
    message: 'Poor art quality',
    className: 'album-details-art-quality-alert',
    focusable: true,
  }));
}

const ALBUM_SERVICE_LINK_PROVIDERS = Object.freeze({
  discogs: Object.freeze({ label: 'Discogs', host: /(^|\.)discogs\.com$/, icon: '/static/images/icons/service-discogs.png' }),
  musicbrainz: Object.freeze({ label: 'MusicBrainz', host: /(^|\.)musicbrainz\.org$/, icon: '/static/images/icons/service-musicbrainz.png' }),
});

// Known release pages under the album art. Only HTTPS pages on each service's own host render.
function buildAlbumServiceLinksHtml(links = []) {
  const items = (Array.isArray(links) ? links : []).map((link) => {
    const provider = ALBUM_SERVICE_LINK_PROVIDERS[String(link?.provider || '')];
    let url = null;
    try { url = new URL(String(link?.url || '')); } catch { url = null; }
    if (!provider || !url || url.protocol !== 'https:' || !provider.host.test(url.hostname)) return '';
    return `<a class="album-details-service-link" href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer"><img class="album-details-service-link__icon" src="${provider.icon}" alt="" width="16" height="16"><span class="album-details-service-link__label">${provider.label}</span></a>`;
  }).filter(Boolean);
  return items.length ? `<div class="album-details-service-links" aria-label="Release pages">${items.join('')}</div>` : '';
}

function buildAlbumDetailsHeaderActionsHtml(config = {}) {
  const missing = Boolean(config.missing);
  const capabilities = typeof window === 'undefined' ? null : window.AlbumHavenCapabilities;
  const canOpenFolder = !capabilities || capabilities.allows('library.files.open_location');
  const editLabel = missing ? 'Edit album tags unavailable while album is missing' : 'Edit album tags';
  const folderLabel = missing ? 'Open album folder unavailable while album is missing' : 'Open album in File Explorer';
  const editAttributes = { id: 'track-modal-edit-tags' };
  const folderAttributes = { id: 'track-modal-folder' };
  if (!missing) {
    editAttributes['data-open-track-modal-editor'] = '1';
    if (canOpenFolder) folderAttributes['data-open-track-modal-folder'] = '1';
  }
  return [
    ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: editLabel,
      title: editLabel,
      disabled: missing,
      className: 'track-modal-edit-tags album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit',
      attributes: editAttributes,
    }),
    canOpenFolder ? ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: folderLabel,
      title: folderLabel,
      disabled: missing,
      className: 'track-modal-folder album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--folder',
      attributes: folderAttributes,
    }) : '',
    ButtonComponent.renderActionButton({
      presentation: 'bare',
      ariaLabel: 'Close tracklist',
      className: 'track-modal-close album-details-header__action',
      iconClass: 'album-details-header__action-icon album-details-header__action-icon--close',
      attributes: { id: 'track-modal-close', 'data-close-track-modal': '1' },
    }),
  ].join('');
}

function buildLooseTracksHeaderActionsHtml() {
  return ButtonComponent.renderActionButton({
    presentation: 'bare',
    ariaLabel: 'Edit tags',
    title: 'Edit tags',
    className: 'track-modal-edit-tags album-details-header__action',
    iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit',
    attributes: { id: 'non-album-modal-edit-tags', 'data-open-non-album-tag-editor': '1' },
  });
}

function buildLooseTracksPageHeaderHtml(config = {}) {
  return buildGalleryBarContentsHtml({
    pageHeading: true,
    leadingHtml: config.leadingHtml,
    title: 'Loose Tracks',
    titleId: 'non-album-modal-title',
    summary: config.subtitle,
    summaryId: 'non-album-modal-subtitle',
    actionsHtml: config.actionsHtml,
  });
}

const MISSING_ALBUM_REASON_TEXT = {
  deleted: 'The files of this album were deleted from disk.',
  unreachable: 'The drive or network share holding this album cannot be reached. It returns on its own once the drive is reachable again.',
};

function buildMissingAlbumDetailsHtml(config = {}) {
  const rescanButton = config.canRemove
    ? ButtonComponent.renderButton({
      label: 'Re-scan',
      size: 'small',
      disabled: config.rescanRunning === true,
      attributes: {
        'data-rescan-missing-album': '1',
        'data-album-key': config.albumKey || '',
        ...(config.rescanRunning === true ? { 'aria-busy': 'true' } : {}),
      },
    })
    : '';
  const removeButton = config.canRemove
    ? ButtonComponent.renderButton({ label: 'Remove from library', variant: 'primary', size: 'small', className: 'on-page-alert__remove', attributes: { 'data-remove-missing-album': '1', 'data-album-key': config.albumKey || '' } })
    : '';
  // A kept album is the user's: it is never removed automatically once its files are deleted.
  const keepButton = ButtonComponent.renderButton({
    label: 'Keep as missing',
    size: 'small',
    attributes: config.canRemove
      ? { 'data-keep-missing-album': '1', 'data-album-key': config.albumKey || '' }
      : { 'data-close-track-modal': '1' },
  });
  const reason = MISSING_ALBUM_REASON_TEXT[config.reason] || 'This album cannot be found under the current libraries.';
  // A Re-scan's answer replaces the stored reason until the alert is closed.
  const rescanMessage = String(config.rescanMessage || '').trim();
  const message = rescanMessage || (config.canRemove
    ? `${reason} Its library entry is still saved.`
    : `${reason} Ask an owner or administrator to remove it.`);
  return buildOnPageAlertHtml({
    severity: 'error',
    title: 'Album details unavailable',
    message,
    className: rescanMessage ? 'missing-album-rescan-result' : '',
    // Remove from library is the right-most action (owner, 2026-11-25).
    actionsHtml: `${rescanButton}${keepButton}${removeButton}`,
  });
}

// The MusicBrainz series the album is part of: a Series line for real series and a Featured
// In line for the lists, awards and collections that name the album.
// Each shows only when it has an entry; every name is a link to that series' gallery.
// Web: one line, "Series: <name>". Several names are comma-separated and,
// when they do not fit, wrap left-aligned under the first name. Phone
// (approved 4A): the label above its names.
function buildAlbumDetailsSeriesHtml(album, { inline = false } = {}) {
  const series = Array.isArray(album?.musicbrainz_series) ? album.musicbrainz_series.filter((item) => item?.mbid) : [];
  return [['series', 'Series'], ['featured_in', 'Featured In']].map(([kind, label]) => {
    const links = series.filter((item) => (item.kind === 'featured_in' ? 'featured_in' : 'series') === kind)
      .map((item) => `<button type="button" class="album-open-trigger album-title-button album-details-series__link" title="Show all albums in this series" data-open-series="${escapeHtml(item.mbid)}">${escapeHtml(item.name || '')}</button>`);
    if (!links.length) return '';
    return inline
      ? `<div class="album-details-series album-details-series--inline" data-album-details-series="${kind}"><span class="album-details-series__label">${label}:</span> <span class="album-details-series__names">${links.join(', ')}</span></div>`
      : `<div class="album-details-series" data-album-details-series="${kind}"><div class="section-split-label">${label}</div>${links.join('')}</div>`;
  }).join('');
}

// Web: under the cover. Phone: below the track table; the header never grows.
function syncAlbumDetailsSeries(album, { cover, list, mobile } = {}) {
  document.querySelectorAll('#track-modal [data-album-details-series]').forEach((block) => block.remove());
  const html = buildAlbumDetailsSeriesHtml(album, { inline: !mobile });
  if (!html) return;
  if (mobile) list?.insertAdjacentHTML('afterend', html);
  else cover?.insertAdjacentHTML('beforeend', html);
}

// A Re-scan that found the album says so where the missing alert stood.
function buildMissingAlbumRescanFoundHtml(message) {
  return buildOnPageAlertHtml({ severity: 'success', message, role: 'status', className: 'missing-album-rescan-result' });
}

/* Inline album metadata and the pinned Gallery Bar never own visible identity
   simultaneously. A taller wrapped identity must finish scrolling out too. */
function resolveMobileAlbumHeaderState({ albumPage, hasInlineIdentity, hasCover,
  viewportTop, coverBottom, identityBottom } = {}) {
  const bodyOwnsIdentity = Boolean(albumPage && hasInlineIdentity
    && (!Number.isFinite(identityBottom) || identityBottom > viewportTop + 1
      || (hasCover && Number.isFinite(coverBottom) && coverBottom > viewportTop + 1)));
  return {
    bodyOwnsIdentity,
    showCover: Boolean(albumPage && hasCover && !bodyOwnsIdentity
      && Number.isFinite(coverBottom) && coverBottom <= viewportTop + 1),
  };
}

/* Both approved small layouts reuse the live artwork, actions and track table.
   Relocate the existing action nodes, rather than duplicating their state/handlers. */
function syncMobileAlbumComposition(album) {
  const overlay = document.getElementById('track-modal');
  const cover = document.getElementById('track-modal-cover');
  const body = cover?.closest('.track-modal-body');
  if (!overlay || !cover || !body || !album) return;
  const mobile = overlay.classList.contains('is-mobile-page') && usesMobilePageLayout();
  const layout = normalizeAlbumDetailsLayout(document.documentElement.getAttribute('data-album-details-layout'));
  const inline = mobile && layout !== 'classic_bar';
  overlay.dataset.mobileAlbumLayout = mobile ? layout : '';
  let overview = body.querySelector('.mobile-album-overview');
  let identity = body.querySelector('.mobile-album-identity');
  let rail = overview?.querySelector(':scope > .mobile-album-overview__rail');
  const freshSourceMarkers = overlay.querySelector('.album-details-header .album-details-cover-source-markers');
  const retainedSourceMarkers = overview?.querySelector('.album-details-cover-source-markers')
    || cover.querySelector('.track-modal-cover-shell > .album-details-cover-source-markers');
  if (freshSourceMarkers && retainedSourceMarkers && freshSourceMarkers !== retainedSourceMarkers) {
    retainedSourceMarkers.remove();
  }
  const sourceMarkers = freshSourceMarkers || retainedSourceMarkers;
  if (inline && !overview) {
    overview = document.createElement('div');
    overview.className = 'mobile-album-overview';
    cover.before(overview);
    overview.appendChild(cover);
  }
  if (inline && !rail) {
    rail = document.createElement('div');
    rail.className = 'mobile-album-overview__rail';
    overview.prepend(rail);
  }
  if (inline && !identity) {
    identity = document.createElement('div');
    identity.className = 'mobile-album-identity';
  }
  // Classic/desktop keeps the copy outside its retired overview; reattach on return.
  if (inline && identity.parentElement !== overview) overview.appendChild(identity);
  if (sourceMarkers) {
    // INT-040 (owner, 11-08 evening): web shows the sources on the art (on hover) in every layout; on a phone
    // Compact and Large cover pin them inside the art's bottom-left corner (Compact's never expand), and
    // Centered cover keeps them beside the art, under Back.
    const artHost = cover.querySelector('.track-modal-cover-shell');
    const host = mobile && layout === 'editorial_canvas' ? rail : artHost;
    if (host) host.appendChild(sourceMarkers);
    sourceMarkers.toggleAttribute('data-badges-fixed', mobile && layout === 'stacked_bar');
  }
  if (identity) {
    identity.hidden = !inline;
    if (inline) {
      const centered = layout === 'editorial_canvas';
      const artist = albumDisplayArtist(album);
      identity.innerHTML = buildAlbumDetailsHeaderHtml({
        variant: 'copy', titleId: 'mobile-album-identity-title', subtitleId: 'mobile-album-identity-summary',
        title: album.display_title || album.display_name || album.name || 'Album',
        eyebrow: centered ? [artist, album.display_year || album.year].filter(Boolean).join(' • ') : artist,
        eyebrowRomanized: albumDetailsRomanizedArtist(album),
        subtitle: centered ? '' : [album.display_year || album.year, album.total_duration_display].filter(Boolean).join(' • '),
      });
      // B has exactly two visible lines. Keep the shared header builder unchanged.
      identity.querySelector('.album-details-header__secondary').hidden = centered;
    }
  }
  const freshActions = cover.querySelector('.album-artbox__overlay');
  const previousActions = overview?.querySelector('.mobile-album-actions');
  if (inline) {
    // A cover refresh creates a new overlay; retire the old, relocated one.
    if (freshActions && previousActions && freshActions !== previousActions) previousActions.remove();
    const actions = freshActions || previousActions;
    if (String(album.inventory_status || '').toLowerCase() === 'missing') actions?.remove();
    else if (actions) {
      actions.classList.add('mobile-album-actions');
      overview.appendChild(actions);
    }
  } else if (overview) {
    const actions = freshActions || previousActions;
    if (freshActions && previousActions && freshActions !== previousActions) previousActions.remove();
    if (actions) {
      actions.classList.remove('mobile-album-actions');
      cover.querySelector('.album-artbox')?.appendChild(actions);
    }
    // The one Back control returns to its shared bar when leaving the inline layout.
    const back = overview.querySelector('#mobile-back-button');
    if (back) document.getElementById('mobile-page-header')?.prepend(back);
    overview.before(cover);
    if (identity) overview.before(identity);
    overview.remove();
  }
  // Here rather than at render time: album details render before the phone page is presented,
  // and this also runs after presentation and on every breakpoint change (approved 1B / 4A).
  syncAlbumDetailsSeries(album, { cover, list: document.getElementById('track-modal-list'), mobile });
  if (mobile) {
    const descriptor = mobilePageState.pages.find(page => page.kind === 'album');
    if (descriptor) Object.assign(descriptor, mobilePageDescriptor('album', album));
    syncMobilePageShell();
  }
}
