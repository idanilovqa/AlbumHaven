const state = {
  view: appBootstrap.getInitialView(),
  busy: false,
  wasPollingBusy: false,
  wasCoverPollingBusy: false,
  toastTimer: null,
  repairAlertTimer: null,
  repairAlertHideTimer: null,
  awaitingInitialDataRefresh: false,
  status: {},
  loopCreateAllowed: window.__ALBUM_HAVEN_PLAYBACK_ALLOWED_ACTIONS__?.['library.loops.create'] === true,
  coverRefreshTokens: {},
  coverFailures: {
    localDisplayPaths: {},
  },
  relatedExpanded: false,
  lightbox: {
    zoom: 1,
    panX: 0,
    panY: 0,
    dragging: false,
    dragStartX: 0,
    dragStartY: 0,
    dragOriginX: 0,
    dragOriginY: 0,
    zoomBasisRect: null,
    zoomOriginX: 50,
    zoomOriginY: 50,
    items: [],
    currentIndex: -1,
    sourceAlbumKey: '',
    activeSources: [],
    activeSourceIndex: -1,
    activeFullSource: '',
      activeAlt: '',
    activePreloader: null,
    openingPreview: null,
      activeSourceTimeoutId: null,
      fullSizeRetryAttempted: false,
      fullSizeRetryNonce: 0,
    loadToken: 0,
  },
  ui: {
    activeViewRequestController: null,
    activeViewRequestId: 0,
    activeViewRequestUrl: '',
    activeViewRequestPush: false,
    activeViewRequestStartupRefresh: false,
    activeViewRequestBackgroundRefresh: false,
    activeViewRequestStartupHydrationTier: '',
    viewStateRevision: 0,
    pendingViewRequest: null,
    deferredUtilityViewRequest: null,
    utilityViewPreemptionSequence: 0,
    utilityViewPreemptions: [],
    pendingScanCompletionViewRefreshEligibleRequestId: 0,
    successfulStatusObservationSequence: 0,
    lastSuccessfulCanonicalFullViewApply: null,
    pendingCoverCompletionViewRefresh: false,
    pendingCoverCompletionViewRefreshRetryCount: 0,
    pendingCoverCompletionViewRefreshRetryExhausted: false,
    pendingCoverCompletionViewRefreshRetryScheduled: false,
    pendingCoverCompletionViewRefreshRetryTimerId: 0,
    pendingCoverCompletionViewRefreshRetryToken: 0,
    pendingStartupHydrationFollowup: null,
    pendingViewTransition: false,
    pendingViewTransitionRequestId: 0,
    pendingViewTransitionKeepsGalleryBar: false,
    activeViewPayloadReady: false,
    pendingSearchCommitTimer: 0,
    recentSearchQueries: [],
    recentSearchesLoaded: false,
    recentSearchPopoverOpen: false,
    recentSearchActiveIndex: -1,
    pendingSelectedArtistReconcileTimer: 0,
    pendingTrackModalLoadAlbumKey: '',
    pendingTrackModalLoadToken: 0,
    trackModalCoverLightboxGallery: true,
    pendingSidebarRevealArtist: '',
    pendingSidebarSelectedArtist: '',
    pendingSidebarAllArtistsActive: false,
    artistsDrawerOpen: false,
    artistTreeFolded: null,
    libraryNavigationMode: 'artists',
    customCollectionArtworkByName: {},
    preSearchView: null,
    preSearchViewOrigin: '',
    pageEntryBrowseContextPending: (() => {
      try {
        const pageEntryUrl = new URL(window.location.href, window.location.origin);
        return Boolean(
          String(pageEntryUrl.searchParams.get('q') || '').trim()
          || String(pageEntryUrl.searchParams.get('artist') || '').trim()
          || pageEntryUrl.searchParams.getAll('category').some((category) => String(category || '').trim())
        );
      } catch (_error) {
        return false;
      }
    })(),
    searchDraftQuery: String(appBootstrap.getInitialView()?.query || ''),
    browseScannedResultsLoading: false,
    scanCancellationPending: false,
    forceScanPageVisible: false,
    scanPageReturnContext: null,
    scanPageCoverLoadSuspensionToken: 0,
    shellLayoutPreferences: {
      contextualPaneWidthPx: 320,
      infoDrawerWidthPx: 360,
    },
  },
  gallery: {
    showNonAlbumTracks: false,
    menuOpen: false,
    combineSimilarArtistsByArtist: {},
    combineSimilarArtistsOrder: [],
    displayPreferences: {
      defaultGalleryDisplayMode: 'cards',
      defaultGalleryScalePercent: 100,
    },
    playbackPreferences: {
      albumTopsEndBehavior: 'continue',
      artistPagesEndBehavior: 'stop',
    },
    albumOpenMode: 'modal',
    sidebarArtistsOverride: null,
    sidebarShowAllArtistsOverride: null,
    reusableRootBrowseView: null,
    reusableRootBrowseViewSignature: '',
    reusableSelectedArtistBrowseViews: {},
    reusableSelectedArtistBrowseViewOrder: [],
    albumIndex: new Map(),
    focusedAlbumGlowCard: null,
    pendingAlbumGlowCard: null,
    focusGlowRaf: 0,
    focusGlowKey: '',
    focusGlowVisible: false,
    relatedFilterBaseArtist: '',
    relatedFilterBaseQuery: '',
    relatedFilterBasePrimaryFilterActive: false,
    relatedFilterBasePrimaryGroups: [],
    relatedFilterBaseFamilyGroups: [],
    relatedFilterDefaultPrimaryGroups: [],
    relatedFilterDefaultFamilyGroups: [],
    mainGalleryVisibleCategories: ['main_library', 'hoard', 'new_arrivals'],
    sourceTotalsByScope: {},
  },
  utility: {
    activeTab: 'problematic-files',
    problematicFiles: [],
    problematicLoadError: '',
    problematicIndexing: null,
    libraryWatchHealthProblems: [],
    selectedProblematicKey: '',
    pendingRepairKey: '',
    pendingRepairAction: '',
    showRepairedDisplay: true,
    repairSelections: {},
    problemExclusionSelections: {},
    problemExclusionMutations: {
      nextOperationId: 1,
      latestByRowKey: {},
      pendingByOperationId: {},
    },
    repairDragActive: false,
    repairDragChoice: 'ignore',
    repairDragClearOnClick: false,
    repairSuppressClick: false,
    deferProblematicAutoSelection: false,
    problematicSelectionCleared: false,
    separateReleaseSelections: {},
    searchQuery: '',
    selectedProblemFilters: [],
    problemDropdownOpen: false,
    focusedTrackPath: '',
    collapsedSections: {
      detected: false,
      suggested: false,
      details: false,
    },
    loaded: false,
    loading: false,
    loadPromise: null,
    completeLoadPromise: null,
    problematicFilesComplete: false,
      problematicHasMore: false,
      problematicNextCursor: '',
      problematicPageLoadPromise: null,
      problematicArtistItems: [],
      problematicArtistHasMore: true,
      problematicArtistNextCursor: '',
      problematicArtistLoadPromise: null,
      problematicServerSearchItems: [],
      problematicServerSearchRequestToken: 0,
      problematicServerSearchPendingQuery: '',
      problematicServerSearchSettledQuery: '',
      problematicServerSearchHasMore: false,
      problematicServerSearchNextCursor: '',
      problematicServerSearchLoadPromise: null,
      problematicServerSearchCache: {},
    completeProblemReasonTypes: [],
    detailLoadPromises: {},
    problematicDiagnostics: {
      summaryLoad: null,
      detailLoads: {},
      lastDetailLoad: null,
    },
    pendingOpenLoadTimer: 0,
    rules: [],
    selectedRuleKey: 'version-exceptions',
    rulesLoaded: false,
    rulesLoadFailed: false,
    rulesLoading: false,
    rulesLoadPromise: null,
      loops: [],
      loopsSearchQuery: '',
      loopOrderPending: {},
      loopViewGeneration: 0,
      loopDataGeneration: 0,
      loopMutationGeneration: 0,
      selectedLoopGroupKey: '',
      selectedLoopDetailMode: 'group',
      collapsedLoopGroups: {},
      selectedLoopId: '',
      loopSpaceOwnerId: '',
      loopRepeatEnabled: false,
      loopEditors: {},
      savedLoopEditorBusy: {},
      savedLoopEditorPointerBinding: false,
      savedLoopEditorDrag: null,
      loopDragType: '',
      loopDragId: '',
      loopDragGroupKey: '',
      loopDropType: '',
      loopDropTargetId: '',
      loopDropGroupKey: '',
      loopDropPosition: '',
      loopSuppressClick: false,
      lastLoopGroupClickKey: '',
      lastLoopGroupClickAt: 0,
      loopsLoaded: false,
      loopsLoading: false,
      loopsLoadingShown: false,
      loopsLoadBackground: false,
      loopsLoadPromise: null,
    logHistory: [],
    selectedLogHistoryId: '',
    logHistoryLoaded: false,
    logHistoryLoading: false,
    logHistoryLoadPromise: null,
    logHistoryRevision: '',
    logHistoryTargetRevision: '',
    logHistorySyncPromise: null,
    logHistoryStorageStatus: {
      persistent: true,
      storage: 'indexeddb',
      message: 'Stored in this browser.',
    },
    integrations: [],
    selectedIntegrationKey: 'lastfm',
    integrationsLoaded: false,
    integrationsLoading: false,
    integrationsLoadPromise: null,
    lastfmScrobbles: {
      summary: null,
      loading: false,
      submitting: false,
      loadPromise: null,
      requestGeneration: 0,
      followToken: 0,
    },
    integrationDrafts: {
      lastfm: {
        username: '',
        password: '',
        timezone: '',
      },
    },
    integrationDraftProvenance: {},
    librarySettings: {
      settings: null,
      draft: null,
      loaded: false,
      loading: false,
      loadPromise: null,
      saveBusy: false,
      error: '',
    },
    appearanceKey: 'backgrounds',
  },
  player: {
    selectedTrack: null,
    // What the player shows: the current song once it sounds (resolveShownPlayerTrack).
    shown: null,
    // A reloaded page's saved place for its restored song, held until that song's stream opens: the engine
    // knows the place only from then, and a Play before it starts the song there (restoreSavedPlayer).
    restoredPlace: null,
    streaming: {
      mode: 'stopped',
      generation: 0,
      context: null,
      sampleRate: 0,
      node: null,
      socket: null,
      preparePromise: null,
      stopPromise: null,
      lifecycleEpoch: 0,
      expectedSocketClose: null,
      deferredCreditFrames: { current: 0, continuity: 0 },
      roles: { current: null, continuity: null },
      limits: { currentSeconds: 12, continuitySeconds: 12 },
      snapshot: {
        currentTime: 0,
        duration: 0,
        paused: true,
        ended: false,
        src: '',
        readyState: 0,
      },
      diagnostics: {
        firstFrameAtMs: 0,
        bufferedFrames: { current: 0, continuity: 0 },
        inFlightFrames: { current: 0, continuity: 0 },
        underruns: 0,
        staleMessages: 0,
        activeRoles: [],
        boundaryCapture: null,
      },
    },
    current: null,
    // The song the server last found no file for: the player shows it as unplayable.
    unplayableTrackPath: '',
    playbackQueue: null,
    lastKnownWasPlaying: false,
    appearance: {
      seekbarMode: 'default',
      waveformFillColor: '#5b8f8e',
      waveformEdgeColor: '#c8ddd5',
    },
    waveform: {
      renderToken: 0,
      compactPeaks: null,
    },
    restoredFromStorage: false,
    lastPersistedSnapshot: '',
    coverLoadId: 0,
    loopActive: false,
    loopStart: 0,
    loopEnd: 30,
    loopReturnTime: 0,
    loopWasPlaying: false,
    timelineDragging: false,
    saveBusy: false,
    listenSession: null,
    ownership: {
      tabId: '',
      lockStatus: 'unlocked',
      blockedReason: '',
      mirroredTrack: null,
      activeClaim: null,
      requestVersion: 0,
      renewing: false,
      expiryTimer: 0,
      channel: null,
      heartbeatTimer: 0,
      initialized: false,
    },
  },
  tagEditor: {
    album: null,
    tracks: [],
    selectedPaths: [],
    anchorPath: '',
    dragSelecting: false,
    dragAnchorPath: '',
    dragBasePaths: null,
    dragMoved: false,
    dragHoverPath: '',
    values: {},
  },
  coverLookup: {
    drawerOpen: false,
    drawerScrollTop: 0,
    returnToDrawerAfterAlbumDetails: false,
    tasks: [],
    tasksHydrated: false,
    tasksLoadFailed: false,
    notificationCounts: null,
    tasksMembershipRevision: '',
    notificationReconciliationPending: false,
    notificationReconciliationRemovedCount: 0,
    notificationReconciliationMembershipChanged: false,
    tasksNextCursor: null,
    pollingTimer: 0,
    selectionTimer: 0,
    taskOpenSelectionGesture: null,
    suppressOpenTaskId: '',
    optimisticAlbumCovers: {},
    tasksSnapshot: '',
    appliedTaskUpdateSignatures: {},
    modal: {
      album: null,
      collectionName: '',
      taskId: '',
      remoteCover: null,
      coverCheck: null,
      localCovers: [],
      pastedImages: [],
      manualImageAttachments: [],
      otherArt: [],
      pendingLocalRef: '',
      pendingPastedImageId: '',
      selectedRemoteId: '',
      orderedCoverSelections: [],
      orderedSelectionMode: false,
      orderedCoversRevision: 0,
      currentCoverToken: '',
      orderedCoverMutationId: '',
      orderedCoverBaseline: '[]',
      orderedSelectionLoaded: false,
      savedCoverCardsPending: false,
      suppressOrderedSelectionClickKey: '',
      possibleMatches: [],
      candidateSnapshot: null,
      candidateGeneration: '',
      activeLocalSelectionRef: '',
      remoteSelectionOverrideGeneration: '',
      seenCandidateImprovementToken: '',
      statusText: '',
      statusTone: 'neutral',
      failureNotice: '',
      loading: false,
      pendingDeletePath: '',
      manualUrlText: '',
      manualBusy: false,
      manualPendingCount: 0,
      manualStatusText: '',
      manualStatusTone: 'neutral',
    },
  },
  modalReleases: [],
  modalReleaseIndex: 0,
  modalDuplicateSourceIndices: {},
};

const ALBUM_MENU_LOG_PREFIX = '[AlbumHaven][AlbumContextMenu]';
const PLAYER_STATE_STORAGE_KEY = 'albumhaven.playerState.v2';


function getDetectedBrowserTimeZone() {
  try {
    return String(Intl.DateTimeFormat().resolvedOptions().timeZone || '').trim();
  } catch (_error) {
    return '';
  }
}

function getSupportedBrowserTimeZones() {
  try {
    if (typeof Intl.supportedValuesOf === 'function') {
      const zones = Intl.supportedValuesOf('timeZone');
      if (Array.isArray(zones) && zones.length) {
        return zones.map((value) => String(value || '').trim()).filter(Boolean);
      }
    }
  } catch (_error) {
    // Fall back to a small durable set when the runtime does not expose the full list.
  }
  return [
    'UTC',
    'America/Los_Angeles',
    'America/Denver',
    'America/Chicago',
    'America/New_York',
    'America/Phoenix',
    'Europe/London',
    'Europe/Berlin',
    'Asia/Tokyo',
    'Australia/Sydney',
  ];
}

function getPreferredUserTimeZone() {
  const draftTimeZone = String(state?.utility?.integrationDrafts?.lastfm?.timezone || '').trim();
  if (draftTimeZone) return draftTimeZone;
  const integrations = Array.isArray(state?.utility?.integrations) ? state.utility.integrations : [];
  const lastfm = integrations.find((item) => String(item?.key || '') === 'lastfm');
  const savedTimeZone = String(lastfm?.user_timezone || '').trim();
  if (savedTimeZone) return savedTimeZone;
  return getDetectedBrowserTimeZone();
}

function resolveSidebarScrollContainer(sidebarList) {
  if (
    sidebarList instanceof HTMLElement
    && sidebarList.clientHeight > 0
    && sidebarList.scrollHeight > sidebarList.clientHeight + 1
  ) {
    return sidebarList;
  }
  const sidebar = sidebarList?.closest?.('.sidebar');
  return sidebar instanceof HTMLElement ? sidebar : null;
}

// A script that moves the tree stores the place it reached, as the tree's own scroll event does: the next render
// reads the stored place before the container's, and a scroll event handled just before this move (one a redraw
// queued at 0) must not stand in for where the list now is (FTC-GALLERY-NAV-052).
function scrollSidebarListTo(sidebarList, scrollContainer, scrollTop) {
  scrollContainer.scrollTop = scrollTop;
  sidebarList.albumHavenSidebarVirtualScrollTop = scrollContainer.scrollTop;
}

function ensureSidebarVirtualScrollListeners(sidebarList) {
  if (!(sidebarList instanceof HTMLElement)) return;
  const sidebar = sidebarList.closest?.('.sidebar');
  for (const scrollContainer of [sidebarList, sidebar]) {
    if (
      !(scrollContainer instanceof HTMLElement)
      || typeof scrollContainer.addEventListener !== 'function'
      || scrollContainer.albumHavenSidebarVirtualScrollBound
    ) continue;
    scrollContainer.addEventListener('scroll', () => {
      sidebarList.albumHavenSidebarVirtualScrollTop = scrollContainer.scrollTop;
      const previousWindow = sidebarList.albumHavenSidebarVirtualWindow;
      const nextWindow = resolveSidebarVirtualWindow(
        sidebarList.albumHavenSidebarArtistList || sidebarList.albumHavenSidebarArtistsSource || [],
        {
          scrollTop: scrollContainer.scrollTop,
          viewportHeight: scrollContainer.clientHeight,
          previousWindow,
        },
      );
      if (
        previousWindow
        && nextWindow.start === previousWindow.start
        && nextWindow.end === previousWindow.end
      ) return;
      if (sidebarList.albumHavenSidebarVirtualRenderScheduled) return;
      sidebarList.albumHavenSidebarVirtualRenderScheduled = true;
      scheduleBrowserAnimationFrame(() => {
        sidebarList.albumHavenSidebarVirtualRenderScheduled = false;
        renderSidebar();
      });
    }, { passive: true });
    scrollContainer.albumHavenSidebarVirtualScrollBound = true;
  }
}

function captureSidebarFocus(sidebarList) {
  const activeLink = document.activeElement?.closest?.('.artist-link');
  if (!activeLink || !sidebarList?.contains?.(activeLink)) return null;
  if (activeLink.getAttribute?.('data-sidebar-all-artists') === '1') {
    return { allArtists: true, artist: '' };
  }
  const artist = String(activeLink.getAttribute?.('data-sidebar-artist') || '');
  return artist ? { allArtists: false, artist } : null;
}

function restoreSidebarFocus(sidebarList, focusIdentity) {
  if (!focusIdentity) return;
  const link = focusIdentity.allArtists
    ? sidebarList.querySelector?.('[data-sidebar-all-artists="1"]')
    : Array.from(sidebarList.querySelectorAll?.('[data-sidebar-artist]') || [])
      .find(item => item.getAttribute?.('data-sidebar-artist') === focusIdentity.artist);
  link?.focus?.({ preventScroll: true });
}


let searchPendingRailFallback = null;
// NEW-005: a running search hides the stale tree until its results render.
function setRailTreesPending(rail, pending) {
  rail?.querySelectorAll?.('.navigation-tree').forEach((tree) => window.NavigationTree?.setPending?.(tree, pending));
}
function releaseSearchPendingRail() {
  if (searchPendingRailFallback !== null) clearTimeout(searchPendingRailFallback);
  searchPendingRailFallback = null;
  const rail = document.getElementById('shell-navigation-rail');
  rail?.removeAttribute?.('data-search-pending');
  rail?.setAttribute?.('aria-busy', 'false');
  setRailTreesPending(rail, false);
}
function holdSearchPendingRail(searching) {
  const rail = document.getElementById('shell-navigation-rail');
  if (searching) {
    if (searchPendingRailFallback !== null) clearTimeout(searchPendingRailFallback);
    searchPendingRailFallback = null;
    rail?.setAttribute?.('data-search-pending', '');
    rail?.setAttribute?.('aria-busy', 'true');
    setRailTreesPending(rail, true);
  } else if (rail?.hasAttribute?.('data-search-pending') && searchPendingRailFallback === null) {
    // renderSidebar releases it with the new tree; a search whose tree needs no re-render releases it shortly.
    searchPendingRailFallback = setTimeout(releaseSearchPendingRail, 1000);
  }
}

// The Series mode's tree (the tree switches, the gallery stays).
function renderSeriesSidebar(el, view) {
  const html = buildSeriesSidebarHtml(view);
  if (el.dataset.sidebarStructureSignature !== html) {
    el.innerHTML = html;
    // The artist tree rebuilds from scratch when it returns.
    el.dataset.sidebarStructureSignature = html;
    el.albumHavenSidebarVirtualWindow = null;
  }
}

function renderSidebar() {
  const el = document.getElementById('sidebar-list');
  const v = state.view;
  if (!el) return;
  // The tree follows the main panel (owner 2026-11-18); a switch redraws the tree itself.
  if (typeof syncLibraryNavigationToMainPanel === 'function' && syncLibraryNavigationToMainPanel()) return;
  // The Custom Collections tree follows the current search (owner 2026-11-17).
  if (typeof syncCustomCollectionSearchIndicator === 'function') void syncCustomCollectionSearchIndicator();
  // The gallery's artist or search names the tab while no page is open (owner 2026-11-17).
  if (typeof syncAlbumHavenDocumentTitle === 'function') syncAlbumHavenDocumentTitle();
  if (state.ui.libraryNavigationMode === 'custom-collections') {
    if (typeof customCollectionCatalogUrl === 'function' && typeof setLibraryNavigationMode === 'function'
        && el.dataset.customCollectionsSearch !== customCollectionCatalogUrl().search) {
      void setLibraryNavigationMode('custom-collections');
    }
    return;
  }
  if (Object.hasOwn(SAVED_LIST_KINDS, state.ui.libraryNavigationMode)) {
    renderSavedListNavigation(state.ui.libraryNavigationMode);
    if (!state.ui?.pendingGallerySearch) releaseSearchPendingRail();
    return;
  }
  if (state.ui.libraryNavigationMode === 'series') {
    renderSeriesSidebar(el, v);
    if (!state.ui?.pendingGallerySearch) releaseSearchPendingRail();
    return;
  }
  const sidebarOverride = Array.isArray(state.gallery.sidebarArtistsOverride) ? state.gallery.sidebarArtistsOverride : null;
  const sidebarShowAllArtistsOverride = Object.prototype.hasOwnProperty.call(state.gallery, 'sidebarShowAllArtistsOverride')
    ? state.gallery.sidebarShowAllArtistsOverride
    : null;
  // While the library's tree waits for its first publication (awaitFirstArtistTreePublication), the rows the
  // page already has stay clickable, the start-up preview's or a selected page's own artist (FTC-GALLERY-STARTUP-008P,
  // FTC-GALLERY-PUBLICATION-001), and placeholder rows stand under them for the rest until the published tree
  // replaces them (owner, question 36). A search tree lists its own matches.
  const treeBuilding = Boolean(state.ui.rootArtistTreeBuilding) && !String(v?.query || '').trim();
  const sidebarArtists = resolveSidebarArtists(v, sidebarOverride);
  const artistList = resolveSidebarArtistList(v, sidebarArtists);
  const pendingSidebarSelectedArtist = String(state.ui.pendingSidebarSelectedArtist || '').trim();
  const usePendingSidebarSelection = (
    pendingSidebarSelectedArtist
    || Boolean(state.ui.pendingSidebarAllArtistsActive)
  );
  // A scan page, library-wide Loose Tracks, a collection page or an Album Top is the page: no Artists tree row is the current
  // selection. Derived from the page, never stored (audit 2026-11-18).
  const selectionSuppressed = Boolean(
    state.ui.scanPageReturnContext
    || state.ui.looseTracksNavigationActive
    || (typeof libraryLooseTracksPageOpen === 'function' && libraryLooseTracksPageOpen())
    || (!usePendingSidebarSelection && typeof resolveViewAlbumTop === 'function' && resolveViewAlbumTop(v)),
  );
  const effectiveView = selectionSuppressed
    ? {
      ...v,
      selected_artist: '',
      all_artists_active: false,
    }
    : usePendingSidebarSelection
    ? {
      ...v,
      selected_artist: pendingSidebarSelectedArtist,
      // The pending tap leaves any series gallery, so the tree marks what was tapped at once.
      selected_series: '',
      all_artists_active: Boolean(state.ui.pendingSidebarAllArtistsActive),
    }
    : v;
  const effectiveAllArtistsActive = !selectionSuppressed && isAllArtistsViewShown(effectiveView);
  const scrollContainer = resolveSidebarScrollContainer(el);
  if (!el.albumHavenSidebarVirtualWindow && !effectiveAllArtistsActive) {
    // Keep the initial selection pending when startup has only a sidebar subset.
    state.ui.pendingSidebarRevealArtist = String(effectiveView.selected_artist || '').trim();
  }
  const virtualWindow = resolveSidebarVirtualWindow(artistList, {
    scrollTop: el.albumHavenSidebarVirtualScrollTop ?? scrollContainer?.scrollTop ?? 0,
    viewportHeight: scrollContainer?.clientHeight ?? 0,
    selectedArtist: effectiveView.selected_artist,
    previousWindow: el.albumHavenSidebarVirtualWindow,
    forceSelected: Boolean(state.ui.pendingSidebarRevealArtist)
      || !el.albumHavenSidebarVirtualWindow,
  });
  const sidebarRenderOptions = {
    view: effectiveView,
    usingSidebarOverride: Boolean(sidebarOverride && sidebarOverride.length),
    showAllArtistsOverride: sidebarOverride ? sidebarShowAllArtistsOverride : null,
    selectedArtistOverride: selectionSuppressed ? '' : effectiveView.selected_artist,
    allArtistsActiveOverride: effectiveAllArtistsActive,
    virtualWindow,
    treeBuilding,
    // A rebuild held under a pressed row is drawn by this render once the press ends.
    redraw: renderSidebar,
  };
  el.dataset.sidebarVirtualized = virtualWindow.virtualized ? 'true' : 'false';
  const structureSignature = buildSidebarStructureSignature(artistList, sidebarRenderOptions);
  if (el.dataset.sidebarStructureSignature === structureSignature) {
    applySidebarSelectionMarkup(el, sidebarRenderOptions);
  } else {
    const focusIdentity = captureSidebarFocus(el);
    // Rows under a press stay as drawn, with everything recorded about them; this render runs again when the
    // press ends.
    if (renderSidebarListMarkup(el, v, artistList, sidebarRenderOptions) === false) return;
    el.dataset.sidebarStructureSignature = structureSignature;
    restoreSidebarFocus(el, focusIdentity);
  }
  el.albumHavenSidebarArtistsSource = sidebarArtists;
  el.albumHavenSidebarArtistList = artistList;
  // Rows the window does not hold yet are read by rank; their spacers keep the scroll in place meanwhile. A
  // selection to reveal outside the window reads the window around it. A tree short enough to render whole
  // (its range is every rank) still reads the rows past the page's first window once.
  const revealArtist = String(state.ui.pendingSidebarRevealArtist || '').trim();
  if (typeof loadSidebarArtistWindow === 'function' && artistList.windowed) {
    if (revealArtist && artistList.findIndex(item => item?.artist === revealArtist) < 0) {
      loadSidebarArtistWindow(0, 0, { artist: revealArtist }).catch(() => {});
    } else if (!artistList.holds(virtualWindow.start, virtualWindow.end)) {
      loadSidebarArtistWindow(virtualWindow.start, virtualWindow.end).catch(() => {});
    }
  }
  el.albumHavenSidebarVirtualWindow = virtualWindow;
  el.albumHavenSidebarShowAllArtists = sidebarRenderOptions.showAllArtistsOverride !== null
    ? Boolean(sidebarRenderOptions.showAllArtistsOverride)
    : v.show_all_artists_sidebar_link !== false;
  el.albumHavenActiveSidebarLink = el.querySelector('.artist-link.active');
  ensureSidebarVirtualScrollListeners(el);
  if (!state.ui?.pendingGallerySearch) releaseSearchPendingRail();
  scheduleBrowserAnimationFrame(() => {
    const activeLink = el.querySelector('.artist-link.active');
    if (activeLink instanceof HTMLElement) {
      // Resolve after the new rows exist: a short search tree is not scrollable, so the container picked
      // before the render (the outer sidebar) is the wrong one once the full tree replaces it.
      const scrollContainer = resolveSidebarScrollContainer(el);
      if (!(scrollContainer instanceof HTMLElement)) return;
      const activeRect = activeLink.getBoundingClientRect();
      // Folded trees have zero-size rows; keep the reveal for their visible layout.
      if (el.hidden || !(activeRect.width > 0) || !(activeRect.height > 0)) return;
      // A closed phone drawer still lays out its rows off-screen, and later renders can reset that
      // scroll. Keep the reveal for openArtistsDrawer (MOBILE-EMPTY-SEARCH, FTC-MOBILE-HOME-006).
      if (typeof isArtistsDrawerMobileViewport === 'function' && isArtistsDrawerMobileViewport()
        && !state.ui.artistsDrawerOpen) return;
      const pendingRevealArtist = String(state.ui.pendingSidebarRevealArtist || '');
      if (pendingRevealArtist && pendingRevealArtist === String(state.view.selected_artist || '')) {
        const containerRect = scrollContainer.getBoundingClientRect();
        const player = document.querySelector('.global-player');
        const playerRect = player instanceof HTMLElement ? player.getBoundingClientRect() : null;
        const safeTop = containerRect.top + 8;
        const safeBottom = Math.min(
          containerRect.bottom - 8,
          playerRect ? playerRect.top - 8 : containerRect.bottom - 8,
        );
        const visibleHeight = Math.max(
          activeRect.height,
          safeBottom - safeTop,
        );
        const desiredActiveTop = safeTop
          + Math.max(0, (visibleHeight - activeRect.height) / 2);
        const centeredTop = scrollContainer.scrollTop
          + (activeRect.top - desiredActiveTop);
        const maxScrollTop = Math.max(0, scrollContainer.scrollHeight - scrollContainer.clientHeight);
        scrollSidebarListTo(el, scrollContainer, Math.max(0, Math.min(centeredTop, maxScrollTop)));
        state.ui.pendingSidebarRevealArtist = '';
        return;
      }
      const containerRect = scrollContainer.getBoundingClientRect();
      const player = document.querySelector('.global-player');
      const playerRect = player instanceof HTMLElement ? player.getBoundingClientRect() : null;
      const bottomOverlap = playerRect ? Math.max(0, containerRect.bottom - playerRect.top) : 0;
      if (bottomOverlap <= 0) return;
      const safeBottom = containerRect.bottom - bottomOverlap - 8;
      if (activeRect.bottom <= safeBottom) return;
      const overflow = activeRect.bottom - safeBottom;
      const maxScrollTop = Math.max(0, scrollContainer.scrollHeight - scrollContainer.clientHeight);
      scrollSidebarListTo(el, scrollContainer, Math.max(0, Math.min(scrollContainer.scrollTop + overflow, maxScrollTop)));
    }
  });
}

function setDomPropertyIfChanged(element, property, value) {
  if (element && element[property] !== value) {
    element[property] = value;
  }
}

function resolveLibraryScanPhaseStates(data = {}) {
  const stages = ['discover', 'metadata', 'covers', 'relations'];
  const states = Object.fromEntries(stages.map(stage => [stage, 'future']));
  const phase = String(data.scan_phase || '').trim().toLowerCase();
  const outcome = String(data.scan_outcome || '').trim().toLowerCase();
  if (!data.scan_in_progress && !data.relations_in_progress
      && String(data.covers_run_mode || '').startsWith('manual')
      && (data.covers_in_progress || data.covers_phase === 'finished')) {
    return { discover: 'inactive', metadata: 'inactive', relations: 'inactive',
      covers: data.covers_in_progress ? 'current' : data.covers_outcome === 'completed' ? 'complete' : 'future' };
  }
  if (isRelationsOnlyRun(data)) {
    return { discover: 'inactive', metadata: 'inactive', covers: 'inactive', relations: 'current' };
  }
  let currentStage = '';
  if (data.relations_in_progress || (data.scan_in_progress && phase === 'finalizing')) currentStage = 'relations';
  else if (data.covers_in_progress) currentStage = 'covers';
  else if (data.scan_in_progress && ['discovering', 'discovery', 'enumerating', 'preparing', 'idle'].includes(phase)) currentStage = 'discover';
  else if (data.scan_in_progress) currentStage = 'metadata';

  const currentIndex = stages.indexOf(currentStage);
  if (currentIndex >= 0) {
    stages.forEach((stage, index) => { states[stage] = index < currentIndex ? 'complete' : index === currentIndex ? 'current' : 'future'; });
    return states;
  }
  if (outcome === 'completed') return Object.fromEntries(stages.map(stage => [stage, 'complete']));
  if (['cancelled', 'failed'].includes(outcome)) {
    if (Number(data.scan_total || 0) > 0 || Number(data.scan_processed || 0) > 0) states.discover = 'complete';
    if (Number(data.scan_total || 0) > 0 && Number(data.scan_processed || 0) >= Number(data.scan_total || 0)) states.metadata = 'complete';
    if (Number(data.covers_total || 0) > 0 && Number(data.covers_completed ?? data.covers_processed ?? 0) >= Number(data.covers_total || 0)) states.covers = 'complete';
    if (Number(data.relations_total || 0) > 0 && Number(data.relations_processed || 0) >= Number(data.relations_total || 0)) states.relations = 'complete';
  }
  return states;
}

let detachedGalleryBar = null;
let detachedGalleryBarParent = null;
let detachedGalleryBarNextSibling = null;

function buildLibraryStatusBarHtml() {
  return `<section class="gallery-bar page-gallery-bar gallery-bar--scan" id="library-status-gallery-bar" data-gallery-bar data-gallery-bar-instance="library-status" data-gallery-bar-layout="mobile-primary" aria-label="Library Status Page controls">
    ${buildGalleryBarContentsHtml({
      leadingHtml: ButtonComponent.renderActionButton({ icon: 'back', presentation: 'bare', ariaLabel: 'Back to previous library view', className: 'gallery-action-button library-loader-back-button page-gallery-bar__back', attributes: { id: 'library-loader-back-button', 'data-close-scan-page': '1' } }),
      titleHtml: '<span>Library State</span>',
      summary: 'Preparing status...',
      summaryId: 'library-scan-gallery-summary',
      summaryLive: 'polite',
      actionsClassName: 'library-loader-actions',
      actionsId: 'library-loader-actions',
      actionsHidden: true,
      actionsHtml: `
      <button class="button ui-button ui-button--secondary ui-button--medium library-loader-browse-button" type="button" id="library-loader-browse-button" data-browse-scanned-library="1" hidden>Browse Library</button>
      <button class="button ui-button ui-button--quiet ui-button--medium library-loader-cancel-button" type="button" id="library-loader-cancel-button" data-cancel-library-scan="1" hidden>Cancel Scan</button>`,
    })}
  </section>`;
}

function mountLibraryStatusBar() {
  const mounted = document.getElementById('library-status-gallery-bar');
  if (mounted) return mounted;
  const galleryBar = document.querySelector?.('[data-gallery-bar-instance="gallery"]');
  if (!galleryBar?.parentNode || typeof document.createElement !== 'function') return null;
  if (typeof closeGalleryMainSurface === 'function') closeGalleryMainSurface(false);
  detachedGalleryBar = galleryBar;
  detachedGalleryBarParent = galleryBar.parentNode;
  detachedGalleryBarNextSibling = galleryBar.nextSibling;
  const holder = document.createElement('div');
  holder.innerHTML = buildLibraryStatusBarHtml();
  const statusBar = holder.firstElementChild;
  detachedGalleryBarParent.insertBefore(statusBar, galleryBar);
  galleryBar.remove();
  return statusBar;
}

function unmountLibraryStatusBar() {
  document.getElementById('library-status-gallery-bar')?.remove?.();
  if (detachedGalleryBar && detachedGalleryBarParent) {
    const anchor = detachedGalleryBarNextSibling?.parentNode === detachedGalleryBarParent
      ? detachedGalleryBarNextSibling : null;
    detachedGalleryBarParent.insertBefore(detachedGalleryBar, anchor);
  }
  detachedGalleryBar = null;
  detachedGalleryBarParent = null;
  detachedGalleryBarNextSibling = null;
}

function renderLibraryLoader(data = {}, options = {}) {
  const scanPageVisible = Boolean(options.scanPageVisible || state.ui.scanPageReturnContext);
  if (scanPageVisible) mountLibraryStatusBar();
  else unmountLibraryStatusBar();
  const loader = document.getElementById('library-loader');
  const scanSummary = document.getElementById('library-scan-gallery-summary');
  const spinner = loader?.querySelector('.library-loader-spinner');
  const title = document.getElementById('library-loader-title');
  const readyCheck = document.getElementById('library-loader-ready-check');
  const status = document.getElementById('library-loader-status');
  const progress = document.getElementById('library-loader-progress');
  const actions = document.getElementById('library-loader-actions');
  const browseButton = document.getElementById('library-loader-browse-button');
  const cancelButton = document.getElementById('library-loader-cancel-button');
  const backButton = document.getElementById('library-loader-back-button');
  const phaseGuide = document.getElementById('library-loader-phase-guide');
  const scroll = document.getElementById('albums-scroll');
  if (!loader || !title || !status || !progress || !scroll || !spinner) return;

  const scanBusy = Boolean(data.scan_in_progress)
    && String(data.scan_phase || '').trim().toLowerCase() !== 'finalizing';
  const relBusy = Boolean(data.relations_in_progress);
  const coverBusy = Boolean(data.covers_in_progress);
  if (typeof syncScanLibraryWatcherHealth === 'function') syncScanLibraryWatcherHealth(data, scanPageVisible);
  const forcedScanPageVisible = Boolean(state.ui.forceScanPageVisible) && (scanBusy || relBusy || state.awaitingInitialDataRefresh);
  const hasSearch = Boolean((state.view?.query || '').trim() || (state.view?.selected_artist || '').trim());
  const pendingViewTransition = Boolean(state.ui.pendingViewTransition);
  const searching = pendingViewTransition && state.ui.pendingGallerySearch === true && !scanPageVisible;
  const isLoadingState = scanBusy || relBusy || state.awaitingInitialDataRefresh || pendingViewTransition;
  const shouldShow = shouldShowLibraryLoader(state.view, data, {
    scanPageVisible,
    forceScanPageVisible: forcedScanPageVisible,
    awaitingInitialDataRefresh: state.awaitingInitialDataRefresh,
    pendingViewTransition,
    looseSearchMatches: typeof hasNonAlbumSearchMatches === 'function' && hasNonAlbumSearchMatches({ libraryWide: true }),
  });
  const finalizingActiveScan = scanPageVisible
    && Boolean(data.scan_in_progress)
    && String(data.scan_phase || '').trim().toLowerCase() === 'finalizing';
  // The dedicated page hides, but deliberately retains, the previous gallery and
  // query. Its Browse action must not wait for that retained view to become empty.
  const retainedBrowseAvailable = scanPageVisible
    && (scanBusy || relBusy || state.awaitingInitialDataRefresh)
    && Number(state.view?.album_count || 0) > 0;
  const canBrowseScanned = shouldShow && (scanPageVisible || !hasSearch)
    && !pendingViewTransition
    && (
      finalizingActiveScan
      || retainedBrowseAvailable
      || shouldOfferBrowseScannedLibraryAction(scanPageVisible ? {} : state.view, data, state.awaitingInitialDataRefresh)
    );
  const canCancelScan = shouldShow && scanPageVisible && Boolean(data.scan_in_progress);
  setDomPropertyIfChanged(loader, 'hidden', !shouldShow);
  loader.classList?.toggle('is-scan-page', scanPageVisible);
  loader.classList?.toggle('is-searching', searching);
  // NEW-005 (owner): while a search runs, the side panel never shows the previous search's tree (leaving Loose
  // Tracks briefly showed the old selected artist). The tree shows again once it has rendered the new results.
  holdSearchPendingRail(searching);
  // Owner 2026-11-22: whichever tree is shown says "Searching" while a search runs, instead of keeping the old results.
  document.getElementById('artist-tree-expanded')?.classList?.toggle('is-search-loading', searching);
  document.getElementById('shell-main-surface')?.classList.toggle('has-library-loader', shouldShow);
  // SMALL-12: a source switch that loads its albums keeps the Gallery header, already showing the new count.
  document.querySelector?.('[data-gallery-bar-instance="gallery"]')?.toggleAttribute('data-kept-over-library-loader',
    shouldShow && pendingViewTransition && state.ui.pendingViewTransitionKeepsGalleryBar === true && !scanPageVisible);
  if (typeof syncMobileHome === 'function') syncMobileHome();
  const galleryWasHidden = scroll.hidden;
  setDomPropertyIfChanged(scroll, 'hidden', shouldShow);
  if (galleryWasHidden && !shouldShow) {
    if (scroll.clientWidth > 0 && typeof virtualGrid !== 'undefined') virtualGrid.onResize();
    // The gallery bar keeps its context while the gallery is hidden; the reveal leaves scrollTop
    // unchanged, so no scroll event resolves it for the view rendered meanwhile.
    if (typeof updateGalleryMainScrollContext === 'function') updateGalleryMainScrollContext();
  }
  setDomPropertyIfChanged(backButton, 'hidden', false);
  setDomPropertyIfChanged(phaseGuide, 'hidden', !scanPageVisible);
  setDomPropertyIfChanged(browseButton, 'hidden', !canBrowseScanned);
  // Only Browse's own load blocks it (owner, OPS-014): a background view request in flight (a live-scan
  // refresh, a next page) never greys it out, because Browse interrupts that request.
  setDomPropertyIfChanged(
    browseButton,
    'disabled',
    Boolean(canBrowseScanned && state.ui.browseScannedResultsLoading),
  );
  setDomPropertyIfChanged(browseButton, 'textContent', 'Browse Library');
  if (cancelButton) {
    setDomPropertyIfChanged(cancelButton, 'hidden', !canCancelScan);
    setDomPropertyIfChanged(
      cancelButton,
      'disabled',
      Boolean(canCancelScan && state.ui.scanCancellationPending),
    );
    setDomPropertyIfChanged(
      cancelButton,
      'textContent',
      canCancelScan && String(data.scan_mode || '') === 'manual_full_rescan'
        ? 'Cancel Full Rescan'
        : 'Cancel Scan',
    );
  }
  setDomPropertyIfChanged(
    actions,
    'hidden',
    Boolean((!browseButton || browseButton.hidden) && (!cancelButton || cancelButton.hidden)),
  );
  if (!shouldShow) return;

  // A search whose loose tracks are still being looked up is still searching: a loose-only match opens Loose Tracks.
  const looseTracksSearchPending = hasSearch && !pendingViewTransition && !scanPageVisible
    && typeof isLibraryLooseTracksSearchPending === 'function' && isLibraryLooseTracksSearchPending();
  if (hasSearch && !pendingViewTransition && !scanPageVisible && !looseTracksSearchPending) {
    spinner.hidden = true;
    title.textContent = 'Nothing found';
    status.textContent = 'No artists, albums, or tracks matched your search.';
    progress.innerHTML = '';
    if (browseButton) browseButton.hidden = true;
    if (cancelButton) cancelButton.hidden = true;
    if (actions) actions.hidden = true;
    return;
  }

  if (searching || looseTracksSearchPending) {
    spinner.hidden = false;
    title.textContent = 'Searching';
    status.textContent = '';
    progress.innerHTML = '';
    if (actions) actions.hidden = true;
    setDomPropertyIfChanged(readyCheck, 'hidden', true);
    return;
  }

  const ready = scanPageVisible && !(Boolean(data.scan_in_progress) || relBusy || coverBusy || state.awaitingInitialDataRefresh || pendingViewTransition);
  spinner.hidden = Boolean(scanPageVisible && ready);
  setDomPropertyIfChanged(readyCheck, 'hidden', !ready);
  const lines = buildLoaderStatusLines(data, {
    scanPageVisible,
    pendingViewTransition: pendingViewTransition && !scanPageVisible,
  });
  title.textContent = ready
    ? 'Your local library is ready.'
    : (scanPageVisible && (Boolean(data.scan_in_progress) || relBusy || coverBusy)
      ? (coverBusy && !data.scan_in_progress ? (data.covers_phase === 'preparing' ? 'Preparing cover search' : 'Fetching covers')
        : isRelationsOnlyRun(data) ? (data.relations_source === 'gallery' ? 'Updating the gallery' : 'Refreshing artist relations')
        : 'Scanning the library')
      : (lines[0]?.title || 'Loading library'));
  status.textContent = lines[0]?.detail || 'Preparing scan...';
  if (scanSummary) scanSummary.textContent = status.textContent;
  if (phaseGuide && scanPageVisible) {
    const phaseStates = resolveLibraryScanPhaseStates(data);
    phaseGuide.querySelectorAll?.('[data-scan-stage]').forEach((item) => {
      const stateName = phaseStates[String(item.getAttribute('data-scan-stage') || '')] || 'future';
      item.classList.toggle('is-current', stateName === 'current');
      item.classList.toggle('is-complete', stateName === 'complete');
      item.classList.toggle('is-future', stateName === 'future');
      item.classList.toggle('is-inactive', stateName === 'inactive');
      const stage = String(item.getAttribute('data-scan-stage') || '');
      let detail = '';
      if ((data.covers_in_progress || data.covers_phase === 'finished') && !data.scan_in_progress && String(data.covers_run_mode || '').startsWith('manual') && ['discover', 'metadata', 'relations'].includes(stage) && !data.relations_in_progress) {
        detail = 'Not needed for this cover-only run';
        item.classList.remove('is-complete');
      } else if (stage === 'covers' && (data.covers_in_progress || (!data.scan_in_progress && data.covers_phase === 'finished'))) {
        detail = buildCoverProgressDetail(data);
      } else if (stage !== 'relations' && isRelationsOnlyRun(data)) {
        detail = 'Not needed for this relations update';
      } else if (stage === 'relations' && data.relations_in_progress) {
        detail = relationsProgressDetail(data);
      } else if (stage === 'discover' && data.scan_in_progress && stateName === 'current') {
        detail = `${Number(data.scan_total || 0)} files found`;
      } else if (stage === 'metadata' && data.scan_in_progress && stateName === 'current') {
        detail = buildScanEstimateParts(data)
          .filter(part => !part.startsWith('elapsed '))
          .join(' · ');
      }
      const stageElapsed = scanStageElapsedDetail(data, stage);
      if (stageElapsed && !detail.includes('elapsed ')) {
        detail = [detail, stageElapsed].filter(Boolean).join(' · ');
      }
      let subprogress = item.querySelector?.('[data-stage-progress]');
      if (!subprogress && detail && typeof document.createElement === 'function') {
        subprogress = document.createElement('span');
        subprogress.setAttribute('data-stage-progress', '');
        item.appendChild(subprogress);
      }
      if (subprogress) subprogress.textContent = detail;
    });
  }
  progress.innerHTML = lines.slice(1).map((line) => `
    <div class="library-loader-progress-line">
      <span class="library-loader-progress-title">${escapeHtml(line.title)}</span>
      <span class="library-loader-progress-detail">${escapeHtml(line.detail)}</span>
    </div>
  `).join('');
  if (scanPageVisible && !data.scan_in_progress && !coverBusy && !relBusy
    && data.scan_outcome === 'failed' && String(data.last_error || '').trim()) {
    progress.innerHTML += buildOnPageAlertHtml({
      severity: 'error',
      title: 'Last scan error',
      message: data.last_error,
    });
  }
}

function renderRelated() {
  const activeFamily = typeof galleryMainSurfaceController !== 'undefined'
    ? galleryMainSurfaceController?.current?.() : null;
  const pendingArtist = String(state.ui?.pendingSidebarSelectedArtist || '').trim();
  // Optimistic navigation can expose the controls before its canonical payload returns.
  // That refresh must not dismiss a panel the user has just opened for the same view.
  const preserveFamily = activeFamily?.key === 'artist-family'
    && typeof getGalleryFamilyContextKey === 'function'
    && activeFamily.familyContextKey === getGalleryFamilyContextKey()
    && (!pendingArtist || pendingArtist === String(state.view.selected_artist || '').trim())
    && !state.ui?.pendingSidebarAllArtistsActive
    && !state.ui?.scanPageReturnContext
    && !state.ui?.forceScanPageVisible;
  if (!preserveFamily) {
    if (typeof galleryMainSurfaceController !== 'undefined'
        && galleryMainSurfaceController?.isOpen?.('artist-family')
        && typeof closeGalleryMainSurface === 'function') {
      closeGalleryMainSurface(false);
    }
    const galleryPanel = document.querySelector?.('[data-artist-family-panel]');
    const galleryToggle = document.querySelector?.('[data-gallery-bar-action="artist-family"]');
    const galleryBody = document.querySelector?.('[data-gallery-family-panel-body]');
    if (galleryPanel) {
      galleryPanel.hidden = true;
      galleryPanel.classList.remove('is-open');
      galleryPanel.setAttribute('aria-hidden', 'true');
    }
    if (galleryToggle) galleryToggle.setAttribute('aria-expanded', 'false');
    if (galleryBody) {
      galleryBody.innerHTML = '';
      delete galleryBody.dataset.galleryRenderSignature;
    }
  }
  const box = document.getElementById('related-box');
  const toggle = document.getElementById('related-toggle');
  const wrap = document.getElementById('related-list-wrap');
  const list = document.getElementById('related-list');
  if (!box || !toggle || !wrap || !list) return;
  const contextualPane = state.view?.shell_layout?.slots?.contextual_pane || {};
  if (Object.prototype.hasOwnProperty.call(contextualPane, 'is_visible')) {
    box.dataset.shellIsVisible = contextualPane.is_visible ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(contextualPane, 'active_pane')) {
    box.dataset.shellActivePane = String(contextualPane.active_pane || '');
  }
  if (Array.isArray(contextualPane.supported_panes)) {
    box.dataset.shellSupportedPanes = contextualPane.supported_panes.join(',');
  }
  const localTree = contextualPane.local_tree || {};
  if (Object.prototype.hasOwnProperty.call(localTree, 'active_submode')) {
    box.dataset.shellLocalTreeSubmode = String(localTree.active_submode || '');
  }
  box.hidden = true;
  box.style.display = 'none';
  box.classList.add('is-collapsed');
  toggle.setAttribute('aria-expanded', 'false');
  wrap.hidden = true;
  list.innerHTML = '';
}

function applyLocalRelatedArtistFilter(nextRelatedArtists, options = {}) {
  const nextView = applyLocalRelatedFilterState(nextRelatedArtists, options);
  if (!nextView) return false;
  renderView();
  pushBrowserViewState(nextView);
  return true;
}
