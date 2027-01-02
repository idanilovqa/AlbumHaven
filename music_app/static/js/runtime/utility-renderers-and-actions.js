const problematicNavigationRowContent = new WeakMap();
const problematicDuplicateReviewContent = new WeakMap();
const renderedProblematicDetails = new WeakMap();
// Under the last result while the list or its search has more pages (owner, PF-FIRST-PAGE-LATEST).
const PROBLEMATIC_LOADING_MORE_TEXT = 'Loading more results…';
const PROBLEMATIC_LOAD_FAILED_TEXT = 'Unable to load problematic albums.';

let problematicFilesVirtualList = null;

function isProblematicDetailShown(pane, key, html) {
  const shown = renderedProblematicDetails.get(pane);
  return Boolean(shown) && shown.key === key && shown.html === html && shown.node === pane.firstElementChild;
}

// Shows an entry's detail. A render that would rebuild the same detail (a later page or Artist page arriving)
// leaves it in place: replacing it restarted its cover, looked like the entry loading a second time, and took the
// table out from under a click. Another entry is always rebuilt, even when its detail reads the same, so no open
// copy carries over to it.
function showProblematicDetail(pane, key, html) {
  if (isProblematicDetailShown(pane, key, html)) return;
  pane.innerHTML = html;
  renderedProblematicDetails.set(pane, { key, html, node: pane.firstElementChild });
}

function disposeProblematicFilesVirtualList() {
  problematicFilesVirtualList?.dispose?.();
  problematicFilesVirtualList = null;
}

// Mounts the list's rows for its current scroll position in this task, so no painted frame shows the
// window of an earlier position.
function syncProblematicFilesVirtualWindow() {
  problematicFilesVirtualList?.sync?.();
}

// Settings opens again: its list may have changed, or the window its size, while it was closed. The rows of where it
// stands now are mounted before it is painted.
function placeUtilityListsOnOpening() {
  if (state.utility.activeTab === 'problematic-files') problematicFilesVirtualList?.moved?.();
  else if (state.utility.activeTab === 'edits-queue' && typeof moveEditsQueueLists === 'function') moveEditsQueueLists();
}

function renderProblematicFiles({ preserveProblematicTree = false } = {}) {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || !els.count) return;
  bindProblematicFocusUserInput(els);

  const priorListScrollTop = Number(els.list.scrollTop);
  const replaceListContents = (html) => {
    disposeProblematicFilesVirtualList();
    const retainedScrollGeometry = els.list.querySelector?.('[data-problematic-scroll-retainer]') || null;
    els.list.innerHTML = html;
    if (retainedScrollGeometry && typeof els.list.appendChild === 'function') {
      els.list.appendChild(retainedScrollGeometry);
    }
    if (Number.isFinite(priorListScrollTop) && priorListScrollTop > 0) {
      els.list.scrollTop = priorListScrollTop;
    }
  };

  const mobileIndex = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout();
  const virtualListApi = typeof window !== 'undefined'
    ? window.ProblematicFilesVirtualList
    : globalThis.ProblematicFilesVirtualList;
  const mountedRows = preserveProblematicTree && !virtualListApi?.create
    ? Array.from(els.list.querySelectorAll?.('[data-problematic-album-key]') || []) : [];
  if (typeof syncMusicBrainzCorrectionRows === 'function') syncMusicBrainzCorrectionRows();
  const albumsByKey = getProblematicItemsByKey();
  const mountedItems = mountedRows.map(row => albumsByKey.get(row.getAttribute('data-problematic-album-key')));
  const retainTree = mountedRows.length > 0 && mountedItems.every(Boolean);
  const items = retainTree ? mountedItems : getFilteredProblematicAlbums();
  const renderTree = selectedKey => {
    if (!problematicFilesVirtualList && virtualListApi?.create) {
      problematicFilesVirtualList = virtualListApi.create({
        list: els.list,
        renderRow: (album, selected) => buildProblematicAlbumListItem(album, selected),
        // A row a scroll mounts records what it shows, as a render's rows do below: otherwise the next render
        // (a re-read the index revision asks for) draws its unchanged artwork again (FTC-UTIL-PROBLEMS-007).
        onRowMounted: (row, album, selected) => {
          problematicNavigationRowContent.set(row, getProblematicAlbumNavigationOptions(album, selected));
        },
        onNearEnd: ({ scrolled = false } = {}) => {
          // A search or filter gets its albums from the server, whole: only its own pages follow, and the Artist rows,
          // which the server's search leaves to the page. Reading on through the list, 50 albums at a time after
          // every refresh, kept the page busy with rows the search never shows.
          const searching = Boolean(problematicServerQuery().key);
          if (searching) void loadNextProblematicServerSearchPage();
          // After a failed list page only a scroll to the list's end asks again: a render there (the failure's
          // own render included) would ask a failing server without end.
          if (state.utility.problematicPageLoadFailed === true && !scrolled) return;
          if (!searching) void loadNextProblematicFilesPage();
          void loadNextProblematicArtistPage();
        },
        onRangeRendered: (end, count) => {
          if (typeof loadMoreMusicBrainzCorrectionRows === 'function') loadMoreMusicBrainzCorrectionRows(end, count);
        },
      });
    }
    if (problematicFilesVirtualList) {
      // While its scroll bar is held the list stays as long as it is, so the bar does not move under the hand: a page
      // that arrives meanwhile is listed once the bar is let go.
      problematicFilesVirtualList.render(items, selectedKey, { footer: listFooter, ahead: true, pushes: false });
      // A refresh can move the track's album; keep it in view until the user scrolls.
      if (state.utility.focusedTrackPath) problematicFilesVirtualList.reveal(selectedKey);
    } else if (!retainTree) {
      replaceListContents(items.map(album => buildProblematicAlbumListItem(album, album.key === selectedKey)).join('')
        + (listFooter ? `<div class="utility-empty-state compact" data-problematic-list-footer>${listFooter}</div>` : ''));
      // Without virtualization every row is rendered: the next page follows.
      if (typeof loadMoreMusicBrainzCorrectionRows === 'function') loadMoreMusicBrainzCorrectionRows(items.length, items.length);
    }
    Array.from(els.list.querySelectorAll?.('[data-problematic-album-key]') || []).forEach(row => {
      const album = albumsByKey.get(row.getAttribute('data-problematic-album-key'));
      if (!album) return;
      const selected = album.key === selectedKey;
      const content = getProblematicAlbumNavigationOptions(album, selected);
      if (retainTree || problematicFilesVirtualList) {
        const previous = problematicNavigationRowContent.get(row);
        window.NavigationTree.updateItem(row, {
          ...content,
          artworkHtml: previous && previous.artworkSource === content.artworkSource ? undefined : content.artworkHtml,
        });
        window.NavigationTree.setItemSelected(row, selected);
      }
      problematicNavigationRowContent.set(row, content);
    });
  };
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Albums';
  els.count.textContent = String(items.length);
  if (els.search) {
    els.search.disabled = false;
    showUtilitySearchBoxForTab(els.search, 'problematic-files');
  }
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = false;
    els.problemFilterButton.hidden = false;
  }
  renderProblemFilterControls(els);
  const indexing = state.utility.problematicIndexing;
  blockProblematicListWhileIndexing(els, Boolean(indexing), mobileIndex);

  const mutation = state.utility.problematicMutation;
  if (
    mutation
    && String(mutation.albumKey || '') === String(state.utility.selectedProblematicKey || '')
  ) {
    els.detail.setAttribute?.('aria-busy', 'true');
    mountProblematicMutationOverlay(els.detail);
    if (Number.isFinite(Number(mutation.priorScrollTop))) {
      els.list.scrollTop = Number(mutation.priorScrollTop);
    }
    return;
  }
  els.detail.removeAttribute?.('aria-busy');
  els.detail.removeAttribute?.('inert');

  if (indexing) {
    // Approved 2026-11-19: the flat shared alert with its progress line; on a phone it takes the list's place.
    const total = Math.max(0, Number(indexing.total) || 0);
    const done = Math.min(Math.max(0, Number(indexing.done) || 0), total);
    const alert = buildOnPageAlertHtml({
      severity: 'info',
      role: 'status',
      flat: true,
      title: 'Indexing Problematic Files…',
      message: 'A one-time step after an update. The list opens by itself when it is ready.',
      progress: total ? {
        value: (done / total) * 100,
        label: `${done.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} albums checked`,
      } : null,
    });
    replaceListContents(mobileIndex ? alert : '');
    if (!mobileIndex) els.detail.innerHTML = alert;
    els.count.textContent = '';
    return;
  }

  if (state.utility.loading && !state.utility.loaded) {
    replaceListContents('<div class="utility-empty-state compact">Loading...</div>');
    els.detail.innerHTML = '<div class="utility-empty-state">Loading problematic albums...</div>';
    return;
  }

  const showListUnavailable = () => {
    replaceListContents(`<div class="utility-empty-state compact">${PROBLEMATIC_LOAD_FAILED_TEXT}</div>`);
    els.detail.innerHTML = buildOnPageAlertHtml({
      severity: 'error',
      title: 'Problematic Files unavailable',
      message: 'Unable to load problematic albums. Try again.',
    });
  };
  if (!items.length && state.utility.problematicLoadError) {
    showListUnavailable();
    return;
  }

  const activeSearchQuery = String(state.utility.searchQuery || '').trim();
  const serverQuery = problematicServerQuery();
  // Rows still to come after the last one shown: the search's or filter's next pages, or the list's.
  const moreToLoad = serverQuery.key
    ? state.utility.problematicServerSearchHasMore === true
    : Boolean(state.utility.problematicHasMore || state.utility.problematicArtistHasMore);
  // A later page of the list that failed (noteProblematicPageLoadFailed): rows are missing and none is loading.
  const pageLoadFailed = !serverQuery.key && state.utility.problematicPageLoadFailed === true;
  const listFooter = !moreToLoad ? '' : pageLoadFailed ? PROBLEMATIC_LOAD_FAILED_TEXT : PROBLEMATIC_LOADING_MORE_TEXT;
  if (!items.length && serverQuery.key && state.utility.problematicServerSearchSettledQuery !== serverQuery.key) {
    replaceListContents('<div class="utility-empty-state compact">Searching...</div>');
    els.detail.innerHTML = '<div class="utility-empty-state">Searching problematic albums...</div>';
    return;
  }
  // No render asks for a failed page again: a failing server would be asked on every render.
  if (!items.length && moreToLoad && pageLoadFailed) {
    showListUnavailable();
    return;
  }
  if (!items.length && moreToLoad) {
    if (serverQuery.key) void loadNextProblematicServerSearchPage();
    else {
      void loadNextProblematicFilesPage();
      void loadNextProblematicArtistPage();
    }
    replaceListContents(`<div class="utility-empty-state compact">${PROBLEMATIC_LOADING_MORE_TEXT}</div>`);
    els.detail.innerHTML = `<div class="utility-empty-state">${PROBLEMATIC_LOADING_MORE_TEXT}</div>`;
    return;
  }
  if (!items.length) {
    replaceListContents('<div class="utility-empty-state compact">Nothing found.</div>');
    els.detail.innerHTML = '<div class="utility-empty-state">Nothing found.</div>';
    return;
  }

  const mobilePage = mobileIndex ? mobilePageState.pages.at(-1) : null;
  if (mobileIndex && (mobilePage?.tab !== 'problematic-files' || !mobilePage.utilityDetail)) {
    renderTree('');
    els.detail.innerHTML = '';
    return;
  }

  const selectedProblematicMissing = !state.utility.selectedProblematicKey
    || !getProblematicListIndex(items).has(state.utility.selectedProblematicKey);
  if (selectedProblematicMissing && (activeSearchQuery || (state.utility.selectedProblemFilters || []).length)) {
    renderTree('');
    els.detail.innerHTML = '<div class="utility-empty-state">Select an entry from the list to see the details.</div>';
    return;
  }

  if (selectedProblematicMissing && state.utility.duplicateCopyRemovalPending) {
    // Owner 2026-11-16: nothing is selected while a duplicate copy is deleted; the loader holds the detail pane.
    renderTree('');
    els.detail.innerHTML = buildProblematicAlbumDetail(null);
    return;
  }

  if (
    selectedProblematicMissing
    && state.utility.selectedProblematicKey
    && state.utility.loading
  ) {
    renderTree('');
    els.detail.innerHTML = '<div class="utility-empty-state">Loading problematic albums...</div>';
    return;
  }

  if (selectedProblematicMissing) {
    const focusedTrackPath = String(state.utility.focusedTrackPath || '');
    const focusedAlbum = focusedTrackPath ? findProblematicAlbumHoldingTrack(items, focusedTrackPath) : null;
    // The selected album left the list (owner, round 12): nothing is selected and the list stays where
    // it is. Only a freshly opened list selects its first album.
    if (!focusedAlbum && (state.utility.selectedProblematicKey || state.utility.problematicSelectionCleared)) {
      clearProblematicSelection();
      renderTree('');
      els.detail.innerHTML = '<div class="utility-empty-state">Select an entry from the list to see the details.</div>';
      return;
    }
    state.utility.selectedProblematicKey = focusedAlbum?.key || items[0].key;
    state.utility.deferProblematicAutoSelection = false;
    state.utility.showRepairedDisplay = true;
  }

  const selectedAlbum = getSelectedProblematicAlbumFrom(items);
  renderTree(state.utility.selectedProblematicKey);
  if (state.utility.focusedTrackPath
      && selectedAlbum?.detail_loading_deferred
      && !selectedAlbum?.detail_loaded) {
    els.list.querySelector?.('.utility-list-item.is-active')
      ?.scrollIntoView?.({ block: 'nearest' });
  }
  // An entry that is not an album shows its own detail. Its kind is read once: every read of the album counts
  // against the list's render budget.
  const selectedEntityKind = selectedAlbum?.entity_kind;
  const entryKind = { entity_kind: selectedEntityKind };
  if (selectedEntityKind === 'artist') {
    showProblematicDetail(els.detail, selectedAlbum.key, buildMusicBrainzArtistProblemDetail(selectedAlbum));
    if (!selectedAlbum.musicbrainz_detail && !selectedAlbum.musicbrainz_detail_failed) {
      void loadMusicBrainzArtistProblemDetail(selectedAlbum);
    }
    return;
  }
  if (typeof isMusicBrainzAlbumProblem === 'function' && isMusicBrainzAlbumProblem(entryKind)) {
    showProblematicDetail(els.detail, selectedAlbum.key, buildMusicBrainzAlbumProblemDetail(selectedAlbum));
    if (selectedAlbum.musicbrainz_release_candidates) void loadMusicBrainzReleaseCandidates(selectedAlbum.musicbrainz_release_candidates);
    return;
  }
  if (typeof isMusicBrainzCorrectionProblem === 'function' && isMusicBrainzCorrectionProblem(entryKind)) {
    showProblematicDetail(els.detail, selectedAlbum.key, buildMusicBrainzCorrectionProblemDetail(selectedAlbum));
    if (!selectedAlbum.musicbrainz_correction?.corrections && !selectedAlbum.musicbrainz_correction_failed) {
      void loadMusicBrainzCorrectionDetail(selectedAlbum);
    }
    return;
  }
  if (selectedEntityKind === 'cue_sheet') {
    showProblematicDetail(els.detail, selectedAlbum.key, buildCueSheetProblemDetail(selectedAlbum));
    return;
  }
  if (selectedAlbum?.detail_load_failed) {
    // A gone entry is a failed load whose cause is known; it is read here alone, so a render of a loaded entry
    // reads no more of its album than before.
    if (selectedAlbum.detail_gone) {
      showProblematicDetail(els.detail, selectedAlbum.key, buildProblematicGoneDetail(selectedAlbum));
      return;
    }
    els.detail.innerHTML = buildOnPageAlertHtml({ severity: 'error', title: 'Album details unavailable', message: 'Unable to load the selected problematic album.' });
    return;
  }
  if (!selectedAlbum?.detail_loaded) {
    els.detail.innerHTML = '<div class="utility-empty-state">Loading selected problematic album...</div>';
    if (!selectedAlbum?.detail_loading_deferred) {
      void loadProblematicAlbumDetail(selectedAlbum?.key || '');
    }
    return;
  }
  initializeRepairSelections(selectedAlbum);
  const detailHtml = buildProblematicAlbumDetail(selectedAlbum);
  if (selectedAlbum.musicbrainz_release_candidates) void loadMusicBrainzReleaseCandidates(selectedAlbum.musicbrainz_release_candidates);
  if (!isProblematicDetailShown(els.detail, selectedAlbum.key, detailHtml)) {
    // Newer data for the same album keeps the duplicate-copy review's disclosure state and focus.
    const priorReview = problematicDuplicateReviewContent.get(els.detail);
    const priorReviewForAlbum = priorReview
      && priorReview.albumKey === selectedAlbum.key
      && priorReview.element === els.detail.querySelector?.('.duplicate-copy-review')
      ? priorReview.element : null;
    const priorDetails = Array.from(priorReviewForAlbum?.querySelectorAll?.('details') || []);
    const openReviewRefs = new Set(priorDetails
      .filter(detail => detail.open)
      .map(detail => detail.getAttribute?.('data-copy-ref'))
      .filter(Boolean));
    const openReviewIndexes = new Set(priorDetails.flatMap((detail, index) => (
      detail.open && !detail.getAttribute?.('data-copy-ref') ? [index] : []
    )));
    const activeElement = typeof document !== 'undefined' ? document.activeElement : null;
    const focusedReviewIndex = priorDetails.findIndex(detail => detail.contains?.(activeElement));
    const focusedReviewRef = priorDetails[focusedReviewIndex]?.getAttribute?.('data-copy-ref');
    // Only a duplicate-copy review is kept mounted. An album in several folders without one lists its folders
    // in the same section, which Combine redraws as the choice of the folder to keep. Such an album's details carry
    // an empty list of copies, the same list on each draw.
    const retainReview = priorReviewForAlbum && selectedAlbum.duplicate_copy_review?.length
      && priorReview.payload === selectedAlbum.duplicate_copy_review;
    const focusedReviewElement = retainReview && priorReview.element.contains(activeElement)
      ? activeElement : null;
    showProblematicDetail(els.detail, selectedAlbum.key, detailHtml);
    let reviewElement = els.detail.querySelector?.('.duplicate-copy-review');
    if (retainReview && reviewElement) {
      reviewElement.replaceWith(priorReview.element);
      reviewElement = priorReview.element;
      focusedReviewElement?.focus({ preventScroll: true });
    } else if (priorReviewForAlbum && reviewElement) {
      const nextDetails = Array.from(reviewElement.querySelectorAll?.('details') || []);
      nextDetails.forEach((detail, index) => {
        const copyRef = detail.getAttribute?.('data-copy-ref');
        detail.open = copyRef ? openReviewRefs.has(copyRef) : openReviewIndexes.has(index);
      });
      if (focusedReviewIndex >= 0) {
        const focused = focusedReviewRef
          ? nextDetails.find(detail => detail.getAttribute?.('data-copy-ref') === focusedReviewRef)
          : nextDetails[focusedReviewIndex];
        focused?.querySelector?.('summary')?.focus?.({ preventScroll: true });
      }
    }
    if (reviewElement) {
      problematicDuplicateReviewContent.set(els.detail, {
        albumKey: selectedAlbum.key,
        payload: selectedAlbum.duplicate_copy_review,
        element: reviewElement,
      });
    } else {
      problematicDuplicateReviewContent.delete(els.detail);
    }
    const coverImage = els.detail.querySelector?.('img[data-gallery-cover-src]');
    const coverUrl = coverImage?.getAttribute?.('data-gallery-cover-src');
    if (coverImage && coverUrl && typeof loadGalleryCoverPreviewImage === 'function') {
      void loadGalleryCoverPreviewImage(coverImage, coverUrl);
    }
  }
  if (state.utility.focusedTrackPath) {
    const focusedTrackPath = String(state.utility.focusedTrackPath);
    const scrollFocusedRowsIntoView = () => {
      let albumGeometryReady = false;
      const activeAlbumRow = els.list.querySelector?.('.utility-list-item.is-active');
      activeAlbumRow?.scrollIntoView?.({ block: 'nearest' });
      if (activeAlbumRow?.getBoundingClientRect && els.list.getBoundingClientRect) {
        const listRect = els.list.getBoundingClientRect();
        const activeAlbumRect = activeAlbumRow.getBoundingClientRect();
        albumGeometryReady = listRect.bottom > listRect.top
          && activeAlbumRect.bottom > activeAlbumRect.top;
        if (activeAlbumRect.bottom > listRect.bottom) {
          els.list.scrollTop += Math.ceil(activeAlbumRect.bottom - listRect.bottom);
        } else if (activeAlbumRect.top < listRect.top) {
          els.list.scrollTop -= Math.ceil(listRect.top - activeAlbumRect.top);
        }
      }
      const focusedTrackSelector = `[data-problematic-track-path="${cssEscape(focusedTrackPath)}"]`;
      const focusedTrackMatch = els.detail.querySelector?.(focusedTrackSelector);
      const focusedTrackRow = focusedTrackMatch?.closest?.('[role="row"]') || focusedTrackMatch;
      let trackGeometryReady = false;
      if (focusedTrackRow?.getBoundingClientRect && els.detail.getBoundingClientRect) {
        const detailRect = els.detail.getBoundingClientRect();
        const focusedTrackRect = focusedTrackRow.getBoundingClientRect();
        trackGeometryReady = detailRect.bottom > detailRect.top
          && focusedTrackRect.bottom > focusedTrackRect.top;
        if (focusedTrackRect.bottom > detailRect.bottom) {
          els.detail.scrollTop += Math.ceil(focusedTrackRect.bottom - detailRect.bottom);
        } else if (focusedTrackRect.top < detailRect.top) {
          els.detail.scrollTop -= Math.ceil(detailRect.top - focusedTrackRect.top);
        }
      }
      return {
        focusedTrackRendered: Boolean(focusedTrackRow),
        layoutReady: albumGeometryReady && trackGeometryReady,
      };
    };
    const initialFocusedNavigation = scrollFocusedRowsIntoView();
    const finishFocusedNavigation = (remainingAttempts) => {
      if (String(state.utility.focusedTrackPath || '') !== focusedTrackPath) return;
      const result = scrollFocusedRowsIntoView();
      if (!result.layoutReady &&
        result.focusedTrackRendered
        && remainingAttempts > 1
        && typeof scheduleBrowserAnimationFrame === 'function'
      ) {
        scheduleBrowserAnimationFrame(() => finishFocusedNavigation(remainingAttempts - 1));
      }
    };
    if (initialFocusedNavigation.focusedTrackRendered && typeof scheduleBrowserAnimationFrame === 'function') {
      scheduleBrowserAnimationFrame(() => finishFocusedNavigation(3));
    }
  }
}

const problematicFocusInputContainers = new WeakSet();

function bindProblematicFocusUserInput(els) {
  for (const container of [els.list, els.detail]) {
    if (!container?.addEventListener || problematicFocusInputContainers.has(container)) continue;
    problematicFocusInputContainers.add(container);
    const relinquish = () => {
      if (state.utility.activeTab === 'problematic-files') state.utility.focusedTrackPath = '';
    };
    container.addEventListener('wheel', event => {
      if (!event.ctrlKey && (event.deltaY || event.deltaX)) relinquish();
    }, { passive: true });
    container.addEventListener('touchmove', relinquish, { passive: true });
    container.addEventListener('pointerdown', event => {
      // Scrollbar/background input belongs to the scroller; an ordinary row
      // click must retain deferred track navigation until its own action runs.
      if (event.target === container && event.button === 0) relinquish();
    });
    container.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.altKey || event.metaKey
        || !['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) return;
      if (event.target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="slider"], [role="spinbutton"]')) return;
      if (event.key === ' ' && event.target?.closest?.('button, a[href], [role="button"], [role="checkbox"], [role="switch"]')) return;
      relinquish();
    });
  }
}

// While the index first fills (owner, 2026-11-19): on desktop the whole left panel is inert under
// the shared overlay, labelled "Under construction"; a phone only disables its filter field.
function blockProblematicListWhileIndexing(els, indexing, mobile) {
  const filterButtons = Array.from(els.search?.closest?.('.search-field')?.querySelectorAll?.('button') || []);
  for (const button of filterButtons) {
    if (indexing && mobile) {
      if (!button.disabled) button.setAttribute('data-indexing-disabled', '');
      button.disabled = true;
    } else if (button.hasAttribute?.('data-indexing-disabled')) {
      button.removeAttribute('data-indexing-disabled');
      button.disabled = false;
    }
  }
  if (indexing && mobile) {
    if (els.search) els.search.disabled = true;
    if (els.problemFilterButton) els.problemFilterButton.disabled = true;
  }
  const sidebar = els.list?.closest?.('.utility-sidebar');
  if (!sidebar) return;
  const blocked = indexing && !mobile;
  let overlay = sidebar.querySelector?.(':scope > [data-problematic-indexing-overlay]') || null;
  sidebar.classList?.toggle('is-indexing', blocked);
  if (blocked) {
    sidebar.setAttribute('inert', '');
    sidebar.setAttribute('aria-hidden', 'true');
  } else {
    sidebar.removeAttribute?.('inert');
    sidebar.removeAttribute?.('aria-hidden');
  }
  if (blocked && !overlay) {
    overlay = (sidebar.ownerDocument || document).createElement('div');
    overlay.className = 'problematic-mutation-overlay';
    overlay.setAttribute('data-problematic-indexing-overlay', '');
    overlay.textContent = 'Under construction';
    sidebar.appendChild(overlay);
  } else if (!blocked && overlay) {
    overlay.remove();
  }
}

function mountProblematicMutationOverlay(detail) {
  const overlayMarkup = `
    <div class="problematic-mutation-overlay" role="status" aria-live="polite">
      <span class="ui-spinner ui-spinner--overlay problematic-mutation-spinner" aria-hidden="true"></span>
      <span>Hold on. Your changes are being applied</span>
    </div>
  `;
  if (detail.querySelector?.('.problematic-mutation-overlay')) return;

  const ownerDocument = detail.ownerDocument
    || (typeof document !== 'undefined' ? document : null);
  if (
    ownerDocument?.createElement
    && typeof detail.appendChild === 'function'
  ) {
    const preservedContent = ownerDocument.createElement('div');
    preservedContent.className = 'problematic-mutation-content';
    preservedContent.setAttribute('data-problematic-mutation-content', '');
    preservedContent.setAttribute('inert', '');
    while (detail.firstChild) preservedContent.appendChild(detail.firstChild);

    const overlay = ownerDocument.createElement('div');
    overlay.className = 'problematic-mutation-overlay';
    overlay.setAttribute('role', 'status');
    overlay.setAttribute('aria-live', 'polite');
    const spinner = ownerDocument.createElement('span');
    spinner.className = 'ui-spinner ui-spinner--overlay problematic-mutation-spinner';
    spinner.setAttribute('aria-hidden', 'true');
    const message = ownerDocument.createElement('span');
    message.textContent = 'Hold on. Your changes are being applied';
    overlay.appendChild(spinner);
    overlay.appendChild(message);
    detail.appendChild(preservedContent);
    detail.appendChild(overlay);
    return;
  }

  detail.innerHTML = `<div class="problematic-mutation-content" data-problematic-mutation-content inert>${String(detail.innerHTML || '')}</div>`;
  if (typeof detail.insertAdjacentHTML === 'function') {
    detail.insertAdjacentHTML('beforeend', overlayMarkup);
    return;
  }
  detail.innerHTML += overlayMarkup;
}

function reconcileUtilitySectionRows(list, attribute, items, selectedKey, renderItem, trailingMarkup = '') {
  const rows = Array.from(list.querySelectorAll(`[${attribute}]`));
  const scrollTop = list.scrollTop;
  if (!rows.length) {
    list.innerHTML = items.map(item => renderItem(item, item.key === selectedKey)).join('') + trailingMarkup;
  } else {
    const byKey = new Map(rows.map(row => [row.getAttribute(attribute), row]));
    const keys = new Set(items.map(item => item.key));
    rows.forEach(row => { if (!keys.has(row.getAttribute(attribute))) row.remove(); });
    let cursor = list.firstElementChild;
    for (const item of items) {
      let row = byKey.get(item.key);
      if (!row) {
        const holder = document.createElement('div');
        holder.innerHTML = renderItem(item, item.key === selectedKey);
        row = holder.firstElementChild;
      }
      if (row !== cursor) list.insertBefore(row, cursor);
      cursor = row.nextElementSibling;
    }
  }
  list.querySelectorAll(`[${attribute}]`).forEach(row => {
    window.NavigationTree.setItemSelected(row, row.getAttribute(attribute) === selectedKey);
  });
  list.scrollTop = scrollTop;
}

function renderUtilityRules() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || !els.count) return;
  const rules = state.utility.rules || [];
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Rules';
  els.count.textContent = String(rules.length);
  if (els.search) {
    showUtilitySearchBoxForTab(els.search, 'rules');
    els.search.disabled = false;
  }
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = true;
    els.problemFilterButton.hidden = true;
  }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;

  // Until the rules are read (or their read failed), the tab says it is loading: the tab paints before its
  // read starts, and "No rules found." in that moment was a false answer (FTC-UTIL-RULES-002 took it as ready).
  if (state.utility.rulesLoading || (!rules.length && !state.utility.rulesLoaded && !state.utility.rulesLoadFailed)) {
    els.list.innerHTML = '<div class="utility-empty-state compact">Loading rules...</div>';
    els.detail.innerHTML = '<div class="utility-empty-state">Loading rules...</div>';
    return;
  }

  if (!rules.length) {
    els.list.innerHTML = '<div class="utility-empty-state compact">No rules found.</div>';
    els.detail.innerHTML = '<div class="utility-empty-state">No rules found.</div>';
    return;
  }

  if (!state.utility.selectedRuleKey || !rules.some((item) => item.key === state.utility.selectedRuleKey)) {
    state.utility.selectedRuleKey = rules[0].key || '';
  }
  const selectedRule = getSelectedUtilityRule();
  reconcileUtilitySectionRows(els.list, 'data-utility-rule-key', rules, state.utility.selectedRuleKey, buildUtilityRuleListItem);
  const rulesByKey = new Map(rules.map(rule => [rule.key, rule]));
  els.list.querySelectorAll('[data-utility-rule-key]').forEach(row => {
    const rule = rulesByKey.get(row.getAttribute('data-utility-rule-key'));
    row.classList.toggle('is-active', rule.key === state.utility.selectedRuleKey);
    for (const [selector, value] of [
      ['.utility-list-item-title', rule.title || 'Rule'],
      ['.utility-list-item-meta', rule.description || ''],
      ['.utility-list-item-issues', `${Number(rule.count || 0)} applied`],
    ]) {
      const field = row.querySelector?.(selector);
      if (field && field.textContent !== value) field.textContent = value;
    }
  });
  els.detail.innerHTML = buildUtilityRuleDetail(selectedRule);
}

function clearUtilityLoopDragState() {
  state.utility.loopDragType = '';
  state.utility.loopDragId = '';
  state.utility.loopDragGroupKey = '';
  state.utility.loopDropType = '';
  state.utility.loopDropTargetId = '';
  state.utility.loopDropGroupKey = '';
  state.utility.loopDropPosition = '';
}

// Only the dragged and drop-target loops carry drag classes, so a drag event restyles the rows
// of the loops it marks or unmarks, never the whole saved-loop list.
let utilityLoopDragMarkedIds = [];
function syncUtilityLoopDragUi() {
  const markedIds = [state.utility.loopDragId, state.utility.loopDropTargetId].filter(Boolean);
  new Set([...utilityLoopDragMarkedIds, ...markedIds]).forEach((id) => {
    const escapedId = cssEscape(id);
    document.querySelectorAll(`[data-utility-loop-entry="${escapedId}"], [data-utility-loop-id="${escapedId}"]`).forEach(node => {
      const dropping = id === state.utility.loopDropTargetId;
      node.classList.toggle('is-dragging', id === state.utility.loopDragId);
      node.classList.toggle('is-drop-before', dropping && state.utility.loopDropPosition === 'before');
      node.classList.toggle('is-drop-after', dropping && state.utility.loopDropPosition === 'after');
    });
  });
  utilityLoopDragMarkedIds = markedIds;
}

function getUtilityLoopNodeId(node) {
  return String(node?.getAttribute('data-utility-loop-entry') || node?.getAttribute('data-utility-loop-id') || '');
}

function syncUtilityLoopMoveButtons() {
  document.querySelectorAll('[data-move-utility-loop]').forEach(button => {
    const id = button.getAttribute('data-move-utility-loop');
    const loop = getUtilityLoopIndex().byId.get(id);
    const scope = loop && getUtilityLoopOrderScope(loop.song_key);
    const index = scope?.loops.findIndex(item => String(item.id) === id) ?? -1;
    const direction = button.getAttribute('data-loop-move-direction');
    const unavailable = !scope || Boolean(state.utility.loopOrderPending?.[loop.song_key])
      || (direction === 'up' ? index <= 0 : index >= scope.loops.length - 1);
    button.setAttribute('aria-disabled', String(unavailable));
    // Keep the focused control in the tab order across an optimistic boundary move.
    button.dataset.moveUnavailable = String(unavailable);
  });
}

function updateUtilityLoopDropState(type, targetId, position, groupKey = '') {
  const next = {
    loopDropType: String(type || ''),
    loopDropTargetId: String(targetId || ''),
    loopDropGroupKey: String(groupKey || ''),
    loopDropPosition: position === 'after' ? 'after' : position === 'before' ? 'before' : '',
  };
  // Dragover repeats while the pointer rests; an unchanged drop target restyles nothing.
  if (Object.entries(next).every(([key, value]) => state.utility[key] === value)) return;
  Object.assign(state.utility, next);
  syncUtilityLoopDragUi();
}

function getUtilityLoopDropPosition(button, clientY) {
  const rect = button.getBoundingClientRect();
  return clientY < rect.top + (rect.height / 2) ? 'before' : 'after';
}

function renderUtilityLoopList(els, loops) {
  const groups = groupUtilityLoops(loops);
  els.list.innerHTML = groups.map((group) => buildUtilityLoopTree(
    group,
    state.utility.selectedLoopGroupKey || getSelectedUtilityLoopGroup()?.key || '',
    state.utility.selectedLoopId || '',
  )).join('') || '<div class="utility-empty-state compact">No matching loops.</div>';
  bindUtilityLoopDragAndDrop();
  syncUtilityLoopDragUi();
}

function bindUtilityLoopDragAndDrop() {
  const clear = () => { clearUtilityLoopDragState(); syncUtilityLoopDragUi(); };
  const payload = () => ({ type: state.utility.loopDragType, id: state.utility.loopDragId, groupKey: state.utility.loopDragGroupKey });
  document.querySelectorAll('[data-loop-tree-song], [data-loop-panel-song]').forEach(container => {
    if (container.dataset.edgeDragBound === '1') return;
    container.dataset.edgeDragBound = '1';
    const edgeTarget = event => {
      if (event.target.closest('[data-utility-loop-id], [data-utility-loop-entry]')) return null;
      const nodes = Array.from(container.querySelectorAll('[data-utility-loop-id], [data-utility-loop-entry]')).filter(node => !node.hidden);
      if (!nodes.length) return null;
      const next = nodes.find(node => event.clientY <= node.getBoundingClientRect().top);
      const node = next || nodes[nodes.length - 1];
      return { target: { type: 'loop', id: getUtilityLoopNodeId(node), groupKey: container.getAttribute('data-loop-tree-song') || container.getAttribute('data-loop-panel-song') }, position: next ? 'before' : 'after' };
    };
    container.addEventListener('dragover', event => {
      const edge = edgeTarget(event);
      if (!edge) {
        if (!event.target.closest('[data-utility-loop-id], [data-utility-loop-entry]')) updateUtilityLoopDropState('', '', '');
        return;
      }
      if (!reorderUtilityLoopSong(state.utility.loops, payload(), edge.target, edge.position)) {
        updateUtilityLoopDropState('', '', '');
        return;
      }
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
      updateUtilityLoopDropState('loop', edge.target.id, edge.position, edge.target.groupKey);
    });
    container.addEventListener('drop', async event => {
      const edge = edgeTarget(event);
      if (!edge) return;
      event.preventDefault(); event.stopPropagation();
      const source = payload(); clear();
      await reorderUtilityLoops(source, edge.target, edge.position);
    });
    container.addEventListener('dragleave', event => {
      if (!event.relatedTarget || !container.contains(event.relatedTarget)) updateUtilityLoopDropState('', '', '');
    });
  });
  document.querySelectorAll('[data-utility-loop-entry], [data-utility-loop-id]').forEach(node => {
    const currentLoop = () => getUtilityLoopIndex().byId.get(getUtilityLoopNodeId(node));
    node.setAttribute('draggable', String(canReorderUtilityLoop(currentLoop())));
    if (node.dataset.dragBound === '1') return;
    node.dataset.dragBound = '1';
    const target = () => ({ type: 'loop', id: getUtilityLoopNodeId(node), groupKey: currentLoop()?.song_key });
    node.addEventListener('dragstart', event => {
      const loop = currentLoop();
      if (!canReorderUtilityLoop(loop) || state.utility.loopOrderPending?.[loop.song_key]
          || event.target?.closest?.('button, input, select, textarea, a, [data-loop-range-surface]')) {
        event.preventDefault(); clear(); return;
      }
      clearUtilityLoopDragState();
      state.utility.loopDragType = 'loop'; state.utility.loopDragId = String(loop.id);
      state.utility.loopDragGroupKey = loop.song_key;
      state.utility.loopSuppressClick = false;
      syncUtilityLoopDragUi();
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', JSON.stringify(payload()));
      }
    });
    node.addEventListener('dragover', event => {
      const position = getUtilityLoopDropPosition(node, event.clientY);
      if (!reorderUtilityLoopSong(state.utility.loops, payload(), target(), position)) {
        updateUtilityLoopDropState('', '', ''); return;
      }
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
      updateUtilityLoopDropState('loop', getUtilityLoopNodeId(node), position, currentLoop().song_key);
    });
    node.addEventListener('dragleave', event => {
      if (!event.relatedTarget || !node.contains(event.relatedTarget)) updateUtilityLoopDropState('', '', '');
    });
    node.addEventListener('drop', async event => {
      event.preventDefault(); event.stopPropagation?.();
      const source = payload(); const destination = target();
      const position = getUtilityLoopDropPosition(node, event.clientY);
      clear();
      state.utility.loopSuppressClick = true;
      try { return await reorderUtilityLoops(source, destination, position); }
      finally { setTimeout(() => { state.utility.loopSuppressClick = false; }, 0); }
    });
    node.addEventListener('dragend', clear);
  });
  document.querySelectorAll('[data-move-utility-loop]').forEach(button => {
    if (button.dataset.moveBound === '1') return;
    button.dataset.moveBound = '1';
    button.addEventListener('click', event => {
      event.preventDefault(); event.stopPropagation?.();
      if (button.getAttribute('aria-disabled') === 'true') return false;
      return moveUtilityLoop(button.getAttribute('data-move-utility-loop'), button.getAttribute('data-loop-move-direction'));
    });
  });
  if (!state.utility.loopDragDismissBound) {
    state.utility.loopDragDismissBound = true;
    document.addEventListener('keydown', event => { if (event.key === 'Escape') clear(); });
    document.addEventListener('drop', clear);
    document.addEventListener('dragend', clear);
  }
  syncUtilityLoopMoveButtons();
}

function syncUtilityLoopPanelVisibility() {
  if (typeof getMobileLoopPage === 'function' && getMobileLoopPage()?.loopSongId) return;
  const visibleIds = new Set(getFilteredUtilityLoops().map(loop => String(loop.id)));
  const els = getUtilityModalElements();
  els.detail?.querySelectorAll('[data-utility-loop-entry]').forEach(panel => { panel.hidden = !visibleIds.has(getUtilityLoopNodeId(panel)); });
  const empty = visibleIds.size === 0;
  const groupDetail = els.detail?.querySelector('.utility-loop-group-detail');
  const panelList = els.detail?.querySelector('.utility-loop-entry-list');
  if (groupDetail) groupDetail.hidden = empty;
  if (panelList) panelList.hidden = empty;
  let message = els.detail?.querySelector('[data-loop-search-empty]');
  if (empty && !message && els.detail) {
    message = document.createElement('div');
    message.setAttribute('data-loop-search-empty', '1');
    message.setAttribute('class', 'utility-empty-state');
    message.textContent = 'No matching loops.';
    els.detail.appendChild(message);
  }
  if (message) message.hidden = !empty;
}

function filterUtilityLoopViews() {
  if (state.utility.activeTab !== 'loops') return;
  const els = getUtilityModalElements();
  const filtered = getFilteredUtilityLoops();
  if (els.count) els.count.textContent = String(filtered.length);
  if (typeof getMobileLoopPage === 'function' && getMobileLoopPage()) {
    renderUtilityLoopList(els, filtered);
    syncMobileUtilityContext();
    return;
  }
  if (filtered.length && !filtered.some(loop => buildUtilityLoopGroupKey(loop) === state.utility.selectedLoopGroupKey)) {
    state.utility.selectedLoopGroupKey = buildUtilityLoopGroupKey(filtered[0]);
    state.utility.selectedLoopId = String(filtered[0].id);
    renderUtilityLoops();
    return;
  }
  const scroll = els.list?.scrollTop;
  renderUtilityLoopList(els, filtered);
  if (els.list && Number.isFinite(scroll)) els.list.scrollTop = scroll;
  syncUtilityLoopPanelVisibility();
}

function renderUtilityLoops() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || !els.count) return;
  state.utility.loopViewGeneration = Number(state.utility.loopViewGeneration || 0) + 1;
  if (typeof disposeMountedLoopActions === 'function') disposeMountedLoopActions(els.detail);
  if (els.overlay.hidden) return;
  els.detail.classList.add('is-loop-detail');
  const loops = state.utility.loops || [];
  const mobilePage = typeof getMobileLoopPage === 'function' ? getMobileLoopPage() : null;
  const mobileGroup = mobilePage ? resolveMobileLoopSongGroup(mobilePage, loops) : null;
  if (mobilePage && mobilePage.loopSongId && !mobileGroup && state.utility.loopsLoaded
      && !state.utility.loopsLoading && !state.utility.loopsLoadError) mobilePage.loopSongId = '';
  els.overlay.dataset.mobileLoopView = mobilePage?.loopSongId ? 'song' : 'list';
  if (mobilePage) pauseOtherUtilityLoopPlayback(null);
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Loops';
  const filtered = getFilteredUtilityLoops();
  els.count.textContent = String(filtered.length);
  if (els.search) {
    showUtilitySearchBoxForTab(els.search, 'loops');
    els.search.disabled = false;
  }
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = true;
    els.problemFilterButton.hidden = true;
  }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;

  if (state.utility.loopsLoading) {
    if (typeof noteUtilityLoopsLoadingShown === 'function') noteUtilityLoopsLoadingShown();
    els.list.innerHTML = '<div class="utility-empty-state compact">Loading loops...</div>';
    els.detail.innerHTML = '<div class="utility-empty-state">Loading loops...</div>';
    return;
  }

  if (state.utility.loopsLoadError) {
    const errorHtml = buildOnPageAlertHtml({ severity: 'error', title: 'Saved loops unavailable', message: state.utility.loopsLoadError });
    els.list.innerHTML = mobilePage ? errorHtml : '';
    els.detail.innerHTML = errorHtml;
    return;
  }
  if (!loops.length) {
    clearUtilityLoopDragState();
    els.list.innerHTML = '<div class="utility-empty-state compact">No saved loops yet.</div>';
    els.detail.innerHTML = '<div class="utility-empty-state">Create a loop from the bottom player and it will appear here.</div>';
    return;
  }

  if (mobilePage && !mobileGroup) {
    renderUtilityLoopList(els, filtered);
    els.detail.innerHTML = '';
    clearUtilityLoopSpaceOwner();
    restoreMobileLoopListScroll(mobilePage);
    return;
  }
  if (mobileGroup) state.utility.selectedLoopGroupKey = String(mobileGroup.key);
  const groupedLoops = groupUtilityLoops(mobileGroup ? loops : (filtered.length ? filtered : loops));
  if (!state.utility.selectedLoopGroupKey || !groupedLoops.some((group) => String(group.key || '') === String(state.utility.selectedLoopGroupKey || ''))) {
    state.utility.selectedLoopGroupKey = String(groupedLoops[0]?.key || '');
  }
  if (!state.utility.selectedLoopId || !loops.some((item) => String(item.id || '') === String(state.utility.selectedLoopId))) {
    const defaultLoop = groupedLoops.find((group) => String(group.key || '') === String(state.utility.selectedLoopGroupKey || ''))?.loops?.[0] || loops[0];
    state.utility.selectedLoopId = String(defaultLoop?.id || '');
  }
  const selectedGroup = getSelectedUtilityLoopGroup();
  state.utility.selectedLoopDetailMode = 'group';
  renderUtilityLoopList(els, getFilteredUtilityLoops());
  els.detail.innerHTML = buildUtilityLoopDetail(selectedGroup);
  (selectedGroup?.loops || []).forEach((loop) => initializeUtilityLoopPlayer(loop));
  bindUtilityLoopDragAndDrop();
  syncUtilityLoopPanelVisibility();
  updateUtilityLoopRepeatButton(String(state.utility.selectedLoopId || ''));
}

function filterUtilityAppearanceNavigation() {
  const els = getUtilityModalElements();
  const query = String(state.utility.appearanceSearchQuery || '').trim().toLocaleLowerCase();
  let matches = 0;
  els.list?.querySelectorAll('[data-utility-appearance-key]').forEach((row) => {
    const keywords = row.getAttribute?.('data-utility-appearance-key') === 'seekbar' ? ' compact sidebar floating edge slow motion' : '';
    row.hidden = !(String(row.textContent || '') + keywords).toLocaleLowerCase().includes(query);
    if (!row.hidden) matches += 1;
  });
  const empty = els.list?.querySelector('[data-appearance-search-empty]');
  if (empty) empty.hidden = matches !== 0;
  if (els.count) els.count.textContent = String(matches);
}

function renderUtilityAppearance() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || !els.count) return;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Appearance';
  els.count.textContent = '5';
  if (els.search) {
    showUtilitySearchBoxForTab(els.search, 'appearance');
    els.search.disabled = false;
  }
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = true;
    els.problemFilterButton.hidden = true;
  }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;
  const appearanceKeys = ['backgrounds', 'seekbar', 'selection-accent', 'alerts', 'album-page'];
  if (!appearanceKeys.includes(state.utility.appearanceKey)) state.utility.appearanceKey = 'backgrounds';
  const selectedKey = state.utility.appearanceKey;
  const navigationTree = typeof window !== 'undefined' ? window.NavigationTree : null;
  const labels = { backgrounds: 'Main elements', seekbar: 'Player & Seekbar', 'selection-accent': 'Selection & Hover', alerts: 'Alerts', 'album-page': 'Album page' };
  reconcileUtilitySectionRows(els.list, 'data-utility-appearance-key', appearanceKeys.map(key => ({ key })), selectedKey,
    (item, selected) => navigationTree?.renderItem
      ? navigationTree.renderItem({ key: item.key, label: labels[item.key], variant: 'panel', action: true, selected, attributes: { 'data-utility-appearance-key': item.key } })
      : buildUtilityAppearanceListItem(item.key, labels[item.key], '', selected),
    '<div class="utility-empty-state compact" data-appearance-search-empty hidden>No matching settings.</div>');
  filterUtilityAppearanceNavigation();
  if (selectedKey === 'backgrounds') {
    if (typeof window !== 'undefined') window.AlbumHavenSelectionAccent?.unmount?.();
    if (typeof mountBackgroundAppearanceEditor === 'function') mountBackgroundAppearanceEditor(els.detail);
  } else if (selectedKey === 'selection-accent') {
    const appearance = typeof window !== 'undefined' ? window.AlbumHavenAppearance?.instance : null;
    if (appearance?.mountSelectionAccent) appearance.mountSelectionAccent(els.detail);
    else els.detail.innerHTML = buildOnPageAlertHtml({ severity: 'error', title: 'Appearance unavailable', message: 'Selection & Hover could not be loaded. Reload this page to try again.' });
  } else if (selectedKey === 'alerts') {
    if (typeof window !== 'undefined') window.AlbumHavenSelectionAccent?.unmount?.();
    if (typeof mountAlertsAppearanceEditor === 'function') mountAlertsAppearanceEditor(els.detail);
  } else if (selectedKey === 'album-page') {
    if (typeof window !== 'undefined') window.AlbumHavenSelectionAccent?.unmount?.();
    if (typeof mountAlbumPageAppearanceEditor === 'function') mountAlbumPageAppearanceEditor(els.detail);
  } else {
    if (typeof unmountAppearanceEditors === 'function') unmountAppearanceEditors();
    els.detail.innerHTML = buildUtilityAppearanceDetail();
    if (typeof mountSeekbarAppearanceEditor === 'function') mountSeekbarAppearanceEditor(els.detail);
  }
}

function filterUtilityIntegrationNavigation() {
  const els = getUtilityModalElements();
  const query = String(state.utility.integrationsSearchQuery || '').trim().toLocaleLowerCase();
  let matches = 0;
  els.list?.querySelectorAll('[data-utility-integration-key]').forEach((row) => {
    row.hidden = !String(row.textContent || '').toLocaleLowerCase().includes(query);
    if (!row.hidden) matches += 1;
  });
  let empty = els.list?.querySelector?.('[data-integration-search-empty]');
  if (!empty && matches === 0 && els.list?.insertAdjacentHTML) {
    els.list.insertAdjacentHTML('beforeend', '<div class="utility-empty-state compact" data-integration-search-empty>No matching integrations.</div>');
    empty = els.list.querySelector('[data-integration-search-empty]');
  }
  if (empty) empty.hidden = matches !== 0;
  if (els.count) els.count.textContent = String(matches);
}

function getSelectedUtilityIntegration() {
  return buildUtilityIntegrationItems().find((item) => String(item.key || '') === String(state.utility.selectedIntegrationKey || '')) || null;
}

function renderUtilityIntegrations() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || !els.count) return;
  const integrations = buildUtilityIntegrationItems();
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Integrations';
  els.count.textContent = String(integrations.length);
  if (els.search) {
    showUtilitySearchBoxForTab(els.search, 'integrations');
    els.search.disabled = false;
  }
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = true;
    els.problemFilterButton.hidden = true;
  }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;

  if (state.utility.integrationsLoading) {
    els.list.innerHTML = '<div class="utility-empty-state compact">Loading integrations...</div>';
    els.detail.innerHTML = '<div class="utility-empty-state">Loading integrations...</div>';
    unmountUtilityPageFooter();
    return;
  }
  if (!state.utility.selectedIntegrationKey || !integrations.some((item) => String(item.key || '') === String(state.utility.selectedIntegrationKey || ''))) {
    state.utility.selectedIntegrationKey = String(integrations[0].key || '');
  }
  const selected = getSelectedUtilityIntegration();
  const scrollTop = els.list.scrollTop;
  const existingRows = Array.from(els.list.querySelectorAll('[data-utility-integration-key]'));
  const rowsByKey = new Map(existingRows.map((row) => [row.getAttribute('data-utility-integration-key'), row]));
  if (!existingRows.length) els.list.replaceChildren();
  const keys = new Set(integrations.map((item) => String(item.key || '')));
  existingRows.forEach((row) => {
    if (!keys.has(row.getAttribute('data-utility-integration-key'))) row.remove();
  });
  let cursor = els.list.firstElementChild;
  integrations.forEach((item) => {
    const key = String(item.key || '');
    const isSelected = key === String(state.utility.selectedIntegrationKey || '');
    let row = rowsByKey.get(key);
    if (!row) {
      const holder = document.createElement('div');
      holder.innerHTML = buildUtilityIntegrationListItem(item, isSelected);
      row = holder.firstElementChild;
    }
    if (row !== cursor) els.list.insertBefore(row, cursor);
    window.NavigationTree.setItemSelected(row, isSelected);
    cursor = row.nextElementSibling;
  });
  els.list.scrollTop = scrollTop;
  filterUtilityIntegrationNavigation();
  els.detail.innerHTML = buildUtilityIntegrationDetail(selected);
  if (typeof syncLibrarySettingsFooter === 'function') syncLibrarySettingsFooter();
  else unmountUtilityPageFooter();
}

function getSelectedUtilityLogHistoryItem() {
  return (state.utility.logHistory || []).find((item) => String(item.id || '') === String(state.utility.selectedLogHistoryId)) || null;
}

function renderUtilityLogHistory() {
  const els = getUtilityModalElements();
  if (!els.overlay || els.overlay.hidden || !els.list || !els.detail || !els.count || state.utility.activeTab !== 'log-history') return;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'History';
  const value = getUtilityLogHistoryController().getState();
  if (els.search) { els.search.disabled = false; els.search.readOnly = true; els.search.value = value.temporaryRowId ? value.periodLabel || '' : ''; els.search.placeholder = 'Choose a log period'; }
  if (els.problemFilterButton) { els.problemFilterButton.hidden = false; els.problemFilterButton.disabled = false; els.problemFilterButton.classList.remove('is-active'); els.problemFilterButton.setAttribute('data-indicator', 'none'); els.problemFilterButton.setAttribute('aria-label', 'Period'); els.problemFilterButton.setAttribute('title', 'Choose a log period'); els.problemFilterButton.setAttribute('aria-haspopup', 'dialog'); els.problemFilterButton.setAttribute('aria-controls', 'app-form-modal'); }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;
  const scroll = els.list.scrollTop;
  reconcileUtilityLogHistoryTree(els, value);
  els.list.scrollTop = scroll;
  els.detail.innerHTML = buildUtilityLogHistoryConsole(value);
  syncUtilityLogHistoryFooter(value);
}

// The Settings dialog's always-visible footer: EditorPage's EditorFooter, as Appearance mounts it. Another page puts
// its page-level actions here while it is on screen; the shell takes it down when that page's tab closes.
let utilityPageFooter = null;
function mountUtilityPageFooter(tab, options) {
  const host = typeof document === 'undefined' ? null : document.getElementById?.('utility-modal-footer');
  if (!host || typeof window === 'undefined' || !window.EditorPage?.mountFooter) return null;
  // A re-render replaces the buttons; the one that had focus gets it back.
  const focused = host.contains(document.activeElement) ? document.activeElement.closest('[data-editor-footer-action]')?.getAttribute('data-editor-footer-action') : '';
  utilityPageFooter?.dispose?.();
  utilityPageFooter = { tab, dispose: window.EditorPage.mountFooter(host, options) };
  host.hidden = false;
  if (focused) host.querySelector(`[data-editor-footer-action="${focused}"]:not(:disabled)`)?.focus({ preventScroll: true });
  return host;
}
function unmountUtilityPageFooter() {
  if (!utilityPageFooter) return;
  utilityPageFooter.dispose?.();
  utilityPageFooter = null;
  const host = document.getElementById?.('utility-modal-footer');
  if (host) { host.innerHTML = ''; host.hidden = true; }
}

// The open tab's shell: tab strip, panel roles and the other tabs' disposals. Null after it painted only the
// loading shell (options.shellOnly).
// The tabs share one search box; each tab keeps its own query and placeholder.
const UTILITY_SEARCH_BOX_BY_TAB = {
  'problematic-files': { queryKey: 'searchQuery', placeholder: 'Filter artist, album, or track' },
  rules: { queryKey: 'rulesSearchQuery', placeholder: 'Filter album, filename, or reason' },
  loops: { queryKey: 'loopsSearchQuery', placeholder: 'Filter song, artist, album, or loop' },
  appearance: { queryKey: 'appearanceSearchQuery', placeholder: 'Search settings' },
  integrations: { queryKey: 'integrationsSearchQuery', placeholder: 'Search integrations' },
};

function utilitySearchQueryForTab(tab) {
  const box = UTILITY_SEARCH_BOX_BY_TAB[tab];
  return box ? String(state.utility[box.queryKey] || '') : '';
}

// Writes the value only when it differs: a late render must never replace what is being typed.
function showUtilitySearchBoxForTab(search, tab) {
  const box = UTILITY_SEARCH_BOX_BY_TAB[tab];
  if (!search || !box) return;
  const query = utilitySearchQueryForTab(tab);
  if (search.value !== query) search.value = query;
  search.placeholder = box.placeholder;
}

function renderUtilityModalShell(options) {
  const els = getUtilityModalElements();
  if (els.search) els.search.readOnly = false;
  if (els.problemFilterButton) { els.problemFilterButton.setAttribute('aria-label', 'Filters'); els.problemFilterButton.setAttribute('title', 'Filter by problem type'); els.problemFilterButton.setAttribute('aria-haspopup', 'listbox'); els.problemFilterButton.setAttribute('aria-controls', 'utility-problem-filter-menu'); }
  const activeTab = state.utility.activeTab || 'problematic-files';
  const navigationChanged = els.list?.dataset?.utilityNavigationOwner !== activeTab;

  if (activeTab !== 'problematic-files') disposeProblematicFilesVirtualList();
  if (activeTab !== 'log-history' && els.list?.dataset
      && els.list.dataset.utilityNavigationOwner !== activeTab) els.list.dataset.utilityNavigationOwner = activeTab;
  if (activeTab !== 'loops' && typeof disposeMountedLoopActions === 'function') disposeMountedLoopActions(els.detail);
  if (activeTab !== 'appearance' && typeof unmountAppearanceEditors === 'function') unmountAppearanceEditors();
  if (utilityPageFooter && utilityPageFooter.tab !== activeTab) unmountUtilityPageFooter();
  els.overlay?.setAttribute('data-active-tab', activeTab);
  els.overlay?.removeAttribute?.('data-utility-tab-pending');
  // Settings opened with its body hidden: the focus waited on the window and goes on to the part that scrolls.
  if (typeof document !== 'undefined' && document.activeElement?.classList?.contains?.('utility-modal-dialog')) focusWindow(els.overlay);
  // The box shows the selected tab's own query at once, before its content loads.
  showUtilitySearchBoxForTab(els.search, activeTab);
  if (activeTab === 'problematic-files' && typeof renderedProblematicViewKey === 'function') {
    els.overlay?.setAttribute('data-rendered-problematic-view', renderedProblematicViewKey());
  }
  els.detail?.classList.remove('is-loop-detail');
  els.tabs.forEach((tab) => {
    const selected = tab.getAttribute('data-utility-tab') === activeTab;
    tab.classList.toggle('is-active', selected);
    tab.setAttribute('aria-selected', selected ? 'true' : 'false');
    tab.setAttribute('role', 'tab');
    tab.setAttribute('tabindex', selected ? '0' : '-1');
    tab.setAttribute('aria-controls', 'utility-problematic-detail');
  });
  const selectedTab = els.tabs.find(tab => tab.getAttribute('data-utility-tab') === activeTab);
  if (selectedTab?.id) {
    els.detail?.setAttribute('role', 'tabpanel');
    els.detail?.setAttribute('aria-labelledby', selectedTab.id);
  }
  syncUtilityTabAlignment(els);
  if (options.shellOnly === true) {
    if (navigationChanged) {
      if (els.list) {
        els.list.innerHTML = '<div class="utility-empty-state compact">Loading...</div>';
        els.list.scrollTop = 0;
      }
      // The queue drawn before another tab took the page goes back as it stood.
      if (els.detail && !(activeTab === 'edits-queue' && typeof putEditsQueueBack === 'function' && putEditsQueueBack(els.detail))) {
        // The Edits Queue names itself from the first moment, as it does while its first read runs.
        els.detail.innerHTML = `<div class="utility-empty-state">${activeTab === 'edits-queue'
          && typeof EDITS_QUEUE_LOADING_TEXT === 'string' ? EDITS_QUEUE_LOADING_TEXT : 'Loading...'}</div>`;
      }
      if (els.count) els.count.textContent = '';
      if (els.sidebarLabel) els.sidebarLabel.textContent = selectedTab?.textContent?.trim() || '';
    }
    finishUtilityModalRender(els);
    return null;
  }
  return { els, activeTab };
}

function finishUtilityModalRender(els) {
  if (typeof updateSearchClearAction === 'function') updateSearchClearAction(els.search);
  if (typeof syncMobileUtilityContext === 'function') syncMobileUtilityContext();
}

function renderUtilityModalContent(options = {}) {
  const shell = renderUtilityModalShell(options);
  if (!shell) return;
  const { activeTab } = shell;
  if (activeTab === 'rules') {
    renderUtilityRules();
  } else if (activeTab === 'loops') {
    renderUtilityLoops();
  } else if (activeTab === 'log-history') {
    renderUtilityLogHistory();
  } else if (activeTab === 'integrations') {
    renderUtilityIntegrations();
  } else if (activeTab === 'appearance') {
    renderUtilityAppearance();
  } else if (activeTab === 'android') {
    renderUtilityAndroid();
  } else if (activeTab === 'edits-queue') {
    renderUtilityEditsQueue();
  } else {
    renderProblematicFiles(options);
  }
  finishUtilityModalRender(shell.els);
}

// The Problematic Files loaders paint only while their tab is open (each checks before it calls): that tab's
// shell and list, never another tab's renderer.
function renderProblematicFilesTab(options = {}) {
  const shell = renderUtilityModalShell(options);
  if (!shell) return;
  renderProblematicFiles(options);
  finishUtilityModalRender(shell.els);
}

const utilityTabAlignmentObservers = new WeakMap();
function syncUtilityTabAlignment(els = getUtilityModalElements()) {
  const strip = els.overlay?.querySelector?.('.utility-modal-tabs');
  const header = els.overlay?.querySelector?.('.utility-modal-header');
  if (!strip || !header) return;
  const update = () => {
    const active = strip.querySelector('[aria-selected="true"]');
    if (!active || els.overlay.hidden) return;
    const outer = header.getBoundingClientRect();
    const rect = active.getBoundingClientRect();
    header.style.setProperty('--active-tab-left', `${Math.max(0, rect.left - outer.left)}px`);
    header.style.setProperty('--active-tab-right', `${Math.min(outer.width, rect.right - outer.left)}px`);
  };
  const revealAndUpdate = () => {
    const active = strip.querySelector('[aria-selected="true"]');
    if (active && !els.overlay.hidden && strip.getBoundingClientRect) {
      const visible = strip.getBoundingClientRect();
      const rect = active.getBoundingClientRect();
      const availableWidth = visible.right - visible.left;
      const delta = rect.right - rect.left > availableWidth || rect.left < visible.left
        ? rect.left - visible.left : rect.right > visible.right ? rect.right - visible.right : 0;
      if (delta) strip.scrollLeft += delta;
    }
    update();
  };
  revealAndUpdate();
  if (!utilityTabAlignmentObservers.has(strip)) {
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(revealAndUpdate) : null;
    observer?.observe(header);
    observer?.observe(strip);
    els.tabs.forEach(tab => observer?.observe(tab));
    strip.addEventListener('scroll', update, { passive: true });
    utilityTabAlignmentObservers.set(strip, { observer, update });
  }
}

function disposeUtilityTabAlignment(els = getUtilityModalElements()) {
  const strip = els.overlay?.querySelector?.('.utility-modal-tabs');
  if (!strip) return;
  const binding = utilityTabAlignmentObservers.get(strip);
  if (!binding) return;
  binding.observer?.disconnect();
  strip.removeEventListener('scroll', binding.update);
  utilityTabAlignmentObservers.delete(strip);
}

