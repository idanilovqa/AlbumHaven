function waitForUtilityTabPaint() {
  if (typeof scheduleBrowserAnimationFrame !== 'function') return Promise.resolve();
  return new Promise((resolve) => {
    scheduleBrowserAnimationFrame(() => scheduleBrowserAnimationFrame(resolve));
  });
}

async function handleUtilityBootstrapClick(event) {
  const chooseCollectionArtwork = event.target.closest('[data-choose-custom-collection-artwork]');
  if (chooseCollectionArtwork) {
    event.preventDefault();
    chooseCollectionArtwork.closest('.album-artbox')
      ?.querySelector('[data-custom-collection-artwork-input]')
      ?.click();
    return;
  }
  const editCollectionArtwork = event.target.closest('[data-edit-custom-collection-artwork]');
  if (editCollectionArtwork) {
    event.preventDefault();
    void openCustomCollectionCoverLookup(
      editCollectionArtwork.getAttribute('data-edit-custom-collection-artwork'),
    );
    return;
  }
  if (event.target.closest('[data-delete-custom-collection-artwork]')) {
    event.preventDefault();
    openCoverLookupDeleteConfirm('custom-collection');
    return;
  }
  if (
    String(state.coverLookup?.modal?.collectionName || '').trim()
    && event.target.closest('[data-confirm-cover-lookup-delete="1"]')
  ) {
    event.preventDefault();
    void deleteCustomCollectionArtwork()
      .then(() => closeCoverLookupDeleteConfirm())
      .catch((error) => showRepairAlert(error.message || 'Unable to delete collection artwork.'));
    return;
  }
  const tagEditorView = event.target.closest('#tag-editor-view-tabs [data-in-page-tab]');
  if (tagEditorView) {
    event.preventDefault();
    setTagEditorView(tagEditorView.getAttribute('data-in-page-tab'));
    return;
  }
  const cueAlertToggle = event.target.closest('[data-toggle-tag-editor-cue-alert="1"]');
  if (cueAlertToggle && state.tagEditor) {
    event.preventDefault();
    state.tagEditor.cueAlertExpanded = cueAlertToggle.getAttribute('aria-expanded') !== 'true';
    renderTagEditor({ preserveTrackList: true });
    return;
  }
  const applyCueCorrection = event.target.closest('[data-apply-cue-correction="1"]');
  if (applyCueCorrection) {
    event.preventDefault();
    applyCueCorrection.disabled = true;
    void applyCueStructureDraft().catch((error) => {
      if (!state.tagEditor) return;
      state.tagEditor.cueError = error.message;
      renderTagEditor({ preserveTrackList: true });
    });
    return;
  }
  const applyCueMetadata = event.target.closest('[data-apply-cue-metadata="1"]');
  if (applyCueMetadata) {
    event.preventDefault();
    applyCueMetadata.disabled = true;
    void applyCueMetadataDrafts().catch((error) => {
      if (!state.tagEditor) return;
      state.tagEditor.cueError = error.message;
      renderTagEditor({ preserveTrackList: true });
    });
    return;
  }
  if (event.target.closest('[data-reload-changed-tag-editor-album="1"]')) {
    event.preventDefault();
    reloadChangedTagEditorAlbum();
    return;
  }
  const restoreCueSource = event.target.closest('[data-restore-cue-source="1"]');
  if (restoreCueSource) {
    event.preventDefault();
    const tagEditor = state.tagEditor;
    const identity = getTagEditorFocusedPath();
    restoreCueSource.disabled = true;
    void restoreCueCorrection('source', identity)
      .then(() => loadCueEditorState(tagEditor))
      .catch((error) => {
        if (!state.tagEditor) return;
        state.tagEditor.cueError = error.message;
        renderTagEditor({ preserveTrackList: true });
      });
    return;
  }
  const restoreCue = event.target.closest('[data-restore-cue-correction="1"]');
  if (restoreCue) {
    event.preventDefault();
    const tagEditor = state.tagEditor;
    const kind = tagEditor.activeView === 'cue' ? 'boundary' : 'metadata';
    const identity = getTagEditorFocusedPath();
    void restoreCueCorrection(kind, identity)
      .then(() => loadCueEditorState(tagEditor))
      .then(() => {
        if (kind !== 'metadata') return;
        tagEditor.values = Object.fromEntries(tagEditor.tracks.map(track => [
          getTagEditorTrackIdentity(track),
          getTrackTagInitialValues(track, tagEditor.album),
        ]));
        renderTagEditor();
      })
      .catch((error) => {
        if (!state.tagEditor) return;
        state.tagEditor.cueError = error.message;
        renderTagEditor({ preserveTrackList: true });
      });
    return;
  }
  if (typeof handleMusicBrainzArtistProblemEvent === 'function' && handleMusicBrainzArtistProblemEvent(event)) return;
  if (typeof handleMusicBrainzLookupEvent === 'function' && handleMusicBrainzLookupEvent(event)) return;
  if (typeof handleMusicBrainzWriteCardEvent === 'function' && handleMusicBrainzWriteCardEvent(event)) return;
  if (typeof handleMusicBrainzMatcherNoticeEvent === 'function' && handleMusicBrainzMatcherNoticeEvent(event)) return;
  if (typeof handleWrongCoversNotificationEvent === 'function' && handleWrongCoversNotificationEvent(event)) return;
  if (typeof handleMusicBrainzCorrectionEvent === 'function' && handleMusicBrainzCorrectionEvent(event)) return;
  const folderLoadButton = event.target.closest('[data-load-tag-editor-folder="1"]');
  if (folderLoadButton) {
    event.preventDefault();
    void loadTagEditorFolderFiles();
    return;
  }

  const openTagEditorFolderButton = event.target.closest('[data-open-tag-editor-folder]');
  if (openTagEditorFolderButton) {
    event.preventDefault();
    if (openTagEditorFolderButton.disabled) return;
    const trackPath = openTagEditorFolderButton.getAttribute('data-open-tag-editor-folder') || '';
    void openAlbumInExplorer({ name: '', tracks: [{ path: trackPath }] });
    return;
  }

  const exceptionOption = event.target.closest('[data-tag-editor-exception-option]');
  if (exceptionOption) {
    event.preventDefault();
    void selectTagEditorExceptionOption(exceptionOption.getAttribute('data-tag-editor-exception-option'));
    return;
  }
  const exceptionInput = event.target.closest('#tag-editor-form [data-tag-field="exception_type"]');
  if (exceptionInput) toggleTagEditorExceptionMenu(exceptionInput);
  else if (!event.target.closest('[data-tag-editor-exception-anchor]')) closeTagEditorExceptionMenu();

  const keepMissingAlbumButton = event.target.closest('#utility-modal [data-keep-missing-album="1"]');
  if (keepMissingAlbumButton) {
    event.preventDefault();
    // A kept album leaves the list.
    void keepMissingAlbum(getSelectedProblematicAlbum()).then((kept) => { if (kept) void loadProblematicFiles(true); });
    return;
  }
  const removeMissingAlbumButton = event.target.closest('#utility-modal [data-remove-missing-album="1"]');
  if (removeMissingAlbumButton) {
    event.preventDefault();
    const album = getSelectedProblematicAlbum();
    const runtimeOptions = typeof album?.constructor === 'function' ? new album.constructor() : {};
    runtimeOptions.source = 'problematic-files';
    void confirmMissingAlbumRemoval(album, runtimeOptions);
    return;
  }
  const repairAlertDismiss = event.target.closest('[data-dismiss-repair-alert="1"]');
  if (repairAlertDismiss) {
    event.preventDefault();
    hideRepairAlert();
    return;
  }

  const openLogHistoryAlertButton = event.target.closest('[data-open-log-history-alert="1"]');
  if (openLogHistoryAlertButton) {
    event.preventDefault();
    const selectedLogHistoryId = openLogHistoryAlertButton.getAttribute('data-log-history-entry-id') || '';
    closeTagEditor();
    hideRepairAlert();
    openUtilityLogHistoryTab(selectedLogHistoryId);
    return;
  }
  if (!event.target.closest('.utility-loop-speed-control, .utility-loop-speed-menu, [data-loop-pitch-value-button]')) {
    closeUtilityLoopSettingMenu(false);
    document.querySelectorAll('.utility-loop-speed-menu').forEach((menu) => {
      menu.hidden = true;
    });
  }

  if (!event.target.closest('.utility-problem-filter-button, .utility-problem-filter-menu')) {
    if (state.utility.problemDropdownOpen) {
      state.utility.problemDropdownOpen = false;
      renderProblemFilterControls(getUtilityModalElements());
    }
    if (typeof closeEditsQueueFilter === 'function') closeEditsQueueFilter();
  }
  if (
    !event.target.closest('#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal')
    && state.coverLookup.drawerOpen
  ) {
    state.coverLookup.drawerOpen = false;
    renderCoverLookupDrawer();
    stopCoverLookupPollingIfIdle();
  }
  const utilitiesButton = event.target.closest('[data-open-utilities="1"]');
  if (utilitiesButton) {
    event.preventDefault();
    // The general Settings entry starts at Appearance; explicit utility routes
    // and browser-history restoration still choose their requested section.
    if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()
        && setUtilityActiveTab('appearance') !== 'appearance') return;
    openUtilityModal();
    return;
  }

  const utilityTabButton = event.target.closest('[data-utility-tab]');
  if (utilityTabButton) {
    event.preventDefault();
    const nextUtilityTab = utilityTabButton.getAttribute('data-utility-tab') || 'problematic-files';
    if (nextUtilityTab === state.utility.activeTab) return;
    setUtilityActiveTab(nextUtilityTab);
    if (state.utility.activeTab !== nextUtilityTab) return;
    renderUtilityModalContent({ shellOnly: true });
    await waitForUtilityTabPaint();
    if (state.utility.activeTab !== nextUtilityTab) return;
    if (state.utility.activeTab === 'rules') {
      loadUtilityRules(!state.utility.rulesLoaded);
    } else if (state.utility.activeTab === 'loops') {
      loadUtilityLoops(!state.utility.loopsLoaded);
    } else if (state.utility.activeTab === 'log-history') {
      loadUtilityLogHistory(!state.utility.logHistoryLoaded);
    } else if (state.utility.activeTab === 'integrations') {
      loadUtilityIntegrations(!state.utility.integrationsLoaded);
      if (!state.utility.selectedIntegrationKey || state.utility.selectedIntegrationKey === 'library') {
        loadUtilityLibrarySettings(!state.utility.librarySettings?.loaded);
      }
    } else if (state.utility.activeTab === 'edits-queue') {
      loadUtilityEditsQueue(true, { render: false });
    } else if (state.utility.activeTab === 'contributions') {
      void loadUtilityContributions();
    } else if (!['appearance', 'android'].includes(state.utility.activeTab)) {
      const navigationToken = {};
      state.utility.problematicNavigationActiveToken = navigationToken;
      try {
        await loadProblematicFiles(!state.utility.loaded, {
          render: false,
          renderInitialPage: true,
        });
      } finally {
        if (state.utility.problematicNavigationActiveToken === navigationToken) {
          state.utility.problematicNavigationActiveToken = null;
        }
      }
      if (state.utility.activeTab !== nextUtilityTab) return;
    }
    renderUtilityModalContent();
    return;
  }

  const utilityLogHistoryButton = event.target.closest('[data-utility-log-history-id]');
  const logAction = event.target.closest('[data-log-history-action]');
  if (utilityLogHistoryButton || logAction) {
    event.preventDefault();
    try {
      if (utilityLogHistoryButton) { openMobileUtilityDetail(utilityLogHistoryButton.getAttribute('data-utility-log-history-id')); await selectUtilityLogHistoryEvent(utilityLogHistoryButton.getAttribute('data-utility-log-history-id')); }
      else await handleUtilityLogHistoryAction(logAction.getAttribute('data-log-history-action'));
    } catch (error) { showToast(error.message || 'Unable to load log history.', 'error', 3200); }
    return;
  }

  const appearanceModeRadio = event.target.closest('[data-appearance-seekbar-mode]');
  if (appearanceModeRadio) {
    // The Appearance editor owns the draft and applies this only after Save.
    return;
  }

  const reconcileProblematicSelectionForFilters = (nextSelectedFilters) => {
    const selectedKey = String(state.utility.selectedProblematicKey || '');
    if (!selectedKey) return;
    const selectedAlbum = (state.utility.problematicFiles || []).find((album) => (
      String(album?.key || '') === selectedKey
    )) || null;
    if (selectedAlbum && albumMatchesProblemFilters(selectedAlbum, nextSelectedFilters)) {
      return;
    }
    state.utility.selectedProblematicKey = '';
  };

  const problemFilterToggle = event.target.closest('[data-toggle-problem-filter="1"]');
  if (problemFilterToggle) {
    event.preventDefault();
    if (state.utility.activeTab === 'log-history') { openUtilityLogHistoryQuery(false); return; }
    state.utility.problemDropdownOpen = !state.utility.problemDropdownOpen;
    renderUtilityModalContent();
    return;
  }

  const problemFilterOption = event.target.closest('[data-problem-filter-value]');
  if (problemFilterOption) {
    event.preventDefault();
    const value = problemFilterOption.getAttribute('data-problem-filter-value') || '';
    // The MusicBrainz editor's kinds live in the same menu; its list is read again and the menu stays open.
    if (value && state.utility.activeTab === 'contributions') {
      state.utility.problemDropdownOpen = true;
      void toggleContributionKind(value);
      return;
    }
    if (value) {
      const selected = state.utility.selectedProblemFilters || [];
      const nextSelectedFilters = selected.includes(value)
        ? selected.filter((reason) => reason !== value)
        : [...selected, value];
      state.utility.selectedProblemFilters = nextSelectedFilters;
      state.utility.deferProblematicAutoSelection = true;
      reconcileProblematicSelectionForFilters(nextSelectedFilters);
      scheduleProblematicServerSearch();
      state.utility.problemDropdownOpen = true;
      state.utility.showRepairedDisplay = true;
      renderUtilityModalContent();
      if (event.detail === 0) {
        Array.from(getUtilityModalElements().problemFilterMenu?.querySelectorAll?.('[data-problem-filter-value]') || [])
          .find((option) => option.getAttribute('data-problem-filter-value') === value)?.focus();
      }
    }
    return;
  }

  const removeProblemFilter = event.target.closest('[data-remove-problem-filter]');
  if (removeProblemFilter) {
    event.preventDefault();
    const value = removeProblemFilter.getAttribute('data-remove-problem-filter') || '';
    const nextSelectedFilters = (state.utility.selectedProblemFilters || []).filter((reason) => reason !== value);
    state.utility.selectedProblemFilters = nextSelectedFilters;
    state.utility.deferProblematicAutoSelection = true;
    reconcileProblematicSelectionForFilters(nextSelectedFilters);
    scheduleProblematicServerSearch();
    state.utility.problemDropdownOpen = false;
    state.utility.showRepairedDisplay = true;
    renderUtilityModalContent();
    return;
  }

  const problematicAlbumButton = event.target.closest('[data-problematic-album-key]');
  if (problematicAlbumButton) {
    event.preventDefault();
    const selectedKey = problematicAlbumButton.getAttribute('data-problematic-album-key') || '';
    openMobileUtilityDetail(selectedKey);
    if (state.utility.selectedProblematicKey === selectedKey && getSelectedProblematicAlbum()?.detail_loaded
        && !state.utility.focusedTrackPath && state.utility.showRepairedDisplay) {
      if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) renderUtilityModalContent();
      return;
    }
    state.utility.selectedProblematicKey = selectedKey;
    state.utility.focusedTrackPath = '';
    state.utility.proposalSelections = {};
    state.utility.deferProblematicAutoSelection = false;
    state.utility.showRepairedDisplay = true;
    state.utility.repairSelections = {};
    state.utility.problemExclusionSelections = {};
    state.utility.separateReleaseSelections = {};
    const selectedAlbum = getSelectedProblematicAlbum();
    if (selectedAlbum && !selectedAlbum.detail_loaded) {
      selectedAlbum.detail_load_failed = false;
      void loadProblematicAlbumDetail(state.utility.selectedProblematicKey, true);
    }
    renderUtilityModalContent({ preserveProblematicTree: true });
    return;
  }

  const utilityRuleButton = event.target.closest('[data-utility-rule-key]');
  if (utilityRuleButton) {
    event.preventDefault();
    const nextRuleKey = utilityRuleButton.getAttribute('data-utility-rule-key') || '';
    if (state.utility.selectedRuleKey === nextRuleKey) return;
    state.utility.selectedRuleKey = nextRuleKey;
    renderUtilityModalContent();
    return;
  }

  const utilityAppearanceButton = event.target.closest('[data-utility-appearance-key]');
  if (utilityAppearanceButton) {
    event.preventDefault();
    const nextAppearanceKey = utilityAppearanceButton.getAttribute('data-utility-appearance-key') || 'seekbar';
    if (nextAppearanceKey === state.utility.appearanceKey) return;
    const sharedAppearanceKeys = ['backgrounds', 'seekbar', 'selection-accent', 'alerts', 'album-page'];
    const sharedAppearanceDraft = sharedAppearanceKeys.includes(state.utility.appearanceKey) && sharedAppearanceKeys.includes(nextAppearanceKey);
    if (nextAppearanceKey !== state.utility.appearanceKey && !sharedAppearanceDraft && typeof confirmBackgroundAppearanceLeave === 'function' && !confirmBackgroundAppearanceLeave(() => {
      state.utility.appearanceKey = nextAppearanceKey;
      renderUtilityModalContent();
    })) return;
    state.utility.appearanceKey = nextAppearanceKey;
    renderUtilityModalContent();
    return;
  }

  const utilityIntegrationButton = event.target.closest('[data-utility-integration-key]');
  if (utilityIntegrationButton) {
    event.preventDefault();
    const integrationKey = utilityIntegrationButton.getAttribute('data-utility-integration-key') || 'lastfm';
    if (state.utility.selectedIntegrationKey === integrationKey) return;
    const integrationHandled = handleLibrarySettingsIntegrationSelection(integrationKey);
    if (integrationHandled && typeof integrationHandled.then === 'function') {
      integrationHandled.then((handled) => {
        if (handled) return;
        state.utility.selectedIntegrationKey = integrationKey;
        renderUtilityModalContent();
        void loadFoobarSource();
      });
      return;
    }
    if (integrationHandled) {
      return;
    }
    state.utility.selectedIntegrationKey = integrationKey;
    renderUtilityModalContent();
    void loadFoobarSource();
    return;
  }

  if (handleLibrarySettingsClick(event)) {
    return;
  }

  const importPlaylistButton = event.target.closest('[data-local-playlist-import="1"]');
  if (importPlaylistButton) {
    event.preventDefault();
    choosePlaylistFiles();
    return;
  }

  const saveLastfmButton = event.target.closest('[data-save-lastfm-integration="1"]');
  if (saveLastfmButton) {
    event.preventDefault();
    saveLastfmIntegration();
    return;
  }

  const saveLastfmTimeZoneButton = event.target.closest('[data-save-lastfm-timezone="1"]');
  if (saveLastfmTimeZoneButton) {
    event.preventDefault();
    saveLastfmTimeZone();
    return;
  }

  const disconnectLastfmButton = event.target.closest('[data-disconnect-lastfm-integration="1"]');
  if (disconnectLastfmButton) {
    event.preventDefault();
    disconnectLastfmIntegration();
    return;
  }

  const unloveRemoved = event.target.closest('input[data-lastfm-unlove-removed="1"]');
  if (unloveRemoved) {
    await loadLastfmHistoryImport({ unloveRemoved: unloveRemoved.checked });
    return;
  }

  if (event.target.closest('[data-foobar-source]')) {
    // The hidden file field's own click opens the computer's file window: it goes through.
    if (event.target.closest('button')) event.preventDefault();
    await handleFoobarSourceClick(event);
    return;
  }

  if (event.target.closest('[data-lastfm-history-import="1"]')) {
    event.preventDefault();
    await loadLastfmHistoryImport({ start: true });
    return;
  }

  const submitLastfmScrobblesButton = event.target.closest('[data-submit-lastfm-scrobbles="1"]');
  if (submitLastfmScrobblesButton) {
    event.preventDefault();
    await submitPendingLastfmScrobbles();
    return;
  }

  const utilityLoopCollapseButton = event.target.closest('[data-utility-loop-collapse]');
  if (utilityLoopCollapseButton) {
    event.preventDefault();
    state.utility.lastLoopGroupClickKey = '';
    state.utility.lastLoopGroupClickAt = 0;
    toggleUtilityLoopGroupCollapse(utilityLoopCollapseButton.getAttribute('data-utility-loop-collapse') || '');
    return;
  }

  const utilityLoopItemButton = event.target.closest('[data-utility-loop-id]');
  if (utilityLoopItemButton) {
    event.preventDefault();
    state.utility.loopSuppressClick = false;
    if (typeof getMobileLoopPage === 'function' && getMobileLoopPage()) {
      const loop = (state.utility.loops || []).find(item => String(item.id) === utilityLoopItemButton.getAttribute('data-utility-loop-id'));
      if (loop) openMobileLoopSong(buildUtilityLoopGroupKey(loop));
    }
    return;
  }

  const utilityLoopButton = event.target.closest('[data-utility-loop-group-key]');
  if (utilityLoopButton) {
    event.preventDefault();
    if (state.utility.loopSuppressClick) {
      state.utility.loopSuppressClick = false;
      return;
    }
    const groupKey = utilityLoopButton.getAttribute('data-utility-loop-group-key') || '';
    if (typeof getMobileLoopPage === 'function' && getMobileLoopPage()) { openMobileLoopSong(groupKey); return; }
    const sameGroup = groupKey === String(state.utility.selectedLoopGroupKey || '');
    const now = Date.now();
    const isDoubleClickCandidate = String(state.utility.lastLoopGroupClickKey || '') === String(groupKey)
      && (now - Number(state.utility.lastLoopGroupClickAt || 0)) <= 350;
    state.utility.lastLoopGroupClickKey = groupKey;
    state.utility.lastLoopGroupClickAt = now;
    state.utility.selectedLoopGroupKey = groupKey;
    const selectedGroup = getSelectedUtilityLoopGroup();
    if (!sameGroup) state.utility.selectedLoopId = selectedGroup?.loops?.[0]?.id || state.utility.selectedLoopId || '';
    state.utility.selectedLoopDetailMode = 'group';
    if (isDoubleClickCandidate) {
      state.utility.lastLoopGroupClickKey = '';
      state.utility.lastLoopGroupClickAt = 0;
      toggleUtilityLoopGroupCollapse(groupKey);
      return;
    }
    if (!sameGroup) renderUtilityModalContent();
    return;
  }

  const utilityLoopRepeatButton = event.target.closest('[data-toggle-loop-repeat]');
  if (utilityLoopRepeatButton) {
    event.preventDefault();
    const loopId = utilityLoopRepeatButton.getAttribute('data-toggle-loop-repeat') || '';
    if (loopId && String(state.utility.selectedLoopId || '') !== String(loopId)) {
      const nextLoop = (state.utility.loops || []).find((item) => String(item?.id || '') === String(loopId)) || null;
      state.utility.selectedLoopId = loopId;
      state.utility.selectedLoopGroupKey = nextLoop ? buildUtilityLoopGroupKey(nextLoop) : state.utility.selectedLoopGroupKey;
      state.utility.selectedLoopDetailMode = 'loop';
    }
    state.utility.loopRepeatEnabled = !state.utility.loopRepeatEnabled;
    updateUtilityLoopRepeatButton(loopId);
    return;
  }

  const utilityLoopSpeedValueButton = event.target.closest('[data-loop-speed-value-button]');
  if (utilityLoopSpeedValueButton) {
    event.preventDefault();
    const loopId = utilityLoopSpeedValueButton.getAttribute('data-loop-speed-value-button') || '';
    if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
      toggleUtilityLoopSettingMenu(loopId, 'speed', event.detail === 0);
      return;
    }
    const menu = document.querySelector(`[data-loop-speed-menu="${cssEscape(loopId)}"]`);
    if (menu) {
      updateUtilityLoopAudioRate(loopId);
      const willOpen = menu.hidden;
      document.querySelectorAll('.utility-loop-speed-menu').forEach((item) => {
        item.hidden = true;
        item.style.visibility = '';
      });
      menu.hidden = !willOpen;
      if (willOpen) positionUtilityLoopSpeedMenu(loopId);
    }
    return;
  }

  const utilityLoopSpeedStepButton = event.target.closest('[data-loop-speed-step]');
  if (utilityLoopSpeedStepButton) {
    event.preventDefault();
    const control = utilityLoopSpeedStepButton.closest('[data-loop-speed-control]');
    const loopId = control?.getAttribute('data-loop-speed-control') || '';
    const audio = document.querySelector(`[data-loop-audio="${cssEscape(loopId)}"]`);
    if (audio) {
      const current = Number(audio.dataset.speed || '1') || 1;
      const delta = Number(utilityLoopSpeedStepButton.getAttribute('data-loop-speed-step') || 0) || 0;
      const next = Math.max(0.25, Math.min(2, Math.round((current + delta) * 20) / 20));
      audio.dataset.speed = String(next);
      updateUtilityLoopAudioRate(loopId);
    }
    return;
  }

  const utilityLoopSpeedOptionButton = event.target.closest('[data-loop-speed-option]');
  if (utilityLoopSpeedOptionButton) {
    event.preventDefault();
    const menu = utilityLoopSpeedOptionButton.closest('[data-loop-speed-menu]');
    const loopId = menu?.getAttribute('data-loop-speed-menu') || '';
    const audio = document.querySelector(`[data-loop-audio="${cssEscape(loopId)}"]`);
    if (audio) {
      const next = Math.max(0.25, Math.min(2, Math.round((Number(utilityLoopSpeedOptionButton.getAttribute('data-loop-speed-option') || 1) || 1) * 4) / 4));
      audio.dataset.speed = String(next);
      updateUtilityLoopAudioRate(loopId);
    }
    if (menu) menu.hidden = true;
    closeUtilityLoopSettingMenu(true);
    return;
  }

  const pitchTrigger = event.target.closest('[data-loop-pitch-value-button]');
  if (pitchTrigger && typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) {
    event.preventDefault();
    toggleUtilityLoopSettingMenu(pitchTrigger.dataset.loopPitchValueButton, 'pitch', event.detail === 0);
    return;
  }
  const pitchOption = event.target.closest('[data-loop-pitch-option]');
  if (pitchOption) {
    event.preventDefault();
    const loopId = pitchOption.closest('[data-loop-pitch-menu]')?.dataset.loopPitchMenu;
    const pitch = Number(pitchOption.dataset.loopPitchOption);
    closeUtilityLoopSettingMenu(true);
    if (loopId && Number.isInteger(pitch) && pitch >= -12 && pitch <= 12) void renderUtilityLoopPitchPreview(loopId, pitch);
    return;
  }

  const utilityLoopPitchButton = event.target.closest('[data-loop-pitch-step]');
  if (utilityLoopPitchButton) {
    event.preventDefault();
    const control = utilityLoopPitchButton.closest('[data-loop-pitch-control]');
    const loopId = control?.getAttribute('data-loop-pitch-control') || '';
    const audio = document.querySelector(`[data-loop-audio="${cssEscape(loopId)}"]`);
    if (audio) {
      const next = Math.max(-12, Math.min(12, (Number(audio.dataset.pitch || '0') || 0) + Number(utilityLoopPitchButton.getAttribute('data-loop-pitch-step') || 0)));
      renderUtilityLoopPitchPreview(loopId, next);
    }
    return;
  }

  const savedLoopAction = event.target.closest('[data-loop-action-owner^="saved-loop-"] [data-loop-action]');
  if (savedLoopAction) {
    const actionRoot = savedLoopAction.closest('[data-loop-action-owner^="saved-loop-"]');
    if (actionRoot?.dataset.loopActionsBound === '1') return;
    event.preventDefault();
    const loopId = String(actionRoot?.getAttribute('data-loop-action-owner') || '').replace(/^saved-loop-/, '');
    mountSavedLoopControls(loopId);
    const action = savedLoopAction.getAttribute('data-loop-action');
    if (action === 'cancel') cancelSavedLoopCreation(loopId);
    else if (action === 'create') createLoopFromSavedLoop(loopId);
    else openSavedLoopCreation(loopId);
    return;
  }

  const deleteSavedLoopButton = event.target.closest('[data-delete-saved-loop]');
  if (deleteSavedLoopButton) {
    event.preventDefault();
    openSavedLoopDeleteConfirm(deleteSavedLoopButton.getAttribute('data-delete-saved-loop') || '');
    return;
  }

  const revertVersionExceptionButton = event.target.closest('[data-revert-version-exception]');
  if (revertVersionExceptionButton) {
    event.preventDefault();
    openRuleRevertConfirm({ kind: 'version-exception', key: revertVersionExceptionButton.getAttribute('data-revert-version-exception') || '' });
    return;
  }

  const revertProblemIgnoreButton = event.target.closest('[data-revert-problem-ignore]');
  if (revertProblemIgnoreButton) {
    event.preventDefault();
    const rowKey = revertProblemIgnoreButton.getAttribute('data-revert-problem-ignore') || '';
    const problemRule = (state.utility.rules || []).find((rule) => rule?.key === 'problem-ignores');
    const ruleItem = [
      ...(Array.isArray(problemRule?.items) ? problemRule.items : []),
      ...(Array.isArray(problemRule?.album_items) ? problemRule.album_items : []),
      ...(Array.isArray(problemRule?.file_items) ? problemRule.file_items : []),
    ].find((item) => String(item?.row_key || '') === rowKey);
    if (ruleItem && !ruleItem.pending) openRuleRevertConfirm({ kind: 'problem-exclusion', key: rowKey, item: ruleItem });
    return;
  }

  const problematicOpenButton = event.target.closest('[data-open-problematic-album-folder="1"]');
  if (problematicOpenButton) {
    event.preventDefault();
    openAlbumInExplorer(getSelectedProblematicAlbum());
    return;
  }

  // Another local album named by key (a bonus disc's main album): its Album Details above Problematic Files.
  const albumLink = event.target.closest('[data-open-album-key]');
  if (albumLink) {
    event.preventDefault();
    const key = albumLink.dataset.openAlbumKey;
    openTrackModal({ album_key: key, key, title: albumLink.dataset.openAlbumTitle || '', preview_only: true, tracks: [] }, { foreground: true });
    return;
  }

  if (event.target.closest('[data-open-problematic-album-details="1"]')) {
    event.preventDefault();
    openTrackModal(problematicAlbumDetailsTarget(getSelectedProblematicAlbum()), { foreground: true });
    return;
  }

  const tagEditorOpenButton = event.target.closest('[data-open-tag-editor="1"]');
  if (tagEditorOpenButton) {
    event.preventDefault();
    openTagEditor(getSelectedProblematicAlbum());
    return;
  }

  const discogsButton = event.target.closest('[data-find-on-discogs="1"]');
  if (discogsButton) {
    event.preventDefault();
    openAlbumOnDiscogs(getSelectedProblematicAlbum());
    return;
  }

  if (event.target.closest('[data-open-problematic-cover-lookup="1"]')) {
    event.preventDefault();
    void openProblematicCoverLookup(getSelectedProblematicAlbum());
    return;
  }

  const fetchCoverButton = event.target.closest('[data-fetch-problematic-cover="1"]');
  if (fetchCoverButton) {
    event.preventDefault();
    fetchCoverForProblematicAlbum(getSelectedProblematicAlbum());
    return;
  }

  const moveProblematicAlbumButton = event.target.closest('[data-move-problematic-album]');
  if (moveProblematicAlbumButton) {
    event.preventDefault();
    performAlbumMove(
      getSelectedProblematicAlbum(),
      moveProblematicAlbumButton.getAttribute('data-move-problematic-album') || '',
    );
    return;
  }

  // A Duplicate files row's copy link opens that copy in the Duplicate copies table and brings it into view.
  const openDuplicateCopyLink = event.target.closest('[data-open-duplicate-copy]');
  if (openDuplicateCopyLink) {
    event.preventDefault();
    const summary = document.getElementById(openDuplicateCopyLink.getAttribute('data-open-duplicate-copy') || '');
    const copy = summary?.closest('details');
    if (copy) {
      copy.open = true;
      summary.scrollIntoView({ block: 'nearest' });
      summary.focus({ preventScroll: true });
    }
    return;
  }

  const deleteDuplicateCopyButton = event.target.closest('[data-delete-duplicate-copy]');
  if (deleteDuplicateCopyButton) {
    event.preventDefault();
    event.stopPropagation();
    const album = getSelectedProblematicAlbum();
    const copyRef = deleteDuplicateCopyButton.getAttribute('data-copy-ref') || '';
    const copy = (album?.duplicate_copy_review || []).find(item => String(item?.copy_ref || '') === copyRef);
    if (copy) void performDuplicateCopyRemoval(album, copy);
    return;
  }

  // Combine: the folder tables fold to one choosable row per folder; the chosen one keeps the album.
  const albumCombineControl = event.target.closest('[data-album-combine-start], [data-album-combine-keep], [data-album-combine-cancel], [data-album-combine-confirm]');
  if (albumCombineControl) {
    if (albumCombineControl.disabled) return;
    const album = getSelectedProblematicAlbum();
    const albumKey = String(album?.key || '');
    if (albumCombineControl.hasAttribute('data-album-combine-confirm')) {
      const keepRef = state.utility.albumCombine?.albumKey === albumKey ? state.utility.albumCombine.keepRef : '';
      const folder = (album?.folder_review || []).find(item => String(item?.copy_ref || '') === keepRef);
      if (folder) void performAlbumFolderCombine(album, folder);
      return;
    }
    state.utility.albumCombine = albumCombineControl.hasAttribute('data-album-combine-cancel') ? null : {
      albumKey, keepRef: albumCombineControl.getAttribute('data-album-combine-keep') || '',
    };
    renderUtilityModalContent();
    return;
  }

  const tagEditorTrackButton = event.target.closest('[data-tag-editor-track]');
  if (tagEditorTrackButton) {
    if (event.target.closest('[data-tag-editor-reorder-grip]')) return;
    event.preventDefault();
    return;
  }

  const tagEditorAutoNumberButton = event.target.closest('[data-auto-number-selected="1"]');
  if (tagEditorAutoNumberButton) {
    event.preventDefault();
    if (!tagEditorAutoNumberButton.disabled) {
      autoNumberSelectedTagEditorTracks();
    }
    return;
  }

  if (typeof handleTagEditorMusicBrainzHintClick === 'function' && handleTagEditorMusicBrainzHintClick(event)) return;

  const tagEditorCloseButton = event.target.closest('[data-close-tag-editor="1"]');
  if (tagEditorCloseButton) {
    event.preventDefault();
    closeTagEditor();
    return;
  }

  const tagEditorOverlay = document.getElementById?.('tag-editor-modal');
  if (tagEditorOverlay && overlayClickStartedOnOverlay(tagEditorOverlay, event)) {
    closeTagEditorFromBackdrop();
    return;
  }

  const tagEditConfirmOpenButton = event.target.closest('[data-open-tag-edit-confirm="1"]');
  if (tagEditConfirmOpenButton) {
    event.preventDefault();
    void openTagEditConfirmAfterNewAlbumCheck();
    return;
  }

  const tagEditConfirmCloseButton = event.target.closest('[data-close-tag-edit-confirm="1"]');
  if (tagEditConfirmCloseButton) {
    event.preventDefault();
    closeTagEditConfirmModal();
    return;
  }

  const tagEditConfirmButton = event.target.closest('[data-confirm-tag-edit="1"]');
  if (tagEditConfirmButton) {
    event.preventDefault();
    confirmManualTagEdit(tagEditConfirmButton.getAttribute('data-musicbrainz-choice') || '');
    return;
  }

  const displayRepairToggle = event.target.closest('[data-toggle-problematic-display-repair="1"]');
  if (displayRepairToggle) {
    event.preventDefault();
    state.utility.showRepairedDisplay = !state.utility.showRepairedDisplay;
    renderUtilityModalContent();
    return;
  }

  const utilitySectionToggle = event.target.closest('[data-utility-section-toggle]');
  if (utilitySectionToggle) {
    event.preventDefault();
    const sectionKey = utilitySectionToggle.getAttribute('data-utility-section-toggle') || '';
    if (sectionKey) {
      state.utility.collapsedSections[sectionKey] = !Boolean(state.utility.collapsedSections[sectionKey]);
      renderUtilityModalContent();
    }
    return;
  }

  const albumProblem = event.target.closest('[data-album-problem-type]');
  if (albumProblem) {
    event.preventDefault();
    if (albumProblem.disabled) return;
    const type = albumProblem.getAttribute('data-album-problem-type');
    const keys = getIgnorableProblemRows(getSelectedProblematicAlbum()).filter(item => normalizeProblemFilterReason(item.reason) === type).map(item => item.row_key);
    const enabled = !keys.every(key => state.utility.problemExclusionSelections?.[key]);
    const selected = { ...(state.utility.problemExclusionSelections || {}) };
    keys.forEach(key => { if (enabled) selected[key] = true; else delete selected[key]; });
    state.utility.problemExclusionSelections = selected;
    syncProblemExclusionSelection();
    return;
  }
  const suggestion = event.target.closest('[data-problem-suggestion-id]');
  if (suggestion) {
    event.preventDefault();
    if (state.utility.proposalSuppressClick) { state.utility.proposalSuppressClick = false; return; }
    if (!suggestion.disabled) toggleProblemSuggestion(suggestion.getAttribute('data-problem-suggestion-id'));
    syncProblemSuggestionSelection();
    return;
  }
  const repairChoiceButton = event.target.closest('[data-repair-choice]');
  if (repairChoiceButton) {
    event.preventDefault();
    const choice = repairChoiceButton.getAttribute('data-repair-choice') || 'repair';
    if (state.utility.repairSuppressClick) {
      state.utility.repairSuppressClick = false;
      return;
    }
    const rowKeys = getRepairRowKeysFromButton(repairChoiceButton);
    if (rowKeys.length) {
      const isNotProblemToggle = repairChoiceButton.classList.contains('utility-problem-not-problem');
      const allAlreadySelected = rowKeys.every((key) => state.utility.repairSelections[key] === choice);
      rowKeys.forEach((key) => {
        state.utility.repairSelections[key] = isNotProblemToggle && allAlreadySelected ? '' : choice;
      });
      renderUtilityModalContent();
    }
    return;
  }

  const problemExclusionPill = event.target.closest('[data-problem-exclusion-row-key]');
  if (problemExclusionPill) {
    event.preventDefault();
    const rowKey = problemExclusionPill.getAttribute('data-problem-exclusion-row-key') || '';
    if (state.utility.problemExclusionSuppressClick) {
      state.utility.problemExclusionSuppressClick = false;
      const clearOnClick = Boolean(state.utility.problemExclusionClearOnClick);
      state.utility.problemExclusionClearOnClick = false;
      if (clearOnClick) {
        selectProblemExclusion(rowKey);
        renderUtilityModalContentAndRestoreProblemExclusionFocus(rowKey);
      }
      return;
    }
    selectProblemExclusion(rowKey);
    renderUtilityModalContentAndRestoreProblemExclusionFocus(rowKey);
    return;
  }

  const separateReleaseCheckbox = event.target.closest('[data-separate-release-key]');
  if (separateReleaseCheckbox) {
    const key = separateReleaseCheckbox.getAttribute('data-separate-release-key') || '';
    if (key) {
      state.utility.separateReleaseSelections[key] = Boolean(separateReleaseCheckbox.checked);
      renderUtilityModalContent();
    }
    return;
  }

  const applySuggestions = event.target.closest('[data-apply-problem-suggestions]');
  if (applySuggestions) { event.preventDefault(); if (!applySuggestions.disabled) openProblemSuggestionsConfirm(); return; }

  const repairOpenButton = event.target.closest('[data-open-repair-confirm="1"]');
  if (repairOpenButton) {
    event.preventDefault();
    const album = getSelectedProblematicAlbum();
    if (!album) {
      showToast('No album selected for repair.', 'error', 3200);
      return;
    }
    state.utility.pendingRepairKey = album.key || '';
    state.utility.pendingRepairAction = repairOpenButton.getAttribute('data-repair-action') || 'repair';
    openRepairConfirmModal();
    return;
  }

  const exclusionOpenButton = event.target.closest('[data-open-exclusion-confirm="1"]');
  if (exclusionOpenButton) {
    event.preventDefault();
    const album = getSelectedProblematicAlbum();
    if (!album || !getIgnoredRepairRowKeys().length) return;
    state.utility.pendingRepairKey = album.key || '';
    state.utility.pendingRepairAction = 'detected';
    openRepairConfirmModal();
    return;
  }

  const separateReleaseOpenButton = event.target.closest('[data-open-separate-release-confirm="1"]');
  if (separateReleaseOpenButton) {
    event.preventDefault();
    const album = getSelectedProblematicAlbum();
    if (!album || !getSelectedSeparateReleaseKeys().length) return;
    state.utility.pendingRepairKey = album.key || '';
    state.utility.pendingRepairAction = 'separate-release';
    openRepairConfirmModal();
    return;
  }

  const repairConfirmButton = event.target.closest('[data-confirm-repair="1"]');
  if (repairConfirmButton) {
    event.preventDefault();
    confirmRepairSelectedAlbum();
    return;
  }

  const trackModalCoverLookupButton = event.target.closest('[data-open-track-modal-cover-lookup="1"]');
  if (trackModalCoverLookupButton) {
    event.preventDefault();
    const album = resolveTrackModalActionAlbum(trackModalCoverLookupButton);
    if (album) openCoverLookupModal(album);
    return;
  }

  const trackModalFetchCoverButton = event.target.closest('[data-track-modal-fast-cover-fetch="1"], [data-open-track-modal-fetch-cover="1"]');
  if (trackModalFetchCoverButton) {
    event.preventDefault();
    const album = await resolveHydratedTrackModalActionAlbum(trackModalFetchCoverButton);
    if (album) {
      startCoverLookupForAlbum(album, {
        backgroundOnly: true,
        triggerButton: trackModalFetchCoverButton,
      });
    }
    return;
  }

  const toggleCoverLookupDrawerButton = event.target.closest('[data-toggle-cover-lookup-drawer="1"]');
  if (toggleCoverLookupDrawerButton) {
    event.preventDefault();
    const firstPage = toggleCoverLookupDrawer({ fromKeyboard: event.detail === 0 });
    // Hosts without the MusicBrainz look ups (the drawer alone) open it with only their own cards. The look ups
    // are asked for once the drawer shows its first page, so they never delay its opening.
    if (firstPage && typeof refreshMusicBrainzLookupNotifications === 'function') {
      void firstPage.then(() => {
        if (state.coverLookup.drawerOpen) void refreshMusicBrainzLookupNotifications({ drawerOpened: true });
      });
    }
    return;
  }

  if (event.target.closest('[data-close-cover-lookup-drawer="1"]')) {
    event.preventDefault();
    closeCoverLookupDrawer();
    return;
  }

  if (event.target.closest('[data-clear-cover-lookup-completed="1"]')) {
    event.preventDefault();
    clearCompletedCoverLookupTasks();
    return;
  }

  const clearCoverLookupTaskButton = event.target.closest('[data-clear-cover-lookup-task]');
  if (clearCoverLookupTaskButton) {
    event.preventDefault();
    event.stopPropagation();
    const taskId = clearCoverLookupTaskButton.getAttribute('data-clear-cover-lookup-task') || '';
    clearCoverLookupTaskNotification(taskId);
    return;
  }

  const retryCoverLookupTaskButton = event.target.closest('[data-retry-cover-lookup-task]');
  if (retryCoverLookupTaskButton) {
    event.preventDefault();
    event.stopPropagation();
    const taskId = retryCoverLookupTaskButton.getAttribute('data-retry-cover-lookup-task') || '';
    const task = (state.coverLookup.tasks || []).find((item) => String(item?.id || '') === String(taskId));
    if (task?.album_payload) {
      startCoverLookupForAlbum(task.album_payload, { backgroundOnly: true, taskId });
    }
    return;
  }

  const openCoverLookupTaskButton = event.target.closest('[data-open-cover-lookup-task]');
  if (openCoverLookupTaskButton) {
    const taskId = openCoverLookupTaskButton.getAttribute('data-open-cover-lookup-task') || '';
    const suppressTaskId = String(state.coverLookup.suppressOpenTaskId || '');
    state.coverLookup.suppressOpenTaskId = '';
    if (event.detail !== 0 && suppressTaskId && suppressTaskId === String(taskId)) {
      return;
    }
    event.preventDefault();
    const task = (state.coverLookup.tasks || []).find((item) => String(item?.id || '') === String(taskId));
    if (task?.album_payload) {
      state.coverLookup.drawerScrollTop = Number(
        document.getElementById?.('cover-lookup-drawer-body')?.scrollTop || 0,
      );
      const finishOpening = showCoverLookupTaskOpening(openCoverLookupTaskButton);
      Promise.resolve(openCoverLookupModal(task.album_payload, { taskId, mobileSheet: true, onVisible: finishOpening }))
        .catch((error) => console.error('[AlbumHaven][CoverLookup] Opening failed.', error))
        .finally(finishOpening);
    }
    return;
  }

  const cancelCoverLookupTaskButton = event.target.closest('[data-cancel-cover-lookup-task]');
  if (cancelCoverLookupTaskButton) {
    event.preventDefault();
    const taskId = cancelCoverLookupTaskButton.getAttribute('data-cancel-cover-lookup-task') || '';
    state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => (
      String(task?.id || '') === String(taskId)
        ? {
          ...task,
          cancel_requested: true,
          progress_label: 'Canceling...',
          message: 'Cancel requested. Finishing the current step...',
        }
        : task
    ));
    renderCoverLookupDrawer();
    fetch(`/utilities/cover-lookup/task/${encodeURIComponent(taskId)}/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    }).then(async (response) => {
      if (response.status !== 409) return;
      const answer = await response.json().catch(() => null);
      if (answer?.code !== 'cover_lookup_task_finished' || !answer.task) return;
      // The search ended before the cancel reached it: the row shows how it ended, not "Canceling...".
      state.coverLookup.tasks = (state.coverLookup.tasks || []).map((task) => (
        String(task?.id || '') === String(taskId) ? { ...task, ...answer.task } : task
      ));
      renderCoverLookupDrawer();
      showToast('This search had already finished.', 'info', 2800);
    }).catch(() => {}).finally(() => loadCoverLookupTasks({ toast: false, mergeFirstPage: true }));
    return;
  }

  if (event.target.closest('[data-close-cover-lookup-modal="1"]')) {
    event.preventDefault();
    closeCoverLookupModal();
    return;
  }

  if (event.target.closest('[data-open-cover-lookup-album-details="1"]')) {
    event.preventDefault();
    openCoverLookupAlbumDetails();
    return;
  }

  if (event.target.closest('[data-dismiss-cover-lookup-notice="1"]')) {
    event.preventDefault();
    dismissCoverLookupInterruptionNotice();
    renderCoverLookupModal();
    return;
  }

  if (event.target.closest('[data-check-cover="1"]')) {
    event.preventDefault();
    void requestCoverLookupCheck();
    return;
  }

  if (event.target.closest('[data-undo-added-covers="1"]')) {
    event.preventDefault();
    void undoAddedCovers();
    return;
  }

  if (event.target.closest('[data-start-cover-lookup="1"]')) {
    event.preventDefault();
    startCoverLookupForAlbum(state.coverLookup.modal.album);
    return;
  }

  if (event.target.closest('[data-save-cover-lookup-remote="1"]')) {
    event.preventDefault();
    saveCoverFromLookup();
    return;
  }

  if (event.target.closest('[data-add-cover-lookup-remote="1"]')) {
    event.preventDefault();
    addRemoteCoverLinksFromLookup();
    return;
  }

  if (event.target.closest('[data-choose-cover-lookup-files="1"]')) {
    event.preventDefault();
    const coverLookupFileInput = document.querySelector('[data-cover-lookup-file-input]');
    bindCoverLookupFileInput(coverLookupFileInput);
    coverLookupFileInput?.click?.();
    return;
  }

  const removePendingCoverAttachment = event.target.closest('[data-remove-cover-lookup-pending-attachment]');
  if (removePendingCoverAttachment) {
    event.preventDefault();
    event.stopPropagation();
    removeCoverLookupPendingAttachment(
      removePendingCoverAttachment.getAttribute('data-remove-cover-lookup-pending-attachment'),
    );
    return;
  }

  const removePastedCoverButton = event.target.closest('[data-remove-pasted-cover]');
  if (removePastedCoverButton) {
    event.preventDefault();
    event.stopPropagation();
    removePastedImageFromCoverLookup(removePastedCoverButton.getAttribute('data-remove-pasted-cover'));
    return;
  }

  const coverLookupExternalButton = event.target.closest('[data-open-cover-lookup-external="1"]');
  if (coverLookupExternalButton) {
    event.preventDefault();
    event.stopPropagation();
    const href = String(coverLookupExternalButton.getAttribute('data-cover-link') || '').trim();
    if (href) window.open(href, '_blank', 'noopener,noreferrer');
    return;
  }

  const coverLookupLightboxButton = event.target.closest('[data-cover-lookup-open-lightbox="1"]');
  if (coverLookupLightboxButton) {
    event.preventDefault();
    event.stopPropagation();
    openImageLightbox(
      coverLookupLightboxButton.getAttribute('data-cover-src'),
      coverLookupLightboxButton.getAttribute('data-cover-alt'),
      { previewSrc: coverLookupLightboxButton.getAttribute('data-cover-preview-src') },
    );
    return;
  }

  const selectLocalCoverButton = event.target.closest('[data-select-local-cover]');
  const heldCoverSelection = event.target.closest('[data-cover-selection-key]');
  if (heldCoverSelection && consumeCoverLookupHeldSelectionClick(heldCoverSelection)) {
    event.preventDefault();
    event.stopPropagation();
    return;
  }
  if (selectLocalCoverButton && !event.target.closest('[data-delete-local-cover]')) {
    event.preventDefault();
    const sourcePath = selectLocalCoverButton.getAttribute('data-select-local-cover') || '';
    selectLocalCoverFromLookup(sourcePath);
    return;
  }

  const selectPastedCoverButton = event.target.closest('[data-select-pasted-cover]');
  if (selectPastedCoverButton) {
    event.preventDefault();
    const imageId = selectPastedCoverButton.getAttribute('data-select-pasted-cover') || '';
    selectPastedCoverFromLookup(imageId);
    return;
  }

  const deleteLocalCoverButton = event.target.closest('[data-delete-local-cover]');
  if (deleteLocalCoverButton) {
    event.preventDefault();
    openCoverLookupDeleteConfirm(deleteLocalCoverButton.getAttribute('data-delete-local-cover') || '');
    return;
  }

  if (event.target.closest('[data-confirm-cover-lookup-delete="1"]')) {
    event.preventDefault();
    deleteLocalCoverFromLookup(state.coverLookup.modal.pendingDeletePath || '');
    return;
  }

  if (event.target.closest('[data-close-cover-lookup-delete-confirm="1"]')) {
    event.preventDefault();
    closeCoverLookupDeleteConfirm();
    return;
  }

  const selectRemoteCoverButton = event.target.closest('[data-select-remote-cover]');
  if (selectRemoteCoverButton) {
    event.preventDefault();
    const candidateId = selectRemoteCoverButton.getAttribute('data-select-remote-cover') || '';
    selectRemoteCoverFromLookup(candidateId);
    return;
  }

  const trackProblematicButton = event.target.closest('[data-open-track-problematic="1"]');
  if (trackProblematicButton) {
    event.preventDefault();
    openUtilityModalForTrack(trackProblematicButton.getAttribute('data-track-path') || '');
    return;
  }

  return false;
}

function renderUtilityModalContentAndRestoreProblemExclusionFocus(rowKey) {
  const normalizedRowKey = String(rowKey || '');
  syncProblemExclusionSelection();
  if (!normalizedRowKey || typeof document === 'undefined') return;
  const matchingPill = Array.from(
    document.querySelectorAll?.('[data-problem-exclusion-row-key]') || [],
  ).find((pill) => (
    String(pill.getAttribute?.('data-problem-exclusion-row-key') || '') === normalizedRowKey
  ));
  if (matchingPill) {
    matchingPill.focus?.();
    return;
  }
  const escapedRowKey = normalizedRowKey
    .replace(/\\/g, '\\\\')
    .replace(/"/g, '\\"');
  document.querySelector?.(
    `[data-problem-exclusion-row-key="${escapedRowKey}"]`,
  )?.focus?.();
}

function handleUtilityBootstrapInput(event) {
  if (typeof handleMusicBrainzArtistProblemEvent === 'function' && handleMusicBrainzArtistProblemEvent(event)) return;
  const lastfmInput = event.target.closest('[data-lastfm-field]');
  if (lastfmInput) {
    const field = lastfmInput.getAttribute('data-lastfm-field') || '';
    if (field) {
      state.utility.integrationDrafts.lastfm = {
        ...(state.utility.integrationDrafts.lastfm || { username: '', password: '', timezone: '' }),
        [field]: String(lastfmInput.value || ''),
      };
      if (field === 'timezone') {
        markLastfmTimeZoneDraftDirty();
        renderUtilityModalContent();
      }
    }
    return;
  }
  const manualCoverLookupInput = event.target.closest('#cover-lookup-pasted-urls');
  if (manualCoverLookupInput) {
    state.coverLookup.modal.manualUrlText = String(manualCoverLookupInput.value || '');
    syncCoverLookupManualControlsUi();
    return;
  }
  if (handleFoobarSourceInput(event)) {
    return;
  }
  if (handleLibrarySettingsInput(event)) {
    return;
  }
  const cueInput = event.target.closest('#tag-editor-form [data-cue-field]');
  if (cueInput) {
    updateCueStructureDraft(cueInput.getAttribute('data-cue-field'), cueInput.value);
    return;
  }
  const autoNumberStartInput = event.target.closest('#tag-editor-auto-number-start');
  if (autoNumberStartInput) {
    state.tagEditor.autoNumberStartValue = String(autoNumberStartInput.value || '');
    return;
  }
  const input = event.target.closest('#tag-editor-form [data-tag-field]');
  if (!input) return;
  const field = input.getAttribute('data-tag-field') || '';
  if (!field) return;
  const selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || []);
  if (!selectedPaths.length) return;
  // The Album the tracks had before this edit, restored when the exception rule's confirm is declined.
  if (field === 'album' && !state.tagEditor.albumBeforeEdit) {
    state.tagEditor.albumBeforeEdit = Object.fromEntries(selectedPaths.map((path) => (
      [path, String(state.tagEditor.values[path]?.album ?? '')]
    )));
  }
  selectedPaths.forEach((path) => {
    state.tagEditor.values[path] = {
      ...(state.tagEditor.values[path] || {}),
      [field]: input.value,
    };
    if (field === 'exception_type' && !isCustomCollectionException(input.value)) {
      state.tagEditor.values[path].custom_collection_name = '';
    }
  });
  if (field === 'exception_type' && typeof syncTagEditorCollectionFields === 'function') {
    syncTagEditorCollectionFields(selectedPaths);
    openTagEditorExceptionMenu();
  }
  syncTagEditorPendingChanges();
}

function handleUtilityBootstrapSubmit(event) {
  const lastfmForm = event.target.closest('[data-lastfm-integration-form="1"]');
  if (!lastfmForm) return;
  event.preventDefault();
  const submitButton = lastfmForm.querySelector('[data-save-lastfm-integration="1"]');
  if (submitButton instanceof HTMLButtonElement && submitButton.disabled) {
    return;
  }
  saveLastfmIntegration();
}

async function handleUtilityBootstrapPaste(event) {
  const coverLookupModal = document.getElementById('cover-lookup-modal');
  if (!coverLookupModal || coverLookupModal.hidden) {
    return;
  }
  const target = event.target instanceof Element ? event.target : null;
  if (!target?.closest('[data-cover-lookup-drop-zone="1"]')) {
    return;
  }
  try {
    const clipboardItems = Array.from(event.clipboardData?.items || []);
    const hasImageItem = clipboardItems.some((item) => String(item?.type || '').startsWith('image/'));
    if (hasImageItem) {
      event.preventDefault();
    }
    const handled = await handleCoverLookupClipboardPaste(event.clipboardData);
    if (!handled && hasImageItem) {
      showToast('Clipboard image could not be read.', 'error', 2800);
    }
  } catch (error) {
    console.error('[AlbumHaven][CoverLookup] Failed to paste clipboard image.', error);
    showToast(error.message || 'Failed to paste clipboard image.', 'error', 2800);
  }
}

function handleUtilityBootstrapDragStart(event) {
  const grip = event.target?.closest?.('[data-tag-editor-reorder-grip]');
  if (!grip) return false;
  const draggedPath = String(grip.getAttribute('data-tag-editor-reorder-grip') || '');
  if (!draggedPath) return false;
  state.tagEditor.reorder = { draggedPath, beforePath: draggedPath };
  event.dataTransfer?.setData?.('text/plain', draggedPath);
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move';
  showTagEditorReorderCue(draggedPath);
  return true;
}

function getTagEditorReorderRows(list) {
  return Array.from(list?.querySelectorAll?.('[data-tag-editor-track]') || []).map((row) => {
    const bounds = row.getBoundingClientRect();
    return {
      path: String(row.getAttribute('data-tag-editor-track') || ''),
      top: bounds.top,
      height: bounds.height,
    };
  });
}

function handleUtilityBootstrapDragOver(event) {
  const reorder = state.tagEditor.reorder;
  const list = event.target?.closest?.('#tag-editor-track-list');
  if (reorder?.draggedPath && list) {
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
    const beforePath = getTagEditorReorderInsertionBefore(
      getTagEditorReorderRows(list),
      reorder.draggedPath,
      event.clientY,
    );
    showTagEditorReorderCue(beforePath);
    return true;
  }
  if (!event.target?.closest?.('[data-cover-lookup-drop-zone]')) return false;
  event.preventDefault();
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  return true;
}

async function handleUtilityBootstrapDrop(event) {
  const reorder = state.tagEditor.reorder;
  const list = event.target?.closest?.('#tag-editor-track-list');
  if (reorder?.draggedPath) {
    if (list) {
      event.preventDefault();
      applyTagEditorTrackReorder(reorder.draggedPath, reorder.beforePath);
    }
    clearTagEditorReorderCue();
    return Boolean(list);
  }
  if (!event.target?.closest?.('[data-cover-lookup-drop-zone]')) return false;
  event.preventDefault();
  try {
    await addCoverLookupFiles(event.dataTransfer?.files || []);
  } catch (error) {
    state.coverLookup.modal.manualStatusText = String(error?.message || 'Unable to add image.');
    state.coverLookup.modal.manualStatusTone = 'error';
    renderCoverLookupModal();
  }
  return true;
}

function handleUtilityBootstrapDragEnd() {
  if (!state.tagEditor.reorder) return false;
  clearTagEditorReorderCue();
  return true;
}

function stageCoverLookupFiles(coverLookupFiles) {
  if (!coverLookupFiles) return Promise.resolve();
  return addCoverLookupFiles(coverLookupFiles.files || [])
    .catch((error) => {
      state.coverLookup.modal.manualStatusText = String(error?.message || 'Unable to add image.');
      state.coverLookup.modal.manualStatusTone = 'error';
      renderCoverLookupModal();
    })
    .finally(() => { coverLookupFiles.value = ''; });
}

function bindCoverLookupFileInput(coverLookupFiles) {
  if (!coverLookupFiles || coverLookupFiles.dataset.coverLookupChangeBound === '1') return;
  coverLookupFiles.dataset.coverLookupChangeBound = '1';
  coverLookupFiles.addEventListener('change', (event) => {
    event.stopPropagation();
    void stageCoverLookupFiles(coverLookupFiles);
  });
}

function handleUtilityBootstrapChange(event) {
  const cueInput = event.target.closest('#tag-editor-form [data-cue-field]');
  if (cueInput) {
    updateCueStructureDraft(cueInput.getAttribute('data-cue-field'), cueInput.value, { commit: true });
    return;
  }
  const collectionArtworkInput = event.target.closest('[data-custom-collection-artwork-input]');
  if (collectionArtworkInput) {
    const file = collectionArtworkInput.files?.[0];
    if (file) {
      void saveCustomCollectionArtworkFile(
        collectionArtworkInput.getAttribute('data-custom-collection-artwork-input'),
        file,
      ).catch((error) => showRepairAlert(error.message || 'Unable to save collection artwork.'))
        .finally(() => { collectionArtworkInput.value = ''; });
    }
    return;
  }
  if (typeof handleMusicBrainzArtistProblemEvent === 'function' && handleMusicBrainzArtistProblemEvent(event)) return;
  const coverLookupFiles = event.target.closest('[data-cover-lookup-file-input]');
  if (coverLookupFiles) {
    void stageCoverLookupFiles(coverLookupFiles);
    return;
  }
  if (handleFoobarSourceChange(event)) {
    return;
  }
  if (handleLibrarySettingsChange(event)) {
    return;
  }
  const albumInput = event.target.closest('#tag-editor-form input[data-tag-field="album"]');
  if (albumInput && typeof confirmTagEditorAlbumChange === 'function') {
    void confirmTagEditorAlbumChange(albumInput);
    return;
  }
  const input = event.target.closest('#tag-editor-form select[data-tag-field]');
  if (!input) return;
  const field = input.getAttribute('data-tag-field') || '';
  if (!field) return;
  const selectedPaths = getSelectedTagEditorPaths(state.tagEditor.tracks || []);
  selectedPaths.forEach((path) => {
    state.tagEditor.values[path] = {
      ...(state.tagEditor.values[path] || {}),
      [field]: input.value,
    };
  });
  syncTagEditorPendingChanges();
}

function getCoverLookupSelectionSignature() {
  if (typeof window === 'undefined' || typeof window.getSelection !== 'function') return null;
  const selection = window.getSelection();
  if (!selection) return null;
  return {
    anchorNode: selection.anchorNode || null,
    anchorOffset: Number(selection.anchorOffset || 0),
    focusNode: selection.focusNode || null,
    focusOffset: Number(selection.focusOffset || 0),
    isCollapsed: Boolean(selection.isCollapsed),
    text: String(selection),
  };
}

function coverLookupSelectionChanged(before, after) {
  if (!before || !after) return before !== after;
  return before.anchorNode !== after.anchorNode
    || before.anchorOffset !== after.anchorOffset
    || before.focusNode !== after.focusNode
    || before.focusOffset !== after.focusOffset
    || before.isCollapsed !== after.isCollapsed
    || before.text !== after.text;
}

// MAC-CARET-01 (owner): Chrome on macOS puts the caret at the start (or end) of a value for a click above (or
// below) the text line, and a tag field's edge strip is outside that line though the pointer is already a caret.
// Such a click gets the caret the same column on the line would get.
function placeTagFieldCaretFromEdgeClick(event) {
  const input = event.target;
  if (event.button !== 0 || event.detail > 1 || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return false;
  if (!input?.matches?.('#tag-editor-form input[type="text"]:not([readonly]):not(:disabled)')) return false;
  const box = input.getBoundingClientRect();
  const style = getComputedStyle(input);
  const lineTop = box.top + parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop);
  const lineBottom = box.bottom - parseFloat(style.borderBottomWidth) - parseFloat(style.paddingBottom);
  // clientY is a whole pixel while the browser hit-tests the exact point, so keep one pixel clear of each line edge.
  if (event.clientY >= lineTop + 1 && event.clientY < lineBottom - 1) return false;
  const position = document.caretPositionFromPoint?.(event.clientX, (lineTop + lineBottom) / 2);
  if (position?.offsetNode !== input) return false;
  event.preventDefault();
  input.focus({ preventScroll: true });
  input.setSelectionRange(position.offset, position.offset);
  return true;
}

function handleUtilityBootstrapMouseDown(event) {
  if (placeTagFieldCaretFromEdgeClick(event)) return;
  const suggestion = event.target.closest('[data-problem-suggestion-id]');
  if (suggestion && event.button === 0 && !suggestion.disabled) {
    event.preventDefault();
    const id = suggestion.getAttribute('data-problem-suggestion-id');
    const visible = getDraggableProblemSuggestions();
    const index = visible.findIndex(item => item.id === id);
    if (index < 0) return;
    const selected = !state.utility.proposalSelections?.[id];
    state.utility.proposalDrag = { lastIndex: index, selected };
    state.utility.proposalSuppressClick = true;
    toggleProblemSuggestion(id, { selected });
    suggestion.focus?.();
    syncProblemSuggestionSelection();
    return;
  }
  const coverLookupTaskButton = event.target.closest('[data-open-cover-lookup-task]');
  state.coverLookup.taskOpenSelectionGesture = coverLookupTaskButton && event.button === 0
    ? {
      button: coverLookupTaskButton,
      taskId: String(coverLookupTaskButton.getAttribute('data-open-cover-lookup-task') || ''),
      startX: Number(event.clientX || 0),
      startY: Number(event.clientY || 0),
      selectionSignature: getCoverLookupSelectionSignature(),
    }
    : null;

  const repairChoiceButton = event.target.closest('[data-repair-choice]');
  if (repairChoiceButton && event.button === 0) {
    event.preventDefault();
    const choice = repairChoiceButton.getAttribute('data-repair-choice') || 'repair';
    const rowKeys = getRepairRowKeysFromButton(repairChoiceButton);
    const isNotProblemToggle = repairChoiceButton.classList.contains('utility-problem-not-problem');
    const allAlreadySelected = rowKeys.length && rowKeys.every((key) => state.utility.repairSelections[key] === choice);
    const nextChoice = isNotProblemToggle && allAlreadySelected ? '' : choice;
    if (applyRepairChoice(repairChoiceButton, nextChoice)) {
      state.utility.repairDragActive = true;
      state.utility.repairDragChoice = nextChoice;
      state.utility.repairDragClearOnClick = Boolean(isNotProblemToggle && allAlreadySelected);
      state.utility.repairSuppressClick = true;
      renderUtilityModalContent();
    }
    return;
  }

  const problemExclusionPill = event.target.closest('[data-problem-exclusion-row-key]');
  if (problemExclusionPill && event.button === 0) {
    event.preventDefault();
    const rowKey = problemExclusionPill.getAttribute('data-problem-exclusion-row-key') || '';
    const scope = problemExclusionPill.getAttribute('data-problem-exclusion-scope') || '';
    const reason = problemExclusionPill.getAttribute('data-problem-exclusion-reason') || '';
    const rowIndex = Number(problemExclusionPill.getAttribute('data-problem-exclusion-row-index'));
    const alreadySelected = Boolean(
      rowKey && state.utility.problemExclusionSelections?.[rowKey],
    );
    state.utility.problemExclusionClearOnClick = alreadySelected;
    if (!alreadySelected) {
      selectProblemExclusion(rowKey, { toggle: false });
    }
    state.utility.problemExclusionDrag = scope === 'file' && Number.isInteger(rowIndex)
      ? { reason, startIndex: rowIndex, lastIndex: rowIndex, selected: !alreadySelected }
      : null;
    state.utility.problemExclusionSuppressClick = true;
    if (!alreadySelected) {
      renderUtilityModalContentAndRestoreProblemExclusionFocus(rowKey);
    }
    return;
  }

  const trackButton = event.target.closest('[data-tag-editor-track]');
  if (event.target.closest('[data-tag-editor-reorder-grip]')) return;
  if (!trackButton || event.button !== 0) return;
  event.preventDefault();
  const path = trackButton.getAttribute('data-tag-editor-track') || '';
  const plain = !event.shiftKey && !event.ctrlKey && !event.metaKey;
  // The stored selection is already validated; re-deriving it would walk every track on each press.
  const selectedPaths = Array.isArray(state.tagEditor.selectedPaths) ? state.tagEditor.selectedPaths.slice() : [];
  // Owner 2026-11-16, as in the shared track table: a drag that starts on a selected track deselects
  // the tracks it passes; a click without a drag still selects only that track (resolved on mouseup).
  const removing = plain && selectedPaths.length > 1 && selectedPaths.includes(path);
  state.tagEditor.dragSelecting = plain;
  state.tagEditor.dragAnchorPath = plain ? path : '';
  state.tagEditor.dragBasePaths = removing ? selectedPaths : null;
  state.tagEditor.dragMoved = false;
  state.tagEditor.dragHoverPath = plain ? path : '';
  if (removing) return;
  selectTagEditorTrack(path, event);
  renderTagEditor({ preserveTrackList: true });
  syncTagEditorAutoNumberControls();
}

function handleUtilityBootstrapKeyDown(event) {
  if (
    !event
    || event.defaultPrevented
    || event.altKey
    || event.ctrlKey
    || event.metaKey
  ) {
    return false;
  }
  // The MusicBrainz results popup closes on Escape before the drawer it opened from.
  if (typeof handleMusicBrainzLookupEvent === 'function' && handleMusicBrainzLookupEvent(event)) return true;
  if (typeof handleMusicBrainzWriteCardEvent === 'function' && handleMusicBrainzWriteCardEvent(event)) return true;
  if (typeof handleMusicBrainzMatcherNoticeEvent === 'function' && handleMusicBrainzMatcherNoticeEvent(event)) return true;
  if (typeof handleWrongCoversNotificationEvent === 'function' && handleWrongCoversNotificationEvent(event)) return true;
  if (typeof handleCoverLookupDrawerKeyDown === 'function' && handleCoverLookupDrawerKeyDown(event)) return true;
  const exceptionInput = event.target?.closest?.('#tag-editor-form [data-tag-field="exception_type"]');
  const exceptionOption = event.target?.closest?.('[data-tag-editor-exception-option]');
  if (exceptionInput || exceptionOption) {
    const menu = document.getElementById('tag-editor-exception-menu');
    if (event.key === 'Escape' && menu && !menu.hidden) {
      event.preventDefault();
      closeTagEditorExceptionMenu({ restoreFocus: true });
      return true;
    }
    if (event.key === 'Enter' && exceptionOption) {
      event.preventDefault();
      void selectTagEditorExceptionOption(exceptionOption.getAttribute('data-tag-editor-exception-option'));
      return true;
    }
    if (exceptionInput && ['Enter', ' '].includes(event.key)) {
      event.preventDefault();
      toggleTagEditorExceptionMenu(exceptionInput);
      return true;
    }
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      if (!menu || menu.hidden) openTagEditorExceptionMenu();
      const options = Array.from(menu?.querySelectorAll?.('[data-tag-editor-exception-option]') || []);
      if (!options.length) return true;
      const current = options.indexOf(exceptionOption);
      const next = event.key === 'Home' ? 0
        : event.key === 'End' ? options.length - 1
          : current < 0 ? (event.key === 'ArrowUp' ? options.length - 1 : 0)
            : (current + (event.key === 'ArrowUp' ? -1 : 1) + options.length) % options.length;
      options[next].focus();
      return true;
    }
  }
  const reorderGrip = event.target?.closest?.('[data-tag-editor-reorder-grip]');
  if (reorderGrip && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
    const path = String(reorderGrip.getAttribute('data-tag-editor-reorder-grip') || '');
    const tracks = state.tagEditor.tracks || [];
    const index = tracks.findIndex((track) => String(track?.path || '') === path);
    const destination = event.key === 'ArrowUp' ? index - 1 : index + 1;
    if (index >= 0 && destination >= 0 && destination < tracks.length) {
      event.preventDefault();
      const beforePath = event.key === 'ArrowUp'
        ? String(tracks[destination]?.path || '')
        : String(tracks[destination + 1]?.path || '') || null;
      applyTagEditorTrackReorder(path, beforePath);
      Array.from(document.querySelectorAll?.('[data-tag-editor-reorder-grip]') || [])
        .find((grip) => String(grip.getAttribute('data-tag-editor-reorder-grip') || '') === path)
        ?.focus?.();
    }
    return true;
  }
  if (event.key === 'Escape' && state.tagEditor.reorder) {
    event.preventDefault();
    clearTagEditorReorderCue();
    return true;
  }
  const collapse = event.target?.closest?.('[data-utility-loop-collapse]');
  if (collapse && ['Enter', ' '].includes(event.key)) {
    event.preventDefault();
    event.stopPropagation?.();
    return toggleUtilityLoopGroupCollapse(collapse.getAttribute('data-utility-loop-collapse'));
  }
  const tab = event.target?.closest?.('[data-utility-tab]');
  if (tab && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
    const tabs = getUtilityModalElements().tabs.filter(item => !item.disabled && !item.hidden);
    const current = tabs.indexOf(tab);
    if (current < 0 || !tabs.length) return false;
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
      : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    event.preventDefault();
    tabs[next].focus();
    tabs[next].click();
    tabs[next].scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    return true;
  }
  if (typeof handleEditsQueueFilterKeydown === 'function' && handleEditsQueueFilterKeydown(event)) return true;
  const filterTarget = event.target?.closest?.('#utility-problem-filter-button, #utility-problem-filter-menu');
  const filterInput = event.target?.matches?.('input, textarea, [contenteditable="true"]');
  if (state.utility.activeTab === 'problematic-files' && filterTarget && !filterInput) {
    const els = getUtilityModalElements();
    // On mobile this component is a page, so modal Escape capture does not own it.
    if (event.key === 'Escape' && state.utility.problemDropdownOpen) {
      event.preventDefault();
      event.stopPropagation?.();
      if (event.repeat || event.isComposing) return true;
      state.utility.problemDropdownOpen = false;
      renderProblemFilterControls(els);
      els.problemFilterButton.focus();
      return true;
    }
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key) && !els.problemFilterButton.disabled) {
      event.preventDefault();
      if (!state.utility.problemDropdownOpen) {
        state.utility.problemDropdownOpen = true;
        renderProblemFilterControls(els);
      }
      const options = Array.from(els.problemFilterMenu.querySelectorAll?.('[data-problem-filter-value]') || []);
      focusUtilityFilterOption(options, event);
      return true;
    }
  }
  if (typeof handleSavedLoopEditKeydown === 'function' && handleSavedLoopEditKeydown(event)) {
    return true;
  }
  const coverLookupTaskButton = event.target?.closest?.('[data-open-cover-lookup-task]') || null;
  if (!coverLookupTaskButton) return false;
  const isActivationKey = event.key === 'Enter'
    || event.key === ' '
    || event.key === 'Spacebar'
    || event.code === 'Space';
  if (!isActivationKey) return false;
  event.preventDefault();
  coverLookupTaskButton.click();
  return true;
}

function handleUtilityBootstrapMouseOver(event) {
  if (state.utility.proposalDrag) {
    const suggestion = event.target.closest('[data-problem-suggestion-id]');
    const drag = state.utility.proposalDrag;
    const visible = getDraggableProblemSuggestions();
    const index = visible.findIndex(item => item.id === suggestion?.getAttribute('data-problem-suggestion-id'));
    if (index >= 0 && index !== drag.lastIndex) {
      const from = Math.min(drag.lastIndex, index);
      const to = Math.max(drag.lastIndex, index);
      const selections = { ...(state.utility.proposalSelections || {}) };
      visible.slice(from, to + 1).forEach((item) => {
        if (drag.selected) selections[item.id] = true;
        else delete selections[item.id];
      });
      state.utility.proposalSelections = selections;
      drag.lastIndex = index;
      syncProblemSuggestionSelection();
    }
    return;
  }
  if (state.utility.problemExclusionDrag) {
    const pill = event.target.closest('[data-problem-exclusion-scope="file"]');
    if (!pill) return true;
    const drag = state.utility.problemExclusionDrag;
    const reason = pill.getAttribute('data-problem-exclusion-reason') || '';
    const rowIndex = Number(pill.getAttribute('data-problem-exclusion-row-index'));
    if (Number.isInteger(rowIndex) && rowIndex !== drag.lastIndex) {
      state.utility.problemExclusionClearOnClick = false;
    }
    if (normalizeProblemFilterReason(reason) !== normalizeProblemFilterReason(drag.reason) || !Number.isInteger(rowIndex)) return true;
    if (rowIndex === drag.lastIndex) return true;
    if (extendProblemExclusionRange(reason, drag.startIndex, rowIndex, drag.selected)) {
      drag.lastIndex = rowIndex;
      syncProblemExclusionSelection();
    }
    return true;
  }
  if (state.utility.repairDragActive) {
    const repairChoiceButton = event.target.closest('[data-repair-choice]');
    if (!repairChoiceButton) return true;
    const isNotProblemToggle = repairChoiceButton.classList.contains('utility-problem-not-problem');
    const nextChoice = state.utility.repairDragClearOnClick && isNotProblemToggle
      ? ''
      : state.utility.repairDragChoice;
    if (applyRepairChoice(repairChoiceButton, nextChoice)) {
      renderUtilityModalContent();
    }
    return true;
  }

  if (!state.tagEditor.dragSelecting) return false;
  const trackButton = event.target.closest('[data-tag-editor-track]');
  if (!trackButton) return false;
  const path = trackButton.getAttribute('data-tag-editor-track') || '';
  state.tagEditor.dragMoved ||= path !== state.tagEditor.dragAnchorPath;
  // Moves within the hovered track change nothing; a new track changes only
  // the rows entering or leaving the dragged range.
  if (path === state.tagEditor.dragHoverPath) return true;
  state.tagEditor.dragHoverPath = path;
  const previousPaths = new Set(state.tagEditor.selectedPaths || []);
  const rangePaths = getTagEditorRangePaths(state.tagEditor.dragAnchorPath, path);
  const basePaths = state.tagEditor.dragBasePaths;
  setTagEditorSelectedPaths(
    basePaths ? basePaths.filter((selectedPath) => !rangePaths.includes(selectedPath)) : rangePaths,
    state.tagEditor.dragAnchorPath,
  );
  const selectedPaths = new Set(state.tagEditor.selectedPaths);
  const changedSelectionPaths = [
    ...[...previousPaths].filter(item => !selectedPaths.has(item)),
    ...[...selectedPaths].filter(item => !previousPaths.has(item)),
  ];
  renderTagEditor({ preserveTrackList: true, changedSelectionPaths });
  syncTagEditorAutoNumberControls();
  return true;
}

function handleUtilityBootstrapMouseUp(event) {
  state.utility.proposalDrag = null;
  if (state.utility.proposalSuppressClick) setTimeout(() => { state.utility.proposalSuppressClick = false; }, 0);
  const selectionGesture = state.coverLookup.taskOpenSelectionGesture;
  state.coverLookup.taskOpenSelectionGesture = null;
  state.coverLookup.suppressOpenTaskId = '';
  const dragDistance = selectionGesture
    ? Math.hypot(
      Number(event?.clientX || 0) - Number(selectionGesture.startX || 0),
      Number(event?.clientY || 0) - Number(selectionGesture.startY || 0),
    )
    : 0;
  const mouseUpTaskButton = event?.target?.closest?.('[data-open-cover-lookup-task]') || null;
  const selection = selectionGesture
    && selectionGesture.button === mouseUpTaskButton
    && typeof window !== 'undefined'
    && typeof window.getSelection === 'function'
    ? window.getSelection()
    : null;
  const selectionTouchesTask = selection
    && !selection.isCollapsed
    && String(selection).trim()
    && typeof selectionGesture.button?.contains === 'function'
    && (
      selectionGesture.button.contains(selection.anchorNode)
      || selectionGesture.button.contains(selection.focusNode)
    );
  const selectionChanged = selectionTouchesTask && coverLookupSelectionChanged(
    selectionGesture?.selectionSignature || null,
    getCoverLookupSelectionSignature(),
  );
  if ((selectionChanged || dragDistance >= 4) && selectionGesture?.taskId) {
    const suppressTaskId = String(selectionGesture.taskId);
    state.coverLookup.suppressOpenTaskId = suppressTaskId;
    scheduleBrowserTimeout(() => {
      if (String(state.coverLookup.suppressOpenTaskId || '') === suppressTaskId) {
        state.coverLookup.suppressOpenTaskId = '';
      }
    }, 0);
  }

  state.utility.repairDragActive = false;
  state.utility.repairDragChoice = 'ignore';
  state.utility.repairDragClearOnClick = false;
  if (state.utility.repairSuppressClick) {
    scheduleBrowserTimeout(() => {
      state.utility.repairSuppressClick = false;
    }, 0);
  }
  state.utility.problemExclusionDrag = null;
  if (state.utility.problemExclusionSuppressClick) {
    scheduleBrowserTimeout(() => {
      state.utility.problemExclusionSuppressClick = false;
      state.utility.problemExclusionClearOnClick = false;
    }, 0);
  }
  const pressedSelectedPath = state.tagEditor.dragBasePaths && !state.tagEditor.dragMoved
    ? state.tagEditor.dragAnchorPath
    : '';
  state.tagEditor.dragSelecting = false;
  state.tagEditor.dragAnchorPath = '';
  state.tagEditor.dragHoverPath = '';
  state.tagEditor.dragBasePaths = null;
  state.tagEditor.dragMoved = false;
  if (pressedSelectedPath) {
    selectTagEditorTrack(pressedSelectedPath);
    renderTagEditor({ preserveTrackList: true });
    syncTagEditorAutoNumberControls();
  }
}

function toggleUtilityLoopGroupCollapse(groupKey) {
  const normalizedGroupKey = String(groupKey || '');
  if (!normalizedGroupKey) return false;
  state.utility.collapsedLoopGroups ||= {};
  state.utility.collapsedLoopGroups[normalizedGroupKey] = !Boolean(state.utility.collapsedLoopGroups[normalizedGroupKey]);
  if (typeof renderUtilityLoopList === 'function') {
    const els = getUtilityModalElements();
    const scroll = els.list?.scrollTop;
    const focusedToggle = document.activeElement?.closest?.('[data-utility-loop-collapse]');
    const restoreFocus = focusedToggle?.getAttribute('data-utility-loop-collapse') === normalizedGroupKey;
    renderUtilityLoopList(els, getFilteredUtilityLoops());
    if (restoreFocus) {
      const replacement = Array.from(els.list?.querySelectorAll?.('[data-utility-loop-collapse]') || [])
        .find(toggle => toggle.getAttribute('data-utility-loop-collapse') === normalizedGroupKey);
      replacement?.focus({ preventScroll: true });
    }
    if (els.list && Number.isFinite(scroll)) els.list.scrollTop = scroll;
  } else renderUtilityModalContent();
  return true;
}
