// How often an open Problematic Files tab asks again while its index fills.
const PROBLEMATIC_INDEXING_POLL_MS = 2000;
// The one pending indexing poll; it asks only while Problematic Files is the open Settings tab (opening the
// tab again loads it anew).
let problematicIndexingPollTimer = 0;

async function loadProblematicFiles(force = false, options = {}) {
  if (force) state.utility.problematicServerSearchCache = {};
  // 'when-open' (a Settings-intent prefetch) paints only once the modal is open.
  const renderRequested = () => (options.render === 'when-open'
    ? isUtilityModalOpen()
    : options.render !== false);
  const shouldRender = () => renderRequested() && state.utility.activeTab === 'problematic-files';
  const shouldRenderInitialPage = () => (
    options.renderInitialPage === true
    && state.utility.activeTab === 'problematic-files'
  );
  const navigationOwnsRendering = () => Boolean(
    state.utility.problematicNavigationActiveToken,
  );
  if (state.utility.loading) {
    const pendingLoad = state.utility.loadPromise;
    const result = await pendingLoad;
    if (pendingLoad && !state.utility.loaded
      && pendingLoad.problematicSummaryRequestToken !== Number(state.utility.problematicSummaryRequestToken || 0)) {
      return loadProblematicFiles(force, options);
    }
    // A background refresh may have read the list before the change this load was asked for, and it leaves the
    // Artist rows as they were: an artist just assigned stayed listed.
    if (force && options.keepUnchangedDetail !== true && pendingLoad?.keepsArtistRows) {
      return loadProblematicFiles(force, options);
    }
    return result;
  }
  const pendingCompleteLoad = state.utility.completeLoadPromise;
  if (
    state.utility.problematicFilesComplete === false
    && pendingCompleteLoad
    && pendingCompleteLoad.problematicSummaryRequestToken
      === Number(state.utility.problematicSummaryRequestToken || 0)
  ) {
    // Returning to the tab while the complete list loads shows the first page
    // it already has, not the tab shell's "Loading..." until the list completes.
    if (state.utility.loaded && shouldRenderInitialPage()) renderProblematicFilesTab();
    return pendingCompleteLoad;
  }
  if (state.utility.loaded && !force) {
    if (shouldRender() && !navigationOwnsRendering()) renderProblematicFilesTab();
    return;
  }
  // The list is paged (owner, BUGFIX-14): a load reads one page, a refresh re-reads the rows already
  // shown in one request and replaces them in one commit, so the list never shrinks to a page and regrows.
  const refreshesShownList = state.utility.loaded === true;
  const pageLimit = refreshesShownList
    ? Math.min(200, Math.max(50, (state.utility.problematicFiles || []).length))
    : 50;
  state.utility.loading = true;
  if (!refreshesShownList) {
    state.utility.problematicFilesComplete = false;
    state.utility.problematicArtistItems = [];
  }
  // A background refresh follows a change of an album; the Artist rows, which it does not touch, stay as read.
  const keepsArtistRows = refreshesShownList && options.keepUnchangedDetail === true;
  if (!keepsArtistRows) {
    state.utility.problematicArtistHasMore = !refreshesShownList;
    state.utility.problematicArtistNextCursor = '';
  }
  state.utility.problematicPageLoadFailed = false;
  state.utility.problematicPageFailureToasted = {};
  const requestToken = Number(state.utility.problematicSummaryRequestToken || 0) + 1;
  state.utility.problematicSummaryRequestToken = requestToken;
  // The first of the background refreshes since the last load something asked for (0: this one was asked for).
  state.utility.problematicBackgroundSince = options.keepUnchangedDetail === true && refreshesShownList
    ? state.utility.problematicBackgroundSince || requestToken : 0;
  if (shouldRender() && !navigationOwnsRendering()) renderProblematicFilesTab();
  let settleInitialSummary;
  const initialSummaryPromise = new Promise((resolve) => { settleInitialSummary = resolve; });
  initialSummaryPromise.problematicSummaryRequestToken = requestToken;
  state.utility.initialLoadPromise = initialSummaryPromise;
  let requestPromise = null;
  requestPromise = (async () => {
    const startedAt = getProblematicUtilityNow();
    let requestMs = 0;
    let parseMs = 0;
    let stateCommitMs = 0;
    let initialDetailKey = '';
    let initialDetailMerged = false;
    let responseStatus = 0;
    let loadSucceeded = false;
    let loadError = '';
    let previousSummaryItems = [];
    try {
      const fetchSummary = async (url) => {
        const requestStartedAt = getProblematicUtilityNow();
        const response = await fetchRetryingPendingProjection(url, { headers: { Accept: 'application/json' } });
        requestMs += roundProblematicUtilityMs(getProblematicUtilityNow() - requestStartedAt);
        responseStatus = Number(response.status || 0);
        const parseStartedAt = getProblematicUtilityNow();
        let data;
        try {
          data = await response.json();
        } finally {
          parseMs += roundProblematicUtilityMs(getProblematicUtilityNow() - parseStartedAt);
        }
        if (!response.ok) {
          throw new Error(readProblematicPayloadError(data, 'Unable to load problematic files.'));
        }
        if (data?.indexing) {
          // The one-time index fill after an update: show its progress, then load the list.
          const indexing = new Error('Problematic Files is indexing.');
          indexing.problematicIndexing = data.indexing;
          throw indexing;
        }
        return data;
      };
      const commitSummary = (data, preserveSelectedDetail, continuation = false) => {
        const validated = validateProblematicSummaryPayload(data);
        const { initialDetail, operationalItems } = validated;
        const summaryItems = keepSettledProblematicSaves(validated.summaryItems, { complete: data.complete !== false });
        const stateCommitStartedAt = getProblematicUtilityNow();
        state.utility.problematicIndexing = null;
        if (Array.isArray(data.problem_reason_types)) {
          state.utility.completeProblemReasonTypes = data.problem_reason_types
            .map((reason) => String(reason || '').trim())
            .filter(Boolean);
        }
        initialDetailKey = String(initialDetail?.key || '').trim();
        const selectedKey = String(state.utility.selectedProblematicKey || '');
        const selectedAlbum = preserveSelectedDetail
          ? (state.utility.problematicFiles || []).find(item => item.key === selectedKey)
          : null;
        // A kept detail must still describe the album: once its problems changed (an exclusion
        // reverted, say), the fresh summary replaces it and the detail reloads at once.
        const freshSelectedSummary = summaryItems.find(item => item.key === selectedKey);
        const sameProblems = (left, right) => JSON.stringify([...(left?.problem_reasons || [])].sort())
          === JSON.stringify([...(right?.problem_reasons || [])].sort());
        // While a save of the album runs, its detail is not read: the save may be taking the album off the list.
        // The fresh row waits for the save's end, which brings the album's own entry or reads the detail.
        const selectedDetail = selectedAlbum
          && !problematicSaveOwnsAlbum(selectedKey)
          && (selectedAlbum.detail_loaded === true || selectedAlbum.musicbrainz_detail)
          && (!freshSelectedSummary || sameProblems(selectedAlbum, freshSelectedSummary))
          ? selectedAlbum : null;
        const selectedSummary = selectedDetail && selectedKey !== initialDetailKey
          ? summaryItems.find(item => item.key === selectedKey) : null;
        const previousSummary = previousSummaryItems.find(item => item.key === selectedKey);
        const nextSummary = summaryItems.find(item => item.key === selectedKey);
        // Client request ownership does not prove that the server snapshot is unchanged.
        const unchangedSelection = continuation && previousSummary && nextSummary
          && JSON.stringify(previousSummary) === JSON.stringify(nextSummary);
        const selectedPendingDetail = preserveSelectedDetail && selectedKey !== initialDetailKey
          ? state.utility.detailLoadPromises?.[selectedKey] : null;
        const refreshChangedSelection = continuation && previousSummary && nextSummary
          && !unchangedSelection && selectedKey !== initialDetailKey;
        // A background refresh (another album changed, a cover run ended) keeps the open detail when the album's
        // own summary row is the one the last load read: reading it again showed the same detail reloading on
        // every change elsewhere (owner, 12-08, Sandbox1: "it constantly reloads").
        const shownSummaryJson = state.utility.problematicShownSummaryJson || {};
        const selectedUnchangedSinceLastLoad = options.keepUnchangedDetail === true && !continuation
          && Boolean(nextSummary) && shownSummaryJson[selectedKey] === JSON.stringify(nextSummary);
        if (!continuation) {
          state.utility.problematicShownSummaryJson = Object.fromEntries(
            summaryItems.map((item) => [item.key, JSON.stringify(item)]));
        }
        initialDetailMerged = false;
        // A track-opened album stays listed until the complete list can confirm it, unless it no longer
        // lists that track: a list read during a merge still held the merged-away album (FTC-TAGS-020).
        const focusedTrackPath = String(state.utility.focusedTrackPath || '');
        const listsFocusedTrack = (album) => {
          const paths = [
            ...(Array.isArray(album?.track_paths) ? album.track_paths : []),
            ...(Array.isArray(album?.tracks) ? album.tracks.map((track) => track?.path) : []),
          ].map((path) => String(path || '')).filter(Boolean);
          // Only a loaded membership can show the track has left; a summary row without one keeps its pin.
          if (!focusedTrackPath || (!paths.length && album?.detail_loaded !== true)) return true;
          return paths.includes(focusedTrackPath);
        };
        // A track-opened (or selected) album stays listed while the page cannot say whether it is still a
        // problem: only when it sorts after the page's last row and more pages follow. Within the page's
        // range, absent means gone. The page also carries the first Artist rows, which are paged apart and reach
        // to the end of the alphabet: the range of an album ends at the page's last row that is no Artist row.
        const pageMayHold = (album) => {
          if (!album || data.complete !== false || data.has_more === false) return false;
          const last = album.entity_kind === 'artist' ? summaryItems.at(-1)
            : summaryItems.findLast((item) => item?.entity_kind !== 'artist');
          if (!last) return true;
          const text = (item, field) => String(item?.[field] || '').toLowerCase();
          return (text(album, 'name').localeCompare(text(last, 'name'))
            || text(album, 'album_artist').localeCompare(text(last, 'album_artist'))
            || String(album.year || '').localeCompare(String(last.year || ''))
            || text(album, 'key').localeCompare(text(last, 'key'))) > 0;
        };
        const pinnedKey = String(
          state.utility.pinnedProblematicKey
          || (data.complete === false && selectedAlbum && !state.utility.problematicMutation
            && listsFocusedTrack(selectedAlbum) ? selectedKey : ''),
        );
        const pinCandidate = pinnedKey && !summaryItems.some((item) => item.key === pinnedKey)
          ? state.utility.problematicFiles.find((item) => item.key === pinnedKey) || null
          : null;
        // Nor can a read say anything of an album a save still running makes (a read right after its commit can
        // come from the index before it evaluated the save, FTC-TAGS-020).
        const awaitsItsSave = (album) => Boolean(album) && Object.values(state.utility.pendingProblematicSaveTasks || {})
          .some((entry) => (entry?.optimisticAlbums || []).some((optimistic) => optimistic?.key === album.key));
        const pinnedAlbum = pageMayHold(pinCandidate) || awaitsItsSave(pinCandidate) ? pinCandidate : null;
        if (!pinnedAlbum) state.utility.pinnedProblematicKey = '';
        state.utility.problematicFiles = summaryItems.map((item) => {
          if (initialDetailKey && String(item?.key || '').trim() === initialDetailKey) {
            initialDetailMerged = true;
            return { ...item, ...initialDetail, detail_loaded: true };
          }
          // Visible problem controls stay usable until the forced refresh replaces them.
          return item === selectedSummary ? selectedDetail : item;
        }).concat(pinnedAlbum ? [pinnedAlbum] : []);
        state.utility.libraryWatchHealthProblems = operationalItems;
        state.utility.musicBrainzCorrectionAlbumCount = Number(data.musicbrainz_correction_album_count || 0);
        state.utility.problematicListToken = requestToken;
        state.utility.detailLoadPromises = selectedPendingDetail
          ? { [selectedKey]: selectedPendingDetail } : {};
        previousSummaryItems = summaryItems.map(item => ({ ...item }));
      state.utility.loaded = true;
      state.utility.problematicLoadError = '';
        stateCommitMs += roundProblematicUtilityMs(getProblematicUtilityNow() - stateCommitStartedAt);
        // A kept detail pinned past this page (its album sorts on a later one) is read again too: only its own
        // detail can show what a change did to it (FTC-NON-ALBUM-014). An absent unpinned album is gone.
        const pinnedSelection = Boolean(selectedDetail && pinnedAlbum === selectedDetail && selectedKey !== initialDetailKey);
        return { selectedKey, selectedDetail,
          selectedSummary: (continuation && unchangedSelection) || (selectedDetail && selectedUnchangedSinceLastLoad)
            ? null : (selectedSummary || (pinnedSelection ? selectedDetail : null)),
          refreshChangedSelection };
      };

      const data = await fetchSummary(`/utilities/problematic-files?limit=${pageLimit}`);
      if (Number(state.utility.problematicSummaryRequestToken || 0) !== requestToken) return null;
      const committedSelection = commitSummary(
        data,
        options.preserveSelectedDetail === true || data.complete === false,
      );
      // The page carries the first Artist rows; Artist paging restarts after them.
      if (!keepsArtistRows) {
        if (refreshesShownList) state.utility.problematicArtistItems = [];
        state.utility.problematicArtistHasMore = true;
      }
      state.utility.problematicHasMore = data.has_more === true
        || (data.has_more === undefined && data.complete === false);
      state.utility.problematicNextCursor = String(data.next_cursor || '');
      // The index revision this page was read at: the status poll reads the list again once it moves.
      state.utility.problematicIndexRevision = data.index_revision ?? null;
      settleInitialSummary(state.utility.problematicFiles);
      // Track navigation paints the page it waits on even when this load draws nothing else.
      if (shouldRenderInitialPage()) {
        renderProblematicFilesTab();
        await waitForProblematicUtilityRenderFrame();
      }
      scheduleProblematicServerSearch();
      scheduleBrowserTimeout(() => { void loadNextProblematicArtistPage(); }, 0);
      state.utility.problematicFilesComplete = !state.utility.problematicHasMore;
      loadSucceeded = true;
      const { selectedKey, selectedDetail, selectedSummary, refreshChangedSelection } = committedSelection;
      if (selectedSummary || refreshChangedSelection) {
        // This forced refresh supersedes any clicked detail request, so it must
        // paint whenever this load will not render its own final state.
        const detailRequest = loadProblematicAlbumDetail(selectedKey, true, {
          render: options.render === false && !navigationOwnsRendering(),
        });
        const detailRequestToken = Number(state.utility.problematicDetailRequestToken || 0);
        const refreshedDetail = await detailRequest;
        if (Number(state.utility.problematicSummaryRequestToken || 0) !== requestToken) return null;
        if (!refreshedDetail) {
          const stillOwnsDetail = Number(state.utility.problematicDetailRequestToken || 0) === detailRequestToken;
          // Discard retained stale detail, but never replace a newer navigation result.
          state.utility.problematicFiles = state.utility.problematicFiles.map(item => (
            item.key === selectedKey && (item === selectedDetail || stillOwnsDetail)
              ? { ...(selectedSummary || item), detail_load_failed: stillOwnsDetail && state.utility.selectedProblematicKey === selectedKey }
              : item
          ));
        }
      }
      return state.utility.problematicFiles;
    } catch (error) {
      if (Number(state.utility.problematicSummaryRequestToken || 0) !== requestToken) return null;
      if (error?.problematicIndexing) {
        state.utility.problematicIndexing = error.problematicIndexing;
        state.utility.loaded = false;
        state.utility.problematicLoadError = '';
        clearBrowserTimeout(problematicIndexingPollTimer);
        problematicIndexingPollTimer = scheduleBrowserTimeout(() => {
          problematicIndexingPollTimer = 0;
          if (state.utility.problematicIndexing && isUtilityModalOpen()
            && state.utility.activeTab === 'problematic-files') void loadProblematicFiles(true);
        }, PROBLEMATIC_INDEXING_POLL_MS);
        if (shouldRender()) renderProblematicFilesTab();
        return null;
      }
      loadError = String(error?.message || error || 'Unable to load problematic files.');
      console.error('[AlbumHaven][Utilities] Failed to load problematic files.', error);
      if (!refreshesShownList) {
        state.utility.problematicFiles = [];
        state.utility.libraryWatchHealthProblems = [];
        state.utility.detailLoadPromises = {};
      }
      state.utility.loaded = false;
      state.utility.problematicFilesComplete = false;
      state.utility.problematicLoadError = loadError;
      showToast('Unable to load problematic files.', 'error', 3200);
      return null;
    } finally {
      settleInitialSummary(null);
      if (state.utility.initialLoadPromise === initialSummaryPromise) {
        state.utility.initialLoadPromise = null;
      }
      const stillOwner = Number(state.utility.problematicSummaryRequestToken || 0) === requestToken;
      // A mutation can invalidate payload ownership while this request still
      // owns the loading slot. Release that slot without touching a newer load.
      if (state.utility.loadPromise === requestPromise) {
        state.utility.loading = false;
        state.utility.loadPromise = null;
      }
      if (state.utility.completeLoadPromise === requestPromise) {
        state.utility.completeLoadPromise = null;
      }
      if (stillOwner) {
        const renderStartedAt = getProblematicUtilityNow();
        if (shouldRender() && !navigationOwnsRendering()) {
          renderProblematicFilesTab();
          await waitForProblematicUtilityRenderFrame();
        }
        recordProblematicUtilityDiagnostics('summary', {
          itemCount: Array.isArray(state.utility.problematicFiles) ? state.utility.problematicFiles.length : 0,
          ok: loadSucceeded,
          status: responseStatus,
          error: loadError || null,
          initialDetailKey,
          initialDetailMerged,
          requestMs,
          parseMs,
          stateCommitMs,
          renderMs: roundProblematicUtilityMs(getProblematicUtilityNow() - renderStartedAt),
          totalMs: roundProblematicUtilityMs(getProblematicUtilityNow() - startedAt),
        });
      }
    }
  })();
  requestPromise.problematicSummaryRequestToken = requestToken;
  requestPromise.keepsArtistRows = keepsArtistRows;
  state.utility.loadPromise = requestPromise;
  state.utility.completeLoadPromise = requestPromise;
  return requestPromise;
}

let problematicServerSearchTimer = 0;

function renderProblematicFilesTabIfOpen() {
  if (state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab();
}

// A later page of the list (albums or Artist rows) that could not be read. Its rows are missing and nothing is
// loading, so the list's end says so in the words a failed first page uses, with that failure's toast, where it
// said "Loading more results…". Nothing asks again by itself: the next scroll to the list's end does. The text
// is the standing signal, so an owner ('albums' or 'artists') toasts for the first failure of a streak only; a
// page of its own that arrives (endProblematicPageFailureStreak) or reading the list again ends the streak.
function noteProblematicPageLoadFailed(owner) {
  state.utility.problematicPageLoadFailed = true;
  const toasted = state.utility.problematicPageFailureToasted || {};
  if (!toasted[owner]) {
    state.utility.problematicPageFailureToasted = { ...toasted, [owner]: true };
    showToast('Unable to load problematic files.', 'error', 3200);
  }
  renderProblematicFilesTabIfOpen();
}

function endProblematicPageFailureStreak(owner) {
  if (state.utility.problematicPageFailureToasted?.[owner]) {
    state.utility.problematicPageFailureToasted = { ...state.utility.problematicPageFailureToasted, [owner]: false };
  }
}

// A page request starting after such a failure: the list's end says "Loading more results…" again.
function clearProblematicPageLoadFailure() {
  if (!state.utility.problematicPageLoadFailed) return false;
  state.utility.problematicPageLoadFailed = false;
  return true;
}

async function loadNextProblematicArtistPage() {
  const summaryToken = Number(state.utility.problematicSummaryRequestToken || 0);
  const activeRequest = state.utility.problematicArtistLoadPromise;
  if (
    activeRequest
    && Number(activeRequest.problematicSummaryRequestToken || 0) === summaryToken
  ) return activeRequest;
  if (state.utility.problematicArtistHasMore === false) return null;
  const cursor = String(state.utility.problematicArtistNextCursor || '');
  const asksAgain = clearProblematicPageLoadFailure();
  let failed = false;
  const request = (async () => {
    try {
      const response = await fetch(`/utilities/problematic-files?artists=true&limit=50&cursor=${encodeURIComponent(cursor)}`, {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) {
        failed = true;
        return null;
      }
      const data = await response.json();
      if (Number(state.utility.problematicSummaryRequestToken || 0) !== summaryToken) return null;
      const { summaryItems } = validateProblematicSummaryPayload(data);
      endProblematicPageFailureStreak('artists');
      const known = new Set((state.utility.problematicArtistItems || []).map((item) => String(item?.key || '')));
      const additions = summaryItems.filter((item) => item?.key && !known.has(String(item.key)));
      const changed = additions.length > 0 || data.cursor_restarted === true;
      // An unchanged owner keeps its array, so the merged list is not built again.
      if (changed) {
        state.utility.problematicArtistItems = data.cursor_restarted === true
          ? summaryItems
          : [...(state.utility.problematicArtistItems || []), ...additions];
      }
      const hadMore = state.utility.problematicArtistHasMore;
      state.utility.problematicArtistNextCursor = String(data.next_cursor || '');
      state.utility.problematicArtistHasMore = data.has_more === true && summaryItems.length > 0;
      // The last Artist page also ends "Loading more results…".
      if ((changed || hadMore !== state.utility.problematicArtistHasMore)
          && state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) {
        renderProblematicFilesTab();
      }
      return additions;
    } catch (error) {
      console.warn('[AlbumHaven][Utilities] Problematic Files artist page failed.', error);
      failed = true;
      return null;
    } finally {
      if (state.utility.problematicArtistLoadPromise === request) state.utility.problematicArtistLoadPromise = null;
      // A list read again since owns its own pages; this page's failure is not its failure.
      if (failed && Number(state.utility.problematicSummaryRequestToken || 0) === summaryToken) noteProblematicPageLoadFailed('artists');
    }
  })();
  request.problematicSummaryRequestToken = summaryToken;
  state.utility.problematicArtistLoadPromise = request;
  if (asksAgain) renderProblematicFilesTabIfOpen();
  return request;
}

// A later page can bring in an album whose detail the search results or the Artist page already loaded. It joins
// with that detail: the open entry went back to Loading and read its detail again, and a read in between saw no
// problems (FTC-DUPES-005).
function withLoadedProblematicDetails(items) {
  const loaded = new Map([
    ...(state.utility.problematicServerSearchItems || []),
    ...(state.utility.problematicArtistItems || []),
  ].filter((item) => item?.key && item.detail_loaded === true).map((item) => [String(item.key), item]));
  return loaded.size ? items.map((item) => loaded.get(String(item?.key || '')) || item) : items;
}

async function loadNextProblematicFilesPage() {
  if (state.utility.problematicPageLoadPromise || !state.utility.problematicHasMore) return state.utility.problematicPageLoadPromise;
  const requestToken = Number(state.utility.problematicSummaryRequestToken || 0);
  const cursor = String(state.utility.problematicNextCursor || '');
  let answered = false;
  let dropped = false;
  let failed = false;
  const asksAgain = clearProblematicPageLoadFailure();
  const request = (async () => {
    try {
      const response = await fetch(`/utilities/problematic-files?limit=50&cursor=${encodeURIComponent(cursor)}`, {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) {
        failed = true;
        return null;
      }
      const data = await response.json();
      // A refresh started since (a new token) or committed since (a new cursor) owns the list now: rows read
      // after this page's cursor would skip the rows between the refreshed list's end and it (FTC-UTIL-PROBLEMS-009).
      if (Number(state.utility.problematicSummaryRequestToken || 0) !== requestToken
          || String(state.utility.problematicNextCursor || '') !== cursor) {
        dropped = true;
        return null;
      }
      const summaryItems = withLoadedProblematicDetails(
        keepSettledProblematicSaves(validateProblematicSummaryPayload(data).summaryItems),
      );
      const known = new Set((state.utility.problematicFiles || []).map((item) => String(item?.key || '')));
      const additions = summaryItems.filter((item) => item?.key && !known.has(String(item.key)));
      state.utility.problematicFiles = data.cursor_restarted === true
        ? summaryItems
        : [...(state.utility.problematicFiles || []), ...additions];
      state.utility.problematicNextCursor = String(data.next_cursor || '');
      state.utility.problematicHasMore = data.has_more === true && summaryItems.length > 0;
      state.utility.problematicFilesComplete = !state.utility.problematicHasMore;
      if (Array.isArray(data.problem_reason_types)) {
        state.utility.completeProblemReasonTypes = Array.from(new Set([
          ...(state.utility.completeProblemReasonTypes || []),
          ...data.problem_reason_types.map((reason) => String(reason || '').trim()).filter(Boolean),
        ]));
      }
      answered = true;
      endProblematicPageFailureStreak('albums');
      return additions;
    } catch (error) {
      console.warn('[AlbumHaven][Utilities] Problematic Files page failed.', error);
      failed = true;
      return null;
    } finally {
      if (state.utility.problematicPageLoadPromise === request) state.utility.problematicPageLoadPromise = null;
      // As for a dropped answer: a list read again since, or already past this cursor, owns its own pages.
      if (failed && Number(state.utility.problematicSummaryRequestToken || 0) === requestToken
          && String(state.utility.problematicNextCursor || '') === cursor) noteProblematicPageLoadFailed('albums');
      // Rendered once the page is no longer in flight, so a list still at its end asks for the next one,
      // from the current cursor when this answer was dropped (a refresh still loading renders when it lands).
      if ((answered || (dropped && !state.utility.loading)) && state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab();
    }
  })();
  state.utility.problematicPageLoadPromise = request;
  if (asksAgain) renderProblematicFilesTabIfOpen();
  return request;
}

// A search or filter read again answers with summary rows. The rows it already lists keep the details they loaded:
// without them the open entry went back to "Loading" at every refresh of the list. The open entry's own changed
// row reads its detail again behind the one shown; a row whose problems changed starts anew, as in the list.
function keepSearchedProblematicDetails(items) {
  const read = state.utility.problematicServerSearchSummaryJson || {};
  const summaries = Object.fromEntries(items.map((item) => [String(item?.key || ''), JSON.stringify(item)]));
  state.utility.problematicServerSearchSummaryJson = summaries;
  const loaded = new Map((state.utility.problematicServerSearchItems || [])
    .filter((item) => item?.detail_loaded === true || item?.musicbrainz_detail || item?.musicbrainz_correction?.corrections)
    .map((item) => [String(item.key), item]));
  const problems = (item) => JSON.stringify([...(item?.problem_reasons || [])].sort());
  let changedKey = '';
  const kept = items.map((item) => {
    const key = String(item?.key || '');
    const shown = loaded.get(key);
    if (!shown || problems(shown) !== problems(item)) return item;
    if (read[key] !== summaries[key] && key === String(state.utility.selectedProblematicKey || '')) changedKey = key;
    return shown;
  });
  return { items: kept, changedKey };
}

// One page of a search or filter (problematicServerQuery) from the server.
function problematicServerQueryUrl({ q, reasons }, cursor = '') {
  const params = new URLSearchParams({ limit: '50' });
  if (q) params.set('q', q);
  reasons.forEach((reason) => params.append('reason', reason));
  if (cursor) params.set('cursor', cursor);
  return `/utilities/problematic-files?${params}`;
}

// A search's or filter's answer is newer than the rows loaded before it: an album it lists replaces its loaded row,
// whose old problems kept the album off the filtered list (FTC-UTIL-PROBLEMS-010). As in a refresh of the list a
// loaded detail with the same problems stays, and so does the row of an album a save still running makes.
function replaceOlderProblematicRows(items) {
  const saving = new Set(Object.values(state.utility.pendingProblematicSaveTasks || {})
    .flatMap((entry) => (entry?.optimisticAlbums || []).map((album) => String(album?.key || ''))));
  const newer = new Map(items.filter((item) => item?.key && !saving.has(String(item.key)))
    .map((item) => [String(item.key), item]));
  const problems = (item) => JSON.stringify([...(item?.problem_reasons || [])].sort());
  for (const owner of ['problematicFiles', 'problematicArtistItems']) {
    const loaded = state.utility[owner] || [];
    const isOlder = (item) => newer.has(String(item?.key || '')) && !((item.detail_loaded === true || item.musicbrainz_detail)
      && problems(item) === problems(newer.get(String(item.key))));
    if (loaded.some(isOlder)) {
      state.utility[owner] = loaded.map((item) => (isOlder(item) ? newer.get(String(item.key)) : item));
    }
  }
}

function scheduleProblematicServerSearch() {
  if (problematicServerSearchTimer) clearBrowserTimeout(problematicServerSearchTimer);
  problematicServerSearchTimer = 0;
  const query = problematicServerQuery();
  state.utility.problematicServerSearchRequestToken = Number(
    state.utility.problematicServerSearchRequestToken || 0,
  ) + 1;
  if (!query.key && state.utility.problematicServerSearchSettledQuery) {
    // The album chosen from the results stays listed once the search is cleared.
    const selectedKey = String(state.utility.selectedProblematicKey || '');
    const selectedSearchItem = (state.utility.problematicServerSearchItems || [])
      .find((item) => String(item?.key || '') === selectedKey);
    if (selectedSearchItem && !(state.utility.problematicFiles || [])
      .some((item) => String(item?.key || '') === selectedKey)) {
      state.utility.problematicFiles = [...(state.utility.problematicFiles || []), selectedSearchItem];
      state.utility.pinnedProblematicKey = selectedKey;
    }
  }
  if (state.utility.problematicServerSearchSettledQuery !== query.key) {
    state.utility.problematicServerSearchItems = [];
    state.utility.problematicServerSearchSettledQuery = '';
    state.utility.problematicServerSearchHasMore = false;
    state.utility.problematicServerSearchNextCursor = '';
  }
  state.utility.problematicServerSearchPendingQuery = '';
  if (!query.key) return;
  const cached = state.utility.problematicServerSearchCache?.[query.key];
  if (cached) {
    state.utility.problematicServerSearchItems = cached.items;
    state.utility.problematicServerSearchSettledQuery = query.key;
    state.utility.problematicServerSearchHasMore = cached.hasMore;
    state.utility.problematicServerSearchNextCursor = cached.nextCursor;
    if (state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab();
    return;
  }
  state.utility.problematicServerSearchPendingQuery = query.key;
  problematicServerSearchTimer = scheduleBrowserTimeout(() => {
    problematicServerSearchTimer = 0;
    void searchProblematicFilesOnServer(query);
  }, 250);
}

async function searchProblematicFilesOnServer(query) {
  const summaryToken = Number(state.utility.problematicSummaryRequestToken || 0);
  const searchToken = Number(state.utility.problematicServerSearchRequestToken || 0);
  let data;
  try {
    const response = await fetch(problematicServerQueryUrl(query), { headers: { Accept: 'application/json' } });
    if (!response.ok) return;
    data = await response.json();
  } catch (error) {
    console.warn('[AlbumHaven][Utilities] Problematic Files search failed.', error);
    return;
  }
  // A newer query or reload supersedes this answer.
  if (problematicServerQuery().key !== query.key
    || Number(state.utility.problematicSummaryRequestToken || 0) !== summaryToken
    || Number(state.utility.problematicServerSearchRequestToken || 0) !== searchToken) return;
  state.utility.problematicServerSearchPendingQuery = '';
  state.utility.problematicServerSearchSettledQuery = query.key;
  const searched = keepSearchedProblematicDetails(keepSettledProblematicSaves(Array.isArray(data?.items) ? data.items : []));
  state.utility.problematicServerSearchItems = searched.items;
  replaceOlderProblematicRows(state.utility.problematicServerSearchItems);
  state.utility.problematicServerSearchHasMore = data?.has_more === true;
  state.utility.problematicServerSearchNextCursor = String(data?.next_cursor || '');
  rememberProblematicServerSearchAnswer();
  if (state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab();
  if (searched.changedKey) void loadProblematicAlbumDetail(searched.changedKey, true);
}

async function loadNextProblematicServerSearchPage() {
  const query = problematicServerQuery();
  if (!query.key || state.utility.problematicServerSearchSettledQuery !== query.key
      || !state.utility.problematicServerSearchHasMore) return null;
  if (state.utility.problematicServerSearchLoadPromise) return state.utility.problematicServerSearchLoadPromise;
  const summaryToken = Number(state.utility.problematicSummaryRequestToken || 0);
  const searchToken = Number(state.utility.problematicServerSearchRequestToken || 0);
  const cursor = String(state.utility.problematicServerSearchNextCursor || '');
  let answered = false;
  const request = (async () => {
    try {
      const response = await fetch(problematicServerQueryUrl(query, cursor), {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) return null;
      const data = await response.json();
      if (problematicServerQuery().key !== query.key
          || Number(state.utility.problematicSummaryRequestToken || 0) !== summaryToken
          || Number(state.utility.problematicServerSearchRequestToken || 0) !== searchToken) return null;
      const knownSearch = new Set(state.utility.problematicServerSearchItems.map((item) => String(item?.key || '')));
      const pageItems = keepSettledProblematicSaves(Array.isArray(data?.items) ? data.items : []);
      const additions = pageItems.filter((item) => item?.key && !knownSearch.has(String(item.key)));
      replaceOlderProblematicRows(pageItems);
      state.utility.problematicServerSearchItems = data?.cursor_restarted === true
        ? pageItems
        : [...state.utility.problematicServerSearchItems, ...additions];
      state.utility.problematicServerSearchNextCursor = String(data?.next_cursor || '');
      state.utility.problematicServerSearchHasMore = data?.has_more === true;
      rememberProblematicServerSearchAnswer();
      answered = true;
      return additions;
    } finally {
      if (state.utility.problematicServerSearchLoadPromise === request) {
        state.utility.problematicServerSearchLoadPromise = null;
      }
      // A filter's later pages can add no row the list does not already show (its loaded rows match), so the
      // list stays at its end: rendered once this page is no longer in flight, it asks for the next one.
      if (answered && state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab();
    }
  })();
  state.utility.problematicServerSearchLoadPromise = request;
  return request;
}

// The album a tag save still running was started from; the save decides whether it stays listed.
function problematicSaveOwnsAlbum(albumKey) {
  return Boolean(albumKey) && String(state.utility.problematicMutation?.albumKey || '') === albumKey;
}

// The album a settled save has just taken off the list, until a list read shows it evaluated.
function problematicSaveTookAlbumOff(albumKey) {
  return (state.utility.problematicSettledSaves || []).some((save) => save.originalKey === albumKey && !save.answer);
}

async function loadProblematicAlbumDetail(albumKey, force = false, options = {}) {
  const normalizedKey = String(albumKey || '').trim();
  if (!normalizedKey) return null;
  const currentAlbum = [
    ...(state.utility.problematicFiles || []),
    ...(state.utility.problematicArtistItems || []),
    ...(state.utility.problematicServerSearchItems || []),
  ].find((item) => String(item?.key || '') === normalizedKey) || null;
  if (currentAlbum?.detail_loaded === true && !force) {
    return currentAlbum;
  }
  // MusicBrainz artist rows load their own detail from the MusicBrainz API; an album row
  // listed only by its MusicBrainz labels is its own detail, and so is a CUE sheet without album.
  if ((typeof isMusicBrainzArtistProblem === 'function'
      && (isMusicBrainzArtistProblem(currentAlbum) || isMusicBrainzAlbumProblem(currentAlbum)))
    || (typeof isCueSheetProblem === 'function' && isCueSheetProblem(currentAlbum))) {
    return currentAlbum;
  }
  // An album listed only for its data correction is its own detail.
  if (typeof isMusicBrainzCorrectionProblem === 'function' && isMusicBrainzCorrectionProblem(currentAlbum)) {
    return currentAlbum;
  }
  if (currentAlbum?.detail_load_failed === true && !force) {
    return null;
  }
  const existingPromise = state.utility.detailLoadPromises?.[normalizedKey];
  if (
    existingPromise
    && Number(existingPromise.problematicDetailRequestToken || 0)
      === Number(state.utility.problematicDetailRequestToken || 0)
  ) {
    return existingPromise;
  }
  const requestToken = Number(state.utility.problematicDetailRequestToken || 0) + 1;
  state.utility.problematicDetailRequestToken = requestToken;
  const nextPromise = Promise.resolve().then(async () => {
    const startedAt = getProblematicUtilityNow();
    let requestMs = 0;
    let parseMs = 0;
    let stateCommitMs = 0;
    let responseStatus = 0;
    let loadSucceeded = false;
    let loadError = '';
    try {
      const requestStartedAt = getProblematicUtilityNow();
      const response = await fetchRetryingPendingProjection(`/utilities/problematic-files/detail?album_key=${encodeURIComponent(normalizedKey)}`, {
        headers: { Accept: 'application/json' },
      });
      requestMs = roundProblematicUtilityMs(getProblematicUtilityNow() - requestStartedAt);
      responseStatus = Number(response.status || 0);
      const parseStartedAt = getProblematicUtilityNow();
      let data;
      try {
        data = await response.json();
      } finally {
        parseMs = roundProblematicUtilityMs(getProblematicUtilityNow() - parseStartedAt);
      }
      if (responseStatus === 404 && (options.allowMissing === true || problematicSaveOwnsAlbum(normalizedKey)
        || problematicSaveTookAlbumOff(normalizedKey))) {
        return null;
      }
      if (responseStatus === 404) {
        // The listed entry is gone (its files were deleted since the list was read): its details say so from the
        // list's own row, and nothing is asked again.
        for (const owner of ['problematicFiles', 'problematicArtistItems', 'problematicServerSearchItems']) {
          state.utility[owner] = (state.utility[owner] || []).map((item) => (
            String(item?.key || '') === normalizedKey ? { ...item, detail_load_failed: true, detail_gone: true } : item));
        }
        return null;
      }
      if (!response.ok) {
        throw new Error(readProblematicPayloadError(data, 'Unable to load problematic album detail.'));
      }
      const detail = validateProblematicDetailPayload(data, normalizedKey);
      if (
        state.utility.detailLoadPromises?.[normalizedKey] !== nextPromise
        || Number(state.utility.problematicDetailRequestToken || 0) !== requestToken
        || String(state.utility.selectedProblematicKey || '') !== normalizedKey
      ) return null;
      const stateCommitStartedAt = getProblematicUtilityNow();
      for (const owner of ['problematicFiles', 'problematicArtistItems', 'problematicServerSearchItems']) {
        state.utility[owner] = (state.utility[owner] || []).map((item) => (
          String(item?.key || '') === normalizedKey
            ? {
              ...(typeof withRowMusicBrainzLabels === 'function' ? withRowMusicBrainzLabels(item, detail) : { ...item, ...detail }),
              detail_loaded: true,
              detail_load_failed: false,
            }
            : item
        ));
      }
      loadSucceeded = true;
      stateCommitMs = roundProblematicUtilityMs(getProblematicUtilityNow() - stateCommitStartedAt);
      return [
        ...(state.utility.problematicFiles || []),
        ...(state.utility.problematicArtistItems || []),
        ...(state.utility.problematicServerSearchItems || []),
      ].find((item) => String(item?.key || '') === normalizedKey) || null;
    } catch (error) {
      if (Number(state.utility.problematicDetailRequestToken || 0) !== requestToken) return null;
      loadError = String(error?.message || error || 'Unable to load problematic album detail.');
      console.error('[AlbumHaven][Utilities] Failed to load problematic album detail.', error);
      if (state.utility.detailLoadPromises?.[normalizedKey] === nextPromise) {
        for (const owner of ['problematicFiles', 'problematicArtistItems', 'problematicServerSearchItems']) {
          state.utility[owner] = (state.utility[owner] || []).map((item) => (
            String(item?.key || '') === normalizedKey
              ? { ...item, detail_load_failed: true }
              : item
          ));
        }
        showToast('Unable to load the selected problematic album.', 'error', 3200);
      }
      return null;
    } finally {
      if (state.utility.detailLoadPromises?.[normalizedKey] === nextPromise) {
        delete state.utility.detailLoadPromises[normalizedKey];
      }
      let renderMs = 0;
      if (
        Number(state.utility.problematicDetailRequestToken || 0) === requestToken
        &&
        options.render !== false
        &&
        state.utility.activeTab === 'problematic-files'
        && String(state.utility.selectedProblematicKey || '') === normalizedKey
      ) {
        const renderStartedAt = getProblematicUtilityNow();
        renderProblematicFilesTab({ preserveProblematicTree: true });
        await waitForProblematicUtilityRenderFrame();
        renderMs = roundProblematicUtilityMs(getProblematicUtilityNow() - renderStartedAt);
      }
      recordProblematicUtilityDiagnostics('detail', {
        albumKey: normalizedKey,
        ok: loadSucceeded,
        status: responseStatus,
        error: loadError || null,
        requestMs,
        parseMs,
        stateCommitMs,
        renderMs,
        totalMs: roundProblematicUtilityMs(getProblematicUtilityNow() - startedAt),
        detailLoaded: Boolean((state.utility.problematicFiles || []).find((item) => String(item?.key || '') === normalizedKey)?.detail_loaded),
      });
    }
  });
  nextPromise.problematicDetailRequestToken = requestToken;
  state.utility.detailLoadPromises[normalizedKey] = nextPromise;
  return nextPromise;
}

function isProblematicPayloadObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function readProblematicPayloadError(payload, fallback) {
  return isProblematicPayloadObject(payload) && String(payload.error || '').trim()
    ? String(payload.error).trim()
    : fallback;
}

function validateProblematicSummaryPayload(payload) {
  if (!isProblematicPayloadObject(payload)) {
    throw new Error('Problematic Files summary response must be a JSON object.');
  }
  if (payload.ok === false) {
    throw new Error(readProblematicPayloadError(payload, 'Unable to load problematic files.'));
  }
  if (!Array.isArray(payload.items)) {
    throw new Error('Problematic Files summary response must include an items array.');
  }
  if (payload.items.some((item) => !isProblematicPayloadObject(item))) {
    throw new Error('Problematic Files summary items must be JSON objects.');
  }
  if (payload.items.some((item) => item.detail_loaded !== false)) {
    throw new Error('Problematic Files summary items must be marked as not detail loaded.');
  }
  const itemKeys = new Set(payload.items.map((item) => String(item.key || '').trim()));
  if (itemKeys.has('')) {
    throw new Error('Problematic Files summary items must include non-empty keys.');
  }
  const rawOperationalItems = Array.isArray(payload.operational_items)
    ? payload.operational_items
    : [];
  if (rawOperationalItems.some((item) => !isProblematicPayloadObject(item))) {
    throw new Error('Problematic Files operational items must be JSON objects.');
  }
  const operationalItems = rawOperationalItems.map((item) => {
    const stateValue = String(item.state || '').trim();
    const rootKey = String(item.root_key || '').trim();
    if (
      ![
        'overflow',
        'reconciliation_failed',
        'root_unavailable',
        'stable_write_unavailable',
      ].includes(stateValue)
      || !/^root_[a-f0-9]{16}$/.test(rootKey)
    ) {
      throw new Error('Problematic Files operational item is invalid.');
    }
    return {
      state: stateValue,
      root_key: rootKey,
      detected_at: String(item.detected_at || ''),
      message: 'Some library changes may have been missed.',
      allowed_actions: item?.allowed_actions?.['library.refresh'] === true
        ? { 'library.refresh': true }
        : {},
    };
  });
  const initialDetailValue = payload.initial_detail;
  if (initialDetailValue === undefined || initialDetailValue === null) {
    return { summaryItems: payload.items, initialDetail: null, operationalItems };
  }
  if (!isProblematicPayloadObject(initialDetailValue)) {
    throw new Error('Problematic Files initial detail must be a JSON object or null.');
  }
  const initialDetailKey = String(initialDetailValue.key || '').trim();
  if (!initialDetailKey || !itemKeys.has(initialDetailKey)) {
    throw new Error('Problematic Files initial detail key must match a summary item.');
  }
  return {
    summaryItems: payload.items,
    initialDetail: validateProblematicDetailPayload(initialDetailValue, initialDetailKey),
    operationalItems,
  };
}

// Album Details opens a track's album directly: waiting for the complete list
// took tens of seconds on a large library whenever the album was off page one.
async function loadProblematicAlbumDetailForTrackPath(trackPath) {
  const path = String(trackPath || '').trim();
  if (!path) return null;
  try {
    const response = await fetch(`/utilities/problematic-files/detail?track_path=${encodeURIComponent(path)}`, {
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) return null;
    const data = await response.json();
    return validateProblematicDetailPayload(data, String(data?.key || '').trim());
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to load the problematic album for a track.', error);
    return null;
  }
}

function validateProblematicDetailPayload(payload, requestedKey) {
  if (!isProblematicPayloadObject(payload)) {
    throw new Error('Problematic Files detail response must be a JSON object.');
  }
  if (payload.ok === false) {
    throw new Error(readProblematicPayloadError(payload, 'Unable to load problematic album detail.'));
  }
  const responseKey = String(payload.key || '').trim();
  if (!responseKey || responseKey !== requestedKey) {
    throw new Error('Problematic Files detail response key does not match the requested album.');
  }
  if (payload.detail_loaded !== true) {
    throw new Error('Problematic Files detail response must be marked as detail loaded.');
  }
  const requiredArrayFields = [
    'tracks',
    'repair_preview_rows',
    'track_problem_rows',
    'problematic_track_paths',
  ];
  const invalidArrayField = requiredArrayFields.find((field) => !Array.isArray(payload[field]));
  if (invalidArrayField) {
    throw new Error(`Problematic Files detail response must include a ${invalidArrayField} array.`);
  }
  return payload;
}

function getProblematicUtilityNow() {
  if (typeof window?.performance?.now === 'function') {
    return window.performance.now();
  }
  return Date.now();
}

function roundProblematicUtilityMs(value) {
  return Math.round(Number(value || 0) * 100) / 100;
}

function buildProblematicUtilityDiagnosticsStore() {
  const existing = state.utility.problematicDiagnostics;
  if (existing && typeof existing === 'object') {
    if (!existing.detailLoads || typeof existing.detailLoads !== 'object') {
      existing.detailLoads = {};
    }
    return existing;
  }
  state.utility.problematicDiagnostics = {
    summaryLoad: null,
    detailLoads: {},
    lastDetailLoad: null,
  };
  return state.utility.problematicDiagnostics;
}

function recordProblematicUtilityDiagnostics(kind, payload) {
  const diagnostics = buildProblematicUtilityDiagnosticsStore();
  const normalizedPayload = {
    ...payload,
    recordedAt: new Date().toISOString(),
  };
  if (kind === 'summary') {
    diagnostics.summaryLoad = normalizedPayload;
  } else if (kind === 'detail') {
    const albumKey = String(normalizedPayload.albumKey || '');
    if (albumKey) {
      diagnostics.detailLoads[albumKey] = normalizedPayload;
    }
    diagnostics.lastDetailLoad = normalizedPayload;
  }
  console.info('[AlbumHaven][Utilities][Diagnostics]', {
    kind,
    ...normalizedPayload,
  });
  return normalizedPayload;
}

function waitForProblematicUtilityRenderFrame() {
  return new Promise((resolve) => {
    scheduleBrowserAnimationFrame(() => {
      scheduleBrowserAnimationFrame(() => {
        scheduleBrowserAnimationFrame(resolve);
      });
    });
  });
}

async function fetchCoverForAlbum(album, options = {}) {
  if (!album) {
    showToast('No album selected for cover fetch.', 'error', 3200);
    return;
  }
  try {
    console.log('[AlbumHaven][Covers] Starting manual single cover fetch.', {
      albumArtist: album.album_artist || '',
      albumName: album.name || album.album || '',
      year: album.year || null,
      trackCount: Array.isArray(album.tracks) ? album.tracks.length : 0,
      options,
    });
    const response = await fetch('/utilities/fetch-cover', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ album }),
    });
    const data = await response.json().catch(() => ({}));
    console.log('[AlbumHaven][Covers] Manual single cover fetch HTTP response.', {
      status: response.status,
      ok: response.ok,
      body: data,
    });
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to fetch cover art');
    }
    console.log('[AlbumHaven][Covers] Manual single cover fetch response:', data);
    const updatedAlbums = Array.isArray(data.updated_albums)
      ? data.updated_albums
      : [data.updated_album].filter(Boolean);
    if (Number(data.downloaded_count || 0) > 0) {
      markAlbumCoverRefsFresh(updatedAlbums);
      window.AlbumHavenAppCopy?.forgetCovers(updatedAlbums.map(updated => updated.cover_ref));
    }
    applyUpdatedAlbumsToCurrentView(updatedAlbums, { originalAlbum: album, preserveScroll: true, preserveGrouping: true });
    updateTrackModalIfStillShowingAlbum(album, updatedAlbums);
    if (options.refreshProblematicFiles !== false) {
      await loadProblematicFiles(true);
    }
    showToast(
      Number(data.downloaded_count || 0) > 0
        ? 'Cover art updated.'
        : (data.job_result?.message
          || `Cover was not updated${data.job_result?.reason ? `: ${String(data.job_result.reason).replaceAll('_', ' ')}` : ''}.`),
      Number(data.downloaded_count || 0) > 0 ? 'success' : 'error',
      3200,
    );
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to fetch cover art.', error);
    showToast(error.message || 'Failed to fetch cover art.', 'error', 3200);
  }
}

async function fetchCoverForProblematicAlbum(album) {
  await fetchCoverForAlbum(album, { refreshProblematicFiles: true });
}

let duplicateCopyRemovalBusy = false;
async function performDuplicateCopyRemoval(album, copy) {
  const albumKey = String(album?.key || '').trim();
  const copyRef = String(copy?.copy_ref || '').trim();
  if (!albumKey || !copyRef || duplicateCopyRemovalBusy) return false;
  duplicateCopyRemovalBusy = true;
  let removedEntry = null;
  try {
    const previewResponse = await fetch(
      `/utilities/problematic-files/duplicate-copy-preview?album_key=${encodeURIComponent(albumKey)}&copy_ref=${encodeURIComponent(copyRef)}`,
      { headers: { Accept: 'application/json' } },
    );
    const previewPayload = await previewResponse.json().catch(() => ({}));
    if (!previewResponse.ok || !previewPayload.ok) {
      throw new Error(previewPayload.error || 'Unable to preview duplicate-copy removal.');
    }
    const preview = previewPayload.preview || {};
    const folderName = String(preview.folder_name || copy.folder_name || `Copy ${copy.copy_number || ''}`).trim();
    const survivingCopies = Number(preview.surviving_copy_count || 0);
    const files = (count, kind) => `${count} ${kind} ${count === 1 ? 'file' : 'files'}`;
    // The dialog opens from the library's stored folder counts; the folder is checked on disk only when the
    // delete is confirmed. Until the one-time count reaches this folder, its other files are not numbered.
    const counted = Number.isInteger(preview.folder_audio_file_count) && Number.isInteger(preview.folder_other_file_count);
    const contents = counted
      ? `${files(preview.folder_audio_file_count, 'audio')}${preview.folder_other_file_count ? ` and ${files(preview.folder_other_file_count, 'other')}` : ''}`
      : `${files(Number(preview.indexed_audio_file_count || 0), 'audio')} and every other file in it`;
    const counting = !counted && preview.folder_counting
      ? ` Other files are still being counted (${Number(preview.folder_counting.folders_counted || 0)} folders so far).`
      : '';
    // A copy holding songs the remaining copy lacks offers to copy those music files first.
    const extraFiles = Array.isArray(preview.extra_files) ? preview.extra_files.map(String) : [];
    const extraTarget = String(preview.extra_target_folder || '').trim();
    let copyExtraFiles = false;
    if (extraFiles.length) {
      const many = extraFiles.length > 1;
      copyExtraFiles = await showAppFormDialog({
        title: `Copy the extra ${many ? 'files' : 'file'} to the remaining folder?`,
        description: `The remaining copy is in "${extraTarget}".`,
        contentHtml: buildUtilityCompactTable({
          id: 'duplicate-copy-extra-files', ariaLabel: 'Extra music files',
          headers: 'screen-reader', density: 'compact', frame: 'outline', overflow: 'none',
          columns: 'minmax(0,1fr)', columnsConfig: [{ key: 'file', label: 'File' }],
          rows: extraFiles.map((name, index) => ({ key: String(index + 1), cells: { file: escapeHtml(name) } })),
        }),
        submitLabel: 'Yes',
        cancelLabel: 'No',
      }) === true;
    }
    const copied = copyExtraFiles
      ? ` ${extraFiles.length} extra music ${extraFiles.length === 1 ? 'file is' : 'files are'} copied to "${extraTarget}" first.`
      : '';
    const confirmed = await showAppConfirmDialog({
      title: 'Delete duplicate copy?',
      message: `Delete the folder "${folderName}" with its ${contents}? This cannot be undone; ${survivingCopies} other ${survivingCopies === 1 ? 'copy remains' : 'copies remain'}.${counting}${copied}`,
      cancelLabel: 'Cancel',
      acceptLabel: 'Delete copy',
      danger: true,
    });
    if (!confirmed) return false;
    // Owner 2026-11-16: the album leaves the list at once and a loader takes its place while the copy is deleted.
    // The entry, its loaded detail and its place are kept, so a failed delete puts them back (DUP-COPY-DELETE-01).
    const priorFiles = state.utility.problematicFiles || [];
    const removedIndex = priorFiles.findIndex((item) => String(item?.key || '') === albumKey);
    removedEntry = removedIndex < 0 ? null : { item: priorFiles[removedIndex], index: removedIndex,
      selected: String(state.utility.selectedProblematicKey || '') === albumKey };
    state.utility.problematicFiles = priorFiles.filter((item) => String(item?.key || '') !== albumKey);
    if (removedEntry?.selected) state.utility.selectedProblematicKey = '';
    state.utility.duplicateCopyRemovalPending = { albumKey };
    if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
    // Copies rated differently ask which rating to keep first; Cancel there deletes nothing.
    const sent = await sendWithRatingChoice(extra => fetch('/utilities/problematic-files/duplicate-copy-remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({
        album_key: albumKey,
        copy_ref: copyRef,
        confirmation_ref: String(preview.confirmation_ref || ''),
        confirmed: true,
        ...(extraFiles.length ? { copy_extra_files: copyExtraFiles } : {}),
        ...extra,
      }),
    }), { album });
    if (!sent) throw Object.assign(new Error(''), { ratingChoiceCancelled: true });
    const { response, payload } = sent;
    if (!response.ok || !payload.ok) {
      throw new Error(payload.error || 'Unable to delete the duplicate copy.');
    }
    state.utility.duplicateCopyRemovalPending = null;
    await loadProblematicFiles(true);
    if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
    showToast(
      payload.cleanup_pending ? payload.message : 'Duplicate copy deleted.',
      payload.cleanup_pending ? 'error' : 'success',
      4000,
    );
    // The gallery catches up in the background; the deletion's result never waits for it.
    void Promise.resolve(fetchAndRender(buildApiUrl(state.view), true)).catch(() => {});
    return true;
  } catch (error) {
    if (!error?.ratingChoiceCancelled) {
      console.error('[AlbumHaven][Utilities] Failed to delete duplicate copy.', error);
      showToast(error.message || 'Unable to delete the duplicate copy.', 'error', 4000);
    }
    if (state.utility.duplicateCopyRemovalPending) {
      // Nothing changed on the server: the entry returns to its place from memory, selected again unless
      // another entry was opened meanwhile, with its loaded detail. No list or detail request is sent.
      state.utility.duplicateCopyRemovalPending = null;
      const current = state.utility.problematicFiles || [];
      if (removedEntry && !current.some((item) => String(item?.key || '') === albumKey)) {
        state.utility.problematicFiles = [
          ...current.slice(0, removedEntry.index), removedEntry.item, ...current.slice(removedEntry.index),
        ];
      }
      if (removedEntry?.selected && !state.utility.selectedProblematicKey) state.utility.selectedProblematicKey = albumKey;
      if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
    }
    return false;
  } finally {
    duplicateCopyRemovalBusy = false;
  }
}

// A disc's track numbers as the dialog lists them: runs joined ("1–12, 14").
function albumCombineTrackRuns(numbers) {
  const runs = [];
  for (const number of numbers) {
    const last = runs.at(-1);
    if (last && number === last[1] + 1) last[1] = number;
    else runs.push([number, number]);
  }
  return runs.map(([first, end]) => (first === end ? `${first}` : `${first}–${end}`)).join(', ');
}

function postAlbumCombine(body) {
  return fetch('/utilities/problematic-files/album-combine', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
  });
}

// The confirm dialog of an edition's Combine, from the server's preview: what moves where, the album the files
// become, and each disc's resulting track numbers. Null (with a toast) when the server refuses the plan.
async function albumEditionCombineDialog(albumKey, keepRef) {
  let preview = null;
  try {
    const response = await postAlbumCombine({ album_key: albumKey, keep_ref: keepRef, edition: true, confirmed: false });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok || !payload.preview) throw new Error(payload.error || 'Unable to combine the albums.');
    preview = payload.preview;
  } catch (error) {
    showToast(error.message || 'Unable to combine the albums.', 'error', 4000);
    return null;
  }
  const files = Number(preview.moved || 0);
  const discs = Number(preview.total_discs || 0);
  const numbers = (preview.discs || []).map(disc => `disc ${disc.disc_number}: ${albumCombineTrackRuns(disc.track_numbers || [])}`).join('; ');
  return {
    title: 'Combine the albums of this edition?',
    message: `Move ${files} music ${files === 1 ? 'file' : 'files'} into "${preview.kept_folder}" and make the albums one album, "${preview.title}", with ${discs} ${discs === 1 ? 'disc' : 'discs'}? Every file takes that album title, its disc number and the disc count. Track numbers: ${numbers}. Folders left empty are removed.`,
  };
}

// An edition Combine's tag saves, followed to their end: null once every album's tags are written, else the
// reason (naming the album whose save failed). Polled while the job runs; never left at "being written".
async function followAlbumCombineTags(jobId) {
  for (;;) {
    let job;
    try {
      const response = await fetch(`/utilities/album-combine-tags/${encodeURIComponent(jobId)}`, { headers: { Accept: 'application/json' } });
      job = await response.json().catch(() => ({}));
      if (!response.ok || !job.ok) return job.error || 'Unable to follow the Combine. Refresh Problematic Files.';
    } catch (error) {
      return error.message || 'Unable to follow the Combine. Refresh Problematic Files.';
    }
    if (!job.running) return job.error || null;
    await waitForBrowserTimeout(500);
  }
}

// Combine: the other folders' music files move into the kept folder, named like its files, and folders left
// empty go. The server re-reads the album's folders and moves nothing when they changed or a name is taken.
// An edition's Combine asks the server for its plan first, and sends edition: true.
async function performAlbumFolderCombine(album, keptFolder) {
  const albumKey = String(album?.key || '').trim();
  const keepRef = String(keptFolder?.copy_ref || '').trim();
  if (!albumKey || !keepRef || state.utility.albumCombinePending) return false;
  const edition = album.folder_review_edition === true;
  let dialog;
  if (edition) {
    dialog = await albumEditionCombineDialog(albumKey, keepRef);
    if (!dialog) return false;
  } else {
    const others = (album.folder_review || []).filter(folder => folder !== keptFolder);
    const files = others.reduce((total, folder) => total + Number(folder.track_count || 0), 0);
    const keptPath = String(keptFolder.folder_path || keptFolder.folder_name || '').trim();
    dialog = {
      title: 'Combine album folders?',
      message: `Move ${files} music ${files === 1 ? 'file' : 'files'} from ${others.length} other ${others.length === 1 ? 'folder' : 'folders'} into "${keptPath}" and rename ${files === 1 ? 'it' : 'them'} like its files? Folders left empty are removed.`,
    };
  }
  const confirmed = await showAppConfirmDialog({ ...dialog, cancelLabel: 'Cancel', acceptLabel: 'Combine' });
  if (!confirmed) return false;
  state.utility.albumCombinePending = { albumKey };
  if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
  try {
    // Folders or albums rated differently ask which rating to keep first; Cancel there moves nothing.
    const sent = await sendWithRatingChoice(
      extra => postAlbumCombine({ album_key: albumKey, keep_ref: keepRef, ...(edition ? { edition: true } : {}), confirmed: true, ...extra }),
      { album });
    if (!sent) {
      state.utility.albumCombinePending = null;
      if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
      return false;
    }
    const { response, payload } = sent;
    if (!response.ok || !payload.ok) throw new Error(payload.error || 'Unable to combine the album folders.');
    state.utility.albumCombine = null;
    // The files moved; an edition's tags are written next, one album after another, and followed to their end.
    let tagsFailed = null;
    if (edition && payload.tags_job) {
      showToast('Albums combined; their tags are being written.', 'info', 8000);
      tagsFailed = await followAlbumCombineTags(payload.tags_job);
    }
    state.utility.albumCombinePending = null;
    await loadProblematicFiles(true);
    if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
    // The gallery catches up in the background; the result never waits for it.
    void Promise.resolve(fetchAndRender(buildApiUrl(state.view), true)).catch(() => {});
    if (tagsFailed) {
      showToast(tagsFailed, 'error', 8000);
      return false;
    }
    const kept = Number(payload.kept_folder_count || 0);
    const done = edition ? 'Albums combined.' : 'Album folders combined.';
    showToast(`${done}${kept ? ` ${kept} ${kept === 1 ? 'folder still holds' : 'folders still hold'} other files.` : ''}`, 'success', 4000);
    return true;
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to combine album folders.', error);
    state.utility.albumCombinePending = null;
    if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
    showToast(error.message || 'Unable to combine the album folders.', 'error', 4000);
    return false;
  }
}

async function performAlbumMove(album, action, options = {}) {
  if (!album) {
    showToast('No album selected for move.', 'error', 3200);
    return false;
  }
  const actionConfig = getAlbumMoveActionConfig(album, action);
  if (!actionConfig?.available) {
    const blockedReason = actionConfig?.blockedReasons?.[0] || 'This move action is no longer available.';
    showToast(blockedReason, 'error', 3200);
    return false;
  }
  if (!options.skipConfirm && !showBrowserConfirm(buildAlbumMoveConfirmMessage(album, actionConfig))) {
    return false;
  }

  try {
    const response = await fetch('/utilities/move-album', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        confirmed: true,
        album_key: String(album.key || ''),
        action: actionConfig.action,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to move album');
    }

    const updatedAlbums = Array.isArray(data.updated_albums)
      ? data.updated_albums.filter(Boolean)
      : [data.updated_album].filter(Boolean);
    updateTrackModalIfStillShowingAlbum(album, updatedAlbums);
    if (state.utility.loaded || data.updated_problematic_album !== undefined) {
      applyRepairResultToProblematicFiles(album, data.updated_problematic_album || null);
    }
    const requiresViewRefresh = data.requires_view_refresh !== undefined
      ? Boolean(data.requires_view_refresh)
      : Boolean(data.move_task?.requires_view_refresh ?? true);
    if (requiresViewRefresh) {
      await fetchAndRender(buildApiUrl(state.view), false, { preserveScroll: true });
    }
    showToast(`Album moved to ${actionConfig.targetLabel}.`, 'success', 3200);
    return true;
  } catch (error) {
    console.error('[AlbumHaven][Utilities] Failed to move album.', error);
    showToast(error.message || 'Failed to move album.', 'error', 3200);
    return false;
  }
}

async function fetchUnsuccessfulAlbumCovers() {
  // An open Library menu keeps its rows, so this row can outlive the idle library it was shown for.
  if (state.status?.covers_in_progress) {
    showToast('Album cover scan is already running.', 'info', 2200);
    return false;
  }
  const previousStatus = { ...state.status };
  const statusAction = claimLibraryStatusAction(true);
  statusAction.coverPreparation = true;
  try {
    console.log('[AlbumHaven][Covers] Starting manual bulk cover fetch.');
    startStatusIndicatorImmediately({
      covers_in_progress: true,
      covers_cancelable: false,
      covers_phase: 'preparing',
      covers_run_mode: 'manual-bulk',
      covers_outcome: '',
      covers_elapsed_seconds: null,
      covers_estimated_remaining_seconds: null,
      covers_processed: 0,
      covers_completed: 0,
      covers_spotify_quota_exceeded: false,
      covers_total: 0,
      covers_downloaded: 0,
      covers_current_folder: '',
    });
    scheduleStatusPoll(250);
    const response = await fetch('/utilities/fetch-covers-unsuccessful', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force_search: true }),
    });
    const data = await response.json().catch(() => ({}));
    console.log('[AlbumHaven][Covers] Manual bulk cover fetch HTTP response.', {
      status: response.status,
      ok: response.ok,
      queuedCount: data.queued_count,
      currentFolder: data.current_folder,
      queuedAfterIndexing: data.queued_after_indexing,
      processed: data.processed_count,
      downloaded: data.downloaded_count,
      failed: data.failed_count,
      mode: data.mode,
      started: data.started,
      alreadyRunning: data.already_running,
      forceSearchUsed: data.force_search_used,
      sampleJobResults: Array.isArray(data.job_results) ? data.job_results.slice(0, 10) : [],
    });
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to fetch album covers');
    }
    if (!settleLibraryStatusAction(statusAction)) return;
    if (data.queued_after_indexing) {
      updateStatusIndicator({
        ...state.status,
        scan_in_progress: true,
        scan_processed: Number(state.status?.scan_processed || 0),
        scan_total: Number(state.status?.scan_total || 0),
        covers_in_progress: false,
        covers_cancelable: false,
        covers_processed: 0,
        covers_completed: 0,
        covers_spotify_quota_exceeded: false,
        covers_total: 0,
        covers_downloaded: 0,
        covers_current_folder: '',
        pending_cover_refresh_after_scan: true,
      });
      state.wasPollingBusy = true;
      scheduleStatusPoll(250);
      return;
    }
    updateStatusIndicator({
      ...state.status,
      covers_in_progress: true,
      covers_cancelable: true,
      covers_phase: 'fetching',
      covers_run_mode: 'manual-bulk',
      covers_processed: 0,
      covers_completed: 0,
      covers_spotify_quota_exceeded: false,
      covers_total: Number(data.queued_count || 0),
      covers_downloaded: 0,
      covers_current_folder: String(data.current_folder || ''),
      pending_cover_refresh_after_scan: false,
    });
    if (data.already_running) {
      state.wasCoverPollingBusy = true;
      scheduleStatusPoll(250);
      return;
    }
    state.wasCoverPollingBusy = true;
    scheduleStatusPoll(250);
  } catch (error) {
    if (settleLibraryStatusAction(statusAction)) updateStatusIndicator(previousStatus);
    console.error('[AlbumHaven][Utilities] Failed to fetch unresolved album covers.', error);
    showToast(error.message || 'Failed to fetch album covers.', 'error', 3200);
  }
}

async function cancelAlbumCoverScan() {
  // An open Library menu keeps its rows, so this row can outlive the cover scan it was shown for.
  if (!state.status?.covers_in_progress) {
    showToast('No album cover scan is running.', 'info', 2200);
    return false;
  }
  const previousStatus = { ...state.status };
  const statusAction = claimLibraryStatusAction(false);
  let cancellationStatus = null;
  try {
    console.log('[AlbumHaven][Covers] Cancelling bulk cover fetch.');
    updateStatusIndicator({
      ...state.status,
      covers_in_progress: false,
      covers_cancelable: false,
      covers_current_folder: '',
      pending_cover_refresh_after_scan: false,
    });
    cancellationStatus = state.status;
    const response = await fetch('/utilities/cancel-cover-scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    });
    const data = await response.json().catch(() => ({}));
    console.log('[AlbumHaven][Covers] Cancel bulk cover fetch response.', {
      status: response.status,
      ok: response.ok,
      cancelled: data.cancelled,
      coversInProgress: data.covers_in_progress,
    });
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to cancel album cover scan');
    }
    settleLibraryStatusAction(statusAction);
  } catch (error) {
    if (settleLibraryStatusAction(statusAction) && state.status === cancellationStatus) {
      updateStatusIndicator(previousStatus);
    }
    console.error('[AlbumHaven][Utilities] Failed to cancel album cover scan.', error);
    showToast(error.message || 'Failed to cancel album cover scan.', 'error', 3200);
  }
}


async function loadUtilityRules(force = false) {
  if (state.utility.rulesLoading) return state.utility.rulesLoadPromise;
  if (state.utility.rulesLoaded && !force) {
    renderUtilityModalContent();
    return;
  }
  const mutationRevision = typeof readProblemExclusionMutationRevision === 'function'
    ? readProblemExclusionMutationRevision()
    : 0;
  state.utility.rulesLoading = true;
  state.utility.rulesLoadFailed = false;
  renderUtilityModalContent();
  state.utility.rulesLoadPromise = (async () => {
    try {
      const response = await fetch('/utilities/rules', { headers: { Accept: 'application/json' } });
      const data = await response.json();
      if (
        typeof readProblemExclusionMutationRevision === 'function'
        && readProblemExclusionMutationRevision() !== mutationRevision
      ) return;
      state.utility.rules = mergePendingProblemExclusionRules(
        Array.isArray(data.rules) ? data.rules : [],
      );
      // 6.5 (11-24): Ignore or Unignore changes a held publication kept back and the drain could not apply.
      state.utility.failedIgnoredRepairs = Array.isArray(data.failed_ignored_repairs) ? data.failed_ignored_repairs : [];
      if (Array.isArray(data.ignored_version_keys)) {
        mergeViewPayload({
          ignored_version_keys: data.ignored_version_keys,
        }, { trackSidebarReveal: false });
      }
      state.utility.rulesLoaded = true;
    } catch (error) {
      console.error('[AlbumHaven][Utilities] Failed to load rules.', error);
      state.utility.rulesLoadFailed = true;
      state.utility.rules = mergePendingProblemExclusionRules([]);
      showToast('Unable to load utility rules.', 'error', 3200);
    } finally {
      state.utility.rulesLoading = false;
      state.utility.rulesLoadPromise = null;
      renderUtilityModalContent();
    }
  })();
  return state.utility.rulesLoadPromise;
}

// `background`: a live change from elsewhere refreshes the saved loops in place. The list keeps its expanded
// groups, selection and detail view and shows no loading state, as it does without live updates.
async function loadUtilityLoops(force = false, { background = false } = {}) {
  const utility = state.utility;
  // A load under way answers a second request, except an open of the tab during a background refresh: that
  // load shows its own loading text and list, and the refresh's answer, no longer current, is dropped.
  if (utility.loopsLoading && !(force && !background && utility.loopsLoadBackground)) return utility.loopsLoadPromise;
  if (utility.loopsLoaded && utility.loopsActionProjectionLoaded === true && !force) {
    renderUtilityModalContent();
    return;
  }
  const generation = Number(utility.loopDataGeneration || 0) + 1;
  utility.loopDataGeneration = generation;
  const mutationGeneration = Number(utility.loopMutationGeneration || 0);
  const isCurrent = () => state.utility === utility
    && Number(utility.loopDataGeneration || 0) === generation
    && Number(utility.loopMutationGeneration || 0) === mutationGeneration;
  utility.loopsLoading = true;
  utility.loopsLoadBackground = background;
  const errorShown = Boolean(utility.loopsLoadError);
  utility.loopsLoadError = '';
  if (!background) renderUtilityModalContent();
  let alreadyShown = false;
  const loadPromise = (async () => {
    try {
      const response = await fetch('/utilities/loops', { headers: { Accept: 'application/json' } });
      const data = await response.json();
      if (!isCurrent()) return;
      if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to load saved loops');
      alreadyShown = background && !errorShown && utilityLoopsPayloadShown(utility, data);
      if (alreadyShown) return;
      utility.allowedActions = { ...(utility.allowedActions || {}) };
      for (const action of ['library.loops.read', 'library.loops.create', 'library.loops.delete', 'library.loops.reorder']) {
        utility.allowedActions[action] = data.allowed_actions?.[action] === true;
      }
      utility.loopsActionProjectionLoaded = true;
      state.loopCreateAllowed = utility.allowedActions['library.loops.create'] === true;
      if (typeof syncLoopCreateCapability === 'function') syncLoopCreateCapability();
      utility.loops = Array.isArray(data.loops) ? data.loops : [];
      utility.loopsLoaded = true;
      const groupedLoops = groupUtilityLoops(utility.loops || []);
      const keptGroup = groupedLoops.find(group => String(group.key || '') === String(utility.selectedLoopGroupKey || ''));
      if (background) {
        const collapsed = utility.collapsedLoopGroups || {};
        utility.collapsedLoopGroups = Object.fromEntries(groupedLoops
          .map(group => String(group?.key || ''))
          .filter(Boolean)
          .map(groupKey => [groupKey, Object.hasOwn(collapsed, groupKey) ? collapsed[groupKey] : true]));
      } else {
        collapseAllUtilityLoopGroups();
      }
      const selectedGroup = keptGroup || groupedLoops[0];
      utility.selectedLoopGroupKey = String(selectedGroup?.key || '');
      const keptLoop = (selectedGroup?.loops || []).some(loop => String(loop.id || '') === String(utility.selectedLoopId || ''));
      if (!keptLoop) {
        utility.selectedLoopId = String(selectedGroup?.loops?.[0]?.id || '');
      }
      if (!background || !keptGroup || !keptLoop) utility.selectedLoopDetailMode = 'group';
    } catch (error) {
      if (!isCurrent()) return;
      console.error('[AlbumHaven][Loops] Failed to load loops.', error);
      utility.loopsLoadError = 'Unable to load saved loops. Reopen the Loops tab to retry.';
      showToast('Unable to load saved loops.', 'error', 3200);
    } finally {
      // "Loading loops..." drawn while this load ran (Settings reopened during a background refresh) is
      // replaced when it ends, even by an answer it drops as unchanged or superseded by a save.
      let loadingShown = false;
      if (utility.loopsLoadPromise === loadPromise) {
        utility.loopsLoading = false;
        utility.loopsLoadPromise = null;
        loadingShown = utility.loopsLoadingShown === true;
        utility.loopsLoadingShown = false;
      }
      if (state.utility === utility && utility.activeTab === 'loops'
          && ((isCurrent() && !alreadyShown) || loadingShown)) renderUtilityModalContent();
    }
  })();
  utility.loopsLoadPromise = loadPromise;
  return loadPromise;
}

// The Loops tab drew its loading text: the load under way redraws the tab when it ends.
function noteUtilityLoopsLoadingShown() {
  state.utility.loopsLoadingShown = true;
}

// The loops and actions a background load read are the ones on screen (the live event of this tab's own drag or
// delete): redrawing would replace every loop's audio and stop the loop that is playing, as main never does.
function utilityLoopsPayloadShown(utility, data) {
  const canonical = value => JSON.stringify(value, (key, item) => (item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map(name => [name, item[name]])) : item));
  const actions = ['library.loops.read', 'library.loops.create', 'library.loops.delete', 'library.loops.reorder'];
  return utility.loopsLoaded === true
    && actions.every(action => (utility.allowedActions?.[action] === true) === (data.allowed_actions?.[action] === true))
    && canonical(utility.loops || []) === canonical(Array.isArray(data.loops) ? data.loops : []);
}

function normalizeUtilityLogHistoryRevision(value) {
  return String(value ?? '').trim();
}

async function loadUtilityLogHistory(force = false) {
  const controller = getUtilityLogHistoryController();
  if (state.utility.logHistoryLoaded && !force) {
    // Opened again: what was read stays on screen while the list of entries is read anew, so one recorded meanwhile is
    // in it. The captured console keeps what it shows and says when there is more.
    renderUtilityLogHistory();
    await controller.refreshNavigation().catch(() => {});
    return { revision: controller.getState().revision };
  }
  if (controller.getState().loading) return state.utility.logHistoryLoadPromise;
  const owner = state.utility;
  owner.logHistoryLoadPromise = controller.refresh().then(() => ({ revision: controller.getState().revision })).catch(() => null).finally(() => { owner.logHistoryLoadPromise = null; });
  return owner.logHistoryLoadPromise;
}

async function syncUtilityLogHistoryRevision(revision) {
  state.utility.logHistoryTargetRevision = normalizeUtilityLogHistoryRevision(revision);
  state.utility.logHistoryController?.markStale(revision);
  return { revision: state.utility.logHistoryRevision };
}

const LASTFM_SUBMIT_ERROR = 'Album Haven could not submit pending Last.fm scrobbles.';
// While the server sends queued scrobbles, the page rereads the pending count.
const LASTFM_SUBMISSION_POLL_MS = 2000;
// A run whose count stops moving for a minute is left to the server; Submit becomes available again.
const LASTFM_SUBMISSION_MAX_UNCHANGED_POLLS = 30;

function ensureLastfmScrobbleState() {
  state.utility.lastfmScrobbles = state.utility.lastfmScrobbles || {
    summary: null, loading: false, submitting: false, loadPromise: null, requestGeneration: 0, followToken: 0,
  };
  state.utility.lastfmScrobbles.requestGeneration = Number(state.utility.lastfmScrobbles.requestGeneration || 0);
  state.utility.lastfmScrobbles.followToken = Number(state.utility.lastfmScrobbles.followToken || 0);
  return state.utility.lastfmScrobbles;
}

function invalidateLastfmScrobbleSummary() {
  const owner = ensureLastfmScrobbleState();
  owner.requestGeneration += 1;
  owner.followToken += 1;
  owner.summary = null;
  owner.preSubmitSummary = null;
  owner.rememberedTotal = null;
  owner.refreshingTotal = false;
  owner.loading = false;
  owner.loadPromise = null;
  owner.submitting = false;
  return owner;
}

// Owner (2026-11-21): Submit shows the expected result at once (every pending scrobble
// sent); the worker's actual saved numbers replace it when the run ends, and a failed
// run rolls back to the numbers shown before Submit.
function applyOptimisticLastfmSubmission(owner) {
  const before = owner.summary;
  if (!before) return;
  const pending = Number(before.pending) || 0;
  owner.preSubmitSummary = { ...before };
  owner.summary = {
    ...before,
    scrobbled: (Number(before.scrobbled) || 0) + pending,
    lastfm_total: before.lastfm_total == null ? null : Number(before.lastfm_total) + pending,
    pending: 0,
  };
}

function rollBackOptimisticLastfmSubmission(owner) {
  if (owner.preSubmitSummary) owner.summary = owner.preSubmitSummary;
  owner.preSubmitSummary = null;
}

function isLastfmSubmissionActive(payload) {
  return ['queued', 'running'].includes(String(payload?.submission?.state || ''));
}

function normalizeLastfmScrobbleSummary(payload, fallback = {}) {
  const nonnegativeInteger = (value, defaultValue = 0) => {
    const parsed = Number(value);
    return Number.isInteger(parsed) && parsed >= 0 ? parsed : defaultValue;
  };
  const hasProviderTotal = Object.prototype.hasOwnProperty.call(payload || {}, 'lastfm_total');
  const providerTotal = hasProviderTotal ? payload.lastfm_total : fallback.lastfm_total;
  const hasPending = Object.prototype.hasOwnProperty.call(payload || {}, 'pending');
  const pending = hasPending ? payload.pending : payload?.pending_after;
  return {
    scrobbled: nonnegativeInteger(
      payload?.scrobbled,
      nonnegativeInteger(fallback.scrobbled, nonnegativeInteger(fallback.listen_history_count)),
    ),
    lastfm_total: providerTotal == null ? null : nonnegativeInteger(providerTotal, null),
    pending: nonnegativeInteger(
      pending,
      nonnegativeInteger(fallback.pending, nonnegativeInteger(fallback.pending_scrobble_count)),
    ),
    // Listens Last.fm can no longer take; a submission pass leaves the count as it was.
    too_old: nonnegativeInteger(payload?.too_old, nonnegativeInteger(fallback.too_old)),
    // Full plays, Partial plays and Total listening time, refreshed with the counts they sit beside.
    playback_statistics: Object.prototype.hasOwnProperty.call(payload || {}, 'playback_statistics')
      ? payload.playback_statistics
      : fallback.playback_statistics,
    can_submit: typeof payload?.can_submit === 'boolean'
      ? payload.can_submit
      : fallback.can_submit === true,
  };
}

// The Last.fm total last shown, for the current Last.fm username only: { username, total }, replaced
// when the username changes (owner, 2026-12-04).
const LASTFM_TOTAL_STORAGE_KEY = 'albumHaven.lastfmTotal';
// Earlier versions kept one key per username and never removed any; the first read moves them away.
const LASTFM_TOTAL_STORAGE_PREFIX = 'albumHaven.lastfmTotal.';
let lastfmTotalKeysMigrated = false;

function readRememberedLastfmTotal(username) {
  if (typeof getLocalStorageItem !== 'function') return null;
  let remembered = null;
  try {
    remembered = JSON.parse(getLocalStorageItem(LASTFM_TOTAL_STORAGE_KEY) || 'null');
  } catch {
    remembered = null;
  }
  if (!lastfmTotalKeysMigrated) {
    lastfmTotalKeysMigrated = true;
    const earlier = remembered ? null : Number(getLocalStorageItem(LASTFM_TOTAL_STORAGE_PREFIX + username) || NaN);
    if (typeof removeLocalStorageItemsWithPrefix === 'function') removeLocalStorageItemsWithPrefix(LASTFM_TOTAL_STORAGE_PREFIX);
    if (Number.isInteger(earlier) && earlier >= 0) {
      rememberLastfmTotal(username, earlier);
      return earlier;
    }
  }
  const total = remembered?.username === username ? Number(remembered.total) : NaN;
  return Number.isInteger(total) && total >= 0 ? total : null;
}

function rememberLastfmTotal(username, total) {
  if (total == null || typeof setLocalStorageItem !== 'function') return;
  // Remembering is a convenience; the next refresh shows the total anyway.
  setLocalStorageItem(LASTFM_TOTAL_STORAGE_KEY, JSON.stringify({ username: String(username), total: Number(total) }));
}

function paintLastfmTotal(owner) {
  const node = document.querySelector('#utility-modal [data-lastfm-total]');
  if (node) node.textContent = `LastFM Total: ${formatLastfmTotal(owner)}`;
}

// Asking Last.fm takes seconds: the page shows the last known total at once
// and this replaces only that number when the fresh one arrives.
async function refreshLastfmTotal(owner, requestGeneration, username) {
  const isCurrent = () => state.utility.lastfmScrobbles === owner && owner.requestGeneration === requestGeneration;
  owner.refreshingTotal = true;
  try {
    const response = await fetch('/utilities/integrations/lastfm/scrobbles?refresh_total=1', { headers: { Accept: 'application/json' } });
    const data = await response.json().catch(() => ({}));
    const total = data.lastfm_total == null ? NaN : Number(data.lastfm_total);
    if (!response.ok || !data.ok || !Number.isInteger(total) || total < 0 || !isCurrent() || !owner.summary) return;
    owner.summary = { ...owner.summary, lastfm_total: total };
    rememberLastfmTotal(username, total);
  } catch (error) {
    console.warn('[AlbumHaven][Integrations] Failed to refresh the Last.fm total.', error);
  } finally {
    if (isCurrent()) {
      owner.refreshingTotal = false;
      paintLastfmTotal(owner);
    }
  }
}

async function loadLastfmScrobbleSummary(lastfm, { replace = false, preserveOnError = false } = {}) {
  const owner = ensureLastfmScrobbleState();
  if (!lastfm?.connected) {
    invalidateLastfmScrobbleSummary();
    return null;
  }
  if (owner.loading && !replace) return owner.loadPromise;
  const requestGeneration = ++owner.requestGeneration;
  const username = String(lastfm.username || '');
  owner.rememberedTotal = readRememberedLastfmTotal(username);
  owner.refreshingTotal = false;
  owner.loading = true;
  renderUtilityModalContent();
  const loadPromise = (async () => {
    try {
      const response = await fetch('/utilities/integrations/lastfm/scrobbles', { headers: { Accept: 'application/json' } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || 'Failed to load Last.fm scrobble status');
      if (state.utility.lastfmScrobbles === owner && owner.requestGeneration === requestGeneration) {
        const summary = normalizeLastfmScrobbleSummary(data, lastfm);
        if (summary.lastfm_total == null) summary.lastfm_total = owner.summary?.lastfm_total ?? owner.rememberedTotal;
        else rememberLastfmTotal(username, summary.lastfm_total);
        // An optimistic Submit keeps its expected numbers until the run ends.
        if (!(owner.submitting && owner.preSubmitSummary)) owner.summary = summary;
        if (data.lastfm_total_current === false) void refreshLastfmTotal(owner, requestGeneration, username);
        // A run started earlier, or from another page, keeps reporting its progress here.
        if (!owner.submitting && isLastfmSubmissionActive(data)) followLastfmScrobbleSubmission(owner, lastfm);
      }
      return owner.summary;
    } catch (error) {
      console.error('[AlbumHaven][Integrations] Failed to load Last.fm scrobble status.', error);
      if (
        state.utility.lastfmScrobbles === owner
        && owner.requestGeneration === requestGeneration
        && !(preserveOnError && owner.summary)
      ) {
        owner.summary = normalizeLastfmScrobbleSummary({}, lastfm);
      }
      return owner.summary;
    } finally {
      if (state.utility.lastfmScrobbles === owner && owner.requestGeneration === requestGeneration) {
        owner.loading = false;
        owner.loadPromise = null;
        renderUtilityModalContent();
      }
    }
  })();
  owner.loadPromise = loadPromise;
  return loadPromise;
}

// Listens of one replay are confirmed one after another: the page reads once after the last of them.
const LISTEN_STATISTICS_SETTLE_MS = 500;
let listenStatisticsTimer = 0;
let listenStatisticsRead = null;

function isIntegrationsPageOpen() {
  return isUtilityModalOpen() && state.utility.activeTab === 'integrations';
}

/** The server confirmed a listen of this device: an open Integrations page reads its numbers once more. */
function refreshListenStatisticsAfterSave() {
  if (!isIntegrationsPageOpen()) return;
  clearBrowserTimeout(listenStatisticsTimer);
  listenStatisticsTimer = scheduleBrowserTimeout(() => {
    // A read not sent yet will see this listen; one already sent may not, so one more follows it.
    if (listenStatisticsRead && !listenStatisticsRead.sent) return;
    listenStatisticsRead = { sent: false, done: null, previous: listenStatisticsRead?.done };
    listenStatisticsRead.done = readListenStatistics(listenStatisticsRead);
  }, LISTEN_STATISTICS_SETTLE_MS);
}

async function readListenStatistics(read) {
  try {
    // Reads already on their way, which may have been answered from before the listen was saved. A failed one holds
    // up neither this read nor a later listen's.
    await Promise.allSettled([read.previous]);
    const utility = state.utility;
    await Promise.allSettled([utility.integrationsLoadPromise]);
    const owner = ensureLastfmScrobbleState();
    await Promise.allSettled([owner.loadPromise]);
    read.sent = true;
    read.previous = null;
    if (!isIntegrationsPageOpen()) return;
    const { requestGeneration } = owner;
    // The progress read answers from the server's own counts and never asks Last.fm.
    const response = await fetch('/utilities/integrations/lastfm/scrobbles?progress=1', { headers: { Accept: 'application/json' } });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Failed to read the playback statistics');
    // A whole-page read begun meanwhile brings newer numbers.
    if (utility.integrationsLoading || owner.requestGeneration !== requestGeneration) return;
    showListenStatistics(utility, owner, data);
  } catch (error) {
    console.warn('[AlbumHaven][Integrations] Failed to refresh the playback statistics.', error);
  } finally {
    read.sent = true;
  }
}

function showListenStatistics(utility, owner, data) {
  const lastfm = utility.integrations.find((item) => String(item?.key || '') === 'lastfm');
  if (!lastfm) return;
  const { playback_statistics } = data;
  Object.assign(lastfm, { playback_statistics });
  // A running Submit owns Scrobbled and Pending; its rollback keeps the new plays too.
  if (owner.preSubmitSummary) Object.assign(owner.preSubmitSummary, { playback_statistics });
  if (owner.summary) {
    owner.summary = owner.submitting
      ? { ...owner.summary, playback_statistics } : normalizeLastfmScrobbleSummary(data, owner.summary);
  }
  const detail = getUtilityModalElements().detail;
  const numbers = describeLastfmNumbers(lastfm);
  const show = (node, text) => { if (node && node.textContent !== text) node.textContent = text; };
  const [fullPlays, partialPlays, listeningTime] = detail?.querySelectorAll('.settings-playback-statistics dd') || [];
  show(fullPlays, numbers.fullPlays);
  show(partialPlays, numbers.partialPlays);
  show(listeningTime, numbers.listeningTime);
  show(detail?.querySelector('[data-lastfm-scrobbled]'), numbers.scrobbled);
  show(detail?.querySelector('[data-lastfm-pending]'), numbers.pending);
  const submit = detail?.querySelector('[data-submit-lastfm-scrobbles]');
  if (submit && submit.disabled !== numbers.submitDisabled) window.ButtonComponent.setDisabled(submit, numbers.submitDisabled);
}

async function loadUtilityIntegrations(force = false) {
  if (state.utility.integrationsLoading) return state.utility.integrationsLoadPromise;
  if (state.utility.integrationsLoaded && !force) {
    renderUtilityModalContent();
    const lastfm = state.utility.integrations.find((item) => String(item?.key || '') === 'lastfm');
    void loadLastfmScrobbleSummary(lastfm, { replace: true, preserveOnError: true });
    return;
  }
  state.utility.integrationsLoading = true;
  renderUtilityModalContent();
  state.utility.integrationsLoadPromise = (async () => {
    try {
      const response = await fetch('/utilities/integrations', { headers: { Accept: 'application/json' } });
      const data = await response.json();
      state.utility.integrations = Array.isArray(data.integrations) ? data.integrations : [];
      state.utility.integrationsLoaded = true;
      const lastfm = state.utility.integrations.find((item) => String(item?.key || '') === 'lastfm');
      if (lastfm && !String(state.utility.integrationDrafts?.lastfm?.username || '').trim()) {
        state.utility.integrationDrafts.lastfm.username = String(lastfm.username || '');
      }
      await reconcileLastfmTimeZoneDraft(lastfm);
      state.utility.integrationsLoading = false;
      renderUtilityModalContent();
      void loadLastfmScrobbleSummary(lastfm);
    } catch (error) {
      console.error('[AlbumHaven][Integrations] Failed to load integrations.', error);
      state.utility.integrations = [];
      showToast('Unable to load integrations.', 'error', 3200);
    } finally {
      state.utility.integrationsLoading = false;
      state.utility.integrationsLoadPromise = null;
      renderUtilityModalContent();
    }
  })();
  return state.utility.integrationsLoadPromise;
}

function getLastfmTimeZoneDraftProvenance() {
  state.utility.integrationDraftProvenance = state.utility.integrationDraftProvenance || {};
  const existing = state.utility.integrationDraftProvenance.lastfmTimezone;
  if (existing) return existing;
  const draftValue = String(state.utility.integrationDrafts?.lastfm?.timezone || '').trim();
  const provenance = {
    source: draftValue ? 'dirty' : '',
    value: draftValue,
  };
  state.utility.integrationDraftProvenance.lastfmTimezone = provenance;
  return provenance;
}

function markLastfmTimeZoneDraftDirty() {
  const provenance = getLastfmTimeZoneDraftProvenance();
  provenance.source = 'dirty';
  provenance.value = String(state.utility.integrationDrafts?.lastfm?.timezone || '').trim();
}

function markLastfmTimeZoneDraftSaved(timezone) {
  const provenance = getLastfmTimeZoneDraftProvenance();
  provenance.source = 'saved';
  provenance.value = String(timezone || '').trim();
}

async function persistDetectedLastfmTimeZone(timezone, provenance) {
  try {
    const response = await fetch('/utilities/integrations/lastfm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        timezone,
        save_timezone_only: true,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to save detected timezone');
    }
    state.utility.integrations = (state.utility.integrations || [])
      .filter((item) => String(item?.key || '') !== 'lastfm');
    state.utility.integrations.unshift(data.integration);
    const currentDraft = String(state.utility.integrationDrafts?.lastfm?.timezone || '').trim();
    if (provenance.source === 'detected' && currentDraft === timezone) {
      const savedTimeZone = String(data.integration?.user_timezone || timezone).trim();
      state.utility.integrationDrafts.lastfm.timezone = savedTimeZone;
      provenance.source = 'saved';
      provenance.value = savedTimeZone;
    }
  } catch (error) {
    console.warn('[AlbumHaven][Integrations] Failed to save detected timezone.', error);
  }
}

async function reconcileLastfmTimeZoneDraft(lastfm) {
  const draft = state.utility.integrationDrafts.lastfm;
  const provenance = getLastfmTimeZoneDraftProvenance();
  const currentDraft = String(draft.timezone || '').trim();
  if (
    provenance.source !== 'dirty'
    && provenance.value
    && currentDraft !== provenance.value
  ) {
    provenance.source = 'dirty';
    provenance.value = currentDraft;
  }
  if (provenance.source === 'dirty') return;

  const savedTimeZone = String(lastfm?.user_timezone || '').trim();
  if (savedTimeZone) {
    draft.timezone = savedTimeZone;
    provenance.source = 'saved';
    provenance.value = savedTimeZone;
    return;
  }

  const detectedTimeZone = String(getDetectedBrowserTimeZone() || 'UTC').trim() || 'UTC';
  draft.timezone = detectedTimeZone;
  provenance.source = 'detected';
  provenance.value = detectedTimeZone;
  await persistDetectedLastfmTimeZone(detectedTimeZone, provenance);
}

function handleLocalPlaylistImportFileSelection(file) {
  state.utility.localPlaylistImport = {
    ...(state.utility.localPlaylistImport || {}),
    selectedFile: file || null,
    selectedFileName: file?.name || '',
    error: '',
    lastAnalysis: null,
  };
  renderUtilityModalContent();
}

async function runLocalPlaylistImportAnalysis() {
  const importState = state.utility.localPlaylistImport || {};
  if (importState.analyzeBusy) return;
  const selectedFile = importState.selectedFile || null;
  if (!selectedFile) {
    state.utility.localPlaylistImport = {
      ...importState,
      error: 'Select a local playlist file before running analysis.',
      lastAnalysis: null,
    };
    renderUtilityModalContent();
    return;
  }
  state.utility.localPlaylistImport = {
    ...importState,
    analyzeBusy: true,
    error: '',
  };
  renderUtilityModalContent();
  try {
    const formData = new FormData();
    formData.append('playlist_file', selectedFile);
    const selectedIntegration = typeof getSelectedUtilityIntegration === 'function'
      ? getSelectedUtilityIntegration()
      : null;
    const analyzeRoute = String(selectedIntegration?.analyze_route || '/utilities/imports/local-playlists/analyze');
    const response = await fetch(analyzeRoute, {
      method: 'POST',
      body: formData,
      headers: { Accept: 'application/json' },
    });
    const data = await response.json();
    if (!response.ok || data?.ok === false) {
      throw new Error(String(data?.error || 'Unable to analyze the selected local playlist.'));
    }
    state.utility.localPlaylistImport = {
      ...state.utility.localPlaylistImport,
      selectedFile,
      selectedFileName: selectedFile?.name || '',
      analyzeBusy: false,
      error: '',
      lastAnalysis: data.analysis || null,
    };
  } catch (error) {
    console.error('[AlbumHaven][LocalPlaylistImport] Failed to analyze playlist.', error);
    state.utility.localPlaylistImport = {
      ...state.utility.localPlaylistImport,
      selectedFile,
      selectedFileName: selectedFile?.name || '',
      analyzeBusy: false,
      error: String(error?.message || 'Unable to analyze the selected local playlist.'),
      lastAnalysis: null,
    };
    showToast('Unable to analyze the selected local playlist.', 'error', 3200);
  } finally {
    renderUtilityModalContent();
  }
}

// A prefetch this recent is as fresh as a forced reload; inventory changes
// still refresh an open list through the status poll.
const PROBLEMATIC_PREFETCH_FRESH_MS = 5000;

function isUtilityModalOpen() {
  const overlay = getUtilityModalElements().overlay;
  return Boolean(overlay && !overlay.hidden);
}

// Opening the account menu signals Settings: when Settings would open on
// Problematic Files, overlap its cold first page with the menu interaction.
function prefetchProblematicFilesForSettingsIntent() {
  if (isUtilityModalOpen() || state.utility.activeTab !== 'problematic-files') return;
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) return;
  if (typeof window !== 'undefined' && window.AlbumHavenCapabilities
      && !window.AlbumHavenCapabilities.allowsUtilityTab('problematic-files')) return;
  if (state.utility.loading || state.utility.completeLoadPromise) return;
  state.utility.problematicPrefetchedAt = Date.now();
  void loadProblematicFiles(true, { render: 'when-open' });
}

// `render: false`: the caller renders the tab itself (the Edits Queue, whose every render is a full one).
function loadActiveUtilityTab(force = false, options = {}) {
  if (typeof window !== 'undefined' && window.AlbumHavenCapabilities && !window.AlbumHavenCapabilities.allowsUtilityTab(state.utility.activeTab)) return null;
  if (state.utility.activeTab === 'rules') {
    return loadUtilityRules(force);
  }
  if (state.utility.activeTab === 'loops') {
    return loadUtilityLoops(force);
  }
  if (state.utility.activeTab === 'log-history') {
    return loadUtilityLogHistory(force);
  }
  if (state.utility.activeTab === 'integrations') {
    loadUtilityIntegrations(force);
    if (state.utility.selectedIntegrationKey === 'library') {
      loadUtilityLibrarySettings(force);
    }
    return null;
  }
  if (['appearance', 'android'].includes(state.utility.activeTab)) {
    renderUtilityModalContent();
    return null;
  }
  if (state.utility.activeTab === 'edits-queue') return loadUtilityEditsQueue(force, options);
  const freshPrefetch = state.utility.loaded
    && Date.now() - Number(state.utility.problematicPrefetchedAt || 0) < PROBLEMATIC_PREFETCH_FRESH_MS;
  return loadProblematicFiles(force && !freshPrefetch);
}

function scheduleUtilityOpenLoad(force = false, delay = 0) {
  if (state.utility.pendingOpenLoadTimer) {
    clearBrowserTimeout(state.utility.pendingOpenLoadTimer);
    state.utility.pendingOpenLoadTimer = 0;
  }
  state.utility.pendingOpenLoadTimer = scheduleBrowserTimeout(() => {
    state.utility.pendingOpenLoadTimer = 0;
    loadActiveUtilityTab(force);
  }, delay);
}

function deferActiveStartupViewForUtilityModal() {
  const ui = state.ui;
  const controller = ui?.activeViewRequestController;
  const hydrationTier = String(ui?.activeViewRequestStartupHydrationTier || '');
  if (
    !ui?.activeViewRequestStartupRefresh
    || hydrationTier === 'sidebar'
    || !String(ui.activeViewRequestUrl || '').trim()
    || !controller
    || typeof controller.abort !== 'function'
  ) {
    return false;
  }
  ui.deferredUtilityViewRequest = {
    url: ui.activeViewRequestUrl,
    push: Boolean(ui.activeViewRequestPush),
    originatingViewStateRevision: Number(ui.viewStateRevision || 0),
    options: {
      startupRefresh: true,
      startupHydrationTier: hydrationTier || 'full',
      preserveScroll: true,
      skipPendingViewTransition: true,
    },
  };
  const sequence = Number(ui.utilityViewPreemptionSequence || 0) + 1;
  ui.utilityViewPreemptionSequence = sequence;
  ui.utilityViewPreemptions = [
    ...(Array.isArray(ui.utilityViewPreemptions) ? ui.utilityViewPreemptions : []),
    Object.freeze({
      normalizedUrl: ui.activeViewRequestUrl,
      reason: 'utility-modal-preemption',
      sequence,
    }),
  ].slice(-24);
  controller.abort();
  return true;
}

function resumeDeferredUtilityViewRequest() {
  const deferredRequest = state.ui?.deferredUtilityViewRequest;
  if (!deferredRequest?.url) return false;
  const originatingViewStateRevision = Number(
    deferredRequest.originatingViewStateRevision || 0,
  );
  if (originatingViewStateRevision !== Number(state.ui.viewStateRevision || 0)) {
    if (state.ui.deferredUtilityViewRequest === deferredRequest) {
      state.ui.deferredUtilityViewRequest = null;
    }
    return false;
  }
  const resumeOptions = {
    ...(deferredRequest.options || {}),
    interruptCurrent: false,
  };
  let resumeUrl = deferredRequest.url;
  const selectedArtist = String(state.view?.selected_artist || '').trim();
  const selectedArtistSource = String(
    state.view?.search_context?.selected_artist_source || '',
  ).trim();
  if (selectedArtist && selectedArtistSource === 'auto_top_match') {
    const parsedUrl = new URL(resumeUrl, window.location?.origin || 'http://localhost');
    if (
      parsedUrl.pathname === '/view-data'
      && parsedUrl.searchParams.get('q') === String(state.view?.query || '').trim()
      && !parsedUrl.searchParams.has('artist')
    ) {
      parsedUrl.searchParams.set('artist', selectedArtist);
      resumeUrl = `${parsedUrl.pathname}${parsedUrl.search}`;
    }
  }
  if (state.busy || String(state.ui.activeViewRequestUrl || '').trim()) {
    if (state.ui.pendingViewRequest) return false;
    state.ui.pendingViewRequest = {
      url: resumeUrl,
      push: deferredRequest.push,
      options: resumeOptions,
      originatingViewStateRevision,
    };
    if (state.ui.deferredUtilityViewRequest === deferredRequest) {
      state.ui.deferredUtilityViewRequest = null;
    }
    return true;
  }
  const restartPromise = fetchAndRender(
    resumeUrl,
    deferredRequest.push,
    resumeOptions,
  );
  Promise.resolve(restartPromise).then((acquiredAndRendered) => {
    if (
      acquiredAndRendered
      && state.ui.deferredUtilityViewRequest === deferredRequest
    ) {
      state.ui.deferredUtilityViewRequest = null;
    }
  }).catch(() => {
    // Retain the deferred request so a later close or released request slot can retry it.
  });
  return true;
}

let utilityCoverLoadSuspensionToken = 0;
let utilityOpenGeneration = 0;

function scheduleUtilityModalOpenWorkAfterPaint(generation, forceLoad) {
  const run = () => {
    const els = getUtilityModalElements();
    if (generation !== utilityOpenGeneration || !els.overlay || els.overlay.hidden) return;
    renderUtilityModalContent();
    if (!forceLoad) return;
    loadActiveUtilityTab(true, { render: false });
  };
  if (typeof scheduleBrowserAnimationFrame !== 'function') {
    run();
    return;
  }
  scheduleBrowserAnimationFrame(() => scheduleBrowserAnimationFrame(run));
}

// What the Problematic Files body shows: its selected album and search.
function renderedProblematicViewKey() {
  return `${state.utility.selectedProblematicKey || ''}${state.utility.searchQuery || ''}`;
}

// Reopening Settings keeps the Problematic Files search and clears only the selection, as on main
// (754510f36, FTC-UTIL-PROBLEMS-001); routes that open a fresh list pass resetSearch: true.
function openUtilityModal({ resetSearch = false, resetSelection = true, forceLoad = true } = {}) {
  if (typeof isMobileClient === 'function' && isMobileClient() && !mobileUtilityTabAllowed(state.utility.activeTab)) state.utility.activeTab = 'appearance';
  const els = getUtilityModalElements();
  if (!els.overlay) return;
  if (typeof window !== 'undefined' && window.AlbumHavenCapabilities) {
    const permittedTab = window.AlbumHavenCapabilities.resolveUtilityTab(state.utility.activeTab);
    if (!permittedTab) return;
    setUtilityActiveTab(permittedTab);
    if (state.utility.activeTab !== permittedTab) return;
  }
  if (typeof presentMobileUtilityPage === 'function') presentMobileUtilityPage();
  document.getElementById('track-modal')?.classList.remove('is-above-settings');
  if (
    !utilityCoverLoadSuspensionToken
    && typeof virtualGrid !== 'undefined'
    && virtualGrid
    && typeof virtualGrid.suspendSelectedArtistCoverLoadsForUserAction === 'function'
  ) {
    utilityCoverLoadSuspensionToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  }
  deferActiveStartupViewForUtilityModal();
  // Owner (11-08): Settings never flashes another section (mobile showed Problematic Files before Appearance).
  // The shell still paints first; its body stays hidden until the requested section renders.
  els.overlay.toggleAttribute?.('data-utility-tab-pending', els.overlay.getAttribute?.('data-active-tab') !== state.utility.activeTab);
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  if (state.utility.activeTab === 'loops') {
    collapseAllUtilityLoopGroups();
  }
  if (resetSelection) {
    state.utility.selectedProblematicKey = '';
    state.utility.problematicSelectionCleared = false;
    state.utility.pendingRepairKey = '';
  state.utility.pendingProblemSuggestions = null;
  state.utility.pendingRuleRevert = null;
    state.utility.pendingRepairAction = '';
    state.utility.focusedTrackPath = '';
    state.utility.showRepairedDisplay = true;
    state.utility.repairSelections = {};
    state.utility.problemExclusionSelections = {};
    state.utility.separateReleaseSelections = {};
    state.utility.selectedProblemFilters = [];
    state.utility.problemDropdownOpen = false;
    state.utility.collapsedSections = {
      detected: false,
      suggested: false,
      details: false,
    };
  }
  if (resetSearch) {
    state.utility.searchQuery = '';
  }
  // Nor another album: Problematic Files opened for a new target or search keeps its body hidden too.
  if (state.utility.activeTab === 'problematic-files'
      && els.overlay.getAttribute?.('data-rendered-problematic-view') !== renderedProblematicViewKey()) {
    els.overlay.toggleAttribute?.('data-utility-tab-pending', true);
  }
  if (state.utility.pendingOpenLoadTimer) {
    clearBrowserTimeout(state.utility.pendingOpenLoadTimer);
    state.utility.pendingOpenLoadTimer = 0;
  }
  if (typeof placeUtilityListsOnOpening === 'function') placeUtilityListsOnOpening();
  utilityOpenGeneration += 1;
  scheduleUtilityModalOpenWorkAfterPaint(utilityOpenGeneration, forceLoad);
}

function openUtilityLogHistoryTab(entryId = '') {
  const canOpen = () => typeof window === 'undefined' || !window.AlbumHavenCapabilities
    || window.AlbumHavenCapabilities.allowsUtilityTab('log-history');
  if (!canOpen()) return;
  const owner = state.utility;
  const open = () => {
    if (state.utility !== owner || !canOpen()) return;
    if (setUtilityActiveTab('log-history', true) !== 'log-history') return;
    openUtilityModal({ resetSearch: false, resetSelection: false, forceLoad: !entryId });
    if (!entryId) return;
    const controller = getUtilityLogHistoryController();
    // Base navigation has its own ownership generation; it cannot replace this
    // explicitly requested event's console/export capture.
    // Loaded before, opening the tab has read it already.
    if (!owner.logHistory?.length && !owner.logHistoryLoaded) controller.refreshNavigation().catch(() => {});
    return controller.selectEvent(entryId).catch(() => null);
  };
  if (owner.activeTab !== 'log-history' && typeof confirmBackgroundAppearanceLeave === 'function'
      && !confirmBackgroundAppearanceLeave(open)) return;
  return open();
}

async function saveLastfmIntegration() {
  const draft = state.utility.integrationDrafts?.lastfm || { username: '', password: '', timezone: '' };
  try {
    const response = await fetch('/utilities/integrations/lastfm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        username: String(draft.username || '').trim(),
        password: String(draft.password || ''),
        timezone: String(draft.timezone || '').trim(),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      state.utility.logHistoryLoaded = false;
      throw new Error(data.error || 'Failed to connect Last.fm');
    }
    state.utility.integrations = (state.utility.integrations || []).filter((item) => String(item?.key || '') !== 'lastfm');
    state.utility.integrations.unshift(data.integration);
    state.utility.integrationsLoaded = true;
    state.utility.selectedIntegrationKey = 'lastfm';
    state.utility.integrationDrafts.lastfm = {
      username: String(data.integration?.username || draft.username || '').trim(),
      password: '',
      timezone: String(data.integration?.user_timezone || draft.timezone || getDetectedBrowserTimeZone() || 'UTC'),
    };
    markLastfmTimeZoneDraftSaved(state.utility.integrationDrafts.lastfm.timezone);
    await loadLastfmScrobbleSummary(data.integration, { replace: true });
    showToast('Last.fm connected.', 'success', 2600);
  } catch (error) {
    console.error('[AlbumHaven][Integrations] Failed to connect Last.fm.', error);
    showToast(error.message || 'Failed to connect Last.fm.', 'error', 3600);
  }
}

async function saveLastfmTimeZone() {
  const draft = state.utility.integrationDrafts?.lastfm || { username: '', password: '', timezone: '' };
  const timezone = String(draft.timezone || '').trim();
  if (!timezone) {
    showToast('Choose a timezone first.', 'error', 2600);
    return;
  }
  try {
    const response = await fetch('/utilities/integrations/lastfm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        timezone,
        save_timezone_only: true,
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to save timezone');
    }
    state.utility.integrations = (state.utility.integrations || []).filter((item) => String(item?.key || '') !== 'lastfm');
    state.utility.integrations.unshift(data.integration);
    state.utility.integrationsLoaded = true;
    state.utility.selectedIntegrationKey = 'lastfm';
    state.utility.integrationDrafts.lastfm = {
      ...(state.utility.integrationDrafts.lastfm || {}),
      username: String(data.integration?.username || draft.username || '').trim(),
      password: '',
      timezone: String(data.integration?.user_timezone || timezone),
    };
    markLastfmTimeZoneDraftSaved(state.utility.integrationDrafts.lastfm.timezone);
    renderUtilityModalContent();
    showToast('Timezone saved.', 'success', 2600);
  } catch (error) {
    console.error('[AlbumHaven][Integrations] Failed to save timezone.', error);
    showToast(error.message || 'Failed to save timezone.', 'error', 3600);
  }
}

async function disconnectLastfmIntegration() {
  try {
    const response = await fetch('/utilities/integrations/lastfm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ disconnect: true }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Failed to disconnect Last.fm');
    }
    state.utility.integrations = (state.utility.integrations || []).filter((item) => String(item?.key || '') !== 'lastfm');
    state.utility.integrations.unshift(data.integration);
    state.utility.integrationsLoaded = true;
    state.utility.integrationDrafts.lastfm = {
      ...(state.utility.integrationDrafts.lastfm || {}),
      username: String(data.integration?.username || ''),
      password: '',
      timezone: String(data.integration?.user_timezone || state.utility.integrationDrafts?.lastfm?.timezone || getDetectedBrowserTimeZone() || 'UTC'),
    };
    markLastfmTimeZoneDraftSaved(state.utility.integrationDrafts.lastfm.timezone);
    invalidateLastfmScrobbleSummary();
    renderUtilityModalContent();
    showToast('Last.fm disconnected.', 'success', 2600);
  } catch (error) {
    console.error('[AlbumHaven][Integrations] Failed to disconnect Last.fm.', error);
    showToast(error.message || 'Failed to disconnect Last.fm.', 'error', 3600);
  }
}

async function submitPendingLastfmScrobbles() {
  const owner = ensureLastfmScrobbleState();
  const lastfm = (state.utility.integrations || []).find((item) => String(item?.key || '') === 'lastfm');
  if (owner.submitting || !lastfm?.connected || Number(owner.summary?.pending) <= 0 || owner.summary?.can_submit !== true) return false;
  const submitGeneration = ++owner.requestGeneration;
  // A disconnect while the request is out ends this submission.
  const submitFollowToken = owner.followToken;
  const stillSubmitting = () => state.utility.lastfmScrobbles === owner && owner.followToken === submitFollowToken;
  owner.loading = false;
  owner.loadPromise = null;
  owner.submitting = true;
  applyOptimisticLastfmSubmission(owner);
  renderUtilityModalContent();
  try {
    const response = await fetch('/utilities/integrations/lastfm/scrobbles/submit', {
      method: 'POST',
      headers: { Accept: 'application/json' },
    });
    const data = await response.json().catch(() => ({}));
    const current = state.utility.lastfmScrobbles === owner && owner.requestGeneration === submitGeneration;
    if (!response.ok || !data.ok) {
      // A refused Submit rolls back and keeps the fresher counts the refusal carries.
      if (current) {
        rollBackOptimisticLastfmSubmission(owner);
        owner.summary = normalizeLastfmScrobbleSummary(data, owner.summary || lastfm);
      }
      throw new Error(data.error || LASTFM_SUBMIT_ERROR);
    }
    if (current && !owner.preSubmitSummary) owner.summary = normalizeLastfmScrobbleSummary(data, owner.summary || lastfm);
    // The server sends the scrobbles in the background; Submit stays busy while the count falls.
    if (stillSubmitting()) followLastfmScrobbleSubmission(owner, lastfm);
    return true;
  } catch (error) {
    console.error('[AlbumHaven][Integrations] Failed to submit pending Last.fm scrobbles.', error);
    if (stillSubmitting()) {
      await finishLastfmScrobbleSubmission(owner, lastfm, error.message || LASTFM_SUBMIT_ERROR);
    }
    return false;
  }
}

function followLastfmScrobbleSubmission(owner, lastfm) {
  const token = ++owner.followToken;
  let unchangedPolls = 0;
  // The worker's real progress; an optimistic Submit shows its expected numbers meanwhile.
  const shown = owner.preSubmitSummary || owner.summary;
  let progress = { pending: shown?.pending, scrobbled: shown?.scrobbled };
  owner.submitting = true;
  renderUtilityModalContent();
  const following = () => state.utility.lastfmScrobbles === owner && owner.followToken === token;
  const pollLastfmScrobbleSubmission = async () => {
    if (!following()) return;
    let data;
    try {
      // The progress read skips the provider total, so polling never calls Last.fm.
      const response = await fetch('/utilities/integrations/lastfm/scrobbles?progress=1', { headers: { Accept: 'application/json' } });
      data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || LASTFM_SUBMIT_ERROR);
    } catch (error) {
      if (following()) await finishLastfmScrobbleSubmission(owner, lastfm, error.message || LASTFM_SUBMIT_ERROR);
      return;
    }
    if (!following()) return;
    const summary = normalizeLastfmScrobbleSummary(data, owner.summary || lastfm);
    if (summary.pending !== progress.pending || summary.scrobbled !== progress.scrobbled) {
      progress = { pending: summary.pending, scrobbled: summary.scrobbled };
      unchangedPolls = 0;
      if (!owner.preSubmitSummary) {
        owner.summary = summary;
        renderUtilityModalContent();
      }
    } else {
      unchangedPolls += 1;
    }
    if (String(data.submission?.state || '') === 'failed') {
      await finishLastfmScrobbleSubmission(owner, lastfm, String(data.submission.error || LASTFM_SUBMIT_ERROR));
    } else if (!isLastfmSubmissionActive(data)) {
      await finishLastfmScrobbleSubmission(owner, lastfm, '');
    } else if (unchangedPolls >= LASTFM_SUBMISSION_MAX_UNCHANGED_POLLS) {
      owner.followToken += 1;
      owner.submitting = false;
      if (owner.preSubmitSummary) {
        // Left to the server: the expected numbers are not confirmed, so show the store's.
        rollBackOptimisticLastfmSubmission(owner);
        await loadLastfmScrobbleSummary(lastfm, { replace: true, preserveOnError: true });
      } else {
        renderUtilityModalContent();
      }
    } else {
      window.setTimeout(pollLastfmScrobbleSubmission, LASTFM_SUBMISSION_POLL_MS);
    }
  };
  window.setTimeout(pollLastfmScrobbleSubmission, LASTFM_SUBMISSION_POLL_MS);
}

async function finishLastfmScrobbleSubmission(owner, lastfm, error) {
  owner.followToken += 1;
  owner.submitting = false;
  if (error) {
    // A failed run rolls back to the numbers before Submit; the refresh below then shows
    // the store's numbers, which differ only if some batches were sent before the failure.
    rollBackOptimisticLastfmSubmission(owner);
    renderUtilityModalContent();
  } else {
    // Confirmed: the refresh below replaces the expected numbers with the saved ones.
    owner.preSubmitSummary = null;
  }
  await loadLastfmScrobbleSummary(lastfm, { replace: true, preserveOnError: true });
  if (error) {
    state.utility.logHistoryLoaded = false;
    showRepairAlert(error, 'error', null);
    return;
  }
  showToast('Pending Last.fm scrobbles submitted.', 'success', 2600);
}

function closeUtilityModal(skipAppearanceGuard = false) {
  if (skipAppearanceGuard !== true && typeof confirmBackgroundAppearanceLeave === 'function' && !confirmBackgroundAppearanceLeave(() => closeUtilityModal(true))) return;
  if (typeof dismissMobilePage === 'function' && dismissMobilePage('utilities')) return;
  if (typeof unmountAppearanceEditors === 'function') unmountAppearanceEditors();
  if (typeof unmountUtilityPageFooter === 'function') unmountUtilityPageFooter();
  if (typeof disposeMountedLoopActions === 'function') disposeMountedLoopActions(getUtilityModalElements()?.detail);
  const els = getUtilityModalElements();
  if (!els.overlay) return;
  utilityOpenGeneration += 1;
  if (typeof disposeUtilityTabAlignment === 'function') disposeUtilityTabAlignment(els);
  if (typeof disposeProblematicFilesVirtualList === 'function') disposeProblematicFilesVirtualList();
  if (els.list) els.list.scrollTop = 0;
  state.utility.problemDropdownOpen = false;
  if (els.problemFilterMenu) {
    els.problemFilterMenu.hidden = true;
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(els.problemFilterMenu);
  }
  els.problemFilterButton?.setAttribute?.('aria-expanded', 'false');
  state.utility.problematicNavigationToken = Number(state.utility.problematicNavigationToken || 0) + 1;
  state.utility.problematicNavigationActiveToken = 0;
  if (typeof clearUtilityLoopSpaceOwner === 'function') {
    clearUtilityLoopSpaceOwner();
  }
  document.querySelectorAll('.utility-loop-audio').forEach((audio) => {
    audio.pause();
  });
  els.overlay.hidden = true;
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const lightboxOpen = !document.getElementById('image-lightbox')?.hidden;
  if (!trackModalOpen && !lightboxOpen) {
    document.body.classList.remove('modal-open');
  }
  resumeDeferredUtilityViewRequest();
  const coverLoadSuspensionToken = utilityCoverLoadSuspensionToken;
  utilityCoverLoadSuspensionToken = 0;
  if (
    coverLoadSuspensionToken
    && typeof virtualGrid !== 'undefined'
    && virtualGrid
    && typeof virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction === 'function'
  ) {
    virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(coverLoadSuspensionToken);
  }
}

let repairConfirmReturnFocus = null;

function openSavedLoopDeleteConfirm(loopId) {
  const loop = (state.utility.loops || []).find(item => String(item.id || '') === String(loopId || ''));
  if (!loop || state.utility.allowedActions?.['library.loops.delete'] !== true) return false;
  const els = getRepairConfirmElements();
  if (!els.overlay) return false;
  state.utility.pendingSavedLoopDeleteId = String(loop.id);
  state.utility.pendingRepairAction = 'saved-loop-delete';
  els.overlay.removeAttribute?.('data-confirm-mode');
  els.dialog?.setAttribute?.('aria-labelledby', 'repair-confirm-title');
  els.dialog?.setAttribute?.('aria-describedby', 'repair-confirm-text');
  if (els.title) { els.title.hidden = false; els.title.textContent = 'Delete saved loop?'; }
  if (els.text) els.text.textContent = `Delete “${loop.name || 'Saved loop'}”? The saved loop will be removed.`;
  if (els.cancel) { els.cancel.textContent = 'No'; els.cancel.disabled = false; }
  if (els.accept) { els.accept.textContent = 'Yes'; els.accept.disabled = false; }
  repairConfirmReturnFocus = document.activeElement?.focus ? document.activeElement : null;
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
  els.cancel?.focus?.();
  return true;
}

function openRepairConfirmModal() {
  const els = getRepairConfirmElements();
  if (!els.overlay) return;
  const action = state.utility.pendingRepairAction || 'repair';
  if (action === 'suggestions') {
    const pending = state.utility.pendingProblemSuggestions;
    if (!pending?.proposals?.length) return;
    els.overlay.removeAttribute?.('data-confirm-mode');
    els.dialog?.setAttribute?.('aria-labelledby', 'repair-confirm-title');
    els.dialog?.setAttribute?.('aria-describedby', 'repair-confirm-text');
    if (els.title) { els.title.hidden = false; els.title.textContent = 'Apply suggested edits?'; }
    if (els.text) els.text.textContent = pending.proposals.map(proposal => {
      const track = (getSelectedProblematicAlbum()?.tracks || []).find(item => item.path === proposal.path);
      return `${track?.title || getTrackFileName(proposal)} — ${formatProblemSuggestionLabel(proposal)}`;
    }).join('\n');
    if (els.cancel) { els.cancel.textContent = 'Cancel'; els.cancel.disabled = false; }
    if (els.accept) { els.accept.textContent = 'Apply'; els.accept.disabled = false; }
    repairConfirmReturnFocus = document.activeElement?.focus ? document.activeElement : null;
    els.overlay.hidden = false;
    document.body.classList.add('modal-open');
    els.cancel?.focus?.();
    return;
  }
  if (action === 'revert-rule') {
    const pending = state.utility.pendingRuleRevert;
    if (!pending) return;
    const rule = (state.utility.rules || []).find(item => item.key === 'version-exceptions');
    const target = pending.item || (rule?.albums || []).find(item => item.key === pending.key) || {};
    const label = target.target_label || target.filename || target.album || target.name || pending.key;
    els.overlay.removeAttribute?.('data-confirm-mode');
    els.dialog?.setAttribute?.('aria-labelledby', 'repair-confirm-title');
    els.dialog?.setAttribute?.('aria-describedby', 'repair-confirm-text');
    if (els.title) { els.title.hidden = false; els.title.textContent = 'Revert rule?'; }
    if (els.text) els.text.textContent = `Revert the rule for ${label}? ${pending.kind === 'problem-exclusion' ? 'This problem can appear again in Problems.' : 'This album can appear in version groups again.'}`;
    if (els.cancel) els.cancel.textContent = 'No';
    if (els.accept) { els.accept.textContent = 'Yes'; els.accept.disabled = false; }
    repairConfirmReturnFocus = document.activeElement?.focus ? document.activeElement : null;
    els.overlay.hidden = false;
    document.body.classList.add('modal-open');
    els.cancel?.focus?.();
    return;
  }
  const selectedRows = action === 'repair' ? getSelectedRepairRowKeys() : [];
  const ignoredRows = action === 'detected' ? getIgnoredRepairRowKeys() : [];
  const separateRows = action === 'separate-release' ? getSelectedSeparateReleaseKeys() : [];
  const actionPaths = new Set([...selectedRows, ...ignoredRows].map((value) => String(value).split('::')[0]).filter(Boolean));
  const isExclusionConfirmation = action === 'detected' && ignoredRows.length > 0;
  if (isExclusionConfirmation) {
    els.overlay.setAttribute?.('data-confirm-mode', 'exclusion');
  } else {
    els.overlay.removeAttribute?.('data-confirm-mode');
  }
  if (els.dialog) {
    els.dialog.setAttribute('aria-labelledby', isExclusionConfirmation ? 'repair-confirm-text' : 'repair-confirm-title');
    if (isExclusionConfirmation) {
      els.dialog.removeAttribute('aria-describedby');
    } else {
      els.dialog.setAttribute('aria-describedby', 'repair-confirm-text');
    }
  }
  if (els.title) {
    els.title.hidden = isExclusionConfirmation;
    els.title.textContent = isExclusionConfirmation ? '' : 'Repair local files';
  }
  if (els.cancel) els.cancel.textContent = 'Cancel';
  if (els.text) {
    if (selectedRows.length) {
      els.text.textContent = actionPaths.size > 1
        ? `This will try to repair ${actionPaths.size} local files with the selected fixes. Are you sure?`
        : 'This will try to repair your local file with the selected fix. Are you sure?';
      if (els.accept) els.accept.textContent = 'Yes, repair files';
    } else if (separateRows.length) {
      els.text.textContent = 'This will treat the selected year mismatch as separate releases and rebuild the album list. Are you sure?';
      if (els.accept) els.accept.textContent = 'Yes, apply';
    } else if (isExclusionConfirmation) {
      const album = getSelectedProblematicAlbum();
      const selected = new Set(ignoredRows);
      const targets = [];
      (album?.album_problem_rows || []).filter(item => selected.has(item.row_key)).forEach(item => targets.push(`${album.name || 'Album'} — ${item.display_reason || item.reason}`));
      (album?.track_problem_rows || []).forEach(row => (row.ignorable_reasons || []).filter(item => selected.has(item.row_key)).forEach(item => targets.push(`${getTrackFileName(row)} — ${item.reason}`)));
      els.text.textContent = `Create an exclusion rule for ${targets.join('; ')}? These problems will be hidden. You can revert this rule in Rules.`;
      if (els.accept) els.accept.textContent = 'Create Exception';
    } else {
      els.text.textContent = 'No problem exclusions are selected.';
      if (els.accept) els.accept.textContent = 'Yes, apply';
    }
  }
  repairConfirmReturnFocus = document.activeElement?.focus
    ? document.activeElement
    : null;
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
}

function closeRepairConfirmModal() {
  const els = getRepairConfirmElements();
  if (!els.overlay) return;
  els.overlay.hidden = true;
  state.utility.pendingSavedLoopDeleteId = '';
  state.utility.pendingRepairKey = '';
  state.utility.pendingProblemSuggestions = null;
  state.utility.pendingRuleRevert = null;
  state.utility.pendingRepairAction = '';
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const lightboxOpen = !document.getElementById('image-lightbox')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  if (!trackModalOpen && !lightboxOpen && !utilityModalOpen) {
    document.body.classList.remove('modal-open');
  }
  const returnFocus = repairConfirmReturnFocus;
  repairConfirmReturnFocus = null;
  returnFocus?.focus?.();
}

function showRepairProgressOverlay(fileCount = 0, title = 'Repairing tags') {
  const els = getRepairProgressElements();
  if (!els.overlay) return;
  if (els.title) {
    els.title.textContent = title;
  }
  if (els.text) {
    els.text.textContent = fileCount > 1
      ? `Applying selected changes to ${fileCount} local files...`
      : 'Applying selected changes...';
  }
  els.overlay.hidden = false;
  document.body.classList.add('modal-open');
}

function hideRepairProgressOverlay() {
  const els = getRepairProgressElements();
  if (!els.overlay) return;
  els.overlay.hidden = true;
  const trackModalOpen = !document.getElementById('track-modal')?.hidden;
  const lightboxOpen = !document.getElementById('image-lightbox')?.hidden;
  const utilityModalOpen = !document.getElementById('utility-modal')?.hidden;
  const repairConfirmOpen = !document.getElementById('repair-confirm-modal')?.hidden;
  const tagEditorOpen = !document.getElementById('tag-editor-modal')?.hidden;
  const tagEditConfirmOpen = !document.getElementById('tag-edit-confirm-modal')?.hidden;
  if (!trackModalOpen && !lightboxOpen && !utilityModalOpen && !repairConfirmOpen && !tagEditorOpen && !tagEditConfirmOpen) {
    document.body.classList.remove('modal-open');
  }
}

function getTagEditorTrackIdentity(track) {
  return String(track?.path || track?.cue_segment_ref || track?.cueSegmentRef || '');
}

function getTagEditorTrackFormat(track) {
  if (track?.cue_segment_ref || track?.cueSegmentRef) return 'CUE';
  return getTrackFileType(track);
}

// Owner 2026-12-05: "00:5:00" was refused, so Apply never enabled. A time is read as mm:ss[:ff] with one- or
// two-digit seconds and frames (75 a second) and shown as mm:ss:ff once committed.
function parseCueTimecode(value) {
  const match = String(value || '').trim().match(/^(\d+):(\d{1,2})(?::(\d{1,2}))?$/);
  const [minutes, seconds, frames = 0] = match ? match.slice(1).filter(Boolean).map(Number) : [];
  if (!match || seconds > 59 || frames > 74) {
    throw new Error('Enter the time as mm:ss or mm:ss:ff (seconds 0-59, frames 0-74).');
  }
  return ((minutes * 60) + seconds) * 75 + frames;
}

function formatCueTimecode(value) {
  const totalFrames = Number(value);
  if (!Number.isInteger(totalFrames) || totalFrames < 0) return '';
  const minutes = Math.floor(totalFrames / (60 * 75));
  const seconds = Math.floor(totalFrames / 75) % 60;
  const frames = totalFrames % 75;
  return [minutes, seconds, frames].map(part => String(part).padStart(2, '0')).join(':');
}

// A track's END is the next track's INDEX 01: one boundary, so a draft of either shows in both fields at once,
// with every neighbouring start the draft pushes along. The last track ends where its image does.
function getCueBoundaryFrames(tracks, index, draft) {
  const startOf = (track) => {
    const identity = getTagEditorTrackIdentity(track);
    const moved = draft?.cue_segment_ref === identity ? draft : draft?.moves?.find(move => move.cue_segment_ref === identity);
    return moved ? moved.start_frame : track?.cue_structure?.start_frame;
  };
  const next = tracks[index + 1];
  return { index01: startOf(tracks[index]), end: next ? startOf(next) : tracks[index]?.cue_structure?.end_frame };
}

// What the owner typed into a timecode field stays there until it is committed valid or applied.
function getCueTypedValue(track, field) {
  const typing = state.tagEditor?.cueTyping;
  return typing?.field === field && typing.identity === getTagEditorTrackIdentity(track) ? typing.value : null;
}

// The shortest a track may become when a moved boundary pushes its neighbours along (cue_corrections.py).
const CUE_MIN_TRACK_FRAMES = 75;

// Owner 2026-12-05: "the border of the next cue track index should move. no overlapping." The starts of one image's
// tracks once track [index] starts at [startFrame]: every neighbour it would overlap moves along, keeping a second.
// The same rule as cue_corrections.cascade_cue_boundaries, which applies it.
function cascadeCueBoundaries(starts, imageEnd, index, startFrame) {
  const earliest = index * CUE_MIN_TRACK_FRAMES;
  const latest = imageEnd - (starts.length - index) * CUE_MIN_TRACK_FRAMES;
  if (startFrame < earliest || startFrame > latest) {
    throw new Error(`This time leaves no room for the other tracks. Choose a time from ${formatCueTimecode(earliest)} to ${formatCueTimecode(latest)}.`);
  }
  const moved = [...starts];
  moved[index] = startFrame;
  for (let position = index - 1; position >= 0; position -= 1) {
    moved[position] = Math.min(moved[position], moved[position + 1] - CUE_MIN_TRACK_FRAMES);
  }
  for (let position = index + 1; position < moved.length; position += 1) {
    moved[position] = Math.max(moved[position], moved[position - 1] + CUE_MIN_TRACK_FRAMES);
  }
  return moved;
}

// The correction a typed time makes (the target's start, which Apply sends) and the neighbouring starts it moves
// (`moves`, shown at once and set by the server's same rule). Only the tracks of the target's image move.
function buildCueBoundaryCorrection(tracks, trackIdentity, field, value) {
  const cueTracks = Array.isArray(tracks) ? tracks : [];
  const selectedIndex = cueTracks.findIndex(
    track => getTagEditorTrackIdentity(track) === String(trackIdentity || ''),
  );
  const targetIndex = field === 'end' ? selectedIndex + 1 : selectedIndex;
  if (!['end', 'index_01'].includes(field) || selectedIndex < 0 || targetIndex >= cueTracks.length) {
    throw new Error('CUE boundary is not editable.');
  }
  const target = cueTracks[targetIndex];
  const targetIdentity = getTagEditorTrackIdentity(target);
  const baseRevision = String(target?.cue_structure?.base_revision_sha256 || '');
  if (!targetIdentity || !/^[0-9a-f]{64}$/.test(baseRevision)) {
    throw new Error('CUE revision is unavailable.');
  }
  const startFrame = parseCueTimecode(value);
  // Changed back to the saved time, the boundary has nothing to apply.
  if (startFrame === Number(target.cue_structure.start_frame)) return null;
  const image = cueTracks.filter(track => (
    String(track?.cue_structure?.media_file_name || '') === String(target.cue_structure.media_file_name || '')
  ));
  const starts = image.map(track => Number(track?.cue_structure?.start_frame));
  const imageEnd = Number(image[image.length - 1]?.cue_structure?.end_frame);
  if (!starts.every(Number.isFinite) || !Number.isFinite(imageEnd)) throw new Error('CUE boundary is not editable.');
  const moved = cascadeCueBoundaries(starts, imageEnd, image.indexOf(target), startFrame);
  return {
    cue_segment_ref: targetIdentity,
    base_revision_sha256: baseRevision,
    start_frame: startFrame,
    moves: image
      .map((track, index) => ({ cue_segment_ref: getTagEditorTrackIdentity(track), start_frame: moved[index] }))
      .filter((move, index) => move.cue_segment_ref !== targetIdentity && move.start_frame !== starts[index]),
  };
}

function getTagEditorTracks(album, mode = 'problematic') {
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  if (mode === 'all') return tracks;
  if (mode === 'selected') {
    const selectedPaths = new Set(
      (Array.isArray(album?.selected_track_paths) ? album.selected_track_paths : [])
        .map(path => String(path || ''))
        .filter(Boolean),
    );
    return tracks.filter(track => selectedPaths.has(getTagEditorTrackIdentity(track)));
  }
  const problemPaths = new Set((Array.isArray(album?.track_problem_rows) ? album.track_problem_rows : [])
    .map((row) => String(row.path || ''))
    .filter(Boolean));
  if (!problemPaths.size) return tracks;
  return tracks.filter((track) => problemPaths.has(getTagEditorTrackIdentity(track)));
}

function getTrackTagInitialValues(track, album) {
  const usesTrackOwnedIdentity = album?.tag_editor_collection === true;
  return {
    artist: usesTrackOwnedIdentity
      ? String(track?.tag_artist ?? track?.artist ?? '')
      : String(track?.tag_artist || track?.artist || album?.album_artist || ''),
    album_artist: usesTrackOwnedIdentity
      ? String(track?.album_artist ?? '')
      : String(track?.album_artist || album?.raw_album_artist || album?.album_artist || track?.artist || ''),
    album: usesTrackOwnedIdentity || Object.prototype.hasOwnProperty.call(track || {}, 'album')
      ? String(track?.album ?? '')
      : String(album?.raw_name || album?.name || ''),
    title: String(track?.title || ''),
    genre: String(track?.genre || ''),
    // A track that reports its own year (even an erased one) wins over the
    // album summary, which may predate the last save.
    year: Object.prototype.hasOwnProperty.call(track || {}, 'year')
      ? String(track?.year ?? '')
      : String(album?.year ?? ''),
    track_number: String(track?.track_number ?? ''),
    disc_number: String(track?.disc_number ?? ''),
    total_discs: String(track?.total_discs ?? ''),
    disc_subtitle: String(track?.disc_subtitle || ''),
    exception_type: String(track?.exception_type || ''),
    custom_collection_name: String(track?.custom_collection_name || ''),
    edition: String(track?.edition || album?.edition || ''),
    album_type: String(track?.album_type || ''),
    // The account's app rating, never the files' rating tag: a cleared rating starts empty.
    album_rating: Number.isInteger(album?.album_preference?.rating) ? String(album.album_preference.rating) : '',
  };
}

function buildChangedTagEditorUpdates(album, tracks, valuesByPath) {
  const updates = {};
  (tracks || []).forEach((track) => {
    const path = getTagEditorTrackIdentity(track);
    if (!path) return;
    const currentValues = valuesByPath?.[path];
    if (!currentValues || typeof currentValues !== 'object') return;
    const initialValues = getTrackTagInitialValues(track, album);
    const changedFields = {};
    Object.keys(initialValues).forEach((field) => {
      const nextValue = String(currentValues[field] ?? '');
      const initialValue = String(initialValues[field] ?? '');
      if (nextValue !== initialValue) {
        changedFields[field] = nextValue;
      }
    });
    if (Object.keys(changedFields).length) {
      updates[path] = changedFields;
    }
  });
  return keepJoinedBonusAlbumTags(album, updates);
}

// The bonus songs of a joined album (track_rows marked joined_bonus) are listed with the album's own, in files
// tagged with the bonus album's title. A new Album typed over the album's own songs and the bonus songs together
// renames the album: it is not written to the bonus files, which would make them plain songs of the album. A new
// Edition typed over them is not written to a disc with a name of its own (named_disc). An Album or Edition given
// to bonus songs only is the user's own choice and is written.
function keepJoinedBonusAlbumTags(album, updates) {
  const bonus = new Map((Array.isArray(album?.track_rows) ? album.track_rows : [])
    .filter((row) => row?.joined_bonus).map((row) => [String(row.path || ''), row]));
  if (!bonus.size) return updates;
  const [albumTyped, editionTyped] = ['album', 'edition'].map((field) => Object.entries(updates).some(
    ([path, fields]) => !bonus.has(path) && Object.prototype.hasOwnProperty.call(fields, field)));
  if (!albumTyped && !editionTyped) return updates;
  return Object.fromEntries(Object.entries(updates).flatMap(([path, fields]) => {
    if (!bonus.has(path)) return [[path, fields]];
    const kept = { ...fields };
    if (albumTyped) delete kept.album;
    if (editionTyped && bonus.get(path).named_disc) delete kept.edition;
    return Object.keys(kept).length ? [[path, kept]] : [];
  }));
}

function applyTagEditsToNonAlbumView(album, updates) {
  const view = state.view || (state.view = {});
  view.non_album_tracks = applyTagEditsToNonAlbumTracks(view.non_album_tracks, album, updates);
  // Owner 2026-11-18: the library-wide list behind Loose Tracks and every collection page follows the same
  // edit, so the open page and the collections tree change at once instead of after a reload.
  // The owned list wins over the view's copy: a background refresh can leave the view with an empty list.
  const ownedLibraryTracks = typeof currentLibraryLooseTracks === 'function' ? currentLibraryLooseTracks(view) : null;
  const libraryBase = ownedLibraryTracks || (Array.isArray(view.library_non_album_tracks) ? view.library_non_album_tracks : null);
  if (libraryBase) {
    const libraryTracks = applyTagEditsToNonAlbumTracks(libraryBase, album, updates);
    if (ownedLibraryTracks) replaceCurrentLibraryLooseTracks(libraryTracks, view);
    view.library_non_album_tracks = libraryTracks;
  }
  // A collection read on its own follows the same edit.
  if (typeof updateCollectionLooseTracks === 'function') {
    updateCollectionLooseTracks((tracks) => applyTagEditsToNonAlbumTracks(tracks, album, updates));
  }
  if (typeof updateGalleryMainControls === 'function') updateGalleryMainControls();
  if (typeof syncCustomCollectionsAfterTagEdit === 'function') syncCustomCollectionsAfterTagEdit();
  // Owner 2026-11-18: an edit that empties the open collection follows its tracks to the collection the last of
  // them went to, and the tree selects it; otherwise the open page redraws in place.
  const destination = collectionLeftByTagEdit(updates);
  if (destination && typeof openLooseTracksPage === 'function') openLooseTracksPage({ collectionName: destination });
  else if (typeof refreshOpenLooseTracksPage === 'function') refreshOpenLooseTracksPage();
  return view.non_album_tracks;
}

function collectionLeftByTagEdit(updates) {
  if (typeof libraryLooseTracksPageOpen !== 'function' || !libraryLooseTracksPageOpen()) return '';
  const openCollection = String(state.ui?.nonAlbumCollectionName || '').trim();
  if (!openCollection || typeof getVisibleNonAlbumTracks !== 'function'
    || getVisibleNonAlbumTracks({ libraryWide: true, collectionName: openCollection }).length) return '';
  const destinations = Object.values(updates || {})
    .map((edits) => String(edits?.custom_collection_name || '').trim())
    .filter((name) => name && name !== openCollection);
  return destinations.at(-1) || '';
}

function applyTagEditsToNonAlbumTracks(tracks, album, updates) {
  const currentTracks = Array.isArray(tracks) ? tracks.slice() : [];
  // A track is known by its path, or by its media reference where the list carries no paths; a track with
  // neither stays as it is (it used to be dropped, emptying the list for such a viewer).
  const identity = (track) => String(track?.path || track?.media_ref || track?.mediaRef || '');
  const tracksByPath = new Map(
    (Array.isArray(album?.tracks) ? album.tracks : [])
      .map((track) => [identity(track), track])
      .filter(([path]) => path),
  );
  const nextByPath = new Map(
    currentTracks.map((track, index) => [identity(track) || `unidentified:${index}`, track]),
  );
  Object.entries(updates || {}).forEach(([path, edits]) => {
    const hasAlbumEdit = Object.prototype.hasOwnProperty.call(edits || {}, 'album');
    const hasExceptionEdit = Object.prototype.hasOwnProperty.call(edits || {}, 'exception_type');
    const hasCollectionNameEdit = Object.prototype.hasOwnProperty.call(
      edits || {},
      'custom_collection_name',
    );
    if (!hasAlbumEdit && !hasExceptionEdit && !hasCollectionNameEdit) return;
    const normalizedPath = String(path || '');
    if (!normalizedPath) return;
    const track = tracksByPath.get(normalizedPath) || nextByPath.get(normalizedPath) || {};
    const albumName = hasAlbumEdit
      ? String(edits.album || '').trim()
      : String(
        Object.prototype.hasOwnProperty.call(track, 'album')
          ? track.album || ''
          : album?.raw_name || album?.name || '',
      ).trim();
    const exceptionType = hasExceptionEdit
      ? String(edits.exception_type || '').trim()
      : String(track?.exception_type || '').trim();
    if (albumName && !exceptionType) {
      nextByPath.delete(normalizedPath);
      return;
    }
    nextByPath.set(normalizedPath, {
      ...track,
      ...edits,
      ...(track.path || !(track.media_ref || track.mediaRef) ? { path: normalizedPath } : {}),
      artist: String(track?.artist || album?.album_artist || 'Unknown Artist'),
      title: String(edits.title || track?.title || 'Unknown track'),
      album: albumName,
      exception_type: exceptionType,
      custom_collection_name: hasCollectionNameEdit
        ? String(edits.custom_collection_name || '').trim()
        : String(track?.custom_collection_name || '').trim(),
      reason_label: exceptionType,
      display_path: String(track?.display_path || track?.file_name || ''),
    });
  });
  return Array.from(nextByPath.values());
}

function normalizeCommittedTrackTagValues(values) {
  const nextValues = { ...(values || {}) };
  ['year', 'track_number', 'disc_number', 'total_discs', 'album_rating'].forEach((field) => {
    if (Object.prototype.hasOwnProperty.call(nextValues, field)) {
      nextValues[field] = parseOptionalInteger(nextValues[field]);
    }
  });
  if (Object.prototype.hasOwnProperty.call(nextValues, 'exception_type')) {
    nextValues.exception_type = String(nextValues.exception_type || '').trim();
  }
  if (Object.prototype.hasOwnProperty.call(nextValues, 'edition')) {
    nextValues.edition = String(nextValues.edition || '').trim();
  }
  return nextValues;
}

function installCommittedTagValues(album, committedValues) {
  if (!committedValues || typeof committedValues !== 'object' || Array.isArray(committedValues)) {
    return;
  }
  const tagEditor = state.tagEditor || (state.tagEditor = {});
  const editorValues = tagEditor.values || (tagEditor.values = {});
  const trackCollections = [
    Array.isArray(album?.tracks) ? album.tracks : [],
    Array.isArray(tagEditor.tracks) ? tagEditor.tracks : [],
    Array.isArray(tagEditor.album?.tracks) ? tagEditor.album.tracks : [],
  ];
  const currentNonAlbumTracks = Array.isArray(state.view?.non_album_tracks)
    ? state.view.non_album_tracks
    : [];
  trackCollections.push(currentNonAlbumTracks);

  Object.entries(committedValues).forEach(([path, values]) => {
    const normalizedPath = String(path || '');
    if (!normalizedPath || !values || typeof values !== 'object' || Array.isArray(values)) return;
    editorValues[normalizedPath] = {
      ...(editorValues[normalizedPath] || {}),
      ...Object.fromEntries(
        Object.entries(values).map(([field, value]) => [field, String(value ?? '')]),
      ),
    };
    const normalizedValues = normalizeCommittedTrackTagValues(values);
    const seen = new Set();
    trackCollections.forEach((tracks) => {
      tracks.forEach((track) => {
        if (!track || seen.has(track) || String(track.path || '') !== normalizedPath) return;
        seen.add(track);
        Object.assign(track, normalizedValues);
      });
    });
  });

  applyTagEditsToNonAlbumView(album, committedValues);
  // An Exception or Album save can move a track into or out of Loose Tracks without raising the inventory
  // revision their reads are keyed by, so the committed save forgets the artist's count and the library's
  // search answer, and asks again for those on screen.
  const changesLooseMembership = Object.values(committedValues).some((values) => (
    values && typeof values === 'object'
    && ['album', 'exception_type', 'custom_collection_name'].some((field) => Object.prototype.hasOwnProperty.call(values, field))
  ));
  if (!changesLooseMembership || !state.view) return;
  if (typeof refreshLooseTrackProblemFlagsAfterSave === 'function') {
    void refreshLooseTrackProblemFlagsAfterSave(Object.keys(committedValues)).catch(() => {});
  }
  delete state.view.library_non_album_search_probe_scope;
  delete state.view.library_non_album_search_probe_answered_scope;
  delete state.view.library_non_album_tracks_hydrated_scope;
  if (state.view.non_album_track_count_scope && typeof hydrateArtistNonAlbumAvailability === 'function') {
    delete state.view.non_album_track_count_scope;
    void hydrateArtistNonAlbumAvailability().catch(() => {});
  }
  if (String(state.view.query || '').trim() && typeof hydrateLibraryNonAlbumTracks === 'function') {
    void hydrateLibraryNonAlbumTracks().catch(() => {});
  }
}

function getTagEditorPendingIconMarkup() {
  return `
    <span class="tag-editor-track-pending" data-tag-editor-pending="1" role="img" aria-label="Pending changes" title="Pending changes">
      <svg viewBox="0 0 16 16" focusable="false" aria-hidden="true">
        <path d="M4 1h8M4 15h8M5 2v2.2c0 1.1.6 2.1 1.6 2.6L8 7.5l1.4-.7c1-.5 1.6-1.5 1.6-2.6V2M5 14v-2.2c0-1.1.6-2.1 1.6-2.6L8 8.5l1.4.7c1 .5 1.6 1.5 1.6 2.6V14"/>
      </svg>
    </span>`;
}

function getLibraryExceptionTypeChoices() {
  const values = ['Interview', 'Non-album rarity', 'Custom Collection'];
  const seen = new Set(values.map((value) => value.toLocaleLowerCase()));
  (Array.isArray(state.view?.non_album_tracks) ? state.view.non_album_tracks : []).forEach((track) => {
    const value = String(track?.exception_type || '').trim();
    const key = value.toLocaleLowerCase();
    if (!value || seen.has(key)) return;
    seen.add(key);
    values.push(value);
  });
  return values;
}

function isCustomCollectionException(value) {
  return String(value || '').trim() === 'Custom Collection';
}

function buildTagEditorExceptionOptionsHtml(values = getLibraryExceptionTypeChoices(), currentValue = '') {
  const selected = String(currentValue || '').trim();
  const choices = ['', ...values.filter((value) => String(value || '').trim())];
  return choices.map((value) => (
    `<button type="button" role="option" aria-selected="${value === selected ? 'true' : 'false'}" tabindex="-1" data-tag-editor-exception-option="${escapeHtml(value)}">${escapeHtml(value || 'None')}</button>`
  )).join('');
}

let tagEditorExceptionMenuCleanup = null;

function getTagEditorExceptionMenuHeight(menu) {
  return Math.max(
    Number(menu?.scrollHeight || 0),
    Number(menu?.getBoundingClientRect?.().height || 0),
  );
}

function getTagEditorExceptionMenuLayout(inputRect, menuHeight, boundaryRect, viewportWidth, viewportHeight) {
  const inset = 8;
  const maxMenuHeight = Math.min(240, Math.floor(viewportHeight * 0.4));
  const boundaryTop = Math.max(inset, Number(boundaryRect?.top ?? inset));
  const boundaryBottom = Math.min(viewportHeight - inset, Number(boundaryRect?.bottom ?? viewportHeight - inset));
  const availableBelow = Math.max(0, boundaryBottom - inputRect.bottom);
  const availableAbove = Math.max(0, inputRect.top - boundaryTop);
  const placement = availableBelow >= Math.min(menuHeight, maxMenuHeight) || availableBelow >= availableAbove
    ? 'below'
    : 'above';
  const availableHeight = placement === 'below' ? availableBelow : availableAbove;
  const height = Math.max(0, Math.min(menuHeight, maxMenuHeight, availableHeight));
  const width = Math.min(inputRect.width, viewportWidth - (inset * 2));
  const left = Math.max(inset, Math.min(inputRect.left, viewportWidth - inset - width));
  const top = placement === 'below' ? inputRect.bottom - 1 : inputRect.top - height + 1;
  return { placement, top, left, width, maxHeight: height, scrolling: height < menuHeight };
}

function positionTagEditorExceptionMenu(input, menu) {
  const footer = document.getElementById('tag-editor-footer');
  const dialog = input.closest('.tag-editor-dialog');
  const viewportWidth = window.visualViewport?.width || window.innerWidth;
  const viewportHeight = window.visualViewport?.height || window.innerHeight;
  const dialogRect = dialog?.getBoundingClientRect();
  const footerRect = footer?.getBoundingClientRect();
  const layout = getTagEditorExceptionMenuLayout(
    input.getBoundingClientRect(),
    getTagEditorExceptionMenuHeight(menu),
    {
      top: dialogRect?.top ?? 0,
      bottom: footerRect?.top ?? dialogRect?.bottom ?? viewportHeight,
    },
    viewportWidth,
    viewportHeight,
  );
  menu.dataset.placement = layout.placement;
  menu.style.position = 'fixed';
  menu.style.top = `${layout.top}px`;
  menu.style.left = `${layout.left}px`;
  menu.style.width = `${layout.width}px`;
  menu.style.maxHeight = `${layout.maxHeight}px`;
  menu.style.overflowY = layout.scrolling ? 'auto' : 'visible';
}

function closeTagEditorExceptionMenu({ restoreFocus = false } = {}) {
  const form = getTagEditorElements().form;
  const input = form?.querySelector('[data-tag-field="exception_type"]');
  const menu = document.getElementById('tag-editor-exception-menu');
  if (!menu) return;
  tagEditorExceptionMenuCleanup?.();
  tagEditorExceptionMenuCleanup = null;
  menu.hidden = true;
  delete menu.dataset.placement;
  ['position', 'top', 'left', 'width', 'max-height', 'overflow-y'].forEach((name) => menu.style.removeProperty(name));
  input?.setAttribute('aria-expanded', 'false');
  if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
  if (restoreFocus) input?.focus?.({ preventScroll: true });
}

function openTagEditorExceptionMenu() {
  const form = getTagEditorElements().form;
  const input = form?.querySelector('[data-tag-field="exception_type"]');
  const menu = document.getElementById('tag-editor-exception-menu');
  if (!input || !menu || input.disabled) return false;
  tagEditorExceptionMenuCleanup?.();
  tagEditorExceptionMenuCleanup = null;
  menu.innerHTML = buildTagEditorExceptionOptionsHtml(getLibraryExceptionTypeChoices(), input.value);
  menu.hidden = false;
  input.setAttribute('aria-expanded', 'true');
  followTrigger(menu, input, () => positionTagEditorExceptionMenu(input, menu));
  const closeOnScroll = () => closeTagEditorExceptionMenu();
  form.addEventListener('scroll', closeOnScroll, { once: true });
  tagEditorExceptionMenuCleanup = () => form.removeEventListener('scroll', closeOnScroll);
  return true;
}

function toggleTagEditorExceptionMenu(input) {
  if (input?.getAttribute('aria-expanded') === 'true') {
    closeTagEditorExceptionMenu();
    return false;
  }
  return openTagEditorExceptionMenu();
}

// Owner rule (2026-11-29): a track whose Album tag is non-empty belongs to that album, so an exception and a
// non-empty Album tag never coexist. Choosing one on tracks that have the other asks first (the shared
// confirm dialog); Yes clears the other on those tracks, No changes nothing. The server keeps the same rule.
async function confirmTagEditorAlbumExceptionRule(field, nextValue, selectedPaths) {
  const value = String(nextValue || '').trim();
  if (!value) return true;
  const values = state.tagEditor.values || {};
  const clearedField = field === 'exception_type' ? 'album' : 'exception_type';
  const affected = selectedPaths.filter((path) => String(values[path]?.[clearedField] ?? '').trim());
  if (!affected.length) return true;
  const tracks = affected.length === 1 ? 'this track' : `these ${affected.length} tracks`;
  const accepted = await showAppConfirmDialog(field === 'exception_type'
    ? {
      title: 'Clear the Album tag?',
      message: `A track with an exception doesn't belong to an album. Setting "${value}" clears the Album tag of ${tracks}.`,
      acceptLabel: 'Clear Album',
      cancelLabel: 'Cancel',
    }
    : {
      title: 'Remove the exception?',
      message: `A track with an Album tag belongs to that album. Setting the Album to "${value}" removes the exception of ${tracks}.`,
      acceptLabel: 'Remove exception',
      cancelLabel: 'Cancel',
    });
  if (!accepted) return false;
  affected.forEach((path) => {
    values[path] = {
      ...values[path],
      [clearedField]: '',
      ...(clearedField === 'exception_type' ? { custom_collection_name: '' } : {}),
    };
  });
  const clearedInput = getTagEditorElements().form?.querySelector(`[data-tag-field="${clearedField}"]`);
  if (clearedInput) clearedInput.value = getTagEditorFieldDisplayValue(clearedField, selectedPaths).value;
  if (clearedField === 'exception_type') syncTagEditorCollectionFields(selectedPaths);
  return true;
}

async function selectTagEditorExceptionOption(value) {
  const input = getTagEditorElements().form?.querySelector('[data-tag-field="exception_type"]');
  if (!input) return;
  const selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || []);
  closeTagEditorExceptionMenu();
  if (!(await confirmTagEditorAlbumExceptionRule('exception_type', value, selectedPaths))) {
    input.focus?.({ preventScroll: true });
    return;
  }
  input.value = String(value || '');
  input.dispatchEvent(new Event('input', { bubbles: true }));
  closeTagEditorExceptionMenu({ restoreFocus: true });
}

// A committed Album value (change) on tracks with an exception asks first; No restores the Album they had.
async function confirmTagEditorAlbumChange(albumInput) {
  const selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || []);
  const before = state.tagEditor.albumBeforeEdit || {};
  state.tagEditor.albumBeforeEdit = null;
  if (await confirmTagEditorAlbumExceptionRule('album', albumInput.value, selectedPaths)) {
    syncTagEditorPendingChanges();
    return true;
  }
  selectedPaths.forEach((path) => {
    if (!Object.prototype.hasOwnProperty.call(before, path)) return;
    state.tagEditor.values[path] = { ...(state.tagEditor.values[path] || {}), album: before[path] };
  });
  albumInput.value = getTagEditorFieldDisplayValue('album', selectedPaths).value;
  syncTagEditorPendingChanges();
  return false;
}

function syncTagEditorCollectionFields(selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || [])) {
  const form = getTagEditorElements().form;
  if (!form) return true;
  const exceptionInput = form.querySelector('[data-tag-field="exception_type"]');
  const collectionInput = form.querySelector('[data-tag-field="custom_collection_name"]');
  const collectionField = form.querySelector('[data-custom-collection-name-field]');
  const menu = document.getElementById('tag-editor-exception-menu');
  if (menu) menu.innerHTML = buildTagEditorExceptionOptionsHtml(getLibraryExceptionTypeChoices(), exceptionInput?.value);
  const isCollection = isCustomCollectionException(exceptionInput?.value);
  if (collectionField) collectionField.hidden = !isCollection;
  if (collectionInput) collectionInput.disabled = !isCollection || selectedPaths.length === 0;
  if (!isCollection) return true;
  return selectedPaths.every((path) => (
    String(state.tagEditor.values?.[path]?.custom_collection_name || '').trim()
  ));
}

function syncTagEditorPendingChanges() {
  const els = getTagEditorElements();
  const pending = buildChangedTagEditorUpdates(
    state.tagEditor.album,
    state.tagEditor.tracks || [],
    state.tagEditor.values || {},
  );
  const pendingPaths = new Set(Object.keys(pending));
  if (state.tagEditor.cueDraft?.cue_segment_ref) {
    pendingPaths.add(String(state.tagEditor.cueDraft.cue_segment_ref));
    (state.tagEditor.cueDraft.moves || []).forEach(move => pendingPaths.add(String(move.cue_segment_ref)));
  }
  if (els.albumInput) {
    els.albumInput.removeAttribute('aria-invalid');
    els.albumInput.removeAttribute('aria-describedby');
  }
  if (els.applyButton) {
    els.applyButton.disabled = Boolean(state.tagEditor.changedAlbum) || (state.tagEditor.activeView === 'cue'
      ? !state.tagEditor.cueDraft
      : pendingPaths.size === 0 || !syncTagEditorCollectionFields());
  }
  els.list?.querySelectorAll('[data-tag-editor-track]').forEach((button) => {
    const path = String(button.getAttribute('data-tag-editor-track') || '');
    const marker = button.querySelector('[data-tag-editor-pending="1"]');
    if (pendingPaths.has(path) && !marker) {
      button.insertAdjacentHTML('beforeend', getTagEditorPendingIconMarkup());
    } else if (!pendingPaths.has(path) && marker) {
      marker.remove();
    }
  });
  if (typeof syncTagEditorMusicBrainzHints === 'function') syncTagEditorMusicBrainzHints();
  return pending;
}

function parseOptionalInteger(value) {
  const text = String(value ?? '').trim();
  if (!text) return null;
  const parsed = Number.parseInt(text, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

function inferOptimisticBlankAlbumMembership(target, tracks) {
  if (String(target?.album || '').trim()) return '';
  const targetNumber = parseOptionalInteger(String(target?.track_number ?? '').split('/', 1)[0]);
  // Same album folder (disc folders count as their parent): the server names it opaquely.
  const targetFolder = String(target?.folder_id || '');
  if (targetNumber == null || targetNumber <= 0 || !targetFolder) return '';
  const targetPath = String(target?.path || '');
  const siblings = tracks.flatMap((candidate) => {
    const candidatePath = String(candidate?.path || '');
    const candidateAlbum = String(candidate?.album || '').trim();
    const candidateNumber = parseOptionalInteger(String(candidate?.track_number ?? '').split('/', 1)[0]);
    const sameContainer = String(candidate?.folder_id || '') === targetFolder;
    const meaningfulAlbum = candidateAlbum
      && !['unknown', 'unknown artist', 'unknown album', 'none', 'null'].includes(candidateAlbum.toLocaleLowerCase())
      && !/^[!\-\s[(]*non[\s_-]*album(?:\b.*)?$/i.test(candidateAlbum);
    return candidatePath && candidatePath !== targetPath && sameContainer
      && candidateNumber != null && candidateNumber > 0 && meaningfulAlbum
      ? [[candidateAlbum, candidateNumber]]
      : [];
  });
  const albumNames = new Map(siblings.map(([name]) => [name.toLocaleLowerCase(), name]));
  if (siblings.length < 2 || albumNames.size !== 1) return '';
  if (!siblings.some(([, number]) => Math.abs(number - targetNumber) === 1)) return '';
  return albumNames.values().next().value;
}

// Tracks moved into an album that already exists join it, so the optimistic
// album is the merged one. Only a destination whose track list is fully known
// can be joined; otherwise the server's answer completes it.
function joinCompleteDestinationAlbum(bucket, sourceTrackPaths) {
  const key = String(bucket?.key || '').trim().toLowerCase();
  if (!key) return;
  const candidates = [
    typeof getCachedHydratedTrackModalAlbum === 'function' ? getCachedHydratedTrackModalAlbum(key) : null,
    typeof getIndexedAlbum === 'function' ? getIndexedAlbum(key) : null,
  ];
  const destination = candidates.find((candidate) => (
    candidate
    && Array.isArray(candidate.tracks)
    && candidate.tracks.length
    && !(typeof albumRequiresHydration === 'function' && albumRequiresHydration(candidate))
  ));
  if (!destination) return;
  const movedPaths = new Set(bucket.tracks.map((track) => String(track?.path || '')));
  const destinationTracks = destination.tracks.filter((track) => {
    const path = String(track?.path || '');
    return !movedPaths.has(path) && !sourceTrackPaths.has(path);
  });
  if (!destinationTracks.length) return;
  bucket.tracks = [...deepCloneJson(destinationTracks), ...bucket.tracks];
  bucket.total_duration_seconds += destinationTracks.reduce((total, track) => total + Number(track?.duration_seconds || 0), 0);
  if (destination.album_id != null) bucket.album_id = destination.album_id;
  ['cover_ref', 'cover_preview_url'].forEach((field) => {
    if (destination[field]) bucket[field] = destination[field];
  });
  // Server track rows cover only part of the merged list; the tracks describe it.
  delete bucket.track_rows;
}

// Owner (2026-11-29, TRACK-ARTIST-FEATURED): an edited credit shows on its Album Details row at Save. The server's
// row is stale, so the row is rebuilt from the edited track: its own title, and its artist when that artist is
// not the album's. The server's row replaces it once the save is read back.
function buildOptimisticCreditTrackRow(sourceTrackRow, track, albumArtist) {
  const artist = String(track?.artist || '').trim();
  const ownsAlbum = artist.toLocaleLowerCase() === String(albumArtist || '').trim().toLocaleLowerCase();
  // The server's credit parts, which the table draws in place of the text, name the credit before the edit.
  const { secondary_credit: _staleParts, ...row } = deepCloneJson(sourceTrackRow);
  return {
    ...row,
    title: String(track?.title || '').trim() || sourceTrackRow.title,
    secondary_artist: artist && !ownsAlbum ? artist : null,
  };
}

// A credit's parts without the album's own artist; its featured artists, from the "feat. " lead on, all stay.
function creditPartsWithoutAlbumArtist(parts, albumArtistKey) {
  const featuredFrom = parts.findIndex((part) => part?.lead);
  const kept = parts.filter((part, index) => (
    (featuredFrom >= 0 && index >= featuredFrom) || String(part?.name || '').trim().toLocaleLowerCase() !== albumArtistKey
  ));
  return kept.map((part, index) => (index === kept.length - 1 ? { ...part, join: '' } : part));
}

function buildOptimisticUpdatedAlbumsFromEdits(album, updates) {
  const sourceTracks = deepCloneJson(Array.isArray(album?.tracks) ? album.tracks : []) || [];
  if (!sourceTracks.length) return [];
  const sourceTrackRows = Array.isArray(album?.track_rows) ? album.track_rows : null;
  const sourceTrackRowByPath = new Map(
    (sourceTrackRows || [])
      .map((row) => {
        const path = String(row?.path || row?.track_ref || '').trim();
        return path ? [path, row] : null;
      })
      .filter(Boolean),
  );
  const sourceTrackPaths = new Set(
    sourceTracks.map((track) => String(track?.path || '')).filter(Boolean),
  );
  const rememberedSourceAlbum = typeof findRememberedRuntimeAlbumCoverAuthority === 'function'
    ? findRememberedRuntimeAlbumCoverAuthority(album)
    : null;
  const visibleSourceAlbum = findVisibleAlbumByTrackPaths(sourceTrackPaths) || album;
  const coverSourceAlbum = rememberedSourceAlbum || visibleSourceAlbum;
  const sourceAlbumPreference = album?.album_preference
    || visibleSourceAlbum?.album_preference
    || null;
  const sourceKey = String(album?.key || '').trim().toLowerCase();
  const sourceSeparateReleaseMarkerIndex = sourceKey.indexOf('::year::');
  const sourceSeparateReleaseBaseKey = sourceSeparateReleaseMarkerIndex >= 0
    ? sourceKey.slice(0, sourceSeparateReleaseMarkerIndex)
    : '';
  const updatedTracks = sourceTracks.map((track) => {
    const path = String(track?.path || '');
    const edits = updates?.[path];
    const inheritedEdition = String(track?.edition || album?.edition || '').trim();
    if (!edits || typeof edits !== 'object') {
      return {
        ...track,
        edition: inheritedEdition || null,
      };
    }
    const hasYearEdit = Object.prototype.hasOwnProperty.call(edits, 'year');
    const hasDiscNumberEdit = Object.prototype.hasOwnProperty.call(edits, 'disc_number');
    const hasTotalDiscsEdit = Object.prototype.hasOwnProperty.call(edits, 'total_discs');
    const discNumber = hasDiscNumberEdit ? parseOptionalInteger(edits.disc_number) : track.disc_number;
    const totalDiscs = hasTotalDiscsEdit ? parseOptionalInteger(edits.total_discs) : track.total_discs;
    return {
      ...track,
      ...edits,
      year: hasYearEdit ? parseOptionalInteger(edits.year) : parseOptionalInteger(track?.year ?? album?.year),
      track_number: Object.prototype.hasOwnProperty.call(edits, 'track_number') ? parseOptionalInteger(edits.track_number) : track.track_number,
      disc_number: discNumber,
      disc_number_raw: hasDiscNumberEdit || hasTotalDiscsEdit
        ? `${discNumber ?? ''}${totalDiscs == null ? '' : `/${totalDiscs}`}`
        : track.disc_number_raw,
      total_discs: totalDiscs,
      disc_subtitle: Object.prototype.hasOwnProperty.call(edits, 'disc_subtitle') ? String(edits.disc_subtitle || '').trim() : track.disc_subtitle,
      // The typed Album Rating is the album's app rating (below); the file's rating tag never changes.
      album_rating: track.album_rating,
      album_type: Object.prototype.hasOwnProperty.call(edits, 'album_type')
        ? String(edits.album_type || '').trim()
        : String(track?.album_type || '').trim(),
      edition: Object.prototype.hasOwnProperty.call(edits, 'edition')
        ? String(edits.edition || '').trim()
        : (inheritedEdition || null),
      exception_type: Object.prototype.hasOwnProperty.call(edits, 'exception_type') ? String(edits.exception_type || '').trim() : track.exception_type,
    };
  });

  const grouped = new Map();
  updatedTracks.forEach((track) => {
    if (String(track?.exception_type || '').trim()) return;
    const albumArtist = String(track?.album_artist || album?.album_artist || '').trim();
    const inferredAlbumName = inferOptimisticBlankAlbumMembership(track, updatedTracks);
    if (inferredAlbumName) track.is_problematic = true;
    const albumName = String(track?.album || inferredAlbumName).trim();
    if (!albumName) return;
    const edits = updates?.[String(track?.path || '')];
    const hasEditionEdit = Boolean(
      edits
      && typeof edits === 'object'
      && Object.prototype.hasOwnProperty.call(edits, 'edition')
    );
    const edition = String(
      hasEditionEdit ? track?.edition : (track?.edition || album?.edition || ''),
    ).trim();
    const hasYearEdit = Boolean(
      edits
      && typeof edits === 'object'
      && Object.prototype.hasOwnProperty.call(edits, 'year')
    );
    const year = parseOptionalInteger(hasYearEdit ? track?.year : (album?.year ?? track?.year));
    const groupingKey = [
      albumArtist.toLowerCase(),
      albumName.toLowerCase(),
      edition.toLowerCase(),
      year != null ? String(year) : '',
    ].join('::');
    const canonicalKeyParts = [
      albumArtist.toLowerCase(),
      albumName.toLowerCase(),
    ];
    if (edition) canonicalKeyParts.push(edition.toLowerCase());
    const canonicalBaseKey = canonicalKeyParts.join('::');
    if (sourceSeparateReleaseBaseKey === canonicalBaseKey && year != null) {
      canonicalKeyParts.push('year', String(year).toLowerCase());
    }
    if (!grouped.has(groupingKey)) {
      let albumPreference = deepCloneJson(sourceAlbumPreference);
      const preferenceRating = parseOptionalInteger(albumPreference?.rating);
      const visiblePreferenceRating = parseOptionalInteger(
        visibleSourceAlbum?.album_preference?.rating,
      );
      const normalizedRating = preferenceRating ?? visiblePreferenceRating;
      if (normalizedRating != null) {
        if (!albumPreference || typeof albumPreference !== 'object' || Array.isArray(albumPreference)) {
          albumPreference = {};
        }
        albumPreference.rating = normalizedRating;
      }
      grouped.set(groupingKey, {
        key: canonicalKeyParts.join('::'),
        name: albumName,
        album_artist: albumArtist,
        root_provenance: deepCloneJson(album?.root_provenance || visibleSourceAlbum?.root_provenance || null),
        library_root_category: album?.library_root_category || visibleSourceAlbum?.library_root_category,
        source: album?.source || visibleSourceAlbum?.source,
        cover_ref: track?.cover_ref || album?.cover_ref || coverSourceAlbum?.cover_ref || null,
        cover_preview_url: track?.cover_preview_url || album?.cover_preview_url || coverSourceAlbum?.cover_preview_url || null,
        remote_cover_url: track?.remote_cover_url || album?.remote_cover_url || coverSourceAlbum?.remote_cover_url || null,
        remote_cover_thumbnail_url: track?.remote_cover_thumbnail_url || album?.remote_cover_thumbnail_url || coverSourceAlbum?.remote_cover_thumbnail_url || null,
        remote_cover_source: track?.remote_cover_source || album?.remote_cover_source || coverSourceAlbum?.remote_cover_source || null,
        remote_cover_source_label: track?.remote_cover_source_label || album?.remote_cover_source_label || coverSourceAlbum?.remote_cover_source_label || null,
        remote_cover_album_url: track?.remote_cover_album_url || album?.remote_cover_album_url || coverSourceAlbum?.remote_cover_album_url || null,
        remote_cover_width: track?.remote_cover_width || album?.remote_cover_width || coverSourceAlbum?.remote_cover_width || null,
        remote_cover_height: track?.remote_cover_height || album?.remote_cover_height || coverSourceAlbum?.remote_cover_height || null,
        year,
        release_date: String(album?.release_date || '').trim(),
        release_type: String(track?.album_type || album?.release_type || 'ALBUM').trim() || 'ALBUM',
        edition: edition || null,
        album_rating: normalizedRating ?? 0,
        album_preference: albumPreference,
        total_duration_seconds: 0,
        total_duration_display: '',
        tracks: [],
        ...(sourceTrackRows ? { track_rows: [] } : {}),
      });
    }
    const bucket = grouped.get(groupingKey);
    bucket.tracks.push(track);
    const sourceTrackRow = sourceTrackRowByPath.get(String(track?.path || '').trim());
    const invalidatesServerTrackRow = Boolean(
      edits
      && ['artist', 'album_artist', 'title'].some((field) => (
        Object.prototype.hasOwnProperty.call(edits, field)
      )),
    );
    if (sourceTrackRow && Array.isArray(bucket.track_rows)) {
      bucket.track_rows.push(invalidatesServerTrackRow
        ? buildOptimisticCreditTrackRow(sourceTrackRow, track, bucket.album_artist)
        : deepCloneJson(sourceTrackRow));
    }
    bucket.total_duration_seconds += Number(track?.duration_seconds || 0);
    if (!bucket.cover_ref && track?.cover_ref) bucket.cover_ref = track.cover_ref;
    if (!bucket.remote_cover_url && track?.remote_cover_url) {
      bucket.remote_cover_url = track.remote_cover_url;
      bucket.remote_cover_thumbnail_url = track?.remote_cover_thumbnail_url || track.remote_cover_url;
      bucket.remote_cover_source = track?.remote_cover_source || null;
      bucket.remote_cover_source_label = track?.remote_cover_source_label || null;
      bucket.remote_cover_album_url = track?.remote_cover_album_url || null;
      bucket.remote_cover_width = track?.remote_cover_width || null;
      bucket.remote_cover_height = track?.remote_cover_height || null;
    }
    if (!bucket.album_rating) bucket.album_rating = parseOptionalInteger(track?.album_rating) || 0;
    if (edits && typeof edits === 'object' && Object.prototype.hasOwnProperty.call(edits, 'album_rating')) {
      // A typed Album Rating rates the album the track ends in, at once; empty clears it.
      const typedRating = parseOptionalInteger(edits.album_rating) ?? null;
      bucket.album_preference = { ...(bucket.album_preference || {}), rating: typedRating };
    }
  });

  const groupedAlbums = Array.from(grouped.values());
  const groupedAlbumBaseKeyCounts = groupedAlbums.reduce((counts, groupedAlbum) => {
    const key = String(groupedAlbum?.key || '');
    const yearMarkerIndex = key.indexOf('::year::');
    const baseKey = yearMarkerIndex >= 0 ? key.slice(0, yearMarkerIndex) : key;
    counts.set(baseKey, Number(counts.get(baseKey) || 0) + 1);
    return counts;
  }, new Map());
  groupedAlbums.forEach((groupedAlbum) => {
    const key = String(groupedAlbum?.key || '');
    const yearMarkerIndex = key.indexOf('::year::');
    const baseKey = yearMarkerIndex >= 0 ? key.slice(0, yearMarkerIndex) : key;
    const year = parseOptionalInteger(groupedAlbum?.year);
    if (year != null && Number(groupedAlbumBaseKeyCounts.get(baseKey) || 0) > 1) {
      groupedAlbum.key = `${baseKey}::year::${year}`;
    }
  });
  groupedAlbums.forEach((groupedAlbum) => joinCompleteDestinationAlbum(groupedAlbum, sourceTrackPaths));

  return groupedAlbums
    .map((bucket) => {
      const tracks = bucket.tracks.slice().sort((left, right) => {
        const discCompare = Number(left?.disc_number ?? 999) - Number(right?.disc_number ?? 999);
        if (discCompare) return discCompare;
        const trackCompare = Number(left?.track_number ?? 999) - Number(right?.track_number ?? 999);
        if (trackCompare) return trackCompare;
        return String(left?.title || '').localeCompare(String(right?.title || ''), undefined, { sensitivity: 'base' });
      });
      const distinctTrackArtists = new Map();
      tracks.forEach((track) => {
        const artist = String(track?.artist || '').trim();
        const key = artist.toLocaleLowerCase();
        if (artist && !distinctTrackArtists.has(key)) distinctTrackArtists.set(key, artist);
      });
      const destinationAlbumArtistKey = String(bucket.album_artist || '').trim().toLocaleLowerCase();
      const promotesSoleCompilationArtist = (
        ['va', 'v.a.', 'various artists', 'various artist', 'various'].includes(destinationAlbumArtistKey)
        && distinctTrackArtists.size === 1
      );
      const promotedAlbumArtist = promotesSoleCompilationArtist
        ? Array.from(distinctTrackArtists.values())[0]
        : '';
      const promotedAlbumArtistKey = promotedAlbumArtist.toLocaleLowerCase();
      const trackRows = Array.isArray(bucket.track_rows)
        ? bucket.track_rows.map((row) => {
          if (!promotedAlbumArtist) return row;
          const secondaryCredits = String(row?.secondary_artist || '')
            .split(/\s+\/\s+/)
            .map((credit) => credit.trim())
            .filter((credit) => credit && credit.toLocaleLowerCase() !== promotedAlbumArtistKey);
          return {
            ...row,
            secondary_artist: secondaryCredits.join(' / ') || null,
            ...(Array.isArray(row?.secondary_credit)
              ? { secondary_credit: creditPartsWithoutAlbumArtist(row.secondary_credit, promotedAlbumArtistKey) } : {}),
          };
        })
        : null;
      return {
        ...bucket,
        ...(promotedAlbumArtist ? {
          album_artist: promotedAlbumArtist,
          key: [promotedAlbumArtistKey, ...String(bucket.key || '').split('::').slice(1)].join('::'),
        } : {}),
        ...(trackRows ? { track_rows: trackRows } : {}),
        preview_only: false,
        track_count_preview: tracks.length,
        track_paths: tracks.map((track) => String(track?.path || '')).filter(Boolean),
        total_duration_display: formatCanonicalAlbumDuration(bucket.total_duration_seconds),
        tracks,
      };
    })
    .sort((left, right) => String(left.album_artist || '').localeCompare(String(right.album_artist || ''), undefined, { sensitivity: 'base' }));
}

function getSelectedTagEditorPaths(tracks) {
  const validPaths = new Set((tracks || []).map(getTagEditorTrackIdentity).filter(Boolean));
  let selectedPaths = Array.isArray(state.tagEditor.selectedPaths)
    ? state.tagEditor.selectedPaths.map((path) => String(path || '')).filter((path) => validPaths.has(path))
    : [];
  if (!Array.isArray(state.tagEditor.selectedPaths) && state.tagEditor.selectedPath && validPaths.has(String(state.tagEditor.selectedPath))) {
    selectedPaths = [String(state.tagEditor.selectedPath)];
  }
  if (!Array.isArray(state.tagEditor.selectedPaths) && !selectedPaths.length && tracks.length) {
    selectedPaths = [getTagEditorTrackIdentity(tracks[0])].filter(Boolean);
  }
  state.tagEditor.selectedPaths = selectedPaths;
  state.tagEditor.selectedPath = selectedPaths[0] || '';
  return selectedPaths;
}

function getTagEditorTrackDisplayName(track) {
  const title = String(track?.title || '').trim();
  if (String(track?.media_ref || track?.mediaRef || '').trim()) return title || 'Track';
  // A CUE track has no file of its own; its identity is an opaque cue: key (owner 2026-11-17: "not helpful").
  if (!String(track?.path || '').trim() && String(track?.cue_segment_ref || track?.cueSegmentRef || '').trim()) {
    const number = Number.parseInt(String(track?.track_number ?? ''), 10);
    return [Number.isInteger(number) && number > 0 ? String(number).padStart(2, '0') : '', title || 'Track']
      .filter(Boolean).join('. ');
  }
  // Track paths are opaque references: the server names each file with it.
  return getTrackFileName(track) || title || '';
}

function getTagEditorTrackPathAt(index) {
  const track = (state.tagEditor.tracks || [])[index];
  return getTagEditorTrackIdentity(track);
}

function getTagEditorTrackIndex(path) {
  return (state.tagEditor.tracks || []).findIndex((track) => getTagEditorTrackIdentity(track) === String(path || ''));
}

function getTagEditorRangePaths(startPath, endPath) {
  const startIndex = getTagEditorTrackIndex(startPath);
  const endIndex = getTagEditorTrackIndex(endPath);
  if (startIndex < 0 || endIndex < 0) return [String(endPath || '')].filter(Boolean);
  const first = Math.min(startIndex, endIndex);
  const last = Math.max(startIndex, endIndex);
  const paths = [];
  for (let index = first; index <= last; index += 1) {
    const path = getTagEditorTrackPathAt(index);
    if (path) paths.push(path);
  }
  return paths;
}

function setTagEditorSelectedPaths(paths, anchorPath = '') {
  const seen = new Set();
  const validPaths = new Set((state.tagEditor.tracks || []).map(getTagEditorTrackIdentity).filter(Boolean));
  const selectedPaths = (paths || [])
    .map((path) => String(path || ''))
    .filter((path) => path && validPaths.has(path) && !seen.has(path) && seen.add(path));
  state.tagEditor.selectedPaths = selectedPaths;
  state.tagEditor.selectedPath = state.tagEditor.selectedPaths[0] || '';
  state.tagEditor.anchorPath = anchorPath || state.tagEditor.anchorPath || state.tagEditor.selectedPath;
  state.tagEditor.autoNumberStatus = '';
}

function selectTagEditorTrack(path, event = {}) {
  const normalizedPath = String(path || '');
  if (!normalizedPath) return;
  const selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || []);
  const anchorPath = state.tagEditor.anchorPath || selectedPaths[0] || normalizedPath;
  if (event.shiftKey) {
    const rangePaths = getTagEditorRangePaths(anchorPath, normalizedPath);
    setTagEditorSelectedPaths(event.ctrlKey || event.metaKey ? [...selectedPaths, ...rangePaths] : rangePaths, anchorPath);
    return;
  }
  if (event.ctrlKey || event.metaKey) {
    const alreadySelected = selectedPaths.includes(normalizedPath);
    const nextPaths = alreadySelected && selectedPaths.length > 1
      ? selectedPaths.filter((selectedPath) => selectedPath !== normalizedPath)
      : [...selectedPaths, normalizedPath];
    setTagEditorSelectedPaths(nextPaths, normalizedPath);
    return;
  }
  setTagEditorSelectedPaths([normalizedPath], normalizedPath);
}

function getTagEditorFieldDisplayValue(field, selectedPaths) {
  const valuesByPath = state.tagEditor.values || {};
  const selectedValues = selectedPaths.map((path) => String(valuesByPath[path]?.[field] ?? ''));
  if (!selectedValues.length) return { value: '', mixed: false };
  const firstValue = selectedValues[0];
  const mixed = selectedValues.some((value) => value !== firstValue);
  return { value: mixed ? '' : firstValue, mixed };
}

function renderTagEditorArtwork(selectedPaths) {
  const els = getTagEditorElements();
  if (!els.artwork) return;
  const selectedPathSet = new Set(selectedPaths);
  const focusedPath = selectedPathSet.has(String(state.tagEditor.anchorPath || ''))
    ? String(state.tagEditor.anchorPath || '')
    : (selectedPaths[0] || '');
  const track = (state.tagEditor.tracks || []).find((item) => getTagEditorTrackIdentity(item) === focusedPath);
  const album = state.tagEditor.album;
  const coverRef = track?.cover_ref || album?.cover_ref || '';
  // The address the gallery and Album Details already show this cover at: small, and new as soon as the cover is.
  const coverSrc = coverRef && buildCoverUrl(coverRef, {
    size: DISPLAY_COVER_MAX_SIZE,
    revision: (coverRef === album?.cover_ref && albumCoverUrlRevision(album)) || albumCoverUrlRevision(track),
  });
  const label = getTagEditorTrackDisplayName(track) || 'selected track';
  // Only an actor who may read paths gets a track's real location (`display_path`). A CUE track shows the
  // image file it plays (owner-only: only the owner's CUE structure carries it).
  const displayPath = String(track?.display_path || '');
  const separatorIndex = Math.max(displayPath.lastIndexOf('/'), displayPath.lastIndexOf('\\'));
  const folderPath = String(track?.path || '').trim() && separatorIndex > 0 ? displayPath.slice(0, separatorIndex) : '';
  const locationLabel = folderPath
    || (track?.cue_structure ? String(track.cue_structure.media_file_name || '') || 'No image' : '');
  const artwork = coverRef
    ? `<img src="${escapeHtml(coverSrc)}" alt="Artwork for ${escapeHtml(label)}">`
    : `<div class="tag-editor-artwork-placeholder" role="img" aria-label="No album artwork">${buildMissingAlbumMarkHtml()}</div>`;
  const canOpenFolder = Boolean(folderPath) && !(typeof window !== 'undefined' && window.AlbumHavenCapabilities
    && !window.AlbumHavenCapabilities.allows('library.files.open_location'));
  // Same ActionButton and open-location route as the Album Details folder action.
  // UI-6 (owner, 11-08 evening): right-aligned, and not shown at all when this client cannot open folders.
  const openFolderButton = canOpenFolder ? ButtonComponent.renderActionButton({
    ariaLabel: 'Open this folder in File Explorer',
    title: 'Open this folder in File Explorer',
    // UI-6 (owner): no outline; the bare action, like the Album Details header folder button.
    presentation: 'bare',
    className: 'tag-editor-open-folder',
    iconClass: 'album-details-header__action-icon album-details-header__action-icon--folder',
    attributes: { 'data-open-tag-editor-folder': focusedPath },
  }) : '';
  const loadFolderButton = state.tagEditor?.folderHasUnloadedTracks === true ? ButtonComponent.renderButton({
    label: 'Load all tracks from the folder',
    variant: 'secondary',
    size: 'small',
    className: 'tag-editor-folder-load ui-text-link',
    disabled: Boolean(state.tagEditor.folderLoading),
    attributes: { 'data-load-tag-editor-folder': '1', ...(state.tagEditor.folderLoading ? { 'aria-busy': 'true' } : {}) },
  }) : '';
  els.artwork.innerHTML = `${artwork}<div class="tag-editor-folder-location"><div class="tag-editor-folder-copy"><div class="tag-editor-folder-path" title="${escapeHtml(locationLabel)}">${escapeHtml(locationLabel)}</div>${loadFolderButton}</div>${openFolderButton}</div>`;
}

function tagEditorFolderRequestBody(tagEditor, sourcePath, extra = {}) {
  return JSON.stringify({
    source_path: sourcePath,
    album: {
      key: String(tagEditor.album?.key || tagEditor.album?.album_key || ''),
      tracks: (tagEditor.tracks || []).map((track) => ({ path: String(track.path || '') })),
    },
    ...extra,
  });
}

// Shows "Load all tracks from the folder" only when the album folder (every disc) has files not in the editor.
async function refreshTagEditorFolderCompleteness(tagEditor) {
  const sourcePath = String(tagEditor?.tracks?.[0]?.path || '');
  if (!sourcePath) return;
  try {
    const response = await fetch('/utilities/tag-editor/folder-files', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: tagEditorFolderRequestBody(tagEditor, sourcePath, { paths_only: true }),
    });
    const data = await response.json().catch(() => ({}));
    if (state.tagEditor !== tagEditor || !response.ok || !data.ok) return;
    const loaded = new Set((tagEditor.tracks || []).map((track) => normalizeTagEditorPathKey(track.path)));
    tagEditor.folderHasUnloadedTracks = (Array.isArray(data.paths) ? data.paths : [])
      .some((path) => !loaded.has(normalizeTagEditorPathKey(path)));
    if (getTagEditorElements().overlay?.hidden !== true) renderTagEditorArtwork(getSelectedTagEditorPaths(tagEditor.tracks || []));
  } catch {
    // Without a folder listing the action stays hidden; editing the loaded tracks is unaffected.
  }
}

function getTagEditorFocusedPath() {
  const tracks = state.tagEditor?.tracks || [];
  const knownPaths = new Set(tracks.map(getTagEditorTrackIdentity).filter(Boolean));
  const anchorPath = String(state.tagEditor?.anchorPath || '');
  if (knownPaths.has(anchorPath)) return anchorPath;
  const selectedPath = (state.tagEditor?.selectedPaths || [])
    .map((path) => String(path || ''))
    .find((path) => knownPaths.has(path));
  return selectedPath || getTagEditorTrackIdentity(tracks[0]);
}

function normalizeTagEditorPathKey(path) {
  return String(path || '').replaceAll('/', '\\').toLocaleLowerCase();
}

async function loadTagEditorFolderFiles() {
  const tagEditor = state.tagEditor;
  const sourcePath = getTagEditorFocusedPath();
  if (!tagEditor || !sourcePath || tagEditor.folderLoading) return;

  tagEditor.folderLoading = true;
  renderTagEditorArtwork(getSelectedTagEditorPaths(tagEditor.tracks || []));
  try {
    const response = await fetch('/utilities/tag-editor/folder-files', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: tagEditorFolderRequestBody(tagEditor, sourcePath),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to load files from this folder.');
    if (state.tagEditor !== tagEditor || getTagEditorElements().overlay?.hidden === true) return;

    const existingPathKeys = new Set(
      (tagEditor.tracks || []).map((track) => normalizeTagEditorPathKey(track.path)),
    );
    const addedTracks = [];
    (Array.isArray(data.tracks) ? data.tracks : []).forEach((track) => {
      const path = String(track?.path || '');
      const pathKey = normalizeTagEditorPathKey(path);
      if (!path || existingPathKeys.has(pathKey)) return;
      existingPathKeys.add(pathKey);
      addedTracks.push(track);
      tagEditor.values[path] = getTrackTagInitialValues(track, tagEditor.album);
    });

    tagEditor.folderHasUnloadedTracks = false;
    if (!addedTracks.length) {
      showRepairAlert('All supported files from this folder are already loaded.', 'success');
      return;
    }
    // The folder listing is in disc order (CD1 files, then CD2, ...): keep the editor in that order.
    const folderOrder = new Map((Array.isArray(data.tracks) ? data.tracks : [])
      .map((track, index) => [normalizeTagEditorPathKey(track?.path), index]));
    const position = (track) => folderOrder.get(normalizeTagEditorPathKey(track.path)) ?? Number.MAX_SAFE_INTEGER;
    tagEditor.tracks = [...tagEditor.tracks, ...addedTracks]
      .map((track, index) => ({ track, index }))
      .sort((a, b) => (position(a.track) - position(b.track)) || (a.index - b.index))
      .map(({ track }) => track);
  } catch (error) {
    showRepairAlert(error.message || 'Unable to load files from this folder.', 'error');
  } finally {
    if (state.tagEditor === tagEditor) {
      tagEditor.folderLoading = false;
      renderTagEditor();
    }
  }
}

function stageTagEditorTrackOrder(tracks) {
  const orderedTracks = Array.isArray(tracks) ? tracks : [];
  orderedTracks.forEach((track, index) => {
    const path = String(track?.path || '');
    if (!path) return;
    state.tagEditor.values[path] = {
      ...(state.tagEditor.values[path] || {}),
      track_number: String(index + 1),
    };
  });
  state.tagEditor.autoNumberActive = false;
  state.tagEditor.autoNumberAppliedSelectionSignature = '';
  state.tagEditor.autoNumberTrackNumberSnapshots = {};
}

function applyTagEditorTrackReorder(draggedPath, beforePath = null) {
  const previous = Array.isArray(state.tagEditor.tracks) ? state.tagEditor.tracks : [];
  const reordered = reorderTagEditorTracksByPath(previous, draggedPath, beforePath);
  if (reordered.every((track, index) => track === previous[index])) return false;
  state.tagEditor.tracks = reordered;
  stageTagEditorTrackOrder(reordered);
  renderTagEditor();
  syncTagEditorAutoNumberControls();
  return true;
}

function clearTagEditorReorderCue() {
  const list = getTagEditorElements().list;
  list?.classList?.remove('is-reorder-end');
  list?.querySelectorAll?.('[data-tag-editor-track]').forEach((row) => {
    row.classList?.remove('is-reorder-before', 'is-reorder-dragged');
  });
  state.tagEditor.reorder = null;
}

function showTagEditorReorderCue(beforePath = null) {
  const list = getTagEditorElements().list;
  if (!list) return;
  list.classList.remove('is-reorder-end');
  list.querySelectorAll('[data-tag-editor-track]').forEach((row) => {
    const path = String(row.getAttribute('data-tag-editor-track') || '');
    row.classList.toggle('is-reorder-before', Boolean(beforePath) && path === String(beforePath));
    row.classList.toggle('is-reorder-dragged', path === String(state.tagEditor.reorder?.draggedPath || ''));
  });
  if (!beforePath) list.classList.add('is-reorder-end');
  if (state.tagEditor.reorder) state.tagEditor.reorder.beforePath = beforePath || null;
}

// Whether an editor's track list holds a CUE track is fixed for that list; asking once spares
// every redraw (each drag-selection step) a pass over all of its tracks.
const tagEditorCueTracks = new WeakMap();
function tagEditorCueTrack(tracks) {
  if (!tagEditorCueTracks.has(tracks)) {
    tagEditorCueTracks.set(tracks, tracks.find(track => track?.cue_segment_ref || track?.cueSegmentRef) || null);
  }
  return tagEditorCueTracks.get(tracks);
}

function tagEditorSubtitleText(album, fileCount, selectedCount) {
  return `${album.tag_editor_title || album.name || 'Album'} - ${fileCount} file${fileCount === 1 ? '' : 's'} in editor - ${selectedCount} selected`;
}

function renderTagEditor(options = {}) {
  const els = getTagEditorElements();
  if (!els.overlay || !els.list || !els.form) return;
  const album = state.tagEditor.album;
  const tracks = state.tagEditor.tracks || [];
  if (!album || !tracks.length) return;

  const selectedPaths = getSelectedTagEditorPaths(tracks);
  const selectedPathSet = new Set(selectedPaths);
  // Only a loaded or failed CUE needs to know which track is the CUE one.
  const cueTrack = state.tagEditor.cueLoaded || state.tagEditor.cueError ? tagEditorCueTrack(tracks) : null;
  const cueLoaded = Boolean(cueTrack && state.tagEditor.cueLoaded);
  const cueEnabled = cueLoaded && state.tagEditor.canEditCueStructure
    && (typeof matchMedia !== 'function' || matchMedia('(min-width: 769px)').matches);
  const activeView = cueEnabled && state.tagEditor.activeView === 'cue' ? 'cue' : 'tags';
  state.tagEditor.activeView = activeView;
  if (els.viewTabs) {
    els.viewTabs.hidden = !cueEnabled;
    els.viewTabs.innerHTML = cueEnabled ? buildInPageTabsHtml({
      id: 'tag-editor-view-tabs-control',
      label: 'Edit Tags views',
      selectedKey: activeView,
      tabs: [
        { key: 'tags', label: 'Tags' },
        { key: 'cue', label: 'CUE structure' },
      ],
    }) : '';
  }
  const showCue = activeView === 'cue';
  if (els.cueStructure) els.cueStructure.hidden = !showCue;
  if (els.artwork) els.artwork.hidden = showCue;
  // A drag-selection step never changes the view, so it leaves the form's fields alone.
  if (!(options.preserveTrackList && Array.isArray(options.changedSelectionPaths))) {
    els.form.querySelectorAll('[data-tag-field]').forEach((input) => {
      const fieldHost = input.closest('label, .tag-editor-exception-field');
      if (fieldHost) fieldHost.hidden = showCue;
    });
  }
  if (els.cueAlert) {
    const focusedTrack = tracks.find(
      track => getTagEditorTrackIdentity(track) === getTagEditorFocusedPath(),
    );
    const canRestore = activeView === 'cue'
      ? focusedTrack?.cue_boundary_corrected
      : focusedTrack?.cue_metadata_corrected;
        const sourceRestoreAction = state.tagEditor.canRestoreCueSource
          ? '<button class="button ui-button ui-button--quiet ui-button--small" type="button" data-restore-cue-source="1">Restore prior CUE</button>'
          : '';
        const message = state.tagEditor.cueError || (state.tagEditor.cueWritesSource
          ? 'Apply writes supported corrections to the external CUE and retains one prior revision.'
          : 'Display only stores CUE corrections in this library. Source files are not changed.');
    // A failed CUE load says so; it used to leave no trace and simply never offer the CUE view.
    const showCueAlert = cueLoaded || Boolean(cueTrack && state.tagEditor.cueError);
    const severity = state.tagEditor.cueError ? 'error' : 'warning';
    // A loaded CUE's error is a change that was not applied (an invalid or overlapping time, a refused save).
    const title = state.tagEditor.cueError
      ? (cueLoaded ? 'CUE change not applied' : 'CUE structure unavailable')
      : (state.tagEditor.cueWritesSource ? 'Write in tags' : 'Display only');
    // Owner 2026-11-17: a compact alert in the footer that expands upward over the form, never pushing it.
    const expanded = showCueAlert && state.tagEditor.cueAlertExpanded === true;
    els.cueAlert.hidden = !showCueAlert;
    els.cueAlert.innerHTML = showCueAlert ? `${buildSmallAlertHtml({
      severity,
      message: state.tagEditor.cueError || title,
      interactive: true,
      attributes: {
        'aria-expanded': String(expanded),
        'aria-controls': 'tag-editor-cue-alert-details',
        'data-toggle-tag-editor-cue-alert': '1',
      },
    })}<div class="tag-editor-cue-alert__details" id="tag-editor-cue-alert-details"${expanded ? '' : ' hidden'}>${buildOnPageAlertHtml({
      severity,
      title,
      message,
      actionsHtml: [
        canRestore
          ? '<button class="button ui-button ui-button--quiet ui-button--small" type="button" data-restore-cue-correction="1">Restore correction</button>'
          : '',
        sourceRestoreAction,
      ].filter(Boolean).join(''),
    })}</div>` : '';
    // An album that changed under the editor outranks the CUE note: nothing here can be applied until the reload.
    if (state.tagEditor.changedAlbum) {
      els.cueAlert.hidden = false;
      els.cueAlert.innerHTML = buildOnPageAlertHtml({
        severity: 'warning',
        message: TAG_EDITOR_ALBUM_CHANGED_MESSAGE,
        actionsPlacement: 'inline',
        actionsHtml: ButtonComponent.renderButton({
          label: 'Reload', size: 'small', quiet: true, attributes: { 'data-reload-changed-tag-editor-album': '1' },
        }),
      });
    }
  }
  if (showCue) {
    const focusedIdentity = getTagEditorFocusedPath();
    const focusedIndex = tracks.findIndex(track => getTagEditorTrackIdentity(track) === focusedIdentity);
    const shownIndex = Math.max(focusedIndex, 0);
    const focusedTrack = tracks[shownIndex];
    const frames = getCueBoundaryFrames(tracks, shownIndex, state.tagEditor.cueDraft);
    if (els.cueIndex01) {
      els.cueIndex01.value = getCueTypedValue(focusedTrack, 'index_01') ?? formatCueTimecode(frames.index01);
      els.cueIndex01.disabled = !focusedTrack?.cue_structure;
    }
    if (els.cueEnd) {
      els.cueEnd.value = getCueTypedValue(focusedTrack, 'end') ?? formatCueTimecode(frames.end);
      els.cueEnd.disabled = !tracks[shownIndex + 1]?.cue_structure;
    }
    if (els.cueIndexes) {
      const indexes = Array.isArray(focusedTrack?.cue_structure?.internal_indexes)
        ? focusedTrack.cue_structure.internal_indexes : [];
      els.cueIndexes.textContent = indexes.length
        ? indexes.map(index => `INDEX ${String(index.number).padStart(2, '0')} - ${formatCueTimecode(index.frame)}`).join(' | ')
        : 'No additional indexes';
    }
  }
  if (els.applyButton) {
    if (showCue) {
      els.applyButton.removeAttribute('data-open-tag-edit-confirm');
      els.applyButton.removeAttribute('data-apply-cue-metadata');
      els.applyButton.setAttribute('data-apply-cue-correction', '1');
      els.applyButton.disabled = !state.tagEditor.cueDraft;
    } else if (cueLoaded) {
      els.applyButton.removeAttribute('data-open-tag-edit-confirm');
      els.applyButton.removeAttribute('data-apply-cue-correction');
      els.applyButton.setAttribute('data-apply-cue-metadata', '1');
    } else {
      els.applyButton.removeAttribute('data-apply-cue-correction');
      els.applyButton.removeAttribute('data-apply-cue-metadata');
      els.applyButton.setAttribute('data-open-tag-edit-confirm', '1');
    }
    if (state.tagEditor.changedAlbum) els.applyButton.disabled = true;
  }

  if (els.subtitle) {
    els.subtitle.textContent = tagEditorSubtitleText(album, tracks.length, selectedPaths.length);
  }
  renderTagEditorArtwork(selectedPaths);
  if (els.autoNumberButton) {
    els.autoNumberButton.disabled = selectedPaths.length < 2;
  }
  if (els.autoNumberStatus) {
    els.autoNumberStatus.textContent = String(state.tagEditor.autoNumberStatus || '');
  }

  const syncTrackRowSelection = (row) => {
    const isSelected = selectedPathSet.has(String(row.getAttribute('data-tag-editor-track') || ''));
    row.classList.toggle('is-active', isSelected);
    row.querySelector?.('.tag-editor-track-select')
      ?.setAttribute?.('aria-pressed', isSelected ? 'true' : 'false');
  };
  // A drag-selection step keeps the mounted list and names the rows it changed.
  const changedSelectionPaths = options.preserveTrackList && Array.isArray(options.changedSelectionPaths)
    ? options.changedSelectionPaths
    : null;
  const existingTrackButtons = options.preserveTrackList && !changedSelectionPaths
    ? Array.from(els.list.querySelectorAll('[data-tag-editor-track]'))
    : [];
  const canPreserveTrackList = existingTrackButtons.length === tracks.length
    && tracks.every((track, index) => (
      String(existingTrackButtons[index]?.getAttribute('data-tag-editor-track') || '')
      === getTagEditorTrackIdentity(track)
    ));
  if (changedSelectionPaths) {
    changedSelectionPaths.forEach((path) => {
      const row = els.list.querySelector(`[data-tag-editor-track="${cssEscape(path)}"]`);
      if (row) syncTrackRowSelection(row);
    });
  } else if (canPreserveTrackList) {
    existingTrackButtons.forEach(syncTrackRowSelection);
  } else {
    const showFolderNames = new Set(tracks.map(getAlbumTrackFolderName)).size > 1;
    const rows = tracks.map((track) => {
      const path = getTagEditorTrackIdentity(track);
      const fileType = getTagEditorTrackFormat(track);
      const filename = getTagEditorTrackDisplayName(track);
      // Multi-disc albums print the disc under the file name ("CD 2"); other multi-folder sets print the folder.
      const discNumber = showFolderNames ? getAlbumTrackDiscNumber(track) : null;
      const folderName = showFolderNames ? (discNumber ? `CD ${discNumber}` : getAlbumTrackFolderName(track)) : '';
      return `
        <div class="tag-editor-track ${selectedPathSet.has(path) ? 'is-active' : ''}" role="listitem" data-tag-editor-track="${escapeHtml(path)}" title="${escapeHtml(track.display_path || filename)}">
          <span class="tag-editor-track-accent" aria-hidden="true"></span>
          <button class="tag-editor-reorder-grip" type="button" draggable="true" data-tag-editor-reorder-grip="${escapeHtml(path)}" aria-label="Reorder ${escapeHtml(filename)}; use Arrow Up or Arrow Down"><span aria-hidden="true">⋮⋮</span></button>
          <button class="tag-editor-track-select" type="button" aria-pressed="${selectedPathSet.has(path) ? 'true' : 'false'}">
            <span class="tag-editor-track-name"><span class="tag-editor-track-title">${escapeHtml(filename)}</span>${folderName ? `<span class="tag-editor-track-folder">${escapeHtml(folderName)}</span>` : ''}</span>
            ${fileType ? `<span class="utility-repair-file-type">${escapeHtml(fileType)}</span>` : ''}
          </button>
        </div>
      `;
    });
    els.list.setAttribute('role', 'list');
    els.list.setAttribute('aria-label', 'Files to edit');
    els.list.innerHTML = rows.join('');
  }

  els.form.querySelectorAll('[data-tag-field]').forEach((input) => {
    const field = input.getAttribute('data-tag-field') || '';
    const displayValue = getTagEditorFieldDisplayValue(field, selectedPaths);
    input.disabled = selectedPaths.length === 0;
    input.value = displayValue.value;
    input.placeholder = displayValue.mixed
      ? 'Mixed values'
      : (field === 'exception_type' ? 'None' : '');
  });
  syncTagEditorCollectionFields(selectedPaths);
  syncTagEditorPendingChanges();
}
