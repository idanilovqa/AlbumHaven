const STARTUP_PREVIEW_HYDRATION_DELAY_MS = 0;

restorePlayerAppearance();
attachModalEvents();
document.querySelectorAll('[data-account-menu-component]').forEach((component) => attachAccountMenu(component, {
  onOpen: (menu) => {
    if (menu.querySelector('[data-open-utilities="1"]')) prefetchProblematicFilesForSettingsIntent();
  },
}));
attachCoverLookupModalEvents();
attachCoverLookupDeleteConfirmEvents();
if (typeof startPreviewMoveAttention === 'function') startPreviewMoveAttention();
if (typeof loadCoverLookupNotificationCounts === 'function') {
  void loadCoverLookupNotificationCounts({ toast: false });
}
document.getElementById('cover-lookup-drawer-body')?.addEventListener(
  'scroll',
  handleCoverLookupDrawerScroll,
  { passive: true },
);
attachUtilityModalEvents();
attachRepairConfirmEvents();
attachPlayerEvents();
if (typeof initCompactPlayer === 'function') initCompactPlayer();
if (typeof initPlaybackOwnershipCoordinator === 'function') {
  initPlaybackOwnershipCoordinator();
  if (typeof initAndroidSettings === 'function') initAndroidSettings();
}
let idlePlaybackPreparationCancelled = false;
if (typeof prepareIdleStreamingPlayback === 'function'
    && (!window.AlbumHavenCapabilities || window.AlbumHavenCapabilities.allows('library.media.read'))) {
  const prepareIdlePlayback = () => {
    if (idlePlaybackPreparationCancelled) return;
    void prepareIdleStreamingPlayback().catch((error) => {
      console.error('[AlbumHaven][Playback] Failed to prepare streaming playback.', error);
    });
  };
  // AudioContext creation can synchronously open the device. Keep that work out
  // of initial rendering; an early play action still awaits engine preparation.
  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(prepareIdlePlayback, { timeout: 1000 });
  } else {
    scheduleBrowserTimeout(prepareIdlePlayback, 0);
  }
}
if (typeof dropViewFromHistoryState === 'function') dropViewFromHistoryState();
const bootstrapSearchParams = new URL(window.location.href).searchParams;
const galleryDisplayPreferenceResolutionOptions = {
  hasExplicitGalleryDisplayOverride: bootstrapSearchParams.has('gallery_display'),
  hasExplicitGalleryScaleOverride: bootstrapSearchParams.has('gallery_scale_percent'),
};
const bootstrapState = normalizeBootstrapRuntimeStatePayload({
  initial_view: state.view,
  bootstrap: appBootstrap.getBootstrap(),
});
const resolvedBootstrapView = resolveGalleryDisplayPreferenceViewState(
  bootstrapState.view,
  galleryDisplayPreferenceResolutionOptions,
);
if (typeof applyArtistLabels === 'function') applyArtistLabels(resolvedBootstrapView.artist_labels);
applyViewPayload(resolvedBootstrapView, { trackSidebarReveal: false });
// The server was unreachable and this address was never kept: the kept page standing in for it
// shows this address's view, named and saying why it cannot load, until the server answers.
// Read from the copy marker the worker wrote into this document when app-copy.js did not run: that
// script is a request of its own, and without it the whole kept library showed under this address.
function standsInForViewNeverKept() {
  if (window.AlbumHavenAppCopy) return Boolean(window.AlbumHavenAppCopy.viewMissing);
  const marker = document.querySelector?.('meta[name="album-haven-app-copy"]');
  return marker?.getAttribute('content') === 'cache' && marker.getAttribute('data-view-missing') === '1';
}
const viewNeverKept = standsInForViewNeverKept();
if (viewNeverKept) applyUnreachableView(window.location.href);
if (typeof appBootstrap?.releasePayloadViewState === 'function') {
  appBootstrap.releasePayloadViewState();
}
function resolveInitialHydrationEndpoint(startupHydration, options = {}) {
  const preferFollowupEndpoint = Boolean(options.preferFollowupEndpoint);
  const serverEndpoint = String(
    preferFollowupEndpoint
      ? startupHydration?.followupEndpoint || ''
      : startupHydration?.endpoint || '',
  ).trim();
  if (typeof buildApiUrl === 'function') {
    const resolvedEndpoint = String(buildApiUrl(state.view) || '').trim();
    if (resolvedEndpoint && !serverEndpoint) {
      return resolvedEndpoint;
    }
    if (resolvedEndpoint && serverEndpoint) {
      const serverUrl = new URL(serverEndpoint, window.location.href);
      const resolvedUrl = new URL(resolvedEndpoint, window.location.href);
      ['gallery_display', 'gallery_scale_percent'].forEach((param) => {
        if (resolvedUrl.searchParams.has(param)) {
          serverUrl.searchParams.set(param, resolvedUrl.searchParams.get(param));
        } else {
          serverUrl.searchParams.delete(param);
        }
      });
      return `${serverUrl.pathname}${serverUrl.search}`;
    }
  }
  return serverEndpoint;
}
state.ui.pendingSidebarRevealArtist = String(state.view.selected_artist || '').trim();
const bootstrap = bootstrapState.bootstrap;
const startupHydration = bootstrap.startupHydration || {};
const startupHydrationRequired = Boolean(startupHydration.required);
const startupHydrationEndpoint = String(startupHydration.endpoint || '').trim();
const startupHydrationFollowupEndpoint = String(startupHydration.followupEndpoint || '').trim();
const startupHydrationTier = String(startupHydration.tier || 'full');
const shellMainContentKind = String(
  state.view?.shell_layout?.slots?.main_content?.content_kind || '',
).trim();
const hasPagedRootInitialView = typeof isPagedRootGallery === 'function' && isPagedRootGallery();
// Its tree's first window follows the first screen (loadDeferredRootArtistTree, when the gallery's continuation is released).
state.ui.rootArtistTreeDeferred = Boolean(hasPagedRootInitialView && bootstrapState.view?.artists_sidebar_deferred);
// A view standing in while the server is unreachable is refreshed once the server answers
// (onServerAnswer below), never by a startup request that can only fail.
const shouldStartImmediateHydration = hasPagedRootInitialView || shellMainContentKind === 'discovery_center_page'
  || state.ui.galleryUnreachable
  ? false
  : shouldRunImmediateStartupHydration(state.view, bootstrap);
let embeddedStartupViewPatch = startupHydration?.embeddedViewPatch && typeof startupHydration.embeddedViewPatch === 'object'
  ? startupHydration.embeddedViewPatch
  : null;
const shouldApplyEmbeddedSidebarHydration = Boolean(
  shouldStartImmediateHydration
  && startupHydrationTier === 'sidebar'
  && Array.isArray(embeddedStartupViewPatch?.artists_sidebar)
  && embeddedStartupViewPatch.artists_sidebar.length
);
const shouldTreatStartupPreviewAsVisibleReady = Boolean(
  bootstrap.startupPreview?.renderedGalleryMarkup
  || (
    shouldApplyEmbeddedSidebarHydration
    && startupHydrationFollowupEndpoint
  )
);
if (shouldStartImmediateHydration) {
  startupMetrics.beginInitialRefresh();
}
if (shouldApplyEmbeddedSidebarHydration) {
  applyViewPayload({
    ...state.view,
    ...embeddedStartupViewPatch,
  }, { trackSidebarReveal: false });
}
embeddedStartupViewPatch = null;
if (startupHydration && typeof startupHydration === 'object') {
  startupHydration.embeddedViewPatch = null;
}
if (bootstrap.startupPayloadTiers?.hydration && typeof bootstrap.startupPayloadTiers.hydration === 'object') {
  bootstrap.startupPayloadTiers.hydration.embeddedViewPatch = null;
}
if (shouldTreatStartupPreviewAsVisibleReady) {
  const startupPreviewGroups = (
    Array.isArray(state.view?.primary_artist_groups) && state.view.primary_artist_groups.length
  ) || (
    Array.isArray(state.view?.family_artist_groups) && state.view.family_artist_groups.length
  )
    ? [
      ...(Array.isArray(state.view.primary_artist_groups) ? state.view.primary_artist_groups : []),
      ...(Array.isArray(state.view.family_artist_groups) ? state.view.family_artist_groups : []),
    ]
    : (Array.isArray(state.view?.artist_groups) ? state.view.artist_groups : []);
  rebuildAlbumIndex(startupPreviewGroups);
  renderView(
    bootstrap.startupPreview?.renderedGalleryMarkup
      && !bootstrap.partialView
      && !startupHydrationRequired
      && !state.view?.initial_view_partial
      ? { preserveMountedGalleryChildren: true }
      : { preserveMountedGallery: true },
  );
} else {
  renderView();
}
if (typeof initGalleryMain === 'function') initGalleryMain();
if (hasPagedRootInitialView) holdRootGalleryContinuationUntilIdle();
if (typeof initMobileNavigation === 'function') initMobileNavigation();
if (typeof syncMobileHome === 'function') syncMobileHome();
startupMetrics.markInitialRender(state.view);
// The Custom Collections tree's catalog loads once the gallery has painted, so opening that tree draws it at once.
if (typeof prefetchCustomCollectionCatalogWhenIdle === 'function') prefetchCustomCollectionCatalogWhenIdle();
const hasAuthoritativeServerRenderedInitialView = Boolean(
  hasPagedRootInitialView || (
    !bootstrap.partialView
    && !startupHydrationRequired
    && !state.view?.initial_view_partial
  )
);
if (
  !shouldStartImmediateHydration
  && hasAuthoritativeServerRenderedInitialView
  && typeof startupMetrics?.completeInitialRefresh === 'function'
) {
  const completeServerRenderedInitialRefresh = () => {
    startupMetrics.completeInitialRefresh(state.view);
  };
  if (typeof scheduleBrowserAnimationFrame === 'function') {
    scheduleBrowserAnimationFrame(() => {
      scheduleBrowserAnimationFrame(completeServerRenderedInitialRefresh);
    });
  } else if (typeof window.requestAnimationFrame === 'function') {
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(completeServerRenderedInitialRefresh);
    });
  } else {
    completeServerRenderedInitialRefresh();
  }
}
if (
  shouldTreatStartupPreviewAsVisibleReady
  && typeof startupMetrics?.completeVisibleInitialRefresh === 'function'
) {
  startupMetrics.completeVisibleInitialRefresh(state.view, {
    hydrationTier: startupHydrationTier,
    source: 'startup_preview',
  });
}
updateStatusIndicator({
  allowed_actions: window.__ALBUM_HAVEN_PLAYBACK_ALLOWED_ACTIONS__ || {},
  scan_in_progress: Boolean(bootstrap.scanInProgress),
  scan_phase: String(bootstrap.scanPhase || 'idle'),
  scan_mode: String(bootstrap.scanMode || 'idle'),
  scan_processed: 0,
  scan_total: 0,
  relations_in_progress: Boolean(bootstrap.relationsInProgress),
  relations_processed: 0,
  relations_total: 0,
  relations_phase: 'Building family artists',
  relations_source: 'local',
  covers_in_progress: Boolean(bootstrap.coversInProgress),
  covers_cancelable: Boolean(bootstrap.coversCancelable),
  covers_processed: 0,
  covers_completed: 0,
  covers_total: 0,
  covers_downloaded: 0,
  last_scan_display: bootstrap.lastScanDisplay || '',
  // The first status poll compares against the revision this page was rendered at.
  ...(Number.isSafeInteger(bootstrap.inventoryMutationRevision)
    ? { inventory_mutation_revision: bootstrap.inventoryMutationRevision }
    : {}),
  ...(Number.isSafeInteger(bootstrap.galleryProcessRevision)
    ? { gallery_process_revision: bootstrap.galleryProcessRevision }
    : {}),
});
state.wasPollingBusy = Boolean(bootstrap.scanInProgress || bootstrap.relationsInProgress);
if (typeof startLibraryLiveEvents === 'function') startLibraryLiveEvents(bootstrap.liveEventsHead);
state.wasCoverPollingBusy = Boolean(bootstrap.coversInProgress);
const shouldAwaitInitialDataRefresh = Boolean(
  shouldStartImmediateHydration
  && (
    isEffectivelyEmptyView(state.view)
    || Boolean(bootstrap.partialView)
    || startupHydrationRequired
  )
);
state.awaitingInitialDataRefresh = shouldAwaitInitialDataRefresh;
if (bootstrap.refreshed) {
  showToast('Library scan started.', 'success', 2200);
}
renderLibraryLoader({
  scan_in_progress: Boolean(bootstrap.scanInProgress),
  scan_phase: String(bootstrap.scanPhase || 'idle'),
  relations_in_progress: Boolean(bootstrap.relationsInProgress),
  relations_phase: 'Building artist families',
  relations_source: 'local',
  covers_in_progress: Boolean(bootstrap.coversInProgress),
});
scheduleBrowserTimeout(pollStatus, 500);
if (shouldStartImmediateHydration) {
  const resolvedStartupHydrationFollowupEndpoint = (
    !startupHydrationFollowupEndpoint && startupHydrationTier !== 'sidebar'
  ) ? '' : resolveInitialHydrationEndpoint({
    followupEndpoint: startupHydrationFollowupEndpoint,
  }, {
    ...galleryDisplayPreferenceResolutionOptions,
    preferFollowupEndpoint: true,
  });
  const immediateHydrationEndpoint = resolveInitialHydrationEndpoint(
    { endpoint: startupHydrationEndpoint },
    galleryDisplayPreferenceResolutionOptions,
  );
  if (immediateHydrationEndpoint) {
    const hydrationOriginQuery = String(state.view?.query || '').trim();
    const hydrationOriginArtist = String(state.view?.selected_artist || '').trim();
    const hydrationOriginRevision = typeof readViewStateRevision === 'function'
      ? readViewStateRevision()
      : null;
    const shouldDelayRootStartupHydration = Boolean(
      shouldTreatStartupPreviewAsVisibleReady
      && !hydrationOriginQuery
      && !hydrationOriginArtist
    );
    // The start-up tree hydration that does not apply (the user's navigation took the view first, or the gallery
    // was still being prepared) leaves the first-start preview's few artists in the sidebar: the root tree's first
    // window is read at once (loadDeferredRootArtistTree waits out a gallery still being prepared), and a failed
    // read is retried by the status poll, as a paged root page's is.
    const deferRootTreeUnlessApplied = (applied) => {
      if (startupHydrationTier !== 'sidebar' || applied === true) return;
      state.ui.rootArtistTreeDeferred = true;
      if (typeof loadDeferredRootArtistTree !== 'function') return;
      void loadDeferredRootArtistTree().catch((error) => {
        console.error('[AlbumHaven][Gallery] Failed to load the artist tree.', error);
      });
    };
    const runHydration = () => {
      if (
        (
          shouldDelayRootStartupHydration
          && state.awaitingInitialDataRefresh !== true
        )
        || String(state.view?.query || '').trim() !== hydrationOriginQuery
        || String(state.view?.selected_artist || '').trim() !== hydrationOriginArtist
        || (
          hydrationOriginRevision !== null
          && typeof readViewStateRevision === 'function'
          && readViewStateRevision() !== hydrationOriginRevision
        )
      ) {
        state.awaitingInitialDataRefresh = false;
        deferRootTreeUnlessApplied(false);
        return;
      }
      void Promise.resolve(fetchAndRender(immediateHydrationEndpoint, false, {
        startupRefresh: true,
        preserveScroll: true,
        startupHydrationTier,
        startupHydrationFollowupEndpoint: resolvedStartupHydrationFollowupEndpoint,
      })).then(deferRootTreeUnlessApplied, (error) => {
        deferRootTreeUnlessApplied(false);
        throw error;
      });
    };
    const scheduleHydration = () => {
      if (
        shouldDelayRootStartupHydration
        && typeof scheduleBrowserTimeout === 'function'
      ) {
        scheduleBrowserTimeout(runHydration, STARTUP_PREVIEW_HYDRATION_DELAY_MS);
        return;
      }
      runHydration();
    };
    if (
      shouldDelayRootStartupHydration
      && typeof scheduleBrowserAnimationFrame === 'function'
    ) {
      scheduleBrowserAnimationFrame(() => {
        scheduleBrowserAnimationFrame(scheduleHydration);
      });
    } else {
      scheduleHydration();
    }
  }
}

// A page shown from the Android app's copy brings its view up to date in place once the server
// answers, keeping its scroll position and open album (app-copy.js). It first reads the account's
// saved preferences again: the kept page holds those of when it was kept, so its Sources could show
// New Arrivals alone after all three were chosen (owner, 2026-12-15). New Sources replace a request
// still in flight for the kept ones, which would otherwise keep the refresh from running.
window.AlbumHavenAppCopy?.onServerAnswer(async () => {
  const sourcesChanged = Boolean(await window.AlbumHavenDevicePreferences?.refresh?.() && applySavedGallerySources());
  void refreshCurrentViewAfterBackgroundCompletion({ preserveScroll: true, replaceInFlight: sourcesChanged });
});
// A view whose page was never kept may still have its data on the device (an artist opened
// online, app-copy-worker.js): asked for once, it replaces the Offline message when the worker
// answers from what it kept, and the message stays when nothing was kept.
if (viewNeverKept) {
  void fetchAndRender(`${window.location.pathname}${window.location.search}`, false).catch(() => {});
}

document.addEventListener('contextmenu', (event) => {
  const sidebarSeries = event.target.closest('[data-sidebar-series]');
  if (sidebarSeries && typeof canReviewMusicBrainzCorrections === 'function' && canReviewMusicBrainzCorrections()
      && showSeriesTreeContextMenu(event.clientX, event.clientY, sidebarSeries.getAttribute('data-sidebar-series') || '')) {
    event.preventDefault();
    return;
  }
  if (event.target.closest('#non-album-modal [data-track-row-path]') && showLooseTracksContextMenu(event)) {
    event.preventDefault();
    return;
  }
  const sidebarArtist = event.target.closest('[data-sidebar-artist]');
  if (sidebarArtist) {
    event.preventDefault();
    clearArtistTreeLongPressGesture();
    showArtistTreeContextMenu(
      event.clientX,
      event.clientY,
      sidebarArtist.getAttribute('data-sidebar-artist') || '',
    );
    return;
  }
  const artboxShell = event.target.closest('#track-modal-cover .track-modal-cover-shell');
  if (artboxShell && showAlbumArtboxContextMenu(event.clientX, event.clientY, Number(artboxShell.dataset.artboxSlot || 0))) {
    event.preventDefault();
    return;
  }
  const versionTab = event.target.closest('[data-version-context-key]');
  if (versionTab) {
    event.preventDefault();
    showVersionContextMenu(versionTab.getAttribute('data-version-context-key') || '', event.clientX, event.clientY);
    return;
  }

  const indicator = event.target.closest('#scan-indicator');
  if (!indicator) return;
  event.preventDefault();
  showStatusContextMenu(indicator);
});

document.addEventListener('click', (event) => {
  if (!event.target.closest('#artist-tree-context-menu') && typeof hideArtistTreeContextMenu === 'function') {
    hideArtistTreeContextMenu();
  }
  hideLooseTracksContextMenu();
  if (!event.target.closest('#status-context-menu')) {
    hideStatusContextMenu();
  }
});

document.addEventListener('keydown', (event) => {
  const statusAnchor = event.target.closest?.('#scan-indicator');
  if (statusAnchor && (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) {
    event.preventDefault();
    showStatusContextMenu(statusAnchor);
    return;
  }
  if (typeof handleArtistsDrawerKeydown === 'function') {
    handleArtistsDrawerKeydown(event);
  }
  if (event.key === 'Escape') {
    hideVersionContextMenu();
    hideStatusContextMenu(true);
    hideLooseTracksContextMenu();
  }
});

window.addEventListener('blur', hideStatusContextMenu);
window.addEventListener('blur', hideVersionContextMenu);
window.addEventListener('blur', hideLooseTracksContextMenu);
window.addEventListener('resize', () => {
  hideStatusContextMenu();
  hideVersionContextMenu();
  hideLooseTracksContextMenu();
});
window.addEventListener('scroll', () => {
  hideStatusContextMenu();
  hideVersionContextMenu();
  hideLooseTracksContextMenu();
}, true);


document.addEventListener('contextmenu', (event) => {
  const albumCard = event.target.closest('.album-card');
  if (!albumCard) return;
  event.preventDefault();
  clearAlbumCardLongPressGesture();
  const trigger = albumCard.querySelector('[data-album-key]');
  const album = trigger ? resolveGalleryCardAlbum(trigger.getAttribute('data-album-key') || '') : null;
  showAlbumCardContextMenu(event.clientX, event.clientY, album, albumCard);
}, true);

document.addEventListener('click', (event) => {
  const insideAlbumMenu = event.target.closest('#album-card-context-menu');
  if (!insideAlbumMenu) {
    hideAlbumCardContextMenu();
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    hideAlbumCardContextMenu();
  }
});

window.addEventListener('blur', () => {
  hideAlbumCardContextMenu();
});

function reconcileLoopEditSessionExpiry(event) {
  if (event?.target?.closest?.('[data-loop-range-handle]')) return;
  if (typeof loopEditSessionExpiryController !== 'undefined') {
    loopEditSessionExpiryController.reconcile();
  }
}

// Coming back to the window never swallows input: the first click or key after
// focus returns acts like any other (owner 2026-12-09).
window.addEventListener('focus', () => {
  reconcileLoopEditSessionExpiry();
});
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    // Inside the APK: the events Android sent while the page was away are not replayed.
    if (typeof resyncAndroidNativePlayback === 'function') resyncAndroidNativePlayback();
    if (typeof reconcileBrowserPlaybackOnForeground === 'function') {
      void Promise.resolve(reconcileBrowserPlaybackOnForeground()).catch((error) => {
        console.warn('[AlbumHaven][Playback] Foreground recovery failed.', error);
      });
    }
    reconcileLoopEditSessionExpiry();
    return;
  }
  if (document.visibilityState !== 'hidden') return;
  persistPlayerState(true, { preservePlayingState: true });
});
document.addEventListener('pointerdown', reconcileLoopEditSessionExpiry, true);
document.addEventListener('keydown', reconcileLoopEditSessionExpiry, true);
let unloadStreamingCleanupPromise = null;
function cleanupStreamingPlaybackForUnload() {
  idlePlaybackPreparationCancelled = true;
  if (unloadStreamingCleanupPromise) return unloadStreamingCleanupPromise;
  if (typeof stopStreamingPlayback !== 'function') {
    unloadStreamingCleanupPromise = Promise.resolve();
    return unloadStreamingCleanupPromise;
  }
  try {
    unloadStreamingCleanupPromise = Promise.resolve(stopStreamingPlayback('unload')).catch((error) => {
      console.warn('[AlbumHaven][Playback] Failed to stop streaming during unload.', error);
    });
  } catch (error) {
    console.warn('[AlbumHaven][Playback] Failed to stop streaming during unload.', error);
    unloadStreamingCleanupPromise = Promise.resolve();
  }
  return unloadStreamingCleanupPromise;
}
window.addEventListener('pagehide', () => {
  persistPlayerStateForUnload('pagehide');
  void cleanupStreamingPlaybackForUnload();
});
window.addEventListener('pageshow', (event) => {
  if (event?.persisted) {
    const playbackSnapshot = resetPlayerUnloadPersistence();
    unloadStreamingCleanupPromise = null;
    if (typeof restorePlaybackOwnershipFromPageCache === 'function') {
      void Promise.resolve(restorePlaybackOwnershipFromPageCache(playbackSnapshot)).then((restored) => {
        if (!restored || typeof resumePlayerPlaybackFromPageCache !== 'function') return;
        return resumePlayerPlaybackFromPageCache(playbackSnapshot);
      }).catch(() => {});
    }
  }
  if (!state.player.loopActive) return;
  setLoopActive(false);
});
window.addEventListener('resize', () => {
  hideAlbumCardContextMenu();
});
window.addEventListener('scroll', hideAlbumCardContextMenuOnScroll, true);
window.addEventListener('album-haven:artist-tree-settled', () => {
  settleAlbumCardContextMenuAfterShift();
});

if (typeof syncArtistsDrawerVisibility === 'function') {
  syncArtistsDrawerVisibility();
}
if (typeof initReturnPlace === 'function') void initReturnPlace();

const tagEditorFooter = document.getElementById('tag-editor-footer');
if (tagEditorFooter) {
  EditorPage.mountFooter(tagEditorFooter, {
    showReset: false,
    canSave: false,
    // Owner 2026-11-17: the CUE notice lives in the footer as a compact alert that expands, where alerts go.
    leadingElement: [
      document.getElementById('tag-editor-cue-alert'),
      document.getElementById('tag-editor-musicbrainz-note'),
      document.getElementById('tag-editor-auto-number-controls'),
    ],
    secondary: { label: 'Cancel', attributes: { 'data-close-tag-editor': '1' } },
    // getTagEditorElements finds Apply by id: CUE mode swaps its data-* action attribute.
    primary: { label: 'Apply', attributes: { id: 'tag-editor-apply', 'data-open-tag-edit-confirm': '1' } },
  });
}

// Standalone admin pages link back to the library-owned Settings surface.
if (new URL(window.location.href).searchParams.get("settings") === "appearance") {
  setUtilityActiveTab("appearance");
  openUtilityModal();
}
