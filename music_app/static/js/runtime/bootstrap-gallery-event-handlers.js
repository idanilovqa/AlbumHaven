function handleGalleryBootstrapClick(event) {
  if (typeof handleGalleryMainClick === 'function' && handleGalleryMainClick(event)) return;
  if (typeof handleLibraryNavigationClick === 'function' && handleLibraryNavigationClick(event)) return;
  // A genre list's "…" and a card's counted genre open the list; neither they nor the open list opens the album.
  const morePills = event.target.closest('[data-metadata-pill-more], [data-metadata-pill-counted]');
  if (morePills) {
    event.preventDefault();
    toggleMetadataPillPopover(morePills);
    return;
  }
  if (event.target.closest('.ui-metadata-pill-popover')) return;
  const artistTreeAction = event.target.closest('[data-artist-tree-action="scroll-to-artist"]');
  if (artistTreeAction) {
    event.preventDefault();
    const menu = artistTreeAction.closest('#artist-tree-context-menu');
    const artist = String(menu?.dataset?.artist || '').trim();
    hideArtistTreeContextMenu();
    closeArtistsDrawer({ restoreFocus: false });
    void scrollRootGalleryToArtist(artist);
    return;
  }
  const seriesKind = event.target.closest('#artist-tree-context-menu [data-series-tree-kind]');
  if (seriesKind) {
    event.preventDefault();
    const mbid = seriesKind.closest('#artist-tree-context-menu').dataset.series || '';
    hideArtistTreeContextMenu();
    void saveSeriesKind(mbid, seriesKind.getAttribute('data-series-tree-kind') || null);
    return;
  }
  // The series header's edit icon opens the same Series or Featured In menu, under the icon.
  const seriesKindEdit = event.target.closest('[data-series-kind-edit]');
  if (seriesKindEdit) {
    event.preventDefault();
    const rect = seriesKindEdit.getBoundingClientRect();
    showSeriesTreeContextMenu(rect.left, rect.bottom, seriesKindEdit.getAttribute('data-series-kind-edit') || '');
    return;
  }
  const seriesGroup = event.target.closest('[data-series-tree-group]');
  if (seriesGroup) {
    event.preventDefault();
    const kind = seriesGroup.getAttribute('data-series-tree-group');
    if (toggleSeriesTreeGroup(kind)) {
      renderSidebar();
      document.querySelector(`[data-series-tree-group="${kind}"]`)?.focus({ preventScroll: true });
    }
    return;
  }
  const keepMissingAlbumButton = event.target.closest('[data-keep-missing-album="1"]');
  if (keepMissingAlbumButton) {
    event.preventDefault();
    void keepMissingAlbum(resolveTrackModalActionAlbum(keepMissingAlbumButton));
    return;
  }
  const rescanMissingAlbumButton = event.target.closest('[data-rescan-missing-album="1"]');
  if (rescanMissingAlbumButton) {
    event.preventDefault();
    if (!rescanMissingAlbumButton.disabled) {
      void rescanMissingAlbum(resolveTrackModalActionAlbum(rescanMissingAlbumButton), rescanMissingAlbumButton);
    }
    return;
  }
  const removeMissingAlbumButton = event.target.closest('[data-remove-missing-album="1"]');
  if (removeMissingAlbumButton) {
    event.preventDefault();
    const album = resolveTrackModalActionAlbum(removeMissingAlbumButton);
    const runtimeOptions = typeof album?.constructor === 'function' ? new album.constructor() : {};
    runtimeOptions.source = 'album-details';
    void confirmMissingAlbumRemoval(album, runtimeOptions);
    return;
  }
  const toggleCombineSimilarArtistsButton = event.target.closest('[data-toggle-combine-similar-artists="1"]');
  if (toggleCombineSimilarArtistsButton && !toggleCombineSimilarArtistsButton.disabled) {
    event.preventDefault();
    const artist = getCurrentGalleryPreferenceArtist();
    if (artist) {
      setCombineSimilarArtistsPreference(artist, !getCombineSimilarArtistsPreference(artist));
      renderGalleryOptionsMenu();
      renderArtistGroups({ preserveScroll: true });
    }
    return;
  }
  // One choice for every family: the view comes again with all the albums of its bands, or with the connected ones.
  if (event.target.closest('[data-toggle-family-all-albums="1"]')) {
    event.preventDefault();
    setFamilyAllAlbumsPreference(!getFamilyAllAlbumsPreference());
    updateGalleryMainControls();
    void refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true, replaceInFlight: true });
    return;
  }
  const openNonAlbumModalButton = event.target.closest('[data-open-non-album-modal="1"]');
  if (openNonAlbumModalButton) {
    event.preventDefault();
    openNonAlbumModal();
    return;
  }

  const closeNonAlbumModalButton = event.target.closest('[data-close-non-album-modal="1"]');
  const nonAlbumOverlay = document.getElementById('non-album-modal');
  // The desktop Loose Tracks page has no backdrop; only the modal presentation closes on an outside click.
  if (closeNonAlbumModalButton || (!nonAlbumOverlay?.classList?.contains('non-album-modal--page')
      && overlayClickStartedOnOverlay(nonAlbumOverlay, event))) {
    event.preventDefault();
    closeNonAlbumModal();
    return;
  }

  const clearNonAlbumTrackSelectionButton = event.target.closest('[data-clear-non-album-track-selection="1"]');
  if (clearNonAlbumTrackSelectionButton) {
    event.preventDefault();
    clearNonAlbumTrackSelection();
    return;
  }

  const openNonAlbumTagEditorButton = event.target.closest('[data-open-non-album-tag-editor="1"]');
  if (openNonAlbumTagEditorButton) {
    event.preventDefault();
    openNonAlbumTagEditor();
    return;
  }

  const openTracklistButton = event.target.closest('[data-open-tracklist="1"]');
  if (openTracklistButton) {
    event.preventDefault();
    openTrackModalForButton(openTracklistButton);
    return;
  }

  const albumRow = event.target.closest('.album-card[data-gallery-display="list"]');
  if (albumRow && !event.target.closest('button, a, input, select, textarea, [role="button"]')) {
    const trigger = albumRow.querySelector('[data-open-tracklist="1"]');
    if (trigger) { event.preventDefault(); openTrackModalForButton(trigger); }
    return;
  }

  const relatedToggle = event.target.closest('#related-toggle');
  if (relatedToggle) {
    event.preventDefault();
    state.relatedExpanded = !state.relatedExpanded;
    renderRelated();
    return;
  }

  const trackModalFolderButton = event.target.closest('[data-open-track-modal-folder="1"]');
  if (trackModalFolderButton) {
    event.preventDefault();
    openAlbumInExplorer(resolveTrackModalActionAlbum(trackModalFolderButton));
    return;
  }

  const trackModalDuplicateFolderButton = event.target.closest('[data-open-track-modal-duplicate-folder="1"]');
  if (trackModalDuplicateFolderButton) {
    event.preventDefault();
    openAlbumInExplorer(resolveTrackModalDuplicateSourceAlbum(trackModalDuplicateFolderButton));
    return;
  }

  if (event.target.closest('[data-open-additional-artbox="1"]')) {
    event.preventDefault();
    openAlbumAdditionalArtboxLookup();
    return;
  }

  if (event.target.closest('[data-additional-artbox-quick-search="1"]')) {
    event.preventDefault();
    void quickSearchAlbumAdditionalArtbox();
    return;
  }

  const trackModalEditTagsButton = event.target.closest('[data-open-track-modal-editor="1"]');
  if (trackModalEditTagsButton) {
    event.preventDefault();
    // Details shown from memory are checked first, so the editor starts from current tags.
    const openEditor = () => openTagEditor(resolveTrackModalDuplicateSourceAlbum(trackModalEditTagsButton), { tracksMode: 'all' });
    if (typeof afterOpenedAlbumDetailsChecked === 'function') void afterOpenedAlbumDetailsChecked(openEditor);
    else openEditor();
    return;
  }

  const albumAction = event.target.closest('[data-album-card-action]');
  if (albumAction) {
    event.preventDefault();
    const action = albumAction.getAttribute('data-album-card-action') || '';
    const menu = document.getElementById('album-card-context-menu');
    const menuAlbumKey = menu?.dataset.albumKey || '';
    const album = menu?.albumContext || resolveGalleryCardAlbum(menuAlbumKey);
    const originCardKey = menu?.dataset.originCardKey || '';

    hideAlbumCardContextMenu();

    if (action === 'add-artbox') {
      beginAlbumAdditionalArtbox();
      return;
    }

    if (action === 'remove-artbox') {
      void removeAlbumAdditionalArtbox();
      return;
    }

    if (action === 'separate-release') {
      void separateAlbumRelease(albumAction.getAttribute('data-separate-release-key') || menuAlbumKey);
      return;
    }

    if (action === 'go-to-artist') {
      openArtistGallery(albumAction.getAttribute('data-go-to-artist') || '');
      return;
    }

    if (action === 'open-explorer') {
      openAlbumInExplorer(album);
      return;
    }

    if (action === 'edit-tags') {
      if (canEditAlbumTags(album)) {
        openTagEditor(album, { tracksMode: 'all', originCardKey });
      }
      return;
    }

    if (action === 'move_to_hoard' || action === 'move_to_library') {
      performAlbumMove(album, action);
      return;
    }

    if (action === 'mark-version') {
      void openVersionPickerModal(album);
      return;
    }

    if (typeof runAlbumMenuMusicBrainzAction === 'function') runAlbumMenuMusicBrainzAction(action, album);

    return;
  }

  // Each artbox browses its own stack (owner 2026-12-11).
  const coverStackArtbox = (element) => Number(
    element.closest?.('.album-details-cover-stack')?.getAttribute?.('data-album-details-artbox'),
  ) || 0;
  const rearCoverButton = event.target.closest('[data-album-details-cover-index]');
  if (rearCoverButton && !rearCoverButton.classList.contains('is-unavailable')) {
    event.preventDefault();
    const artbox = coverStackArtbox(rearCoverButton);
    browseTrackModalSelectedCover(
      Number(rearCoverButton.getAttribute('data-album-details-cover-index')),
      artbox ? { absolute: true, artbox } : { absolute: true },
    );
    return;
  }

  const coverStepButton = event.target.closest('[data-album-details-cover-step]');
  if (coverStepButton) {
    event.preventDefault();
    const artbox = coverStackArtbox(coverStepButton);
    const step = Number(coverStepButton.getAttribute('data-album-details-cover-step'));
    if (artbox) browseTrackModalSelectedCover(step, { artbox });
    else browseTrackModalSelectedCover(step);
    return;
  }

  const lightboxTrigger = event.target.closest('[data-open-lightbox="1"]');
  if (lightboxTrigger) {
    event.preventDefault();
    const items = lightboxTrigger.getAttribute('data-lightbox-gallery') === 'visible'
      ? getLightboxGalleryItems()
      : [];
    const shownPreview = lightboxTrigger.querySelector('img');
    const open = () => openImageLightbox(
      lightboxTrigger.getAttribute('data-cover-src'),
      lightboxTrigger.getAttribute('data-cover-alt'),
      {
        items,
        sourceAlbumKey: getTrackModalLightboxSourceAlbumKey(lightboxTrigger),
        previewSrc: lightboxTrigger.getAttribute('data-cover-preview-src'),
        shownPreviewSrc: shownPreview?.complete && shownPreview.naturalWidth > 0 ? shownPreview.currentSrc : '',
      },
    );
    if (typeof pressAlbumTrackArt !== 'function' || !pressAlbumTrackArt(lightboxTrigger, event, open)) open();
    return;
  }

  const lightboxOverlay = event.target.closest('#image-lightbox');
  if (lightboxOverlay) {
    const closeButton = event.target.closest('#image-lightbox-close');
    const prevButton = event.target.closest('#image-lightbox-prev');
    const nextButton = event.target.closest('#image-lightbox-next');
    const retryButton = event.target.closest('#image-lightbox-retry');
    const image = event.target.closest('#image-lightbox-image');
    if (retryButton) {
      event.preventDefault();
      retryActiveLightboxImage();
      return;
    }
    if (prevButton) {
      event.preventDefault();
      stepLightbox(-1);
      return;
    }
    if (nextButton) {
      event.preventDefault();
      stepLightbox(1);
      return;
    }
    if (closeButton || (!image && overlayClickStartedOnOverlay(lightboxOverlay, event))) {
      event.preventDefault();
      closeImageLightbox();
      return;
    }
  }

  const tabButton = event.target.closest('[data-track-tab-index]');
  if (tabButton) {
    event.preventDefault();
    const index = Number(tabButton.getAttribute('data-track-tab-index'));
    if (Number.isInteger(index) && state.modalReleases[index]) {
      state.modalReleaseIndex = index;
      hideVersionContextMenu();
      openTrackModal(state.modalReleases[index], {
        coverLightboxGallery: state.ui.trackModalCoverLightboxGallery !== false,
        releaseSet: { releases: state.modalReleases.slice(), selectedIndex: index },
      });
    }
    return;
  }

  const fullRescanAction = event.target.closest('[data-status-action="full-rescan"]');
  if (fullRescanAction) {
    event.preventDefault();
    hideStatusContextMenu();
    triggerLibraryRefresh(true);
    return;
  }

  const goToScanPageAction = event.target.closest('[data-status-action="go-to-scan-page"]');
  if (goToScanPageAction) {
    event.preventDefault();
    hideStatusContextMenu();
    openScanPage();
    return;
  }

  const fetchCoversAction = event.target.closest('[data-status-action="fetch-covers"]');
  if (fetchCoversAction) {
    event.preventDefault();
    hideStatusContextMenu();
    fetchUnsuccessfulAlbumCovers();
    return;
  }

  const cancelCoverScanAction = event.target.closest('[data-status-action="cancel-cover-scan"]');
  if (cancelCoverScanAction) {
    event.preventDefault();
    hideStatusContextMenu();
    cancelAlbumCoverScan();
    return;
  }

  const musicBrainzSyncAction = event.target.closest('[data-status-action="musicbrainz-sync"]');
  if (musicBrainzSyncAction) {
    event.preventDefault();
    triggerMusicBrainzArtistSync();
    return;
  }

  const artistProblemAction = event.target.closest('[data-open-musicbrainz-artist-problem]');
  if (artistProblemAction) {
    event.preventDefault();
    openMusicBrainzArtistProblem(artistProblemAction.dataset.openMusicbrainzArtistProblem);
    return;
  }

  const indicator = event.target.closest('#scan-indicator');
  if (indicator) {
    event.preventDefault();
    hideStatusContextMenu();
    if (
      indicator.classList.contains('is-busy')
      || state.status?.scan_in_progress
      || state.status?.relations_in_progress
      || state.status?.covers_in_progress
    ) {
      return;
    }
    triggerLibraryRefresh();
    return;
  }

  const allArtistsLink = event.target.closest('[data-sidebar-all-artists="1"]');
  if (allArtistsLink) {
    event.preventDefault();
    const isLibraryHome = allArtistsLink.getAttribute?.('data-library-home') === '1';
    const opensMobileHome = Boolean(
      isLibraryHome
      && typeof usesMobilePageLayout === 'function'
      && usesMobilePageLayout()
    );
    if (opensMobileHome && typeof prepareMobileGalleryNavigation === 'function') {
      prepareMobileGalleryNavigation();
    }
    // The logo is the library landing page (owner 2026-11-16): the All artists gallery it opens brings the side
    // panel back to the Artists tree through syncLibraryNavigationToMainPanel.
    const activeSearchQuery = isLibraryHome ? '' : String(state.view?.query || '').trim();
    if (isLibraryHome) {
      resetLibraryHomeNavigation();
      clearMobileSearchResultsMarker();
      state.ui.gallerySearchGeneration = Number(state.ui.gallerySearchGeneration || 0) + 1;
      state.ui.preSearchView = null;
      state.ui.preSearchViewOrigin = null;
      state.ui.failedGallerySearch = null;
    }
    clearPendingGallerySearchCommit();
    updateGallerySearchDraftQuery(activeSearchQuery);
    state.ui.pendingSearchClearOnBlur = false;
    const searchInput = document.getElementById('search-input');
    if (searchInput) searchInput.value = activeSearchQuery;
    if (isLibraryHome && typeof syncMobileSearchQueryIndicator === 'function') {
      syncMobileSearchQueryIndicator();
    }
    closeRecentSearchPopover();
    // A freshly loaded root gallery says all_artists_active: false yet shows exactly what Home shows;
    // only the view's surface decides whether Home has anything to load.
    const alreadyAtLibraryHome = Boolean(
      isLibraryHome
      && !opensMobileHome
      && resolveViewSurface(state.view || {}) === 'albums'
      && !String(state.view?.query || '').trim()
      && !String(state.view?.selected_artist || '').trim()
      && !String(state.view?.selected_album_top || '').trim()
      && !String(state.view?.selected_series || '').trim()
      && !(Array.isArray(state.view?.related_filter_artists) && state.view.related_filter_artists.length)
      && !Boolean(state.view?.primary_filter_active)
      && !Boolean(state.view?.gallery_page?.has_previous)
      && !String(state.view?.gallery_page?.anchor_artist || '').trim()
      && !Boolean(state.busy)
      && !Boolean(state.ui?.activeViewRequestController)
      && !Boolean(state.ui?.pendingViewRequest)
      && !String(state.ui?.pendingSidebarSelectedArtist || '').trim()
    );
    if (alreadyAtLibraryHome) {
      releasePendingGallerySearchSuspensions();
      renderSidebar();
      renderArtistGroups({ preserveScroll: true });
      closeArtistsDrawer({ restoreFocus: false });
      state.view.search_context = null;
      pushBrowserViewState({
        ...state.view,
        query: '',
        selected_artist: '',
        all_artists_active: true,
        related_filter_artists: [],
        primary_filter_active: false,
        search_context: null,
      });
      return;
    }
    releasePendingGallerySearchSuspensions();
    let coverLoadSuspensionToken = 0;
    if (
      typeof virtualGrid !== 'undefined'
      && virtualGrid
      && typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction === 'function'
    ) {
      coverLoadSuspensionToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
    }
    const resumeCoverLoads = (requestResult = true, force = false) => {
      if (
        !force
        && requestResult === false
        && (Boolean(state.ui?.activeViewRequestController) || Boolean(state.ui?.pendingViewRequest))
      ) {
        scheduleBrowserTimeout(() => resumeCoverLoads(false), 16);
        return;
      }
      if (
        typeof virtualGrid !== 'undefined'
        && virtualGrid
        && typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction === 'function'
      ) {
        virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(coverLoadSuspensionToken);
      }
    };
    closeArtistsDrawer({ restoreFocus: false });
    const nextView = {
      ...state.view,
      ...(opensMobileHome ? {
        surface: {
          ...(state.view?.surface || {}),
          active: 'home',
        },
        surface_request: 'home',
      } : {}),
      query: activeSearchQuery,
      selected_artist: '',
      selected_album_top: '',
      album_top: null,
      // A series gallery is left too: a view that keeps its series resolves to that series again.
      selected_series: '',
      series: null,
      all_artists_active: !opensMobileHome,
      related_filter_artists: [],
      primary_filter_active: false,
      ...(isLibraryHome ? { search_context: null } : {}),
    };
    state.gallery.sidebarArtistsOverride = null;
    state.gallery.sidebarShowAllArtistsOverride = null;
    state.ui.pendingSidebarSelectedArtist = '';
    state.ui.pendingSidebarAllArtistsActive = !opensMobileHome;
    if (opensMobileHome) {
      const reusableHomeBrowseView = typeof getReusableRootBrowseView === 'function'
        ? getReusableRootBrowseView({ ...nextView, surface: { active: 'albums' }, surface_request: 'albums' })
        : null;
      const holdsLibraryTree = Array.isArray(reusableHomeBrowseView?.artists_sidebar);
      if (holdsLibraryTree) {
        nextView.artists_sidebar = reusableHomeBrowseView.artists_sidebar;
        nextView.artists_sidebar_start = reusableHomeBrowseView.artists_sidebar_start ?? null;
        if (reusableHomeBrowseView.artist_count !== undefined) nextView.artist_count = reusableHomeBrowseView.artist_count;
        nextView.show_all_artists_sidebar_link = reusableHomeBrowseView.show_all_artists_sidebar_link;
      }
      applyViewPayload(nextView, { trackSidebarReveal: false });
      pushBrowserViewState(nextView);
      renderSidebar();
      renderRelated();
      renderLibraryLoader(state.status);
      // Home then asks only for what it lacks: the server builds no tree for a tree already shown.
      Promise.resolve(fetchAndRender(holdsLibraryTree ? '/home-data?omit_sidebar=1' : '/home-data', false, {
        preserveScroll: true,
        skipPendingViewTransition: true,
      })).then(resumeCoverLoads, () => resumeCoverLoads(true, true));
      return;
    }
    const reusableRootBrowseView = !opensMobileHome && typeof getReusableRootBrowseView === 'function'
      ? getReusableRootBrowseView(nextView)
      : null;
    if (reusableRootBrowseView) {
      const showsCurrentRootGallery = Boolean(readCurrentRememberedRootGallery(reusableRootBrowseView));
      showRememberedRootGallery(reusableRootBrowseView, nextView);
      if (showsCurrentRootGallery) {
        resumeCoverLoads();
        return;
      }
      Promise.resolve(fetchAndRender(buildApiUrl(
        nextView,
        isLibraryHome ? {} : { omitSidebar: true },
      ), false, {
        preserveScroll: true,
      })).then(resumeCoverLoads, () => resumeCoverLoads(true, true));
      return;
    }
    renderSidebar();
    Promise.resolve(fetchAndRender(buildApiUrl(nextView), true))
      .then(resumeCoverLoads, () => resumeCoverLoads(true, true));
    return;
  }

  const duplicateSourceTabButton = event.target.closest('[data-track-duplicate-source-index]');
  if (duplicateSourceTabButton) {
    event.preventDefault();
    const index = Number(duplicateSourceTabButton.getAttribute('data-track-duplicate-source-index'));
    const album = state.modalReleases[state.modalReleaseIndex] || null;
    const duplicateSources = Array.isArray(album?.duplicate_sources) ? album.duplicate_sources : [];
    if (album && Number.isInteger(index) && index >= 0 && index < duplicateSources.length) {
      setTrackModalDuplicateSourceIndex(album.key || '', index);
      renderTrackModalRelease(album);
    }
    return;
  }

  const relatedChip = event.target.closest('[data-related-artist]');
  if (relatedChip) {
    event.preventDefault();
    const artist = relatedChip.getAttribute('data-related-artist') || '';
    const activeArtists = new Set(Array.isArray(state.view.related_filter_artists) ? state.view.related_filter_artists : []);
    if (activeArtists.has(artist)) activeArtists.delete(artist);
    else activeArtists.add(artist);
    const nextView = {
      ...state.view,
      related_filter_artists: [...activeArtists],
      primary_filter_active: false,
    };
    const localFilterOptions = activeArtists.size
      ? { primary_filter_active: false }
      : {};
    if (applyLocalRelatedArtistFilter(
      nextView.related_filter_artists,
      localFilterOptions,
    )) return;
    fetchAndRender(buildUrl(nextView), true);
    return;
  }

  const relatedPrimaryChip = event.target.closest('[data-related-primary="1"]');
  if (relatedPrimaryChip) {
    event.preventDefault();
    const nextPrimaryFilterActive = !Boolean(state.view.primary_filter_active);
    const nextView = {
      ...state.view,
      primary_filter_active: nextPrimaryFilterActive,
    };
    if (applyLocalRelatedArtistFilter(nextView.related_filter_artists, {
      primary_filter_active: nextPrimaryFilterActive,
    })) {
      return;
    }
    fetchAndRender(buildUrl(nextView), true);
    return;
  }

  const link = event.target.closest('a[data-nav="1"]');
  if (link) {
    event.preventDefault();
    // A series row opens its gallery from the Status page too, as an artist row does (its own handler above).
    if (link.matches?.('[data-sidebar-series]') && (state.ui.scanPageReturnContext || state.ui.forceScanPageVisible)) {
      abandonScanPageForNavigation();
    }
    fetchAndRender(link.href, true);
  }
  return false;
}

function getStableLightboxZoomOrigin(lightboxImage, clientX, clientY) {
  let basisRect = state.lightbox.zoomBasisRect;
  if (
    !basisRect
    || !(basisRect.width > 0)
    || !(basisRect.height > 0)
    || state.lightbox.zoom <= 1
  ) {
    const rect = lightboxImage.getBoundingClientRect();
    basisRect = {
      left: Number(rect.left || 0),
      top: Number(rect.top || 0),
      width: Number(rect.width || 0),
      height: Number(rect.height || 0),
    };
    state.lightbox.zoomBasisRect = basisRect;
  }
  const zoom = Math.max(1, Number(state.lightbox.zoom || 1));
  const panX = Number(state.lightbox.panX || 0);
  const panY = Number(state.lightbox.panY || 0);
  const priorOriginX = Number(state.lightbox.zoomOriginX ?? 50);
  const priorOriginY = Number(state.lightbox.zoomOriginY ?? 50);
  const targetLeft = basisRect.left
    + panX
    + ((basisRect.width * priorOriginX) / 100) * (1 - zoom);
  const targetTop = basisRect.top
    + panY
    + ((basisRect.height * priorOriginY) / 100) * (1 - zoom);
  const targetWidth = basisRect.width * zoom;
  const targetHeight = basisRect.height * zoom;
  const originX = targetWidth > 0
    ? ((Number(clientX || 0) - targetLeft) / targetWidth) * 100
    : 50;
  const originY = targetHeight > 0
    ? ((Number(clientY || 0) - targetTop) / targetHeight) * 100
    : 50;
  return {
    originX: Math.round(Math.min(100, Math.max(0, originX)) * 1000000) / 1000000,
    originY: Math.round(Math.min(100, Math.max(0, originY)) * 1000000) / 1000000,
  };
}

let rootGalleryArtistAlignmentGeneration = 0;

function cancelRootGalleryArtistAlignment() {
  rootGalleryArtistAlignmentGeneration += 1;
}

function stabilizeRootGalleryArtistAlignment(artist) {
  const targetArtist = String(artist || '').trim();
  if (!targetArtist) return;
  const generation = rootGalleryArtistAlignmentGeneration + 1;
  rootGalleryArtistAlignmentGeneration = generation;
  let attempts = 0;
  let stableFrames = 0;
  const align = () => {
    if (rootGalleryArtistAlignmentGeneration !== generation) return;
    attempts += 1;
    const scroll = document.getElementById('albums-scroll');
    if (!scroll) return;
    const header = Array.from(document.querySelectorAll('[data-scroll-artist]')).find((candidate) => (
      String(candidate.getAttribute('data-scroll-artist') || '') === targetArtist
    ));
    const rows = header?.parentElement?.querySelector?.('.artist-rows');
    const chromeName = document.querySelector?.(
      '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]',
    );
    const aligned = Boolean(scroll && rows)
      && Math.abs(rows.getBoundingClientRect().top - scroll.getBoundingClientRect().top) <= 1
      // A split group's chrome shows "Twin Name" with the "(Poland)" beside it.
      && String(chromeName?.textContent || '').trim() === (typeof galleryArtistDisplayParts === 'function'
        ? galleryArtistDisplayParts(targetArtist).name.trim() : targetArtist);
    if (aligned) stableFrames += 1;
    else {
      stableFrames = 0;
      virtualGrid?.scrollToArtist?.(targetArtist);
    }
    if (stableFrames >= 45 || attempts >= 240) return;
    scheduleBrowserAnimationFrame(align);
  };
  scheduleBrowserAnimationFrame(align);
}

function scrollRootGalleryToArtist(artist) {
  const targetArtist = String(artist || '').trim();
  if (!targetArtist) return Promise.resolve(false);
  cancelRootGalleryArtistAlignment();
  const navigationGeneration = rootGalleryArtistAlignmentGeneration;
  const isUnfilteredGallery = !String(state.view?.query || '').trim()
    && !String(state.view?.selected_artist || '').trim()
    && !(state.view?.related_filter_artists || []).length
    && !state.view?.primary_filter_active;
  if (isUnfilteredGallery && virtualGrid?.scrollToArtist?.(targetArtist)) {
    stabilizeRootGalleryArtistAlignment(targetArtist);
    return Promise.resolve(true);
  }
  clearPendingSelectedArtistReconcile();
  const nextView = {
    ...state.view,
    surface_request: 'albums',
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
  };
  const url = buildApiUrl(nextView, {
    galleryAnchorArtist: targetArtist,
    omitSidebar: true,
  });
  renderLibraryLoader(state.status);
  return Promise.resolve(fetchAndRender(url, true, { preserveScroll: false })).then((result) => {
    if (result === false || rootGalleryArtistAlignmentGeneration !== navigationGeneration) return false;
    const galleryPage = state.view?.gallery_page;
    const anchoredGalleryPage = galleryPage;
    const renderedArtist = String(
      galleryPage?.anchor_artist === targetArtist
        ? galleryPage?.anchor_group_artist || targetArtist
        : targetArtist,
    ).trim();
    const scrollWhenRendered = (attemptsRemaining) => {
      if (rootGalleryArtistAlignmentGeneration !== navigationGeneration) return;
      if (state.view?.gallery_page !== anchoredGalleryPage) return;
      if (virtualGrid?.scrollToArtist?.(renderedArtist)) {
        stabilizeRootGalleryArtistAlignment(renderedArtist);
        return;
      }
      if (attemptsRemaining <= 0) return;
      scheduleBrowserAnimationFrame(() => scrollWhenRendered(attemptsRemaining - 1));
    };
    scrollWhenRendered(180);
    return true;
  });
}

// Home is an in-app restart: leave every surface the user navigated into and
// land on the default library page with the Artist Tree at All artists.
function resetLibraryHomeNavigation() {
  // The library's link guard has already let an unsaved Appearance editor confirm leaving.
  if (typeof returnMobilePagesToGallery === 'function') returnMobilePagesToGallery();
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const surface = typeof getDismissibleForegroundSurface === 'function'
      ? getDismissibleForegroundSurface()
      : null;
    if (!surface) break;
    surface.dismiss();
    if (typeof getDismissibleForegroundSurface === 'function'
        && getDismissibleForegroundSurface()?.surface === surface.surface) break;
  }
  if (state.ui.scanPageReturnContext || state.ui.forceScanPageVisible) {
    abandonScanPageForNavigation({ clearSelection: true });
  }
  if (state.gallery.mainState) {
    state.gallery.mainState.familyArtists = [];
    delete state.gallery.mainState.familySelectionExplicit;
  }
  // The tree is not switched here: the All artists gallery this opens switches it when it arrives, through
  // syncLibraryNavigationToMainPanel (owner 2026-11-18).
  state.ui.pendingSidebarRevealArtist = '';
  const sidebarList = document.getElementById('sidebar-list');
  if (sidebarList) {
    sidebarList.albumHavenSidebarVirtualScrollTop = 0;
    const sidebarScroll = typeof resolveSidebarScrollContainer === 'function'
      ? resolveSidebarScrollContainer(sidebarList)
      : sidebarList;
    if (sidebarScroll) sidebarScroll.scrollTop = 0;
  }
  const galleryScroll = document.getElementById('albums-scroll');
  if (galleryScroll) galleryScroll.scrollTop = 0;
}

function beginSidebarArtistCoverLoadSuspension() {
  if (
    typeof virtualGrid === 'undefined'
    || !virtualGrid
    || typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction !== 'function'
  ) return () => {};
  const token = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  const resume = (requestResult = true) => {
    if (
      requestResult === false
      && (Boolean(state.ui?.activeViewRequestController) || Boolean(state.ui?.pendingViewRequest))
    ) {
      scheduleBrowserTimeout(() => resume(false), 16);
      return;
    }
    virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction?.(token);
  };
  return resume;
}

function handleSidebarArtistSelectionClick(event) {
  const sidebarArtistLink = event.target.closest('[data-sidebar-artist]');
  if (!sidebarArtistLink) return false;

  event.preventDefault();
  if (
    state.ui.scanPageReturnContext
    || state.ui.forceScanPageVisible
  ) {
    abandonScanPageForNavigation();
  }
  hideVersionContextMenu();
  if (state.gallery.menuOpen) {
    hideGalleryOptionsMenu();
  }
  document.querySelectorAll('.utility-loop-speed-menu').forEach((menu) => {
    menu.hidden = true;
  });
  if (state.utility?.problemDropdownOpen) {
    state.utility.problemDropdownOpen = false;
    renderUtilityModalContent();
  }
  if (state.coverLookup?.drawerOpen) {
    state.coverLookup.drawerOpen = false;
    renderCoverLookupDrawer();
    stopCoverLookupPollingIfIdle();
  }
  closeArtistsDrawer({ restoreFocus: false });
  const artist = sidebarArtistLink.getAttribute('data-sidebar-artist') || '';
  // What the page showed before the click, put back if the artist cannot be loaded.
  const previousPage = {
    view: state.view,
    mainState: state.gallery.mainState,
    sidebarArtistsOverride: state.gallery.sidebarArtistsOverride,
    sidebarShowAllArtistsOverride: state.gallery.sidebarShowAllArtistsOverride,
  };
  const usingSidebarOverride = Array.isArray(state.gallery.sidebarArtistsOverride)
    && state.gallery.sidebarArtistsOverride.length > 0;
  // A window of the root tree (0374) stays the view's own: every later view keeps or replaces it as the root tree,
  // and a pinned copy would lose its place in the tree.
  if (!usingSidebarOverride && !Number.isSafeInteger(state.view.artists_sidebar_start)) {
    state.gallery.sidebarArtistsOverride = Array.isArray(state.view.artists_sidebar)
      ? state.view.artists_sidebar
      : [];
    state.gallery.sidebarShowAllArtistsOverride = state.view.show_all_artists_sidebar_link !== false;
  }
  state.ui.pendingSidebarSelectedArtist = artist;
  state.ui.pendingSidebarAllArtistsActive = false;
  const currentSelectedArtist = String(state.view?.selected_artist || '').trim();
  const primaryArtistChanged = String(artist || '').trim() !== currentSelectedArtist;
  if (primaryArtistChanged && typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
  const activeSearchQuery = String(state.view?.query || '').trim();
  const previousGalleryMainState = state.gallery.mainState;
  const galleryFiltersWereCustomized = Boolean(previousGalleryMainState && (
    Object.values(previousGalleryMainState.sources || {}).some((enabled) => enabled === false)
    || previousGalleryMainState.hiddenAlbumTypes?.length
    || previousGalleryMainState.familySelectionExplicit === true
    || (previousGalleryMainState.familyArtists || []).length
    || previousGalleryMainState.splitAlbums === 'hide'
  ));
  if (primaryArtistChanged) {
    clearPendingSelectedArtistReconcile();
    clearPendingGallerySearchCommit();
    updateGallerySearchDraftQuery(activeSearchQuery);
    state.ui.pendingSearchClearOnBlur = false;
    const searchInput = document.getElementById('search-input');
    if (searchInput) searchInput.value = activeSearchQuery;
    closeRecentSearchPopover();
    releasePendingGallerySearchSuspensions();
    state.gallery.mainState = resetGalleryMainStateForPrimaryArtist(
      state.gallery.mainState || {},
    );
  }
  const nextView = {
    ...state.view,
    query: state.view.query,
    selected_artist: artist,
    all_artists_active: false,
    visible_library_categories: primaryArtistChanged && !(typeof isMobileClient === 'function' && isMobileClient())
      ? ['main_library', 'new_arrivals', 'hoard']
      : state.view.visible_library_categories,
    related_filter_artists: [],
    primary_filter_active: false,
    search_context: state.view.search_context,
    ...(activeSearchQuery ? {
      search_context: {
        ...(state.view?.search_context && typeof state.view.search_context === 'object'
          ? state.view.search_context
          : {}),
        selected_artist: artist,
        selected_artist_source: 'requested_artist',
      },
    } : {}),
  };
  const sidebarSelectionUpdated = applyImmediateSidebarArtistSelection(sidebarArtistLink, artist);
  const currentRelatedArtists = Array.isArray(state.view?.related_artists)
    ? state.view.related_artists
    : [];
  const currentFamilyGroups = Array.isArray(state.view?.family_artist_groups)
    ? state.view.family_artist_groups
    : [];
  const hasCurrentFamilyContext = Boolean(
    currentSelectedArtist
    && (currentRelatedArtists.length || currentFamilyGroups.length)
  );
  const currentFamilyArtistNames = new Set([
    currentSelectedArtist,
    ...currentRelatedArtists,
    ...(Array.isArray(state.view?.primary_artist_groups) ? state.view.primary_artist_groups : [])
      .map((group) => String(group?.artist || group?.artist_display || '').trim()),
    ...currentFamilyGroups
      .map((group) => String(group?.artist || group?.artist_display || '').trim()),
  ].filter(Boolean));
  const isUnrelatedFamilyTransition = Boolean(
    hasCurrentFamilyContext
    && !currentFamilyArtistNames.has(String(artist || '').trim())
  );
  if (!isUnrelatedFamilyTransition && tryRenderOptimisticSidebarArtistSelection(nextView, {
    forceFetch: primaryArtistChanged && galleryFiltersWereCustomized,
  })) {
    resumeScanPageGalleryCoverLoads();
    return true;
  }
  if (isUnrelatedFamilyTransition) {
    applyViewPayload({
      ...nextView,
      related_artists: [],
      primary_artist_groups: [],
      family_artist_groups: [],
      artist_groups: [],
      artist_count: 0,
      album_count: 0,
    }, {
      trackSidebarReveal: false,
    });
    renderView({
      preserveScroll: true,
      resetScrollForUserArtistSelection: true,
    });
  }
  const resumeCoverLoads = beginSidebarArtistCoverLoadSuspension();
  const shownView = state.view;
  // The chosen artist shows as selected now, so the address names it when the request starts, as the
  // optimistic path does: a reload before the response keeps the choice.
  Promise.resolve(fetchAndRender(buildApiUrl(nextView, {
    omitSidebar: true,
  }), true, {
    pushViewNow: nextView,
    // The page this click left, put back without a message when the chosen artist's answer cannot be shown and is
    // not asked again, or when a tag save takes the view while it loads.
    restoreShownPage: () => restoreSidebarArtistSelectionPage(previousPage, shownView, { silent: true }),
    // Asked once more after a dropped answer, the artist can still fail to load: the same way back, with the message.
    navigationFailed: () => restoreSidebarArtistSelectionPage(previousPage, shownView),
  })).then(resumeCoverLoads, () => {
    resumeCoverLoads(true);
    restoreSidebarArtistSelectionPage(previousPage, shownView);
  });
  if (!sidebarSelectionUpdated) {
    renderSidebar();
  }
  return true;
}

// An artist that could not be loaded (owner 2026-11-21: the server restarted under load) leaves nothing half-applied:
// the tree, heading, gallery and address go back to the page it left, and the owner is told.
function restoreSidebarArtistSelectionPage(previousPage, shownView, { silent = false } = {}) {
  if (state.view !== shownView) {
    // After a failed load, a newer navigation owns the page now. A silent restore runs only while this click is
    // still the latest navigation, so the page was drawn again by an edit shown during the load: that page, with
    // the edit, stays, and the tree and the address name it. The page captured at the click is from before the edit.
    if (silent) {
      if (typeof clearPendingSidebarSelection === 'function') clearPendingSidebarSelection();
      if (typeof replaceBrowserViewState === 'function') replaceBrowserViewState(state.view);
      renderSidebar();
    }
    return;
  }
  if (typeof clearPendingSidebarSelection === 'function') clearPendingSidebarSelection();
  // The request named the chosen artist in the address when it started; the page shown is the one it left.
  if (typeof replaceBrowserViewState === 'function') replaceBrowserViewState(previousPage.view);
  state.gallery.mainState = previousPage.mainState;
  state.gallery.sidebarArtistsOverride = previousPage.sidebarArtistsOverride;
  state.gallery.sidebarShowAllArtistsOverride = previousPage.sidebarShowAllArtistsOverride;
  if (previousPage.view !== shownView) applyViewPayload(previousPage.view, { trackSidebarReveal: false });
  renderView({ preserveScroll: true });
  renderSidebar();
  if (!silent && typeof showToast === 'function') {
    showToast('This artist could not be loaded. Try again.', 'error', 4800, {
      errorKey: 'sidebar-artist-selection-failed',
    });
  }
}

function applyImmediateSidebarArtistSelection(sidebarArtistLink, artist) {
  const sidebarList = typeof sidebarArtistLink?.closest === 'function'
    ? sidebarArtistLink.closest('#sidebar-list')
    : null;
  if (!sidebarList) return false;
  const sidebarOverride = Array.isArray(state.gallery.sidebarArtistsOverride)
    ? state.gallery.sidebarArtistsOverride
    : null;
  const sidebarArtists = resolveSidebarArtists(state.view, sidebarOverride);
  const showAllArtistsLink = sidebarOverride
    ? state.gallery.sidebarShowAllArtistsOverride !== false
    : state.view.show_all_artists_sidebar_link !== false;
  if (
    sidebarList.albumHavenSidebarArtistsSource !== sidebarArtists
    || sidebarList.albumHavenSidebarShowAllArtists !== showAllArtistsLink
  ) {
    return false;
  }

  const previousActiveLink = sidebarList.albumHavenActiveSidebarLink;
  if (previousActiveLink && previousActiveLink !== sidebarArtistLink) {
    previousActiveLink.classList?.remove('active');
    previousActiveLink.removeAttribute?.('aria-current');
  }
  sidebarArtistLink.classList?.add('active');
  sidebarArtistLink.setAttribute?.('aria-current', 'true');
  sidebarList.albumHavenActiveSidebarLink = sidebarArtistLink;
  state.ui.pendingSidebarSelectedArtist = artist;
  state.ui.pendingSidebarAllArtistsActive = false;
  return true;
}

// The root tree is held a window at a time, so the typed artist may be outside the rows the page holds. The
// window around that exact name is then read once (loadSidebarArtistWindow, which never repeats a read on its
// way) and the same check runs again over every row it returned. The route matches the name as typed: another
// letter case finds nothing there and is selected when the search answer arrives. A window that arrives after
// the search field changed, or after the search answer, is dropped.
function loadExactSearchArtistWindow(query, sidebarList) {
  const artist = String(query || '').trim();
  if (typeof loadSidebarArtistWindow !== 'function' || !Array.isArray(state.view?.artists_sidebar)
    || sidebarList?.albumHavenSidebarArtistsSource !== state.view.artists_sidebar) return;
  const input = document.getElementById('search-input');
  loadSidebarArtistWindow(0, 0, {
    artist,
    wanted: () => String(input?.value || '').trim() === artist,
    shown: () => { applyImmediateExactSearchArtistSelection(artist, { loadWindow: false }); },
  }).catch(() => {});
}

function applyImmediateExactSearchArtistSelection(query, { loadWindow = true } = {}) {
  const normalizedQuery = String(query || '').trim().toLocaleLowerCase();
  if (!normalizedQuery) return false;
  const mountedMatches = Array.from(
    document.querySelectorAll('#sidebar-list [data-sidebar-artist]'),
  ).filter((link) => (
    String(link.getAttribute?.('data-sidebar-artist') || '')
      .trim()
      .toLocaleLowerCase() === normalizedQuery
  ));
  const sidebarList = document.getElementById?.('sidebar-list')
    || mountedMatches[0]?.closest?.('#sidebar-list');
  const sidebarArtists = Array.isArray(sidebarList?.albumHavenSidebarArtistsSource)
    ? sidebarList.albumHavenSidebarArtistsSource
    : [];
  const sourceMatches = sidebarArtists.filter((entry) => (
    String(entry?.artist || '').trim().toLocaleLowerCase() === normalizedQuery
  ));
  if (!sourceMatches.length && loadWindow) loadExactSearchArtistWindow(query, sidebarList);
  if (sourceMatches.length !== 1) return false;
  const artist = String(sourceMatches[0]?.artist || '').trim();
  if (!artist) return false;
  if (mountedMatches.length === 1) {
    if (applyImmediateSidebarArtistSelection(mountedMatches[0], artist)) return true;
  }
  state.ui.pendingSidebarSelectedArtist = artist;
  state.ui.pendingSidebarAllArtistsActive = false;
  state.ui.pendingSidebarRevealArtist = artist;
  renderSidebar();
  return true;
}

function handleGalleryBootstrapWheel(event) {
  if (event.target?.closest?.('#albums-scroll')) cancelRootGalleryArtistAlignment();
  const lightboxImage = event.target.closest('#image-lightbox-image');
  if (!lightboxImage) return;
  const overlay = document.getElementById('image-lightbox');
  if (!overlay || overlay.hidden) return;

  event.preventDefault();
  const { originX, originY } = getStableLightboxZoomOrigin(
    lightboxImage,
    event.clientX,
    event.clientY,
  );
  const direction = event.deltaY < 0 ? 1 : -1;
  const step = state.lightbox.zoom < 2 ? 0.2 : 0.35;
  setLightboxZoom(state.lightbox.zoom + (direction * step), { originX, originY });
}

const LIGHTBOX_DOUBLE_TAP_INTERVAL_MS = 360;
const LIGHTBOX_DOUBLE_TAP_DISTANCE_PX = 32;
const LIGHTBOX_TAP_MOVE_TOLERANCE_PX = 12;
const LIGHTBOX_SYNTHETIC_DOUBLE_CLICK_GUARD_MS = 700;
let activeLightboxTouchTap = null;
let previousLightboxTouchTap = null;
let suppressLightboxDoubleClickUntil = 0;

function getLightboxPointerTimestamp(event) {
  const timestamp = Number(event?.timeStamp);
  return Number.isFinite(timestamp) && timestamp > 0 ? timestamp : Date.now();
}

function toggleLightboxPointZoom(lightboxImage, clientX, clientY) {
  if (state.lightbox.zoom > 1) {
    setLightboxZoom(1);
    return true;
  }
  const { originX, originY } = getStableLightboxZoomOrigin(
    lightboxImage,
    clientX,
    clientY,
  );
  setLightboxZoom(2, { originX, originY });
  return true;
}

// Two fingers on the open picture: their spread zooms it between fit and the wheel's 5x around
// the point between them, and moving them together pans it. Letting go below fit snaps to fit.
const LIGHTBOX_MAX_ZOOM = 5;
const lightboxTouchPointers = new Map();
let lightboxPinch = null;

function lightboxPinchGeometry() {
  const [first, second] = [...lightboxTouchPointers.values()];
  return {
    distance: Math.hypot(second.x - first.x, second.y - first.y),
    x: (first.x + second.x) / 2,
    y: (first.y + second.y) / 2,
  };
}

/** The picture's untransformed rectangle, measured while it is at fit and kept while zoomed. */
function lightboxBasisRect(lightboxImage) {
  if (state.lightbox.zoom <= 1 || !(state.lightbox.zoomBasisRect?.width > 0)) {
    const rect = lightboxImage.getBoundingClientRect();
    state.lightbox.zoomBasisRect = {
      left: Number(rect.left || 0), top: Number(rect.top || 0),
      width: Number(rect.width || 0), height: Number(rect.height || 0),
    };
  }
  return state.lightbox.zoomBasisRect;
}

/**
 * A touch anywhere on the open picture view, since fingers spread around a small fitted picture;
 * a second one starts a pinch, which ends any tap or one-finger drag.
 */
function beginLightboxPinchPointer(event) {
  const overlay = document.getElementById('image-lightbox');
  const lightboxImage = document.getElementById('image-lightbox-image');
  if (String(event?.pointerType || '').toLowerCase() !== 'touch' || !lightboxImage || !overlay || overlay.hidden
      || !event.target?.closest?.('#image-lightbox')) {
    return false;
  }
  lightboxTouchPointers.set(event.pointerId, { x: Number(event.clientX || 0), y: Number(event.clientY || 0) });
  if (lightboxTouchPointers.size !== 2) return lightboxTouchPointers.size > 2;
  activeLightboxTouchTap = null;
  previousLightboxTouchTap = null;
  stopLightboxDrag();
  startLightboxPinch(lightboxImage);
  return true;
}

/** Anchors a pinch on the two fingers down now, from the picture's current zoom and pan. */
function startLightboxPinch(lightboxImage) {
  const geometry = lightboxPinchGeometry();
  const basis = lightboxBasisRect(lightboxImage);
  // The screen point the transform's origin sits at, which no zoom or pan moves.
  const originX = basis.left + (basis.width * Number(state.lightbox.zoomOriginX ?? 50)) / 100;
  const originY = basis.top + (basis.height * Number(state.lightbox.zoomOriginY ?? 50)) / 100;
  const zoom = Math.max(1, Number(state.lightbox.zoom || 1));
  lightboxPinch = {
    distance: Math.max(1, geometry.distance),
    zoom,
    originX,
    originY,
    // The picture point between the fingers, relative to the origin at zoom 1.
    anchorX: (geometry.x - originX - Number(state.lightbox.panX || 0)) / zoom,
    anchorY: (geometry.y - originY - Number(state.lightbox.panY || 0)) / zoom,
  };
  state.lightbox.dragging = true;
}

/** Keeps the picture point that began between the fingers under them, at their new spread. */
function updateLightboxPinch(event) {
  if (!lightboxTouchPointers.has(event?.pointerId)) return false;
  lightboxTouchPointers.set(event.pointerId, { x: Number(event.clientX || 0), y: Number(event.clientY || 0) });
  if (!lightboxPinch) return false;
  // A third finger neither pinches nor drags; the pinch resumes when it lifts.
  if (lightboxTouchPointers.size !== 2) return true;
  const geometry = lightboxPinchGeometry();
  const zoom = Math.min(LIGHTBOX_MAX_ZOOM, Math.max(1, lightboxPinch.zoom * (geometry.distance / lightboxPinch.distance)));
  state.lightbox.zoom = Math.round(zoom * 1000) / 1000;
  state.lightbox.panX = geometry.x - lightboxPinch.originX - state.lightbox.zoom * lightboxPinch.anchorX;
  state.lightbox.panY = geometry.y - lightboxPinch.originY - state.lightbox.zoom * lightboxPinch.anchorY;
  setLightboxTransform();
  return true;
}

/** A finger lifts: the pinch ends at fit or where it zoomed, and a finger left on a zoomed picture drags it. */
function finishLightboxPinchPointer(event) {
  if (!lightboxTouchPointers.delete(event?.pointerId) || !lightboxPinch) return false;
  if (lightboxTouchPointers.size >= 2) {
    // A third finger lifted: the two still down go on pinching from here.
    if (lightboxTouchPointers.size === 2) startLightboxPinch(document.getElementById('image-lightbox-image'));
    return true;
  }
  lightboxPinch = null;
  state.lightbox.dragging = false;
  if (state.lightbox.zoom <= 1) {
    setLightboxZoom(1);
  } else {
    setLightboxTransform();
    const [remaining] = [...lightboxTouchPointers.values()];
    if (remaining) startLightboxDrag({ clientX: remaining.x, clientY: remaining.y });
  }
  return true;
}

function cancelLightboxPinch() {
  lightboxTouchPointers.clear();
  if (!lightboxPinch) return;
  lightboxPinch = null;
  state.lightbox.dragging = false;
  if (state.lightbox.zoom <= 1) setLightboxZoom(1); else setLightboxTransform();
}

function beginLightboxTouchTap(event, lightboxImage) {
  const overlay = document.getElementById('image-lightbox');
  if (
    String(event?.pointerType || '').toLowerCase() !== 'touch'
    || event?.isPrimary === false
    || !lightboxImage
    || !overlay
    || overlay.hidden
  ) {
    activeLightboxTouchTap = null;
    if (String(event?.pointerType || '').toLowerCase() === 'touch') previousLightboxTouchTap = null;
    return;
  }
  activeLightboxTouchTap = {
    pointerId: event.pointerId,
    image: lightboxImage,
    x: Number(event.clientX || 0),
    y: Number(event.clientY || 0),
  };
}

function updateLightboxTouchTap(event) {
  const tap = activeLightboxTouchTap;
  if (!tap || tap.pointerId !== event.pointerId) return;
  const distance = Math.hypot(
    Number(event.clientX || 0) - tap.x,
    Number(event.clientY || 0) - tap.y,
  );
  if (distance > LIGHTBOX_TAP_MOVE_TOLERANCE_PX) activeLightboxTouchTap = null;
}

function finishLightboxTouchTap(event) {
  const tap = activeLightboxTouchTap;
  activeLightboxTouchTap = null;
  if (
    !tap
    || tap.pointerId !== event.pointerId
    || event.target?.closest?.('#image-lightbox-image') !== tap.image
  ) return false;

  const currentTap = {
    image: tap.image,
    x: Number(event.clientX || 0),
    y: Number(event.clientY || 0),
    time: getLightboxPointerTimestamp(event),
  };
  const previousTap = previousLightboxTouchTap;
  previousLightboxTouchTap = currentTap;
  if (
    !previousTap
    || previousTap.image !== currentTap.image
    || currentTap.time - previousTap.time > LIGHTBOX_DOUBLE_TAP_INTERVAL_MS
    || Math.hypot(currentTap.x - previousTap.x, currentTap.y - previousTap.y)
      > LIGHTBOX_DOUBLE_TAP_DISTANCE_PX
  ) return false;

  previousLightboxTouchTap = null;
  suppressLightboxDoubleClickUntil = currentTap.time + LIGHTBOX_SYNTHETIC_DOUBLE_CLICK_GUARD_MS;
  event.preventDefault?.();
  return toggleLightboxPointZoom(tap.image, currentTap.x, currentTap.y);
}

function handleGalleryBootstrapDoubleClick(event) {
  const lightboxImage = event.target?.closest?.('#image-lightbox-image');
  const overlay = document.getElementById('image-lightbox');
  if (!lightboxImage || !overlay || overlay.hidden) return false;

  event.preventDefault();
  if (getLightboxPointerTimestamp(event) <= suppressLightboxDoubleClickUntil) return true;
  return toggleLightboxPointZoom(lightboxImage, event.clientX, event.clientY);
}

const ARTIST_TREE_LONG_PRESS_DELAY_MS = 500;
const ARTIST_TREE_LONG_PRESS_MOVE_TOLERANCE_PX = 12;
const ARTIST_TREE_LONG_PRESS_CLICK_GUARD_MS = 1000;
let artistTreeLongPressGesture = null;
let artistTreeLongPressClickGuard = null;

function clearArtistTreeLongPressGesture() {
  if (artistTreeLongPressGesture?.timeoutId) {
    clearBrowserTimeout(artistTreeLongPressGesture.timeoutId);
  }
  artistTreeLongPressGesture = null;
}

function armArtistTreeLongPressClickGuard(artist) {
  if (artistTreeLongPressClickGuard?.timeoutId) {
    clearBrowserTimeout(artistTreeLongPressClickGuard.timeoutId);
  }
  const guard = { artist, timeoutId: 0 };
  artistTreeLongPressClickGuard = guard;
  guard.timeoutId = scheduleBrowserTimeout(() => {
    if (artistTreeLongPressClickGuard === guard) artistTreeLongPressClickGuard = null;
  }, ARTIST_TREE_LONG_PRESS_CLICK_GUARD_MS);
}

function beginArtistTreeLongPress(event) {
  if (String(event?.pointerType || '').toLowerCase() !== 'touch' || event?.isPrimary === false) {
    return false;
  }
  const artistLink = event.target?.closest?.('[data-sidebar-artist]');
  const artist = String(artistLink?.getAttribute?.('data-sidebar-artist') || '').trim();
  if (!artist) return false;
  clearArtistTreeLongPressGesture();
  const gesture = {
    pointerId: event.pointerId,
    x: Number(event.clientX || 0),
    y: Number(event.clientY || 0),
    artist,
    opened: false,
    timeoutId: 0,
  };
  artistTreeLongPressGesture = gesture;
  gesture.timeoutId = scheduleBrowserTimeout(() => {
    if (artistTreeLongPressGesture !== gesture) return;
    gesture.opened = true;
    gesture.timeoutId = 0;
    armArtistTreeLongPressClickGuard(artist);
    showArtistTreeContextMenu(gesture.x, gesture.y, artist);
  }, ARTIST_TREE_LONG_PRESS_DELAY_MS);
  return true;
}

function updateArtistTreeLongPress(event) {
  const gesture = artistTreeLongPressGesture;
  if (!gesture || event?.pointerId !== gesture.pointerId || gesture.opened) return false;
  const deltaX = Number(event.clientX || 0) - gesture.x;
  const deltaY = Number(event.clientY || 0) - gesture.y;
  if (Math.hypot(deltaX, deltaY) <= ARTIST_TREE_LONG_PRESS_MOVE_TOLERANCE_PX) return false;
  clearArtistTreeLongPressGesture();
  return true;
}

function finishArtistTreeLongPress(event) {
  const gesture = artistTreeLongPressGesture;
  if (!gesture || event?.pointerId !== gesture.pointerId) return false;
  const opened = gesture.opened;
  clearArtistTreeLongPressGesture();
  if (opened) event.preventDefault?.();
  return opened;
}

function consumeArtistTreeLongPressClick(event) {
  const guard = artistTreeLongPressClickGuard;
  if (!guard) return false;
  const artistLink = event.target?.closest?.('[data-sidebar-artist]');
  const artist = String(artistLink?.getAttribute?.('data-sidebar-artist') || '').trim();
  if (artist !== guard.artist) return false;
  if (guard.timeoutId) clearBrowserTimeout(guard.timeoutId);
  artistTreeLongPressClickGuard = null;
  event.preventDefault?.();
  event.stopPropagation?.();
  return true;
}

let albumCardLongPressGesture = null;
let albumCardLongPressClickGuard = null;

function getAlbumCardLongPressTarget(target) {
  const card = target?.closest?.('.album-card');
  const trigger = card?.querySelector?.('[data-album-key]');
  const key = String(trigger?.getAttribute?.('data-album-key') || '').trim();
  const album = key && typeof resolveGalleryCardAlbum === 'function' ? resolveGalleryCardAlbum(key) : null;
  return album ? { key } : null;
}

function clearAlbumCardLongPressGesture() {
  if (albumCardLongPressGesture?.timeoutId) {
    clearBrowserTimeout(albumCardLongPressGesture.timeoutId);
  }
  albumCardLongPressGesture = null;
}

function beginAlbumCardLongPress(event) {
  if (String(event?.pointerType || '').toLowerCase() !== 'touch') return false;
  // A second finger makes the touch a pinch, never a long press: the waiting menu is dropped.
  if (event?.isPrimary === false) { clearAlbumCardLongPressGesture(); return false; }
  const target = getAlbumCardLongPressTarget(event.target);
  if (!target) return false;
  clearAlbumCardLongPressGesture();
  const gesture = {
    ...target,
    pointerId: event.pointerId,
    x: Number(event.clientX || 0),
    y: Number(event.clientY || 0),
    opened: false,
    timeoutId: 0,
  };
  albumCardLongPressGesture = gesture;
  gesture.timeoutId = scheduleBrowserTimeout(() => {
    if (albumCardLongPressGesture !== gesture) return;
    const currentAlbum = typeof resolveGalleryCardAlbum === 'function' ? resolveGalleryCardAlbum(gesture.key) : null;
    if (!currentAlbum) {
      clearAlbumCardLongPressGesture();
      return;
    }
    gesture.opened = true;
    gesture.timeoutId = 0;
    if (albumCardLongPressClickGuard?.timeoutId) clearBrowserTimeout(albumCardLongPressClickGuard.timeoutId);
    albumCardLongPressClickGuard = { key: gesture.key, timeoutId: 0 };
    albumCardLongPressClickGuard.timeoutId = scheduleBrowserTimeout(() => {
      if (albumCardLongPressClickGuard?.key === gesture.key) albumCardLongPressClickGuard = null;
    }, ARTIST_TREE_LONG_PRESS_CLICK_GUARD_MS);
    showAlbumCardContextMenu(gesture.x, gesture.y, currentAlbum);
  }, ARTIST_TREE_LONG_PRESS_DELAY_MS);
  return true;
}

function updateAlbumCardLongPress(event) {
  const gesture = albumCardLongPressGesture;
  if (!gesture || gesture.pointerId !== event.pointerId) return;
  const deltaX = Number(event.clientX || 0) - gesture.x;
  const deltaY = Number(event.clientY || 0) - gesture.y;
  if (Math.hypot(deltaX, deltaY) > ARTIST_TREE_LONG_PRESS_MOVE_TOLERANCE_PX && (!gesture.opened || liftAlbumFromMenu(event))) {
    clearAlbumCardLongPressGesture();
  }
}

function finishAlbumCardLongPress(event) {
  const gesture = albumCardLongPressGesture;
  if (!gesture || gesture.pointerId !== event.pointerId) return false;
  const opened = gesture.opened;
  clearAlbumCardLongPressGesture();
  if (opened) event.preventDefault?.();
  return opened;
}

function consumeAlbumCardLongPressClick(event) {
  const guard = albumCardLongPressClickGuard;
  if (!guard) return false;
  if (getAlbumCardLongPressTarget(event.target)?.key !== guard.key) return false;
  if (guard.timeoutId) clearBrowserTimeout(guard.timeoutId);
  albumCardLongPressClickGuard = null;
  event.preventDefault?.();
  event.stopPropagation?.();
  return true;
}

function handleGalleryBootstrapPointerDown(event) {
  if (event.target?.closest?.('#albums-scroll')) cancelRootGalleryArtistAlignment();
  beginArtistTreeLongPress(event);
  beginAlbumCardLongPress(event);
  if (state.view?.album_top) beginAlbumOfTopHold(event);
  const lightboxImage = event.target.closest('#image-lightbox-image');
  if (beginLightboxPinchPointer(event)) {
    event.preventDefault();
    return true;
  }
  beginLightboxTouchTap(event, lightboxImage);
  if (!lightboxImage || state.lightbox.zoom <= 1) return;
  event.preventDefault();
  startLightboxDrag(event);
  return true;
}

function handleGalleryBootstrapPointerMove(event) {
  updateArtistTreeLongPress(event);
  updateAlbumCardLongPress(event);
  updateLightboxTouchTap(event);
  if (!updateLightboxPinch(event)) updateLightboxDrag(event);
  if (String(event?.pointerType || '').toLowerCase() !== 'mouse') return;
  const albumCard = event.target?.closest?.('.album-card');
  if (!albumCard) return;
  const detailsButton = albumCard.querySelector(
    '.album-title-button[data-open-tracklist="1"][data-album-key]',
  );
  const albumKey = String(detailsButton?.getAttribute('data-album-key') || '').trim();
  if (albumKey && typeof queueTrackModalAlbumDetailsPrewarm === 'function') {
    queueTrackModalAlbumDetailsPrewarm(albumKey);
  }
}

function handleGalleryBootstrapPointerUp(event) {
  finishArtistTreeLongPress(event);
  finishAlbumCardLongPress(event);
  if (finishLightboxPinchPointer(event)) return true;
  stopLightboxDrag();
  return finishLightboxTouchTap(event);
}

function handleGalleryBootstrapPointerCancel() {
  clearArtistTreeLongPressGesture();
  clearAlbumCardLongPressGesture();
  activeLightboxTouchTap = null;
  cancelLightboxPinch();
  stopLightboxDrag();
}

const SEARCH_COMMIT_DEBOUNCE_MS = 150;
const RECENT_SEARCH_STORAGE_KEY = 'albumhaven.recentSearches.v1';
const RECENT_SEARCH_LIMIT = 8;
const CACHED_SELECTED_ARTIST_RECONCILE_DELAY_MS = 1200;

function ensureRecentSearchState() {
  if (!state.ui || typeof state.ui !== 'object') return null;
  if (!Array.isArray(state.ui.recentSearchQueries)) state.ui.recentSearchQueries = [];
  if (typeof state.ui.recentSearchesLoaded !== 'boolean') state.ui.recentSearchesLoaded = false;
  if (typeof state.ui.recentSearchPopoverOpen !== 'boolean') state.ui.recentSearchPopoverOpen = false;
  if (!Number.isInteger(state.ui.recentSearchActiveIndex)) state.ui.recentSearchActiveIndex = -1;
  return state.ui;
}

function normalizeRecentSearchQueries(queries) {
  const normalized = [];
  const seen = new Set();
  for (const query of Array.isArray(queries) ? queries : []) {
    const value = String(query || '').trim();
    const key = value.toLocaleLowerCase();
    if (!value || seen.has(key)) continue;
    seen.add(key);
    normalized.push(value);
    if (normalized.length >= RECENT_SEARCH_LIMIT) break;
  }
  return normalized;
}

function readRecentSearchQueries() {
  const ui = ensureRecentSearchState();
  if (!ui) return [];
  if (!ui.recentSearchesLoaded) {
    const storedValue = getSessionStorageItem(RECENT_SEARCH_STORAGE_KEY, '');
    if (storedValue) {
      try {
        ui.recentSearchQueries = normalizeRecentSearchQueries(JSON.parse(storedValue));
      } catch (_error) {
        ui.recentSearchQueries = [];
        if (typeof removeSessionStorageItem === 'function') {
          removeSessionStorageItem(RECENT_SEARCH_STORAGE_KEY);
        }
      }
    }
    ui.recentSearchesLoaded = true;
  }
  return [...ui.recentSearchQueries];
}

function recordRecentSearchQuery(query) {
  const value = String(query || '').trim();
  if (!value) return false;
  const ui = ensureRecentSearchState();
  if (!ui) return false;
  const key = value.toLocaleLowerCase();
  ui.recentSearchQueries = [
    value,
    ...readRecentSearchQueries().filter((item) => item.toLocaleLowerCase() !== key),
  ].slice(0, RECENT_SEARCH_LIMIT);
  setSessionStorageItem(RECENT_SEARCH_STORAGE_KEY, JSON.stringify(ui.recentSearchQueries));
  return true;
}

function getRecentSearchElements() {
  return {
    input: document.getElementById('search-input'),
    popover: document.getElementById('recent-search-popover'),
  };
}

function renderRecentSearchPopover() {
  const ui = ensureRecentSearchState();
  const { input, popover } = getRecentSearchElements();
  if (!ui || !input || !popover) return;
  const queries = readRecentSearchQueries();
  const mobileReady = typeof mobilePageState === 'undefined' || typeof usesMobilePageLayout !== 'function' || !usesMobilePageLayout()
    || (mobilePageState.searchOpen && mobilePageState.searchSuggestionsReady && String(getRecentSearchElements().input?.value || '').trim());
  const open = Boolean(ui.recentSearchPopoverOpen && queries.length && mobileReady);
  if (ui.recentSearchActiveIndex >= queries.length) ui.recentSearchActiveIndex = -1;
  popover.innerHTML = queries.map((query, index) => {
    const selected = open && index === ui.recentSearchActiveIndex;
    return `<button class="recent-search-option" id="recent-search-option-${index}" type="button" role="option" tabindex="-1" data-recent-search-index="${index}" aria-selected="${selected ? 'true' : 'false'}">${escapeHtml(query)}</button>`;
  }).join('');
  popover.hidden = !open;
  input.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (open && ui.recentSearchActiveIndex >= 0) {
    input.setAttribute('aria-activedescendant', `recent-search-option-${ui.recentSearchActiveIndex}`);
    popover.querySelector?.(`#recent-search-option-${ui.recentSearchActiveIndex}`)?.scrollIntoView?.({
      block: 'nearest',
    });
  } else {
    input.removeAttribute('aria-activedescendant');
  }
}

function openRecentSearchPopover() {
  const ui = ensureRecentSearchState();
  if (!ui || !readRecentSearchQueries().length) return false;
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()
      && (!mobilePageState.searchOpen || !mobilePageState.searchSuggestionsReady || !String(getRecentSearchElements().input?.value || '').trim())) return false;
  ui.recentSearchPopoverOpen = true;
  ui.recentSearchActiveIndex = -1;
  renderRecentSearchPopover();
  const { input, popover } = getRecentSearchElements();
  if (typeof openGalleryMainSurface === 'function' && input && popover) {
    positionSearchSuggestionsSurface(popover);
    if (typeof galleryMainSurfaceController === 'undefined' || !galleryMainSurfaceController?.isOpen?.('search-suggestions')) {
      openGalleryMainSurface('search-suggestions', input, popover, 'left');
    }
  }
  return true;
}

function closeRecentSearchPopover() {
  const ui = ensureRecentSearchState();
  if (!ui) return;
  ui.recentSearchPopoverOpen = false;
  ui.recentSearchActiveIndex = -1;
  renderRecentSearchPopover();
  if (typeof galleryMainSurfaceController !== 'undefined' && galleryMainSurfaceController?.isOpen?.('search-suggestions')) {
    closeGalleryMainSurface(false);
  }
}

function selectRecentSearchQuery(query) {
  const { input } = getRecentSearchElements();
  const value = String(query || '').trim();
  if (!input || !value) return false;
  input.value = value;
  closeRecentSearchPopover();
  beginAlbumDetailPrewarmSearchSuspension();
  beginSearchCoverLoadSuspension();
  beginSearchWaveformPeakLoadSuspension();
  scheduleGallerySearchCommit(value, {
    immediate: true,
    recordRecentSearch: true,
  });
  input.blur?.();
  return true;
}

function handleGalleryBootstrapSearchFocus() {
  clearPendingSelectedArtistReconcile();
  openRecentSearchPopover();
}

function handleGalleryBootstrapSearchClick(event) {
  const option = event.target.closest('[data-recent-search-index]');
  if (option) {
    event.preventDefault();
    const queries = readRecentSearchQueries();
    return selectRecentSearchQuery(queries[Number(option.getAttribute('data-recent-search-index'))]);
  }
  if (event.target.closest('#search-input')) {
    openRecentSearchPopover();
    return false;
  }
  closeRecentSearchPopover();
  return false;
}

function handleGalleryBootstrapSearchMouseDown(event) {
  if (!event.target.closest('[data-recent-search-index]')) return false;
  event.preventDefault();
  return true;
}

function handleGalleryBootstrapSearchKeyDown(event) {
  const ui = ensureRecentSearchState();
  if (!ui) return false;
  const queries = readRecentSearchQueries();
  const mobileReady = typeof mobilePageState === 'undefined' || typeof usesMobilePageLayout !== 'function' || !usesMobilePageLayout()
    || (mobilePageState.searchOpen && mobilePageState.searchSuggestionsReady && String(getRecentSearchElements().input?.value || '').trim());
  const open = Boolean(ui.recentSearchPopoverOpen && queries.length && mobileReady);
  if (event.key === 'Tab') {
    closeRecentSearchPopover();
    return false;
  }
  if (event.key === 'Escape') {
    if (!open) return false;
    event.preventDefault();
    closeRecentSearchPopover();
    return true;
  }
  if (event.key === 'Enter') {
    if (!open || ui.recentSearchActiveIndex < 0) {
      closeRecentSearchPopover();
      const form = event.currentTarget?.form || document.getElementById('search-form');
      if (!form || typeof form.requestSubmit !== 'function') return false;
      event.preventDefault();
      event.stopPropagation();
      form.requestSubmit();
      return true;
    }
    event.preventDefault();
    return selectRecentSearchQuery(queries[ui.recentSearchActiveIndex]);
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return false;
  if (!queries.length) return false;
  event.preventDefault();
  if (!open) openRecentSearchPopover();
  if (event.key === 'Home') ui.recentSearchActiveIndex = 0;
  else if (event.key === 'End') ui.recentSearchActiveIndex = queries.length - 1;
  else if (event.key === 'ArrowDown') {
    ui.recentSearchActiveIndex = ui.recentSearchActiveIndex >= queries.length - 1
      ? 0
      : ui.recentSearchActiveIndex + 1;
  } else {
    ui.recentSearchActiveIndex = ui.recentSearchActiveIndex <= 0
      ? queries.length - 1
      : ui.recentSearchActiveIndex - 1;
  }
  renderRecentSearchPopover();
  return true;
}

function clearPendingSelectedArtistReconcile() {
  if (!state.ui || typeof state.ui !== 'object') return;
  clearBrowserTimeout(state.ui.pendingSelectedArtistReconcileTimer);
  state.ui.pendingSelectedArtistReconcileTimer = 0;
}

function updateGallerySearchDraftQuery(nextQuery) {
  const normalizedQuery = String(nextQuery || '');
  if (state.ui && typeof state.ui === 'object') {
    state.ui.searchDraftQuery = normalizedQuery;
  }
  if (typeof syncGalleryBarSearchVisibility === 'function') {
    syncGalleryBarSearchVisibility();
  }
  return normalizedQuery;
}

function clearPendingGallerySearchCommit() {
  if (!state.ui || typeof state.ui !== 'object') return;
  clearBrowserTimeout(state.ui.pendingSearchCommitTimer);
  state.ui.pendingSearchCommitTimer = 0;
}

function beginAlbumDetailPrewarmSearchSuspension() {
  if (!state.ui || typeof state.ui !== 'object') return 0;
  const generation = Number(state.ui.albumDetailPrewarmSearchGeneration || 0) + 1;
  state.ui.albumDetailPrewarmSearchGeneration = generation;
  state.ui.albumDetailPrewarmSearchSuspended = true;
  return generation;
}

function releaseAlbumDetailPrewarmSearchSuspension(generation) {
  if (!state.ui || typeof state.ui !== 'object') return;
  if (
    Number(generation || 0) > 0
    && Number(state.ui.albumDetailPrewarmSearchGeneration || 0) !== Number(generation)
  ) {
    return;
  }
  state.ui.albumDetailPrewarmSearchSuspended = false;
}

function beginSearchCoverLoadSuspension() {
  if (!state.ui || typeof state.ui !== 'object') return null;
  const pendingToken = state.ui.pendingSearchCoverLoadSuspensionToken;
  if (pendingToken !== null && pendingToken !== undefined) return pendingToken;
  if (
    typeof virtualGrid === 'undefined'
    || !virtualGrid
    || typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction !== 'function'
  ) {
    return null;
  }
  const token = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  state.ui.pendingSearchCoverLoadSuspensionToken = token;
  return token;
}

function takePendingSearchCoverLoadSuspension() {
  if (!state.ui || typeof state.ui !== 'object') return null;
  const token = state.ui.pendingSearchCoverLoadSuspensionToken;
  state.ui.pendingSearchCoverLoadSuspensionToken = null;
  return token === undefined ? null : token;
}

function releasePendingSearchCoverLoadSuspension() {
  const token = takePendingSearchCoverLoadSuspension();
  if (
    token === null
    || typeof virtualGrid === 'undefined'
    || !virtualGrid
    || typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction !== 'function'
  ) {
    return;
  }
  virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(token);
}

function beginSearchWaveformPeakLoadSuspension() {
  if (!state.ui || typeof state.ui !== 'object') return null;
  if (state.ui.pendingSearchWaveformPeakLoadSuspension) {
    return state.ui.pendingSearchWaveformPeakLoadSuspension;
  }
  if (typeof suspendPlayerWaveformPeakLoadsForForegroundView !== 'function') return null;
  const suspension = suspendPlayerWaveformPeakLoadsForForegroundView();
  state.ui.pendingSearchWaveformPeakLoadSuspension = suspension || null;
  return state.ui.pendingSearchWaveformPeakLoadSuspension;
}

function releasePendingSearchWaveformPeakLoadSuspension() {
  if (!state.ui || typeof state.ui !== 'object') return;
  const suspension = state.ui.pendingSearchWaveformPeakLoadSuspension || null;
  state.ui.pendingSearchWaveformPeakLoadSuspension = null;
  if (
    !suspension
    || typeof resumePlayerWaveformPeakLoadsAfterForegroundView !== 'function'
  ) return;
  void Promise.resolve(
    resumePlayerWaveformPeakLoadsAfterForegroundView(suspension),
  ).catch(() => {});
}

function releasePendingGallerySearchSuspensions() {
  releaseAlbumDetailPrewarmSearchSuspension(
    Number(state.ui?.albumDetailPrewarmSearchGeneration || 0),
  );
  releasePendingSearchCoverLoadSuspension();
  releasePendingSearchWaveformPeakLoadSuspension();
}

function scheduleGallerySearchCommit(nextQuery, options = {}) {
  const normalizedQuery = updateGallerySearchDraftQuery(nextQuery);
  let committedQuery = String(state.view?.query || '');
  const pendingQuery = state.busy
    && String(state.ui.activeViewRequestUrl || '').startsWith('/view-data?')
    && String(state.ui.activeViewRequestUrl).match(/(?:[?&])q=([^&]*)/);
  if (pendingQuery) {
    try {
      committedQuery = decodeURIComponent(pendingQuery[1].replace(/\+/g, ' '));
    } catch (_error) {
      // Invalid request encoding cannot supersede the applied query.
    }
  }
  const retriesFailedSearch = Boolean(
    options.immediate
    && state.ui?.failedGallerySearch?.query === normalizedQuery
  );
  const selectedArtistSource = String(
    state.view?.search_context?.selected_artist_source || ''
  ).trim().toLowerCase();
  const shouldReselectCommittedQuery = Boolean(
    options.immediate
    && selectedArtistSource === 'requested_artist'
    && String(resolveEffectiveSearchSelectedArtist(state.view) || '').trim()
  );
  if (String(normalizedQuery || '').trim()) {
    state.ui.pendingSearchClearOnBlur = false;
  }
  if (normalizedQuery === committedQuery && !shouldReselectCommittedQuery
    && !retriesFailedSearch
    && !(typeof hasActiveMobilePage === 'function' && hasActiveMobilePage())) {
    clearPendingGallerySearchCommit();
    if (options.recordRecentSearch === true) recordRecentSearchQuery(normalizedQuery);
    releasePendingGallerySearchSuspensions();
    return false;
  }
  clearPendingGallerySearchCommit();
  const commitSearch = () => {
    state.ui.pendingSearchCommitTimer = 0;
    commitGallerySearchQuery(normalizedQuery, {
      recordRecentSearch: options.recordRecentSearch === true,
      scanPageAbandonHandled: options.scanPageAbandonHandled === true,
    });
  };
  if (options.immediate) {
    commitSearch();
    return true;
  }
  state.ui.pendingSearchCommitTimer = scheduleBrowserTimeout(
    commitSearch,
    SEARCH_COMMIT_DEBOUNCE_MS,
  );
  return true;
}

function revealArtistTreeForSearch() {
  // The tree is not switched here: where the best match is (an artist or a collection) is known only once the
  // results arrive (owner 2026-11-18). syncLibraryNavigationToMainPanel picks it from the settled view.
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
    const button = document.getElementById('mobile-library-button');
    button?.setAttribute('data-search-results', 'true');
    button?.setAttribute('aria-description', 'Search results available in Artists');
    // The drawer stays closed: its button's dot says results wait in Artists, and the results stay tappable
    // (main's INT-016; an open drawer covered the cards and cleared the dot).
    return;
  }
  const shell = document.getElementById('app-shell');
  if (shell?.classList?.contains('is-artist-tree-folded') && typeof toggleArtistTreeFold === 'function') {
    toggleArtistTreeFold({ instant: true });
  }
}

// Ending a search (an empty submit or Home) removes the mobile Artists button's search-results dot and the
// Custom Collections (Loose Tracks) and Artists tree buttons' search-match dots in the same frame (INT-016/INT-021).
function clearMobileSearchResultsMarker() {
  const button = document?.getElementById?.('mobile-library-button');
  button?.removeAttribute('data-search-results');
  button?.removeAttribute('aria-description');
  // The ended search's loose-track answers go with it, so no later control update shows its dot again.
  for (const key of ['library_non_album_search_match', 'library_non_album_tracks_search_matched']) {
    if (state.view?.[key]) state.view[key] = false;
  }
  for (const selector of [':is(.library-navigation-mode-action, .shell-navigation-compact-action)[data-library-navigation-mode="custom-collections"]',
    '[data-library-navigation-mode="artists"]']) {
    document?.querySelectorAll?.(selector)?.forEach((modeButton) => {
      modeButton.dataset.searchMatch = 'false';
      modeButton.setAttribute('aria-description', '');
    });
  }
}

function handleGalleryBootstrapSearchSubmit(event) {
  event.preventDefault();
  if (typeof handleMobileSearchSubmit === 'function' && handleMobileSearchSubmit()) return;
  const input = document.getElementById('search-input');
  const nextQuery = input?.value || '';
  // A submitted search shows its results, so an open phone drawer closes (main's behaviour).
  // Owner (2026-11-18): an empty search clears the query on phones exactly as on web: the full artist
  // tree returns with the selected artist kept. Home stays the logo's job.
  if (state.ui.artistsDrawerOpen
      && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()
      && typeof closeArtistsDrawer === 'function') {
    closeArtistsDrawer({ restoreFocus: false });
  }
  applyImmediateExactSearchArtistSelection(nextQuery);
  if (String(nextQuery).trim()) revealArtistTreeForSearch();
  else clearMobileSearchResultsMarker();
  closeRecentSearchPopover();
  beginAlbumDetailPrewarmSearchSuspension();
  beginSearchCoverLoadSuspension();
  beginSearchWaveformPeakLoadSuspension();
  const scanPageIsVisible = Boolean(
    state.ui.scanPageReturnContext
    || state.ui.forceScanPageVisible
  );
  const queryChanged = nextQuery !== String(state.view?.query || '');
  const scanPageWasAbandoned = scanPageIsVisible
    ? abandonScanPageForNavigation(queryChanged ? { clearSelection: true } : {})
    : false;
  const searchWasScheduled = scheduleGallerySearchCommit(nextQuery, {
    immediate: true,
    recordRecentSearch: true,
    scanPageAbandonHandled: true,
  });
  if (scanPageWasAbandoned && !searchWasScheduled) {
    renderView();
    resumeScanPageGalleryCoverLoads();
  }
  input?.blur?.();
}

function handleGalleryBootstrapSearchInput(nextQuery) {
  if (typeof mobilePageState !== 'undefined') mobilePageState.searchSuggestionsReady = Boolean(String(nextQuery || '').trim());
  clearPendingSelectedArtistReconcile();
  clearPendingGallerySearchCommit();
  const prewarmSearchGeneration = beginAlbumDetailPrewarmSearchSuspension();
  beginSearchWaveformPeakLoadSuspension();
  if (typeof cancelTrackModalAlbumDetailsPrewarms === 'function') {
    cancelTrackModalAlbumDetailsPrewarms();
  }
  const normalizedQuery = updateGallerySearchDraftQuery(nextQuery);
  state.ui.pendingSearchClearOnBlur = !String(normalizedQuery).trim()
    && Boolean(String(state.view?.query || '').trim());
  if (
    String(normalizedQuery || '').trim()
    && normalizedQuery !== String(state.view?.query || '')
  ) {
    beginSearchCoverLoadSuspension();
  } else {
    releasePendingSearchCoverLoadSuspension();
  }
  const ui = ensureRecentSearchState();
  if (ui && !String(normalizedQuery || '').trim()) {
    closeRecentSearchPopover();
  } else if (ui && !ui.recentSearchPopoverOpen) {
    openRecentSearchPopover();
  }
  if (ui && ui.recentSearchActiveIndex >= 0) {
    ui.recentSearchActiveIndex = -1;
    renderRecentSearchPopover();
  }
  if (normalizedQuery === String(state.view?.query || '')) {
    releaseAlbumDetailPrewarmSearchSuspension(prewarmSearchGeneration);
    releasePendingSearchWaveformPeakLoadSuspension();
  }
}

function commitGallerySearchQuery(nextQuery, options = {}) {
  const mobileLeaveConfirmed = options.mobileLeaveConfirmed === true;
  if (mobileLeaveConfirmed) {
    beginAlbumDetailPrewarmSearchSuspension();
    beginSearchCoverLoadSuspension();
    beginSearchWaveformPeakLoadSuspension();
  }
  // Owner 2026-11-18: the trees are equal and exclusive. Clearing the search on a Loose Tracks or collection page
  // keeps that page, now unfiltered, and its tree; only a new search leaves it for its best match.
  const keepsLibraryPage = !String(nextQuery || '').trim()
    && typeof libraryLooseTracksPageOpen === 'function' && libraryLooseTracksPageOpen();
  // Until this search's view arrives the main panel is in between: closing a page for it must not move the tree
  // (owner 2026-11-18: "when I hit search the side bar immediately selects the Artists button. That's wrong").
  state.ui.libraryNavigationAwaitingQuery = String(nextQuery || '').trim();
  if (!keepsLibraryPage && typeof prepareMobileGallerySearch === 'function'
    && !prepareMobileGallerySearch(() => commitGallerySearchQuery(nextQuery, { ...options, mobileLeaveConfirmed: true }), mobileLeaveConfirmed)) {
    releasePendingGallerySearchSuspensions();
    return;
  }
  // Only a search the owner just submitted may open its best collection; redraws never do.
  state.ui.customCollectionSearchAutoOpenQuery = String(nextQuery || '').trim();
  // and only it may open Loose Tracks for a loose-only match (openLooseTracksForLooseOnlySearch).
  state.ui.looseOnlySearchSubmittedQuery = String(nextQuery || '').trim();
  if (typeof prefetchCustomCollectionCatalogForSearch === 'function') prefetchCustomCollectionCatalogForSearch(nextQuery);
  clearPendingSelectedArtistReconcile();
  clearPendingGallerySearchCommit();
  if (
    options.scanPageAbandonHandled !== true
    && (
      state.ui.scanPageReturnContext
      || state.ui.forceScanPageVisible
    )
  ) {
    abandonScanPageForNavigation({ clearSelection: true });
  }
  const normalizedQuery = String(nextQuery || '');
  // Owner (11-08): a new search never sits on Loose Tracks showing the previous search's matches. It returns to
  // the artist tree so the gallery opens the best matching artist; a Loose Tracks match shows as the dot on the
  // Loose Tracks side-bar button.
  if (normalizedQuery.trim() && normalizedQuery.trim() !== String(state.view.query || '').trim()
      && document.getElementById('non-album-modal')?.hidden === false
      && typeof closeNonAlbumModal === 'function') closeNonAlbumModal();
  const searchGeneration = Number(state.ui.gallerySearchGeneration || 0) + 1;
  state.ui.gallerySearchGeneration = searchGeneration;
  state.ui.failedGallerySearch = null;
  updateGallerySearchDraftQuery(normalizedQuery);
  if (options.recordRecentSearch === true) {
    recordRecentSearchQuery(normalizedQuery);
  }
  if (!String(normalizedQuery || '').trim()) {
    releasePendingSearchCoverLoadSuspension();
    const effectiveSelectedArtist = resolveEffectiveSearchSelectedArtist(state.view);
    if (
      !String(state.view.query || '').trim()
      && effectiveSelectedArtist === String(state.view.selected_artist || '').trim()
    ) {
      if (state.busy && /(?:[?&])q=[^&]+/.test(String(state.ui.activeViewRequestUrl || ''))) {
        state.ui.activeViewRequestController?.abort();
      }
      state.ui.pendingSearchClearOnBlur = false;
      releaseAlbumDetailPrewarmSearchSuspension(
        Number(state.ui.albumDetailPrewarmSearchGeneration || 0),
      );
      releasePendingSearchWaveformPeakLoadSuspension();
      return;
    }
  }
  if (!String(state.view.query || '').trim() && String(normalizedQuery || '').trim()) {
    // Saved by reference: nothing changes a tree in place (a change builds a new list), and copying the whole
    // tree on every search made the garbage collection that ran inside the artist search (SEARCH-SCAN-001P).
    const preSearchSidebar = Array.isArray(state.view?.artists_sidebar) ? state.view.artists_sidebar : null;
    state.ui.preSearchView = {
      ...(Array.isArray(state.view.sidebar_library_categories)
        ? { sidebar_library_categories: [...state.view.sidebar_library_categories] }
        : {}),
      selected_artist: String(state.view.selected_artist || ''),
      related_filter_artists: [...(Array.isArray(state.view.related_filter_artists) ? state.view.related_filter_artists : [])],
      primary_filter_active: Boolean(state.view.primary_filter_active),
      ...(preSearchSidebar && preSearchSidebar.length
        ? {
          artists_sidebar: preSearchSidebar,
          ...(Number.isSafeInteger(state.view.artists_sidebar_start)
            ? { artists_sidebar_start: state.view.artists_sidebar_start }
            : {}),
        }
        : {}),
      ...(Number.isFinite(Number(state.view?.artist_count))
        ? { artist_count: Number(state.view.artist_count) }
        : {}),
      ...(Object.prototype.hasOwnProperty.call(state.view || {}, 'show_all_artists_sidebar_link')
        ? { show_all_artists_sidebar_link: state.view.show_all_artists_sidebar_link !== false }
        : {}),
    };
    state.ui.preSearchViewOrigin = (
      String(window.location?.pathname || '') === '/'
      && !String(window.location?.search || '')
    ) ? 'canonical_root' : 'interactive';
  }
  if (!String(normalizedQuery || '').trim() && String(state.view.query || '').trim()) {
    // The full tree saved when the search started: a cleared search shows all artists again (owner 2026-11-16).
    const preSearchSidebar = Array.isArray(state.ui.preSearchView?.artists_sidebar)
      ? state.ui.preSearchView.artists_sidebar : null;
    const next = withActiveGallerySources(buildClearedSearchView(), state.gallery.mainState);
    const reusableRootBrowseView = readReusableRootBrowseViewForClearedSearch(next);
    const retainsSelectedArtist = Boolean(String(next?.selected_artist || '').trim());
    const preserveSelectedGallery = options.preserveSelectedGallery === true && retainsSelectedArtist;
    const mountedSelectedGalleryComplete = Boolean(
      retainsSelectedArtist
      && isMountedSelectedGalleryComplete(next.selected_artist, reusableRootBrowseView)
    );
    const clearSourceView = reusableRootBrowseView || state.view;
    const clearScopeMatches = !state.gallery.mainState || gallerySourceScopesEqual(
      activeGallerySourceCategories(state.gallery.mainState),
      clearSourceView.non_album_library_categories || clearSourceView.loaded_library_categories
        || clearSourceView.visible_library_categories || ['main_library', 'new_arrivals', 'hoard'],
    );
    // A gallery kept on screen, whole or by request, shows the held library tree: the tree is requested
    // only when none is held.
    const canRestoreCachedClear = Boolean(clearScopeMatches && (
      !retainsSelectedArtist || mountedSelectedGalleryComplete || preserveSelectedGallery
    ));
    const currentRootGallery = !retainsSelectedArtist && clearScopeMatches
      ? readCurrentRememberedRootGallery(reusableRootBrowseView)
      : null;
    if (currentRootGallery) {
      state.ui.pendingSearchClearOnBlur = false;
      showRememberedRootGallery(currentRootGallery);
      releaseAlbumDetailPrewarmSearchSuspension(
        Number(state.ui.albumDetailPrewarmSearchGeneration || 0),
      );
      releasePendingSearchWaveformPeakLoadSuspension();
      return;
    }
    if (
      canRestoreCachedClear
      && tryRestoreClearedSearchView(next, { reusableRootBrowseView })
    ) {
      state.ui.pendingSearchClearOnBlur = false;
      releaseAlbumDetailPrewarmSearchSuspension(
        Number(state.ui.albumDetailPrewarmSearchGeneration || 0),
      );
      releasePendingSearchWaveformPeakLoadSuspension();
      return;
    }
    state.gallery.sidebarArtistsOverride = null;
    state.gallery.sidebarShowAllArtistsOverride = null;
    state.ui.pendingSearchClearOnBlur = false;
    const completesPageEntryHomeBrowseContext = Boolean(
      String(next?.surface?.active || '').trim().toLowerCase() === 'home'
      && !String(next?.selected_artist || '').trim()
    );
    if (completesPageEntryHomeBrowseContext) {
      applyViewPayload(next, { trackSidebarReveal: false });
      fetchAndRender(buildApiUrl({
        ...next,
        surface: {
          ...(next.surface || {}),
          active: 'albums',
        },
        surface_request: 'albums',
      }), true, { completePageEntryBrowseContext: true });
    } else {
      const retainMountedSelectedArtist = Boolean(
        preserveSelectedGallery || (retainsSelectedArtist
        && mountedSelectedGalleryComplete
        && clearScopeMatches)
      );
      if (retainMountedSelectedArtist) {
        fetchLibraryArtistTree(next, true);
      } else if (preSearchSidebar?.length) {
        // An artist page's request carries no tree: the tree saved when the search started comes back whole, its
        // count included (it read the artist page's own count, "All artists 1", owner 2026-11-21).
        state.view.artists_sidebar = buildRestoredSearchSidebar(preSearchSidebar, next.selected_artist);
        state.view.artist_count = Number.isFinite(state.ui.preSearchView?.artist_count)
          ? state.ui.preSearchView.artist_count
          : preSearchSidebar.length;
        state.view.show_all_artists_sidebar_link = state.ui.preSearchView?.show_all_artists_sidebar_link !== false;
        renderSidebar();
        fetchAndRender(buildApiUrl(next), true, { preserveSidebarState: true });
      } else {
        loadLibraryArtistTreeAfter(fetchAndRender(buildApiUrl(next), true), next.selected_artist);
      }
    }
    return;
  }
  const previousView = state.view;
  const mountedSelectedArtist = String(previousView?.selected_artist || '').trim();
  const pendingExactSearchArtist = String(
    state.ui?.pendingSidebarSelectedArtist || '',
  ).trim();
  const retainsMountedExactArtist = Boolean(
    mountedSelectedArtist
    && pendingExactSearchArtist
    && pendingExactSearchArtist.toLocaleLowerCase() === mountedSelectedArtist.toLocaleLowerCase()
    && String(normalizedQuery || '').trim().toLocaleLowerCase()
      === pendingExactSearchArtist.toLocaleLowerCase()
    && isMountedSelectedGalleryComplete(mountedSelectedArtist, null)
  );
  const next = {
    ...withActiveGallerySources(state.view, state.gallery.mainState),
    query: normalizedQuery,
    selected_artist: '',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
  };
  if (retainsMountedExactArtist) {
    applyViewPayload({
      ...previousView,
      query: normalizedQuery,
      all_artists_active: false,
    }, { trackSidebarReveal: false });
  }
  state.gallery.sidebarArtistsOverride = null;
  state.gallery.sidebarShowAllArtistsOverride = null;
  state.ui.pendingSearchClearOnBlur = false;
  let coverLoadSuspensionToken = takePendingSearchCoverLoadSuspension();
  if (coverLoadSuspensionToken === null) {
    beginSearchCoverLoadSuspension();
    coverLoadSuspensionToken = takePendingSearchCoverLoadSuspension();
  }
  const resumeCoverLoads = () => {
    if (
      coverLoadSuspensionToken !== null
      &&
      typeof virtualGrid !== 'undefined'
      && virtualGrid
      && typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction === 'function'
    ) {
      virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(coverLoadSuspensionToken);
    }
  };
  const hydrationUrl = buildApiUrl(next);
  const handleSearchFailure = (error) => {
    if (state.ui.gallerySearchGeneration !== searchGeneration) return;
    const activeSearchStage = 'hydration';
    state.ui.failedGallerySearch = {
      query: normalizedQuery,
      stage: activeSearchStage,
    };
    if (String(state.view?.query || '') === normalizedQuery) {
      applyViewPayload(previousView, { trackSidebarReveal: false });
      renderRelated();
    }
    if (typeof showToast === 'function') {
      showToast(
        'Full search results failed to load. Retry the search.',
        'error',
        4800,
        { errorKey: `gallery-search-${activeSearchStage}-failed` },
      );
    }
  };
  const request = fetchAndRender(hydrationUrl, true, {
    preserveScroll: retainsMountedExactArtist
      || String(previousView.query || '') === normalizedQuery,
    restartIfSameUrl: true,
    skipPendingViewTransition: true,
    showSearchProgress: true,
    shouldApplyResponse: () => state.ui.gallerySearchGeneration === searchGeneration,
  });
  void Promise.resolve(request).then(
    resumeCoverLoads,
    (error) => {
      resumeCoverLoads();
      throw error;
    },
  ).catch(handleSearchFailure);
}

function resolveEffectiveSearchSelectedArtist(view) {
  if (state.ui?.pendingSidebarAllArtistsActive) {
    return '';
  }
  const pendingSidebarSelectedArtist = String(
    state.ui?.pendingSidebarSelectedArtist || ''
  ).trim();
  if (pendingSidebarSelectedArtist) {
    return pendingSidebarSelectedArtist;
  }
  const selectedArtist = String(view?.selected_artist || '').trim();
  if (selectedArtist) {
    return selectedArtist;
  }
  return '';
}

function buildClearedSearchView() {
  const hasPreviousSearchView = Boolean(
    state.ui.preSearchView
    && typeof state.ui.preSearchView === 'object'
  );
  const previous = hasPreviousSearchView ? state.ui.preSearchView : {};
  const pendingAllArtistsSelection = Boolean(state.ui?.pendingSidebarAllArtistsActive);
  const restoredSelectedArtist = resolveEffectiveSearchSelectedArtist(state.view);
  const currentSurface = String(state.view?.surface?.active || '').trim().toLowerCase();
  const restoreCanonicalRoot = (
    !pendingAllArtistsSelection
    && (
      !restoredSelectedArtist
      || state.ui.preSearchViewOrigin === 'canonical_root'
      || (!hasPreviousSearchView && currentSurface === 'albums')
    )
  );
  if (restoreCanonicalRoot) {
    return {
      ...state.view,
      surface: {
        ...(state.view?.surface && typeof state.view.surface === 'object' ? state.view.surface : {}),
        active: restoredSelectedArtist ? 'albums' : 'home',
      },
      surface_request: restoredSelectedArtist ? 'albums' : 'home',
      query: '',
      selected_artist: restoredSelectedArtist,
      all_artists_active: false,
      gallery_scope: restoredSelectedArtist ? state.view.gallery_scope : '',
      visible_library_categories: restoredSelectedArtist
        ? [...(Array.isArray(state.view.visible_library_categories) ? state.view.visible_library_categories : [])]
        : [],
      related_filter_artists: restoredSelectedArtist
        ? state.view.related_filter_artists
        : [],
      primary_filter_active: restoredSelectedArtist
        ? Boolean(state.view.primary_filter_active)
        : false,
      search_context: null,
      search_filters: {
        genre: [],
        mood: [],
        style: [],
        duration: {
          min_seconds: null,
          max_seconds: null,
        },
      },
    };
  }
  return {
    ...state.view,
    query: '',
    selected_artist: restoredSelectedArtist,
    all_artists_active: false,
    related_filter_artists: restoredSelectedArtist || pendingAllArtistsSelection
      ? (
        restoredSelectedArtist
          ? state.view.related_filter_artists
          : []
      )
      : [...(Array.isArray(previous.related_filter_artists) ? previous.related_filter_artists : [])],
    primary_filter_active: restoredSelectedArtist || pendingAllArtistsSelection
      ? (
        restoredSelectedArtist
          ? Boolean(state.view.primary_filter_active)
          : false
      )
      : Boolean(previous.primary_filter_active),
    search_context: null,
  };
}

// Returns the saved tree itself, or a new list with the selected artist on top; never changes the saved tree.
// A window of the root tree (0374) is restored as it is: a selection outside it is revealed by reading the
// window around it.
function buildRestoredSearchSidebar(cachedSidebar, selectedArtist, { windowed = false } = {}) {
  const restoredSidebar = Array.isArray(cachedSidebar) ? cachedSidebar : [];
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  if (!normalizedSelectedArtist || windowed) {
    return restoredSidebar;
  }
  if (restoredSidebar.some((item) => String(item?.artist || '').trim() === normalizedSelectedArtist)) {
    return restoredSidebar;
  }
  const currentSidebarArtists = Array.isArray(state.view?.artists_sidebar)
    ? state.view.artists_sidebar
    : [];
  const currentSidebarMatch = currentSidebarArtists.find(
    (item) => String(item?.artist || '').trim() === normalizedSelectedArtist,
  );
  return [currentSidebarMatch || {
    artist: normalizedSelectedArtist,
    artist_display: normalizedSelectedArtist,
    count: 0,
  }, ...restoredSidebar];
}

function mountedGalleryShowsOnlyArtist(artist) {
  const gallery = typeof document !== 'undefined' && typeof document.getElementById === 'function'
    ? document.getElementById('artist-groups')
    : null;
  if (!gallery || typeof gallery.querySelectorAll !== 'function') return true;
  return Array.from(gallery.querySelectorAll('.artist-section .artist-name'))
    .map((heading) => String(heading?.textContent || '').trim())
    .every((name) => !name || name === artist);
}

function buildOptimisticSidebarArtistSelectionGroups(artist) {
  const normalizedArtist = String(artist || '').trim();
  if (!normalizedArtist) return null;
  const resolveGroupArtist = (group) => String(group?.artist || group?.artist_display || '').trim();
  const matchesArtist = (group) => {
    const groupArtist = resolveGroupArtist(group);
    return groupArtist === normalizedArtist;
  };
  const currentPrimaryGroups = Array.isArray(state.view?.primary_artist_groups)
    ? state.view.primary_artist_groups
    : [];
  const currentFamilyGroups = Array.isArray(state.view?.family_artist_groups)
    ? state.view.family_artist_groups
    : [];
  // Primary groups include guest appearances. Their shared "featured" marker
  // cannot prove membership when that artist becomes a family member.
  if (currentPrimaryGroups.some((group) => (
    !matchesArtist(group)
    && (group.albums || []).some((album) => album.artist_relationship === 'featured')
  ))) return null;
  const currentSelectedArtist = String(state.view?.selected_artist || '').trim();
  const currentRelatedArtists = Array.isArray(state.view?.related_artists)
    ? state.view.related_artists
    : [];
  const currentSelectedArtistGroups = [...currentPrimaryGroups, ...currentFamilyGroups];
  const query = String(state.view?.query || '').trim();
  const currentSelectedArtistGroupNames = currentSelectedArtistGroups
    .map(resolveGroupArtist)
    .filter(Boolean);
  const expectedFamilyArtistNames = [
    currentSelectedArtist,
    ...currentRelatedArtists.map((relatedArtist) => String(relatedArtist || '').trim()),
  ].filter(Boolean);
  const sameArtistSet = (left, right) => {
    const leftSet = new Set(left);
    const rightSet = new Set(right);
    return leftSet.size === rightSet.size
      && [...leftSet].every((value) => rightSet.has(value));
  };
  const hasAuthoritativeMountedFamilyContext = Boolean(
    !query
    && currentSelectedArtist
    && currentSelectedArtistGroups.length > 1
    && currentRelatedArtists.length > 0
    && !Boolean(state.view?.initial_view_partial)
    && String(state.view?.payload_tier || '').trim().toLowerCase() !== 'sidebar'
    && !Boolean(state.view?.primary_filter_active)
    && !(Array.isArray(state.view?.related_filter_artists)
      && state.view.related_filter_artists.length)
    && sameArtistSet(currentSelectedArtistGroupNames, expectedFamilyArtistNames)
  );
  const searchContext = state.view?.search_context;
  const artistNameMatchArtists = Array.isArray(searchContext?.artist_name_match_artists)
    ? searchContext.artist_name_match_artists
    : null;
  const classifiedSearchMatchArtists = [
    ...(Array.isArray(searchContext?.direct_match_artists)
      ? searchContext.direct_match_artists
      : []),
    ...(Array.isArray(searchContext?.related_match_artists)
      ? searchContext.related_match_artists
      : []),
  ];
  const hasClassifiedSearchMatchArtists = (
    Array.isArray(searchContext?.direct_match_artists)
    && Array.isArray(searchContext?.related_match_artists)
  );
  const matchesSearchArtist = (candidate) => (
    String(candidate || '').trim() === normalizedArtist
  );
  const isArtistNameMatch = Boolean(artistNameMatchArtists?.some(matchesSearchArtist));
  const isClassifiedSearchMatch = classifiedSearchMatchArtists.some(matchesSearchArtist);
  const matchedSelectedArtistGroupIndex = currentSelectedArtistGroups.findIndex(matchesArtist);
  const matchedSelectedArtistGroup = matchedSelectedArtistGroupIndex >= 0
    ? currentSelectedArtistGroups[matchedSelectedArtistGroupIndex]
    : null;
  const normalizedQuery = query.toLocaleLowerCase();
  const hasVisibleAlbumTitleMatch = Boolean(
    normalizedQuery
    && (Array.isArray(matchedSelectedArtistGroup?.albums)
      ? matchedSelectedArtistGroup.albums
      : []
    // By either title, as the server's search matches: the tag's, or the applied correction's the card shows.
    ).some((album) => [album?.name, album?.display_title]
      .some((title) => String(title || '').toLocaleLowerCase().includes(normalizedQuery)))
  );
  // Clicking the artist already shown, who has no family to resolve, reuses the mounted gallery:
  // it is what the fetch would return (owner, 11-18: navigation never reloads the view on screen).
  const isMountedSoloSelectedArtist = Boolean(
    !query
    && currentSelectedArtist === normalizedArtist
    && currentPrimaryGroups.length === 1
    && !currentFamilyGroups.length
    && !currentRelatedArtists.length
    && !Boolean(state.view?.initial_view_partial)
    && String(state.view?.payload_tier || '').trim().toLowerCase() !== 'sidebar'
    && !Boolean(state.view?.primary_filter_active)
    && !(Array.isArray(state.view?.related_filter_artists) && state.view.related_filter_artists.length)
    // The view state names this artist, but the gallery on screen must be that view too: while a transition is
    // pending, or another artist's section is mounted (FTC-ALBUM-DETAILS-023: an all-artists copy stayed on
    // screen), reusing it would keep the wrong gallery. The artist's gallery is then read again.
    && !state.ui?.pendingViewTransition
    && mountedGalleryShowsOnlyArtist(normalizedArtist)
  );
  const canReuseCurrentSelectedArtistFamilyContext = query
    ? Boolean(
      currentSelectedArtist
      && (
        currentFamilyGroups.length
        || currentRelatedArtists.length
      )
      && (
        artistNameMatchArtists === null
        || isArtistNameMatch
        || (
          hasClassifiedSearchMatchArtists
          && !isClassifiedSearchMatch
          && !hasVisibleAlbumTitleMatch
        )
      )
    )
    : hasAuthoritativeMountedFamilyContext || isMountedSoloSelectedArtist;
  if (matchedSelectedArtistGroupIndex >= 0) {
    const optimisticMatchedSelectedArtistGroup = deepCloneJson(matchedSelectedArtistGroup);
    const selectedAlbumKeys = new Set(
      (matchedSelectedArtistGroup.albums || []).map((album) => album.key),
    );
    const hasUnresolvedAlbumMembership = currentSelectedArtistGroups.some((group) => (
      (group.albums || []).some((album) => (
        !selectedAlbumKeys.has(album.key)
        && Array.isArray(album.artists)
        && album.artists.includes(normalizedArtist)
      ))
    ));
    const familyGroups = currentSelectedArtistGroups
      .filter((_, index) => index !== matchedSelectedArtistGroupIndex)
      .map((group) => deepCloneJson(group));
    const relatedArtists = [];
    const seenRelatedArtists = new Set();
    familyGroups.forEach((group) => {
      const groupArtist = resolveGroupArtist(group);
      if (!groupArtist || seenRelatedArtists.has(groupArtist)) return;
      seenRelatedArtists.add(groupArtist);
      relatedArtists.push(groupArtist);
    });
    return {
      primaryGroups: [optimisticMatchedSelectedArtistGroup],
      familyGroups,
      relatedArtists,
      skipFetch: canReuseCurrentSelectedArtistFamilyContext && !hasUnresolvedAlbumMembership && (
        Boolean(query) || (
          optimisticMatchedSelectedArtistGroup.albums?.length
          === readSidebarAlbumCount(state.view?.artists_sidebar, normalizedArtist)
        )
      ),
    };
  }
  const currentArtistGroups = Array.isArray(state.view?.artist_groups)
    ? state.view.artist_groups
    : [];
  const matchedGroup = currentArtistGroups.find(matchesArtist);
  if (!matchedGroup) return null;
  return {
    primaryGroups: [deepCloneJson(matchedGroup)],
    familyGroups: [],
    relatedArtists: [],
  };
}

function scheduleCachedSelectedArtistReconcile(nextView) {
  clearPendingSelectedArtistReconcile();
  const reconcile = () => {
    state.ui.pendingSelectedArtistReconcileTimer = 0;
    const activeQuery = String(state.view?.query || '').trim();
    const activeSearchDraft = String(state.ui?.searchDraftQuery ?? activeQuery).trim();
    const activeSelectedArtist = String(state.view?.selected_artist || '').trim();
    if (state.ui?.pendingSearchCommitTimer && activeSearchDraft !== activeQuery) return;
    if (activeQuery !== String(nextView.query || '').trim()) return;
    if (activeSelectedArtist !== String(nextView.selected_artist || '').trim()) return;
    const activeRelatedArtists = Array.isArray(state.view?.related_filter_artists) ? state.view.related_filter_artists : [];
    if (activeRelatedArtists.length || Boolean(state.view?.primary_filter_active)) return;
    const trackModalOpen = !document.getElementById('track-modal')?.hidden;
    if (trackModalOpen) {
      state.ui.pendingSelectedArtistReconcileTimer = scheduleBrowserTimeout(reconcile, 500);
      return;
    }
    fetchAndRender(buildApiUrl(nextView, {
      omitSidebar: true,
    }), false, {
      preserveScroll: true,
      skipPendingViewTransition: true,
    });
  };
  state.ui.pendingSelectedArtistReconcileTimer = scheduleBrowserTimeout(
    reconcile,
    CACHED_SELECTED_ARTIST_RECONCILE_DELAY_MS,
  );
}

function isCompleteReusableSelectedArtistBrowseView(view, selectedArtist) {
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  if (!normalizedSelectedArtist) return false;
  const primaryGroup = (Array.isArray(view?.primary_artist_groups)
    ? view.primary_artist_groups
    : []
  ).find((group) => (
    String(group?.artist || group?.artist_display || '').trim() === normalizedSelectedArtist
  ));
  const albums = Array.isArray(primaryGroup?.albums) ? primaryGroup.albums : [];
  const expectedAlbumCount = [
    readSidebarAlbumCount(view?.artists_sidebar, normalizedSelectedArtist),
    readSidebarAlbumCount(state.view?.artists_sidebar, normalizedSelectedArtist),
  ].reduce(
    (largestCount, count) => (
      count === null || (largestCount !== null && largestCount >= count)
        ? largestCount
        : count
    ),
    null,
  );
  return expectedAlbumCount !== null
    && albums.length === expectedAlbumCount
    && albums.every((album) => !Boolean(album?.preview_only));
}

// An artist drawn from what is already loaded still needs its own sections: without them the server is asked once.
function selectedArtistSectionsKnown(view) {
  return typeof galleryArtistSections !== 'function' || Boolean(galleryArtistSections(view));
}

function tryRenderOptimisticSidebarArtistSelection(nextView, options = {}) {
  const query = String(state.view?.query || '').trim();
  const selectedArtist = String(nextView.selected_artist || '').trim();
  const optimisticGroups = buildOptimisticSidebarArtistSelectionGroups(nextView.selected_artist);
  const selectedAlbums = optimisticGroups?.primaryGroups?.[0]?.albums;
  const expectedAlbumCount = readSidebarAlbumCount(state.view?.artists_sidebar, selectedArtist);
  if (
    query
    && String(state.view?.selected_artist || '').trim() === selectedArtist
    && state.view?.search_context?.artist_name_match_artists?.includes(selectedArtist)
    && Array.isArray(selectedAlbums)
    && selectedAlbums.length === expectedAlbumCount
  ) {
    // The gallery already shows exactly this artist's matches, so it stays mounted; only the selection becomes
    // the user's own, which offers the artist's own controls (Non-album tracks) a search's top match does not.
    if (nextView.search_context?.selected_artist_source === 'requested_artist'
      && state.view.search_context?.selected_artist_source === 'auto_top_match') {
      state.view.search_context = { ...state.view.search_context, selected_artist_source: 'requested_artist' };
      if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    }
    if (!selectedArtistSectionsKnown(state.view)) scheduleCachedSelectedArtistReconcile(nextView);
    return true;
  }
  const reusableSelectedArtistBrowseView = query
    && (!optimisticGroups || optimisticGroups.skipFetch)
    && typeof getReusableSelectedArtistBrowseView === 'function'
    ? getReusableSelectedArtistBrowseView(nextView)
    : null;
  if (reusableSelectedArtistBrowseView) {
    state.ui.viewStateRevision = Number(state.ui.viewStateRevision || 0) + 1;
    applyViewPayload({
      ...reusableSelectedArtistBrowseView,
      query: nextView.query,
      selected_artist: nextView.selected_artist,
      all_artists_active: nextView.all_artists_active,
      visible_library_categories: nextView.visible_library_categories,
      related_filter_artists: nextView.related_filter_artists,
      primary_filter_active: nextView.primary_filter_active,
      search_context: nextView.search_context,
    }, {
      trackSidebarReveal: false,
    });
    renderView({
      preserveScroll: true,
      resetScrollForUserArtistSelection: true,
    });
    pushBrowserViewState(nextView);
    if (options.forceFetch || !selectedArtistSectionsKnown(state.view) || !isCompleteReusableSelectedArtistBrowseView(
      reusableSelectedArtistBrowseView,
      nextView.selected_artist,
    )) {
      scheduleCachedSelectedArtistReconcile(nextView);
    }
    return true;
  }
  if (!optimisticGroups) return false;
  if (!query && !optimisticGroups.skipFetch) return false;
  state.ui.viewStateRevision = Number(state.ui.viewStateRevision || 0) + 1;
  const optimisticPrimaryGroups = optimisticGroups.primaryGroups;
  const optimisticFamilyGroups = optimisticGroups.familyGroups;
  const optimisticRelatedArtists = Array.isArray(optimisticGroups.relatedArtists)
    ? optimisticGroups.relatedArtists
    : [];
  const shouldSkipFetch = Boolean(optimisticGroups.skipFetch) && options.forceFetch !== true
    && selectedArtistSectionsKnown({ ...state.view, ...nextView });
  const optimisticArtistGroups = typeof buildSelectedArtistRuntimeArtistGroups === 'function'
    ? buildSelectedArtistRuntimeArtistGroups(nextView, optimisticPrimaryGroups, optimisticFamilyGroups)
    : [...optimisticPrimaryGroups, ...optimisticFamilyGroups];
  applyViewPayload({
    ...state.view,
    ...nextView,
    related_artists: optimisticRelatedArtists,
    primary_artist_groups: optimisticPrimaryGroups,
    family_artist_groups: optimisticFamilyGroups,
    ...(optimisticFamilyGroups.length ? {
      related_filter_base_primary_groups: optimisticPrimaryGroups,
      related_filter_base_family_groups: optimisticFamilyGroups,
    } : {}),
    artist_groups: optimisticArtistGroups,
    artist_count: optimisticPrimaryGroups.length + optimisticFamilyGroups.length,
    album_count: optimisticArtistGroups.reduce((sum, group) => sum + ((group?.albums || []).length), 0),
  }, {
    trackSidebarReveal: false,
  });
  renderView({
    preserveScroll: true,
    resetScrollForUserArtistSelection: true,
    ...(!query && shouldSkipFetch
      ? { preserveMountedGalleryChildren: true }
      : {}),
  });
  pushBrowserViewState(nextView);
  if (shouldSkipFetch) {
    return true;
  }
  fetchAndRender(buildApiUrl(nextView, {
    omitSidebar: true,
  }), false, {
    preserveScroll: true,
    restartIfSameUrl: true,
    skipPendingViewTransition: true,
  });
  return true;
}

function readReusableRootBrowseViewForClearedSearch(nextView) {
  return typeof getReusableRootBrowseView === 'function'
    ? getReusableRootBrowseView({
      ...(nextView.gallery_display_mode ? { gallery_display_mode: nextView.gallery_display_mode } : {}),
      ...(nextView.gallery_scale_percent != null ? { gallery_scale_percent: nextView.gallery_scale_percent } : {}),
      query: '',
      selected_artist: '',
      all_artists_active: true,
      gallery_scope: nextView.gallery_scope,
      visible_library_categories: nextView.visible_library_categories,
      related_filter_artists: [],
      primary_filter_active: false,
    })
    : null;
}

function readSidebarAlbumCount(sidebar, selectedArtist) {
  if (!Array.isArray(sidebar)) return null;
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  if (!normalizedSelectedArtist) return null;
  const match = sidebar.find(
    (item) => String(item?.artist || '').trim() === normalizedSelectedArtist
  );
  const count = Number(match?.count);
  return Number.isFinite(count) && count > 0 ? count : null;
}

function readMountedSelectedPrimaryAlbumCount(selectedArtist) {
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  if (!normalizedSelectedArtist) return null;
  const selectedGroup = (Array.isArray(state.view?.primary_artist_groups)
    ? state.view.primary_artist_groups
    : []
  ).find((group) => (
    String(group?.artist || group?.artist_display || '').trim() === normalizedSelectedArtist
  ));
  return Array.isArray(selectedGroup?.albums) ? selectedGroup.albums.length : null;
}

function readSelectedArtistCompletionDenominator(selectedArtist) {
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  const artistScope = state.view?.listen_through_scope_candidates?.artist;
  if (
    !normalizedSelectedArtist
    || String(artistScope?.artist_ref || '').trim() !== normalizedSelectedArtist
  ) {
    return null;
  }
  const count = Number(artistScope?.local_completion_denominator?.album_count);
  return Number.isFinite(count) && count > 0 ? count : null;
}

function isMountedSelectedGalleryComplete(selectedArtist, reusableRootBrowseView) {
  const normalizedSelectedArtist = String(selectedArtist || '').trim();
  const hasActiveFamilyFilter = Boolean(
    state.view?.primary_filter_active
    || (Array.isArray(state.view?.related_filter_artists) && state.view.related_filter_artists.length)
  );
  if (hasActiveFamilyFilter) {
    return Array.isArray(state.view?.artist_groups) && state.view.artist_groups.length > 0;
  }
  const canonicalRootAlbumCount = readSidebarAlbumCount(
    reusableRootBrowseView?.artists_sidebar,
    normalizedSelectedArtist,
  );
  const capturedPreSearchView = (
    state.ui.preSearchView
    && typeof state.ui.preSearchView === 'object'
  )
    ? state.ui.preSearchView
    : null;
  const capturedSelectedArtist = String(
    capturedPreSearchView?.selected_artist || '',
  ).trim();
  const currentSidebarCanCertifyCompleteness = Boolean(
    !capturedPreSearchView
    || capturedSelectedArtist === normalizedSelectedArtist
  );
  const completionDenominator = readSelectedArtistCompletionDenominator(
    normalizedSelectedArtist,
  );
  const currentSidebarAlbumCount = currentSidebarCanCertifyCompleteness
    ? readSidebarAlbumCount(state.view?.artists_sidebar, normalizedSelectedArtist)
    : null;
  const capturedSidebarMatchesSources = Array.isArray(
    capturedPreSearchView?.sidebar_library_categories,
  ) && gallerySourceScopesEqual(
    capturedPreSearchView.sidebar_library_categories,
    state.gallery.mainState
      ? activeGallerySourceCategories(state.gallery.mainState)
      : state.view.visible_library_categories || [],
  );
  const capturedSidebarAlbumCount = capturedSidebarMatchesSources
    ? readSidebarAlbumCount(capturedPreSearchView.artists_sidebar, normalizedSelectedArtist)
    : null;
  const expectedAlbumCount = [
    completionDenominator,
    canonicalRootAlbumCount,
    capturedSidebarAlbumCount,
    currentSidebarAlbumCount,
  ].reduce(
    (largestCount, count) => (
      count === null || (largestCount !== null && largestCount >= count)
        ? largestCount
        : count
    ),
    null,
  );
  const mountedAlbumCount = readMountedSelectedPrimaryAlbumCount(selectedArtist);
  return expectedAlbumCount !== null
    && mountedAlbumCount !== null
    && mountedAlbumCount === expectedAlbumCount;
}

// A remembered full gallery that no library change has outdated, so showing it needs no request.
// While another gallery request is loading, the normal refresh supersedes it instead, so that
// request's late answer can never replace the gallery shown from memory.
function readCurrentRememberedRootGallery(rootView) {
  if (!rootView || state.ui.activeViewRequestController
    || (typeof isRootGalleryPageRequestLoading === 'function' && isRootGalleryPageRequestLoading())
    || rootView.initial_view_partial
    || String(rootView.payload_tier || '').trim().toLowerCase() === 'sidebar') {
    return null;
  }
  const rootRevision = Number(rootView.inventory_mutation_revision);
  return Number.isSafeInteger(rootRevision)
    && rootRevision === Number(state.status?.inventory_mutation_revision)
    ? rootView
    : null;
}

function showRememberedRootGallery(rootView, historyView = rootView) {
  state.gallery.sidebarArtistsOverride = null;
  state.gallery.sidebarShowAllArtistsOverride = null;
  applyViewPayload(rootView, { trackSidebarReveal: false });
  pushBrowserViewState(historyView);
  renderSidebar();
  renderRelated();
  renderLibraryLoader(state.status);
  scheduleBrowserAnimationFrame(() => {
    renderArtistGroups({ preserveScroll: true });
  });
}

function tryRestoreClearedSearchView(nextView, options = {}) {
  const preserveHomeBrowseContext = Boolean(
    String(nextView?.surface?.active || '').trim().toLowerCase() === 'home'
    && !String(nextView?.selected_artist || '').trim()
  );
  const reusableRootBrowseView = Object.prototype.hasOwnProperty.call(
    options,
    'reusableRootBrowseView',
  )
    ? options.reusableRootBrowseView
    : readReusableRootBrowseViewForClearedSearch(nextView);
  const capturedPreSearchView = (
    state.ui?.preSearchView
    && typeof state.ui.preSearchView === 'object'
  )
    ? state.ui.preSearchView
    : null;
  const sidebarRestoreSource = (
    Array.isArray(capturedPreSearchView?.artists_sidebar)
    && capturedPreSearchView.artists_sidebar.length
  )
    ? capturedPreSearchView
    : reusableRootBrowseView;
  const cachedSidebar = Array.isArray(sidebarRestoreSource?.artists_sidebar)
    ? buildRestoredSearchSidebar(
      sidebarRestoreSource.artists_sidebar,
      nextView.selected_artist,
      { windowed: Number.isSafeInteger(sidebarRestoreSource.artists_sidebar_start) },
    )
    : null;
  if (!cachedSidebar || !cachedSidebar.length) {
    return false;
  }
  const cachedRootIsPreviewOnly = Boolean(
    reusableRootBrowseView?.initial_view_partial
    || String(reusableRootBrowseView?.payload_tier || '').trim().toLowerCase() === 'sidebar'
  );
  const preserveRetainedSelectedArtistSidebar = Boolean(
    String(nextView?.selected_artist || '').trim()
  );
  const retainedMountedGalleryGroups = (
    preserveRetainedSelectedArtistSidebar
    && Array.isArray(state.view?.artist_groups)
    && state.view.artist_groups.length
  )
    ? state.view.artist_groups
    : null;
  const retainedMountedPrimaryGroups = retainedMountedGalleryGroups
    && Array.isArray(state.view?.primary_artist_groups)
    ? state.view.primary_artist_groups
    : null;
  const retainedMountedFamilyGroups = retainedMountedGalleryGroups
    && Array.isArray(state.view?.family_artist_groups)
    ? state.view.family_artist_groups
    : null;
  // The browse cache hands out its own copy of the loaded groups, so they are shown as they are.
  const cachedRootGalleryGroups = (
    !preserveRetainedSelectedArtistSidebar
    && Array.isArray(reusableRootBrowseView?.artist_groups)
    && reusableRootBrowseView.artist_groups.length
  )
    ? reusableRootBrowseView.artist_groups
    : null;
  const cachedRootPrimaryGroups = cachedRootGalleryGroups
    ? (
      Array.isArray(reusableRootBrowseView?.primary_artist_groups)
      && reusableRootBrowseView.primary_artist_groups.length
        ? reusableRootBrowseView.primary_artist_groups
        : cachedRootGalleryGroups
    )
    : null;
  const cachedRootFamilyGroups = cachedRootGalleryGroups
    ? (
      Array.isArray(reusableRootBrowseView?.family_artist_groups)
        ? reusableRootBrowseView.family_artist_groups
        : []
    )
    : null;
  state.gallery.sidebarArtistsOverride = null;
  state.gallery.sidebarShowAllArtistsOverride = null;
  const restoredView = {
    ...state.view,
    ...nextView,
    artists_sidebar: cachedSidebar,
    ...(Number.isSafeInteger(sidebarRestoreSource.artists_sidebar_start)
      ? { artists_sidebar_start: sidebarRestoreSource.artists_sidebar_start }
      : {}),
    ...(cachedRootGalleryGroups
      ? {
        artist_groups: cachedRootGalleryGroups,
        primary_artist_groups: cachedRootPrimaryGroups,
        family_artist_groups: cachedRootFamilyGroups,
        album_count: cachedRootGalleryGroups.reduce(
          (sum, group) => sum + (Array.isArray(group?.albums) ? group.albums.length : 0),
          0,
        ),
      }
      : {}),
    ...(
      Object.prototype.hasOwnProperty.call(sidebarRestoreSource || {}, 'artist_count')
      && Number.isFinite(Number(sidebarRestoreSource.artist_count))
        ? { artist_count: Number(sidebarRestoreSource.artist_count) }
        : {}
    ),
    show_all_artists_sidebar_link: sidebarRestoreSource.show_all_artists_sidebar_link !== false,
  };
  if (retainedMountedGalleryGroups) {
    applyViewPayload(restoredView, { preserveMountedGalleryChildren: true });
  } else {
    applyViewPayload(restoredView);
  }
  if (retainedMountedGalleryGroups) {
    state.view.artist_groups = retainedMountedGalleryGroups;
    if (retainedMountedPrimaryGroups) {
      state.view.primary_artist_groups = retainedMountedPrimaryGroups;
    }
    if (retainedMountedFamilyGroups) {
      state.view.family_artist_groups = retainedMountedFamilyGroups;
    }
    clearPendingSelectedArtistReconcile();
    state.ui.viewStateRevision = Number(state.ui.viewStateRevision || 0) + 1;
    state.ui.pendingViewRequest = null;
    const hadPendingTransition = state.ui.pendingViewTransition;
    state.ui.pendingViewTransition = false;
    state.ui.pendingGallerySearch = false;
    state.ui.pendingViewTransitionRequestId = 0;
    if (hadPendingTransition) renderLibraryLoader(state.status);
    // renderSidebar asks syncLibraryNavigationToMainPanel first, now that the transition has ended.
    renderSidebar();
    // The mounted gallery is kept, so refresh its controls explicitly: the
    // Loose Tracks search dot must disappear with the query.
    if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
    pushBrowserViewState(nextView);
    return true;
  }
  renderView();
  pushBrowserViewState(nextView);
  fetchAndRender(buildApiUrl(
    preserveHomeBrowseContext
      ? {
        ...nextView,
        surface: {
          ...(nextView.surface || {}),
          active: 'albums',
        },
        surface_request: 'albums',
      }
      : nextView,
    {
      omitSidebar: (
        preserveHomeBrowseContext
        || preserveRetainedSelectedArtistSidebar
        || !cachedRootIsPreviewOnly
      ),
    },
  ), false, {
    preserveScroll: true,
    restartIfSameUrl: true,
    ...(
      preserveHomeBrowseContext || preserveRetainedSelectedArtistSidebar
        ? { preserveSidebarState: true }
        : {}
    ),
    ...(preserveHomeBrowseContext ? { completePageEntryBrowseContext: true } : {}),
  });
  return true;
}

function handleGalleryBootstrapMouseOver(event) {
  const albumCard = event.target.closest('.album-card');
  if (albumCard) {
    scheduleGalleryFocusGlow(albumCard);
    return;
  }
  if (event.target.closest('#artist-groups')) {
    hideGalleryFocusGlow();
  }
  return false;
}

function handleGalleryBootstrapMouseOut(event) {
  if (!event.target.closest('.album-card')) return;
  const related = event.relatedTarget;
  if (related instanceof Node && related.closest && related.closest('.album-card')) return;
  hideGalleryFocusGlow();
}

function handleGalleryBootstrapFocusIn(event) {
  const albumCard = event.target.closest('.album-card');
  if (albumCard) {
    scheduleGalleryFocusGlow(albumCard);
  }
  return true;
}

function handleGalleryBootstrapFocusOut(event) {
  if (!event.target.closest('.album-card')) return;
  const next = event.relatedTarget;
  if (next instanceof Node && next.closest && next.closest('.album-card')) return;
  hideGalleryFocusGlow();
}

function handleGalleryBootstrapSearchBlur(event) {
  const input = document.getElementById('search-input');
  if (!input) return;
  closeRecentSearchPopover();
  if (event?.relatedTarget && document.getElementById('search-form')?.contains(event.relatedTarget)) return;
  // Only a field the user emptied ends the search, once: the submit's own blur finds the flag already spent.
  const applyEmptySearch = state.ui.pendingSearchClearOnBlur
    && !String(input.value || '').trim() && Boolean(String(state.view?.query || '').trim());
  state.ui.pendingSearchClearOnBlur = false;
  // Owner 2026-11-18: an emptied field ends the search when focus leaves it, as Enter does: the full Artists
  // tree returns with the selected artist revealed.
  if (applyEmptySearch) {
    handleGalleryBootstrapSearchSubmit({ preventDefault() {} });
    return;
  }
  if (String(state.ui.searchDraftQuery || '') !== String(state.view?.query || '')) {
    releasePendingGallerySearchSuspensions();
  }
}

function handleGalleryBootstrapAlbumsScroll() {
  // The glow is positioned in the same scrollable viewport coordinate space as album cards,
  // so normal vertical scrolling moves them together without needing a forced recompute.
}

function handleGalleryBootstrapResize() {
  if (state.gallery.focusedAlbumGlowCard instanceof HTMLElement) {
    scheduleGalleryFocusGlow(state.gallery.focusedAlbumGlowCard, { force: true });
  }
  syncArtistsDrawerVisibility();
}

function syncSearchClear() {
  const input = document.getElementById('search-input');
  if (!input) return;
  const normalizedQuery = updateGallerySearchDraftQuery(input.value || '');
  state.ui.pendingSearchClearOnBlur = !normalizedQuery.trim()
    && Boolean(String(state.view?.query || '').trim());
  clearPendingGallerySearchCommit();
  releasePendingGallerySearchSuspensions();
  if (!normalizedQuery.trim()) closeRecentSearchPopover();
}

// The view on screen can stand in for a navigation toward it: it is complete and none is replacing it.
function isMountedViewSettled() {
  if (state.ui?.activeViewRequestController || state.ui?.pendingViewRequest) return false;
  if (state.view?.initial_view_partial) return false;
  return String(state.view?.payload_tier || '').trim().toLowerCase() !== 'sidebar';
}

// The library's whole Artists tree for a view without a search, keeping the mounted gallery of that view. An artist
// page's own request carries no tree: the library's tree comes with the library view, a search's with the search.
// The tree request names only the view's sources and display: the root sidebar request rejects (400) the gallery's
// own parameters (All Artists, related and search filters).
function fetchLibraryArtistTree(view, push) {
  const treeView = {
    ...view,
    selected_artist: '',
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    search_filters: null,
  };
  return fetchAndRender(buildApiUrl(treeView, { payloadTier: 'sidebar' }), push, {
    preserveScroll: true,
    retainMountedGalleryIfEquivalent: true,
    retainMountedSelectedViewState: view,
    skipPendingViewTransition: true,
  });
}

// After an artist page's request leaves a search, its tree is still the search's: the library's tree follows,
// unless another navigation took over meanwhile. A view without an artist brings its own tree.
function loadLibraryArtistTreeAfter(request, artist) {
  const selectedArtist = String(artist || '').trim();
  if (!selectedArtist) return;
  const stillShown = () => !String(state.view?.query || '').trim()
    && String(state.view?.selected_artist || '').trim() === selectedArtist;
  void Promise.resolve(request).then((applied) => {
    if (!applied || !stillShown()) return false;
    // The library tree lists the artist off screen: it is scrolled to and shown selected (owner HISTORY-01).
    return Promise.resolve(fetchLibraryArtistTree({ ...state.view }, false)).then(() => {
      if (!stillShown() || typeof renderSidebar !== 'function') return;
      state.ui.pendingSidebarRevealArtist = selectedArtist;
      renderSidebar();
    });
  }).catch(() => {});
}

// Back and Forward show the search of the address they reach at once, not once its view has loaded.
function showHistoryStepSearch(href) {
  const input = typeof document === 'undefined' ? null : document.getElementById?.('search-input');
  if (!input) return;
  const query = String(parseBrowserUrlState(href).query || '');
  if (input.value === query) return;
  input.value = query;
  updateGallerySearchDraftQuery(query);
  if (typeof updateSearchClearAction === 'function') updateSearchClearAction(input);
}

// A history step onto the address of the view already shown (a duplicate history entry) keeps
// that view: reloading it is navigation that changes nothing (owner, 11-18).
function historyStepShowsCurrentView(href) {
  if (!isMountedViewSettled()) return false;
  return buildUrl(parseBrowserUrlState(href)) === buildUrl(state.view || {});
}

function handleGalleryBootstrapPopState(options = {}) {
  if (!options.parentViewUrl && !options.galleryAnchorArtist && historyStepShowsCurrentView(getBrowserLocationHref())) return;
  const parentViewUrl = options.parentViewUrl || getBrowserLocationHref();
  // The history entry owns the search field: unsubmitted text, or a typed search still waiting to commit, would
  // otherwise stay over the entry's page (and an emptied field would clear the restored search when it blurs).
  const destination = parseBrowserUrlState(parentViewUrl);
  clearPendingGallerySearchCommit();
  state.ui.pendingSearchClearOnBlur = false;
  updateGallerySearchDraftQuery(destination.query);
  showHistoryStepSearch(parentViewUrl);
  if (typeof syncGalleryMainStateFromLocation === 'function') syncGalleryMainStateFromLocation(options.parentViewUrl);
  // Home is a phone page. On a wider screen the root address shows the library gallery, as it does when loaded:
  // its Home answer carries no albums, so a Back to it showed an empty gallery (owner HISTORY-01, 2026-12-05).
  const desktopRoot = typeof resolveViewSurface === 'function' && resolveViewSurface(destination) === 'home'
    && !(typeof usesMobilePageLayout === 'function' && usesMobilePageLayout());
  const requestUrl = options.galleryAnchorArtist
    ? buildApiUrl(destination, { galleryAnchorArtist: options.galleryAnchorArtist })
    : desktopRoot ? buildApiUrl({ ...destination, surface_request: 'albums' }) : parentViewUrl;
  // Leaving a search for an artist page would keep the search's tree (owner 2026-11-21).
  const leavesSearchTree = Boolean(String(state.view?.query || '').trim()) && !String(destination.query || '').trim();
  const request = fetchAndRender(requestUrl, false, options);
  if (leavesSearchTree) loadLibraryArtistTreeAfter(request, destination.selected_artist);
}
