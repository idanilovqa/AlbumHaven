let lastStatusPresentationSignature = null;

function stableStatusPresentationSignature(value) {
  const normalize = (current) => {
    if (Array.isArray(current)) return current.map(normalize);
    if (!current || typeof current !== 'object') return current;
    return Object.keys(current).sort().reduce((result, key) => {
      result[key] = normalize(current[key]);
      return result;
    }, {});
  };
  return JSON.stringify(normalize(value));
}

function invalidateStatusIndicatorPresentation() {
  lastStatusPresentationSignature = null;
}

function buildStatusIndicatorTitleParts(data = {}) {
  const progressText = {
    value: '',
  };
  const parts = [];
  if (data.scan_in_progress) {
    const scanPhase = String(data.scan_phase || '').trim().toLowerCase();
    const scanTotal = Number(data.scan_total || 0);
    const scanProcessed = Number(data.scan_processed || 0);
    const hasScanProgress = scanTotal > 0 || scanProcessed > 0 || Boolean(data.scan_current_path || data.scan_current_file);
    const standaloneRelationRefresh = scanPhase === 'finalizing' && !data.relations_in_progress;
    if (standaloneRelationRefresh) parts.push('Refreshing artist relationships');
    if (scanPhase === 'discovering') {
      parts.push('Discovering music files');
      parts.push(`Found so far: ${scanTotal}`);
      if (data.scan_current_path || data.scan_current_file) {
        parts.push(`Current file: ${data.scan_current_path || data.scan_current_file}`);
      }
    } else if (hasScanProgress) {
      progressText.value = `${scanProcessed} / ${scanTotal}`;
      parts.push(`Library scan: ${progressText.value}`);
      if (Number(data.scan_estimated_remaining_seconds || 0) > 0) {
        parts.push(`Estimated time left: ${formatDurationCompact(data.scan_estimated_remaining_seconds)}`);
      }
      if (Number(data.scan_elapsed_seconds || 0) > 0) {
        parts.push(`Elapsed: ${formatDurationCompact(data.scan_elapsed_seconds)}`);
      }
      if (Number(data.scan_album_folders_total || 0) > 0) {
        parts.push(`Album folders: ${Number(data.scan_album_folders_processed || 0)} / ${Number(data.scan_album_folders_total || 0)}`);
      }
      if (data.scan_current_path || data.scan_current_file) {
        parts.push(`Current file: ${data.scan_current_path || data.scan_current_file}`);
      }
    } else if (!standaloneRelationRefresh) {
      parts.push('Preparing library scan');
      parts.push('Discovering music files before progress is available');
    }
  }
  if (data.relations_in_progress) {
    if (!progressText.value) {
      progressText.value = `${Number(data.relations_processed || 0)} / ${Number(data.relations_total || 0)}`;
    }
    parts.push(`${data.relations_phase}: ${Number(data.relations_processed || 0)} / ${Number(data.relations_total || 0)} (${data.relations_source})`);
  }
  if (data.folder_check_in_progress) {
    const checked = Number(data.folder_check_processed || 0);
    const total = Number(data.folder_check_total || 0);
    if (!progressText.value && total > 0) progressText.value = `${checked} / ${total}`;
    parts.push(total > 0
      ? `Checking library folders for missed changes: ${checked} / ${total}`
      : 'Checking library folders for missed changes');
  }
  if (data.covers_in_progress && data.covers_phase === 'preparing') {
    parts.push('Preparing cover search');
  } else if (data.covers_in_progress) {
    if (!progressText.value) {
      progressText.value = `${Number(data.covers_completed ?? data.covers_processed ?? 0)} / ${Number(data.covers_total || 0)}`;
    }
    parts.push(`Updating cover art: ${Number(data.covers_completed ?? data.covers_processed ?? 0)} / ${Number(data.covers_total || 0)} cover searches completed`);
    if (data.covers_spotify_quota_exceeded) parts.push('Spotify quota reached — skipped for this run');
    parts.push(`Downloaded covers: ${Number(data.covers_downloaded || 0)}`);
    if (data.covers_current_folder || data.covers_current_folder_name) {
      parts.push(`Current album folder: ${data.covers_current_folder || data.covers_current_folder_name}`);
    }
  }
  // The one-time cover picture signature backfill (migration 0363), counted in album folders.
  const signatures = data.cover_signature_backfill;
  if (signatures && Number(signatures.total) > 0) {
    const total = Number(signatures.total);
    parts.push(`Reading cover pictures: ${Math.min(Number(signatures.done || 0), total)} / ${total} folders`);
  }
  // The one-time fill of the stored search rows (migration 0902); search answers without them meanwhile.
  const searchRows = data.search_index_backfill;
  if (searchRows && Number(searchRows.total) > 0) {
    parts.push(`Preparing search: ${Number(searchRows.done || 0)} / ${Number(searchRows.total)} albums`);
  }
  const watcherProblems = Array.isArray(data?.watcher_health?.problems)
    ? data.watcher_health.problems
    : [];
  if (data?.watcher_health?.state === 'warning' || watcherProblems.length) {
    parts.push('Some library changes may have been missed.');
  }
  if (!parts.length) {
    parts.push('Library ready');
  }
  if (typeof data.album_total === 'number') {
    parts.push(`Total albums: ${data.album_total}`);
  }
  if (data.last_scan_display) {
    parts.push(`Last scan: ${data.last_scan_display}`);
  }
  return parts;
}

function resolveStatusIndicatorTone(data = {}) {
  if (data?.watcher_health?.state === 'warning') return 'warning';
  if (data.scan_in_progress || data.relations_in_progress || data.covers_in_progress
    || data.folder_check_in_progress) {
    return 'busy';
  }
  return 'done';
}

function buildStatusIndicatorTitleText(data = {}) {
  return buildStatusIndicatorTitleParts(data).join('\n');
}

function freezeStatusIndicatorTitleSnapshot(indicator, fallbackTitle = '') {
  if (!indicator || !indicator.dataset) return;
  const liveTitle = String(indicator.getAttribute?.('title') || indicator.title || fallbackTitle || '');
  indicator.dataset.hoverTitleFrozen = '1';
  indicator.dataset.hoverTitleSnapshot = liveTitle;
}

function releaseStatusIndicatorTitleSnapshot(indicator) {
  if (!indicator || !indicator.dataset) return;
  const pendingTitle = String(indicator.dataset.pendingTitle || '');
  indicator.dataset.hoverTitleFrozen = '';
  indicator.dataset.hoverTitleSnapshot = '';
  if (pendingTitle) {
    indicator.title = pendingTitle;
  }
}

function ensureStatusIndicatorHoverSnapshotBehavior(indicator) {
  if (!indicator || indicator.__albumHavenHoverSnapshotBound) return;
  indicator.addEventListener('mouseenter', () => {
    freezeStatusIndicatorTitleSnapshot(indicator);
  });
  indicator.addEventListener('mouseleave', () => {
    releaseStatusIndicatorTitleSnapshot(indicator);
  });
  indicator.addEventListener('focus', () => {
    freezeStatusIndicatorTitleSnapshot(indicator);
  });
  indicator.addEventListener('blur', () => {
    releaseStatusIndicatorTitleSnapshot(indicator);
  });
  indicator.__albumHavenHoverSnapshotBound = true;
}

function resolveStatusIndicatorTitleText(indicator, data = {}) {
  const nextTitle = buildStatusIndicatorTitleText(data);
  if (!indicator || !indicator.dataset) {
    return nextTitle;
  }
  indicator.dataset.pendingTitle = nextTitle;
  if (indicator.dataset.hoverTitleFrozen === '1') {
    return String(indicator.dataset.hoverTitleSnapshot || nextTitle);
  }
  return nextTitle;
}

let musicBrainzArtistSyncPromise = null;

function ensureStatusContextMenu() {
  const canRequestMusicBrainzSync = state.status?.allowed_actions?.['catalogue.enrichment.request'] === true;
  const actions = [
    ['scan-action', 'full-rescan', 'Full Rescan'],
    ['cover-action', 'fetch-covers', 'Fetch Album Covers'],
    ['scan-page', 'go-to-scan-page', 'Open Library Status Page'],
  ];
  if (canRequestMusicBrainzSync) {
    actions.splice(2, 0, ['musicbrainz-sync', 'musicbrainz-sync', 'MusicBrainz sync']);
  }
  const actionSignature = actions.map(([, action]) => action).join('|');
  let menu = document.getElementById('status-context-menu');
  if (!menu) {
    menu = document.createElement('div');
    menu.id = 'status-context-menu';
    menu.className = 'gallery-anchored-menu';
    menu.hidden = true;
    menu.setAttribute('role', 'group');
    menu.setAttribute('aria-label', 'Library actions');
    menu.dataset.statusActionSignature = '';
    document.body.appendChild(menu);
  }
  // An existing unsigned menu already holds the base actions; only a
  // capability change that adds or removes MusicBrainz sync re-renders it.
  const renderedSignature = menu.dataset.statusActionSignature ?? 'full-rescan|fetch-covers|go-to-scan-page';
  // An open menu keeps its rows (see syncStatusContextMenu); the next opening renders the change.
  if (renderedSignature !== actionSignature && menu.hidden !== false) {
    menu.innerHTML = actions.map(([role, action, label]) => ButtonComponent.renderButton({
      label, className: 'gallery-menu-action',
      attributes: { 'data-status-role': role, 'data-status-action': action },
    })).join('') + (canRequestMusicBrainzSync
      ? '<span data-status-role="musicbrainz-feedback" role="status" aria-live="polite"></span>'
      : '');
    menu.dataset.statusActionSignature = actionSignature;
  }
  return menu;
}

function setMusicBrainzSyncFeedback(severity, message) {
  const menu = ensureStatusContextMenu();
  const feedback = menu.querySelector('[data-status-role="musicbrainz-feedback"]');
  if (feedback) feedback.innerHTML = buildSmallAlertHtml({ severity, message });
}

const MUSICBRAINZ_SYNC_PROGRESS_MS = 1000;

async function musicBrainzSyncPayload(response) {
  const payload = await response.json();
  if (!response.ok) throw new Error(payload?.detail || `Request failed (${response.status})`);
  return payload;
}

// One keyed read of the running sync's progress.
async function readMusicBrainzArtistSyncProgress() {
  return musicBrainzSyncPayload(await fetch('/api/musicbrainz/artists/sync', { headers: { Accept: 'application/json' } }));
}

function triggerMusicBrainzArtistSync() {
  if (musicBrainzArtistSyncPromise) return musicBrainzArtistSyncPromise;
  state.status.musicbrainz_sync_in_progress = true;
  syncStatusContextMenu();
  musicBrainzArtistSyncPromise = fetch('/api/musicbrainz/artists/sync', { method: 'POST' })
    .then(musicBrainzSyncPayload)
    .then(async (started) => {
      // The server queues the artists in the background; follow its progress until it completes.
      let payload = started;
      while (payload?.completed !== true) {
        await new Promise((resolve) => setTimeout(resolve, MUSICBRAINZ_SYNC_PROGRESS_MS));
        payload = await readMusicBrainzArtistSyncProgress();
      }
      const count = Math.max(0, Number(payload?.enqueued_count || 0));
      setMusicBrainzSyncFeedback('info', `MusicBrainz sync queued ${count} ${count === 1 ? 'artist' : 'artists'}.`);
      if (typeof refreshGalleryArtistMusicBrainzStatus === 'function') void refreshGalleryArtistMusicBrainzStatus({ force: true });
      return payload;
    })
    .catch((error) => {
      setMusicBrainzSyncFeedback('error', error?.message || 'MusicBrainz sync failed.');
      return false;
    })
    .finally(() => {
      state.status.musicbrainz_sync_in_progress = false;
      musicBrainzArtistSyncPromise = null;
      syncStatusContextMenu();
    });
  return musicBrainzArtistSyncPromise;
}

function resolvePrimaryStatusContextAction(status = {}, options = {}) {
  const scanBusy = Boolean(status.scan_in_progress);
  const relationBusy = Boolean(status.relations_in_progress);
  const coverBusy = Boolean(status.covers_in_progress);
  const anyBusy = scanBusy || relationBusy || coverBusy;
  if (anyBusy) {
    return {
      action: 'go-to-scan-page',
      label: 'Go to Library Status Page',
      disabled: false,
    };
  }
  return {
    action: 'full-rescan',
    label: 'Full Rescan',
    disabled: false,
  };
}

function syncStatusContextButtonPresentation(button, presentation) {
  if (!button) return;
  if (button.getAttribute('data-status-action') !== presentation.action) {
    button.setAttribute('data-status-action', presentation.action);
  }
  const label = button.querySelector?.('.ui-button__content') || button;
  if (label.textContent !== presentation.label) {
    label.textContent = presentation.label;
  }
  const disabled = Boolean(presentation.disabled);
  if (button.disabled !== disabled) {
    button.disabled = disabled;
  }
  if (button.getAttribute('aria-disabled') !== String(disabled)) {
    button.setAttribute('aria-disabled', String(disabled));
  }
}

function syncStatusContextMenu() {
  const menu = ensureStatusContextMenu();
  const primaryButton = menu.querySelector('[data-status-role="scan-action"]');
  const fetchOrCancelButton = menu.querySelector('[data-status-role="cover-action"]');
  const musicBrainzSyncButton = menu.querySelector('[data-status-role="musicbrainz-sync"]');
  if (musicBrainzSyncButton) {
    syncStatusContextButtonPresentation(musicBrainzSyncButton, {
      action: 'musicbrainz-sync',
      label: 'MusicBrainz sync',
      disabled: Boolean(state.status?.musicbrainz_sync_in_progress),
    });
  }
  // An open menu keeps the rows it opened with until it closes, so nothing
  // changes under the pointer: which rows are shown, each row's label and action, and whether it is enabled.
  // A status update once turned "Go to Library Status Page" into Full Rescan under a click (FTC-LIBROOTS-023).
  // Only the MusicBrainz row above still follows its own run: the click that starts it leaves the menu open.
  // A row that is out of date is answered where it acts (triggerLibraryRefresh refuses a second scan; the
  // server refuses one too). Every opening passes through here while the menu is still hidden.
  if (menu.hidden === false) return menu;
  if (primaryButton) {
    const scanPageVisible = Boolean(state.ui?.scanPageReturnContext);
    const primaryAction = resolvePrimaryStatusContextAction(state.status || {}, { scanPageVisible });
    syncStatusContextButtonPresentation(primaryButton, primaryAction);
  }
  const scanPageButton = menu.querySelector('[data-status-role="scan-page"]');
  if (scanPageButton) scanPageButton.hidden = Boolean(state.status?.scan_in_progress || state.status?.relations_in_progress || state.status?.covers_in_progress);
  if (!fetchOrCancelButton) return menu;
  const scanBusy = Boolean(state.status?.scan_in_progress || state.status?.relations_in_progress);
  const coverBusy = Boolean(state.status?.covers_in_progress);
  const coverCancelable = Boolean(state.status?.covers_cancelable);
  const coverQueued = Boolean(state.status?.pending_cover_refresh_after_scan);
  const initialFullScanBusy = scanBusy && Number(state.status?.album_total || 0) <= 0;
  if (coverBusy && coverCancelable) {
    syncStatusContextButtonPresentation(fetchOrCancelButton, {
      action: 'cancel-cover-scan',
      label: 'Cancel Album Cover Scan',
      disabled: false,
    });
  } else if (coverBusy || coverQueued) {
    syncStatusContextButtonPresentation(fetchOrCancelButton, {
      action: 'fetch-covers-queued',
      label: 'Fetching Covers Is Queued',
      disabled: true,
    });
  } else if (initialFullScanBusy) {
    syncStatusContextButtonPresentation(fetchOrCancelButton, {
      action: 'fetch-covers',
      label: 'Fetch Album Covers',
      disabled: true,
    });
  } else {
    syncStatusContextButtonPresentation(fetchOrCancelButton, {
      action: 'fetch-covers',
      label: 'Fetch Album Covers',
      disabled: false,
    });
  }
  return menu;
}

function hideStatusContextMenu(restoreFocus = false) {
  const menu = document.getElementById('status-context-menu');
  if (typeof galleryMainSurfaceController !== 'undefined'
    && galleryMainSurfaceController?.current()?.key === 'library-status') {
    closeGalleryMainSurface(restoreFocus === true);
  } else if (menu) {
    menu.hidden = true;
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
  }
}

function showStatusContextMenu(anchor = document.getElementById('scan-indicator')) {
  const menu = syncStatusContextMenu();
  return openGalleryMainSurface('library-status', anchor, menu);
}

function startStatusIndicatorImmediately(overrides = {}) {
  updateStatusIndicator({
    ...state.status,
    scan_in_progress: Boolean(state.status?.scan_in_progress),
    relations_in_progress: Boolean(state.status?.relations_in_progress),
    covers_in_progress: Boolean(state.status?.covers_in_progress),
    scan_processed: Number(state.status?.scan_processed || 0),
    scan_total: Number(state.status?.scan_total || 0),
    relations_processed: Number(state.status?.relations_processed || 0),
    relations_total: Number(state.status?.relations_total || 0),
    covers_processed: Number(state.status?.covers_processed || 0),
    covers_total: Number(state.status?.covers_total || 0),
    covers_downloaded: Number(state.status?.covers_downloaded || 0),
    ...overrides,
  });
}

function updateStatusIndicator(data) {
  const normalizedStatus = applyStatusPayload(data);
  if (typeof refreshGalleryArtistMusicBrainzStatus === 'function') void refreshGalleryArtistMusicBrainzStatus();
  const presentationSignature = stableStatusPresentationSignature(normalizedStatus);
  if (presentationSignature === lastStatusPresentationSignature) return;
  if (typeof syncLibraryWatcherWarning === 'function') syncLibraryWatcherWarning(data);
  syncStatusContextMenu();
  const indicator = document.getElementById('scan-indicator');
  if (!indicator) return;
  ensureStatusIndicatorHoverSnapshotBehavior(indicator);
  const progressEl = document.getElementById('scan-indicator-progress');
  const scanBusy = Boolean(normalizedStatus.scan_in_progress);
  const relBusy = Boolean(normalizedStatus.relations_in_progress);
  const coverBusy = Boolean(normalizedStatus.covers_in_progress);
  const busy = scanBusy || relBusy || coverBusy;
  indicator.classList.remove('is-idle', 'is-busy', 'is-done', 'is-warning');
  indicator.classList.add(busy ? 'is-busy' : 'is-done');
  if (resolveStatusIndicatorTone(normalizedStatus) === 'warning') {
    indicator.classList.add('is-warning');
  }

  indicator.title = resolveStatusIndicatorTitleText(indicator, normalizedStatus);
  if (progressEl) {
    progressEl.textContent = '';
    progressEl.style.display = 'none';
  }

  renderLibraryLoader(normalizedStatus);
  lastStatusPresentationSignature = presentationSignature;
}
