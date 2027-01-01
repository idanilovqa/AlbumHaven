const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'bootstrap-utility-event-handlers.js',
);
const utilityListBuildersPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-list-builders.js',
);
const utilityLoadersPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

test('opening the notification drawer retains accepted tasks during persistence lag', () => {
  assert.match(helperSource, /toggleCoverLookupDrawer\(\{ fromKeyboard: event\.detail === 0 \}\);/);
  assert.match(
    fs.readFileSync(path.join(path.dirname(helperPath), 'cover-lookup-modal-and-drawer.js'), 'utf8'),
    /function toggleCoverLookupDrawer[\s\S]*?state\.coverLookup\.drawerOpen = true;[\s\S]*?loadCoverLookupTasks\(\{ toast: false, mergeFirstPage: true \}\);/,
  );
});

test('cancel refresh retains the task until its terminal state is persisted', () => {
  assert.match(
    helperSource,
    /\.finally\(\(\) => loadCoverLookupTasks\(\{ toast: false, mergeFirstPage: true \}\)\);/,
  );
});

test('a cancel that reached a finished search shows how it ended and says it had already finished', () => {
  assert.match(
    helperSource,
    /answer\?\.code !== 'cover_lookup_task_finished'[\s\S]*?\{ \.\.\.task, \.\.\.answer\.task \}[\s\S]*?renderCoverLookupDrawer\(\);\s*showToast\('This search had already finished\.', 'info', 2800\);/,
  );
});

test('dismissing an interrupted cover lookup notice clears and rerenders it', () => {
  assert.match(
    helperSource,
    /data-dismiss-cover-lookup-notice[\s\S]*?dismissCoverLookupInterruptionNotice\(\);[\s\S]*?renderCoverLookupModal\(\);/,
  );
});

test('split release choices are no longer rendered inside Cover Lookup', () => {
  assert.doesNotMatch(helperSource, /data-cover-lookup-current-release|chooseCoverLookupCurrentRelease/);
});

test('Cover Lookup album link uses the shared album-details navigation action', () => {
  assert.match(
    helperSource,
    /closest\('\[data-open-cover-lookup-album-details="1"\]'\)[\s\S]*?openCoverLookupAlbumDetails\(\)/,
  );
});
test('Cover Lookup lightbox passes the already-loaded preview fallback', () => {
  assert.match(
    helperSource,
    /openImageLightbox\([\s\S]*?getAttribute\('data-cover-src'\)[\s\S]*?previewSrc:\s*coverLookupLightboxButton\.getAttribute\('data-cover-preview-src'\)/,
  );
});

const utilityListBuildersSource = fs.readFileSync(utilityListBuildersPath, 'utf8');
const utilityLoadersSource = fs.readFileSync(utilityLoadersPath, 'utf8');
const utilityRenderersSource = fs.readFileSync(path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-renderers-and-actions.js',
), 'utf8');
const confirmModalsTemplate = fs.readFileSync(path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'templates',
  'partials',
  'confirm-modals.html',
), 'utf8');

test('all Appearance pages share one draft without a leave confirmation', () => {
  assert.match(
    helperSource,
    /const sharedAppearanceKeys = \['backgrounds', 'seekbar', 'selection-accent', 'alerts', 'album-page'\]/,
  );
  assert.match(
    helperSource,
    /sharedAppearanceKeys\.includes\(state\.utility\.appearanceKey\)\s*&&\s*sharedAppearanceKeys\.includes\(nextAppearanceKey\)/,
  );
});

function createElement(attributes = {}) {
  return {
    checked: Boolean(attributes.checked),
    classList: {
      contains() {
        return false;
      },
    },
    getAttribute(name) {
      return attributes[name] || '';
    },
  };
}

function createEvent(selectorMap = {}, eventProperties = {}) {
  let prevented = false;
  return {
    event: {
      ...eventProperties,
      preventDefault() {
        prevented = true;
      },
      target: {
        closest(selector) {
          return selectorMap[selector] || null;
        },
      },
    },
    wasPrevented() {
      return prevented;
    },
  };
}

function createContext(stateOverrides = {}) {
  const calls = {
    pendingSyncs: 0,
    renders: 0,
    serverQueries: 0,
    filterRenders: 0,
    keptMissingAlbums: [],
    rescannedMissingAlbums: [],
    missingAlbumRemovalConfirms: [],
    exceptionMenuToggles: [],
  };
  const filterMenu = {
    hidden: false,
    set innerHTML(value) { this.markup = value; calls.filterRenders += 1; },
  };
  const utilityElements = {
    problemFilterMenu: filterMenu,
    problemFilterChips: { innerHTML: '' },
    problemFilterButton: {
      classList: { toggle() {} },
      setAttribute() {},
      focus() { this.focused = true; },
    },
  };
  const context = {
    getUtilityModalElements() { return utilityElements; },
    document: {
      getElementById(id) {
        return id === 'tag-editor-exception-menu' ? { hidden: true } : null;
      },
      querySelectorAll() {
        return [];
      },
    },
    state: {
      utility: {
        activeTab: 'problematic-files',
        loaded: true,
        problemDropdownOpen: true,
        problematicFiles: [],
        selectedProblemFilters: [],
        selectedProblematicKey: '',
        showRepairedDisplay: false,
        repairSelections: {},
        separateReleaseSelections: {},
        ...stateOverrides,
      },
      coverLookup: {
        drawerOpen: false,
      },
      tagEditor: {
        dragSelecting: false,
        dragAnchorPath: '',
      },
      player: {
        appearance: {},
      },
    },
    clearBrowserTimeout() {},
    closeRepairConfirmModal() {},
    closeTagEditorExceptionMenu() {},
    closeUtilityModal() {},
    closeUtilityLoopSettingMenu() {},
    openMobileUtilityDetail() {},
    buildCompactDataTable() {
      return '';
    },
    createTrackModalApplyFieldSelection() {
      return [];
    },
    escapeHtml(value) {
      return String(value ?? '');
    },
    fetchCoverForProblematicAlbum() {},
    getRepairRowKeysFromButton() {
      return [];
    },
    getSelectedProblematicAlbum() {
      return null;
    },
    getTagEditorRangePaths() {
      return [];
    },
    handleLibrarySettingsClick() {
      return false;
    },
    handleLibrarySettingsInput() {
      return false;
    },
    handleLibrarySettingsIntegrationSelection() {
      return false;
    },
    handleLocalPlaylistImportFileSelection() {},
    hideRepairAlert() {},
    exportBrowserLogHistory() {},
    loadProblematicFiles() {},
    loadUtilityIntegrations() {},
    loadUtilityLogHistory() {},
    loadUtilityLoops() {},
    loadUtilityRules() {},
    normalizePlayerAppearance(value) {
      return value;
    },
    openAlbumInExplorer() {},
    openAlbumOnDiscogs() {},
    keepMissingAlbum(album) {
      calls.keptMissingAlbums.push(album);
      return Promise.resolve(true);
    },
    rescanMissingAlbum(album, button) {
      calls.rescannedMissingAlbums.push({ album, button });
      return Promise.resolve(true);
    },
    confirmMissingAlbumRemoval(album, runtimeOptions) {
      calls.missingAlbumRemovalConfirms.push({ album, runtimeOptions });
      return Promise.resolve(true);
    },
    openRepairConfirmModal() {},
    openTagEditor() {},
    openTagEditorExceptionMenu() {},
    openUtilityLogHistoryTab() {},
    openUtilityModal() {},
    persistPlayerAppearance() {},
    renderCoverLookupDrawer() {},
    renderTagEditor() {},
    renderUtilityModalContent() {
      calls.renders += 1;
    },
    scheduleProblematicServerSearch() {
      calls.serverQueries += 1;
    },
    runLocalPlaylistImportAnalysis() {},
    saveLastfmIntegration() {},
    saveLastfmTimeZone() {},
    scheduleBrowserTimeout(callback) {
      if (typeof callback === 'function') callback();
      return 1;
    },
    scheduleBrowserAnimationFrame(callback) {
      if (typeof callback === 'function') callback();
      return 1;
    },
    selectTagEditorExceptionOption() {},
    selectTagEditorTrack() {},
    setTagEditorSelectedPaths() {},
    showToast() {},
    stopCoverLookupPollingIfIdle() {},
    syncTagEditorPendingChanges() {
      calls.pendingSyncs += 1;
    },
    updateWaveformAppearance() {},
    toggleTagEditorExceptionMenu(input) {
      calls.exceptionMenuToggles.push(input);
      return true;
    },
  };

  vm.createContext(context);
  context.window = context;
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/button-component.js'), 'utf8'), context);
  vm.runInContext(utilityListBuildersSource, context, {
    filename: utilityListBuildersPath,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, calls };
}

for (const key of ['Enter', ' ']) {
  test(`exception dropdown ${JSON.stringify(key)} activation uses the shared toggle`, () => {
    const { context, calls } = createContext();
    const input = createElement({ 'aria-expanded': 'false' });
    const { event, wasPrevented } = createEvent({
      '#tag-editor-form [data-tag-field="exception_type"]': input,
    }, { key });

    const handled = context.handleUtilityBootstrapKeyDown(event);

    assert.equal(handled, true);
    assert.equal(wasPrevented(), true);
    assert.deepEqual(calls.exceptionMenuToggles, [input]);
  });
}

test('clicking the exception dropdown uses the shared toggle', async () => {
  const { context, calls } = createContext();
  const input = createElement({ 'aria-expanded': 'true' });
  const { event } = createEvent({
    '#tag-editor-form [data-tag-field="exception_type"]': input,
  });

  await context.handleUtilityBootstrapClick(event);

  assert.deepEqual(calls.exceptionMenuToggles, [input]);
});

test('clicking the filter search input dismisses only the dropdown without consuming input focus', async () => {
  const selected = ['Missing cover art'];
  const { context, calls } = createContext({ selectedProblemFilters: selected });
  const { event, wasPrevented } = createEvent({
    // The input shares this wrapper; the old boundary must reproduce the bug.
    '.utility-problem-filter, .utility-problem-filter-chips': createElement(),
  });
  context.document.activeElement = event.target;
  event.target.focus = () => assert.fail('Dismissal must not redirect focus');
  await context.handleUtilityBootstrapClick(event);
  assert.equal(context.state.utility.problemDropdownOpen, false);
  assert.equal(context.getUtilityModalElements().problemFilterMenu.hidden, true);
  assert.equal(calls.filterRenders, 1);
  assert.equal(calls.renders, 0);
  assert.equal(wasPrevented(), false);
  assert.equal(context.document.activeElement, event.target);
  assert.equal(context.state.utility.selectedProblemFilters, selected);
});

test('Cover Lookup opens from the current album without waiting for hydration', async () => {
  const { context } = createContext();
  const compactAlbum = {
    key: 'revelations-of-divine-love',
    preview_only: true,
  };
  const button = createElement({ 'data-open-track-modal-cover-lookup': '1' });
  const click = createEvent({ '[data-open-track-modal-cover-lookup="1"]': button });
  let openedAlbum = null;
  context.resolveTrackModalActionAlbum = (candidate) => {
    assert.equal(candidate, button);
    return compactAlbum;
  };
  context.resolveHydratedTrackModalActionAlbum = async () => {
    assert.fail('the modal shell must not wait for Album Details hydration');
  };
  context.showCoverLookupTaskOpening = () => () => {};
  context.openCoverLookupModal = (album) => {
    openedAlbum = album;
  };

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.strictEqual(openedAlbum, compactAlbum);
});

test('the action of a wrong cover\u2019s detail opens Cover Look Up for the selected album', async () => {
  const { context } = createContext();
  const selected = { key: 'musicbrainz-album:lanterns' };
  const opened = [];
  context.getSelectedProblematicAlbum = () => selected;
  context.openProblematicCoverLookup = async (album) => { opened.push(album); };
  const click = createEvent({ '[data-open-problematic-cover-lookup="1"]': createElement({ 'data-open-problematic-cover-lookup': '1' }) });

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.deepEqual(opened, [selected]);
});

test('Fast Cover Search hydrates its album and passes its clicked control to immediate busy feedback', async () => {
  const { context } = createContext();
  const album = {
    key: 'sola-scriptura',
    tracks: [{ path: 'C:\\Music\\Sola Scriptura\\01 Track.flac' }],
  };
  const button = createElement({ 'data-track-modal-fast-cover-fetch': '1' });
  const click = createEvent({ '[data-track-modal-fast-cover-fetch="1"], [data-open-track-modal-fetch-cover="1"]': button });
  let startCall = null;
  context.resolveTrackModalActionAlbum = () => {
    assert.fail('Fast Cover Search must not use the compact synchronous resolver');
  };
  context.resolveHydratedTrackModalActionAlbum = async (candidate) => {
    assert.equal(candidate, button);
    return album;
  };
  context.startCoverLookupForAlbum = (candidate, options) => {
    startCall = { candidate, options };
  };

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.equal(startCall.candidate, album);
  assert.equal(startCall.options.backgroundOnly, true);
  assert.equal(startCall.options.triggerButton, button);
});

for (const ancestor of ['.utility-problem-filter-menu', '.utility-problem-filter-button']) {
  test(`clicking within ${ancestor} preserves its normal dropdown behavior`, async () => {
    const { context, calls } = createContext();
    const element = createElement();
    const { event } = createEvent();
    event.target.closest = selector => {
      if (selector.split(', ').includes(ancestor)) return element;
      if (ancestor === '.utility-problem-filter-button' && selector === '[data-toggle-problem-filter="1"]') return element;
      return null;
    };
    await context.handleUtilityBootstrapClick(event);
    const trigger = ancestor === '.utility-problem-filter-button';
    assert.equal(context.state.utility.problemDropdownOpen, !trigger);
    assert.equal(calls.filterRenders, 0);
    assert.equal(calls.renders, trigger ? 1 : 0);
  });
}

test('editing a tag field refreshes the canonical pending-change presentation', () => {
  const path = 'C:\\Music\\Artist\\Album\\01 Track.flac';
  const input = createElement({ 'data-tag-field': 'title' });
  input.value = 'Proposed title';
  const { context, calls } = createContext();
  context.state.tagEditor = {
    tracks: [{ path }],
    values: { [path]: { title: 'Original title' } },
  };
  context.getSelectedTagEditorPaths = () => [path];
  const { event } = createEvent({
    '#tag-editor-form [data-tag-field]': input,
  });

  context.handleUtilityBootstrapInput(event);

  assert.equal(context.state.tagEditor.values[path].title, 'Proposed title');
  assert.equal(calls.pendingSyncs, 1);
});

test('Problematic Files tab activation owns one settled render', () => {
  assert.match(
    helperSource,
    /await loadProblematicFiles\(!state\.utility\.loaded, \{[\s\S]{0,120}render: false,[\s\S]{0,120}renderInitialPage: true,[\s\S]{0,500}renderUtilityModalContent\(\);/,
  );
});

test('switching Settings tabs paints selected navigation before loading panel content', async () => {
  const frames = [];
  const events = [];
  const { context } = createContext({ activeTab: 'problematic-files', rulesLoaded: false });
  context.scheduleBrowserAnimationFrame = callback => {
    frames.push(callback);
    return frames.length;
  };
  context.setUtilityActiveTab = nextTab => {
    context.state.utility.activeTab = nextTab;
    events.push(`select:${nextTab}`);
    return nextTab;
  };
  context.renderUtilityModalContent = options => {
    events.push(options?.shellOnly ? 'shell' : 'render');
  };
  context.loadUtilityRules = () => events.push('load');
  const click = createEvent({
    '[data-utility-tab]': createElement({ 'data-utility-tab': 'rules' }),
  });

  const completion = context.handleUtilityBootstrapClick(click.event);

  assert.deepEqual(events, ['select:rules', 'shell']);
  assert.equal(frames.length, 1);
  frames.shift()();
  await Promise.resolve();
  assert.deepEqual(events, ['select:rules', 'shell']);
  assert.equal(frames.length, 1);
  frames.shift()();
  await completion;
  assert.deepEqual(events, ['select:rules', 'shell', 'load', 'render']);
});

test('opening the Edits Queue lets one render show it, not the loader and the tab one after the other', async () => {
  const events = [];
  const { context } = createContext({ activeTab: 'problematic-files' });
  context.scheduleBrowserAnimationFrame = callback => { callback(); return 1; };
  context.setUtilityActiveTab = nextTab => { context.state.utility.activeTab = nextTab; return nextTab; };
  context.renderUtilityModalContent = options => events.push(options?.shellOnly ? 'shell' : 'render');
  context.loadUtilityEditsQueue = (force, options) => events.push(['load', force, options?.render]);
  await context.handleUtilityBootstrapClick(createEvent({
    '[data-utility-tab]': createElement({ 'data-utility-tab': 'edits-queue' }),
  }).event);
  assert.deepEqual(events, ['shell', ['load', true, false], 'render']);
});

test('switching from Rules clears its tree before Problematic Files data arrives', () => {
  const list = { dataset: { utilityNavigationOwner: 'rules' }, innerHTML: 'Rules tree', scrollTop: 120 };
  const detail = { innerHTML: 'Rule detail', classList: { remove() {} }, setAttribute() {} };
  const count = { textContent: '7' };
  const sidebarLabel = { textContent: 'Rules' };
  const tab = { textContent: 'Problematic Files', getAttribute: () => 'problematic-files',
    classList: { toggle() {} }, setAttribute() {} };
  const context = vm.createContext({
    state: { utility: { activeTab: 'problematic-files' } },
    getUtilityModalElements: () => ({ list, detail, count, sidebarLabel, tabs: [tab] }),
  });
  vm.runInContext(utilityRenderersSource, context);
  context.syncUtilityTabAlignment = () => {};
  context.renderUtilityModalContent({ shellOnly: true });
  assert.doesNotMatch(list.innerHTML, /Rules tree/);
  assert.match(list.innerHTML, /Loading/);
  assert.match(detail.innerHTML, /Loading/);
  assert.equal(sidebarLabel.textContent, 'Problematic Files');
  assert.equal(count.textContent, '');
  assert.equal(list.scrollTop, 0);
});

test('Settings shell-only render stops before active panel rendering', () => {
  const shellReturn = utilityRenderersSource.indexOf('if (options.shellOnly === true) {');
  const problematicRender = utilityRenderersSource.indexOf('renderProblematicFiles(options);');
  assert.ok(shellReturn >= 0);
  assert.ok(shellReturn < problematicRender);
});

test('switching away from Loops clears session-only Space ownership', () => {
  assert.match(
    helperSource,
    /nextUtilityTab[\s\S]{0,200}setUtilityActiveTab\(nextUtilityTab\)/,
    'the utility tab click path must use the shared transition policy',
  );
});

test('failure alert Log History link passes its exact entry to the authoritative open owner', async () => {
  const link = createElement({
    'data-log-history-entry-id': 'tag-edit-failure-42',
  });
  const click = createEvent({
    '[data-open-log-history-alert="1"]': link,
  });
  const { context } = createContext({
    selectedLogHistoryId: 'older-entry',
  });
  const transitions = [];
  let opened = false;
  context.closeTagEditor = () => { transitions.push('close-editor'); };
  context.hideRepairAlert = () => { transitions.push('hide-alert'); };
  context.openUtilityLogHistoryTab = entryId => {
    transitions.push('open-history');
    opened = entryId;
  };

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.deepEqual(transitions, ['close-editor', 'hide-alert', 'open-history']);
  assert.equal(opened, 'tag-edit-failure-42');
  assert.equal(context.state.utility.selectedLogHistoryId, 'older-entry', 'the controller accepts selection after its scoped request');
});

test('applying a problem filter preserves the selected album in the live bootstrap handler when it still matches', () => {
  const { context, calls } = createContext({
    problematicFiles: [
      { key: 'album-1', problem_reasons: ['Poor art quality', 'Missing year'] },
      { key: 'album-2', problem_reasons: ['Missing cover art'] },
    ],
    selectedProblematicKey: 'album-1',
    problemDropdownOpen: true,
  });
  let replacementFocused = false;
  context.getUtilityModalElements().problemFilterMenu.querySelectorAll = () => [{
    getAttribute(name) { return name === 'data-problem-filter-value' ? 'Poor art quality' : ''; },
    focus() { replacementFocused = true; },
  }];
  const filterContainer = createElement();
  const { event, wasPrevented } = createEvent({
    '.utility-problem-filter-button, .utility-problem-filter-menu': filterContainer,
    '[data-problem-filter-value]': createElement({
      'data-problem-filter-value': 'Poor art quality',
    }),
  }, { detail: 0 });

  context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), ['Poor art quality']);
  assert.equal(context.state.utility.deferProblematicAutoSelection, true);
  assert.equal(context.state.utility.selectedProblematicKey, 'album-1');
  assert.equal(context.state.utility.problemDropdownOpen, true);
  assert.equal(context.state.utility.showRepairedDisplay, true);
  assert.equal(calls.renders, 1);
  assert.equal(calls.serverQueries, 1, 'the filter asks the server for its matches');
  assert.equal(Boolean(context.getUtilityModalElements().problemFilterButton.focused), false);
  assert.equal(replacementFocused, true);
});

test('removing a problem filter preserves the selected album in the live bootstrap handler when it still matches', () => {
  const { context, calls } = createContext({
    problematicFiles: [
      { key: 'album-1', problem_reasons: ['Poor art quality', 'Missing year'] },
      { key: 'album-2', problem_reasons: ['Missing year'] },
    ],
    selectedProblematicKey: 'album-1',
    selectedProblemFilters: ['Poor art quality', 'Missing year'],
    problemDropdownOpen: true,
  });
  const { event, wasPrevented } = createEvent({
    '[data-remove-problem-filter]': createElement({ 'data-remove-problem-filter': 'Poor art quality' }),
  });

  context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), ['Missing year']);
  assert.equal(context.state.utility.deferProblematicAutoSelection, true);
  assert.equal(context.state.utility.selectedProblematicKey, 'album-1');
  assert.equal(context.state.utility.problemDropdownOpen, false);
  assert.equal(calls.renders, 1);
});

test('applying a problem filter clears the selected album in the live bootstrap handler when it no longer matches', () => {
  const { context } = createContext({
    problematicFiles: [
      { key: 'album-1', problem_reasons: ['Missing cover art'] },
      { key: 'album-2', problem_reasons: ['Poor art quality'] },
    ],
    selectedProblematicKey: 'album-1',
    problemDropdownOpen: true,
  });
  const filterContainer = createElement();
  const { event } = createEvent({
    '.utility-problem-filter-button, .utility-problem-filter-menu': filterContainer,
    '[data-problem-filter-value]': createElement({
      'data-problem-filter-value': 'Poor art quality',
    }),
  });

  context.handleUtilityBootstrapClick(event);

  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), ['Poor art quality']);
  assert.equal(context.state.utility.deferProblematicAutoSelection, true);
  assert.equal(context.state.utility.selectedProblematicKey, '');
  assert.equal(context.state.utility.problemDropdownOpen, true);
});

test('applying a problem filter on a paged list responds at once and asks the server for its matches', async () => {
  const { context, calls } = createContext({
    problematicFiles: [{ key: 'partial', problem_reasons: ['Missing cover art'] }],
    problematicFilesComplete: false,
  });
  const filterContainer = createElement();
  const { event } = createEvent({
    '.utility-problem-filter-button, .utility-problem-filter-menu': filterContainer,
    '[data-problem-filter-value]': createElement({
      'data-problem-filter-value': 'Poor art quality',
    }),
  });

  await context.handleUtilityBootstrapClick(event);

  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), ['Poor art quality']);
  assert.equal(calls.renders, 1);
  assert.equal(calls.serverQueries, 1);
});

for (const initiallySelected of [false, true]) {
  test(`Suggested Edit drag ${initiallySelected ? 'deselects' : 'selects'} from the origin without reprocessing a crossed label`, () => {
    const { context } = createContext({
      proposalSelections: initiallySelected ? { a: true, b: true, c: true } : {},
    });
    const suggestions = ['a', 'b', 'c'].map((id) => ({ id }));
    const buttons = Object.fromEntries(suggestions.map(({ id }) => [id, createElement({
      'data-problem-suggestion-id': id,
    })]));
    let syncs = 0;
    context.getDraggableProblemSuggestions = () => suggestions;
    context.toggleProblemSuggestion = (id, { selected }) => {
      const selections = { ...(context.state.utility.proposalSelections || {}) };
      if (selected) selections[id] = true;
      else delete selections[id];
      context.state.utility.proposalSelections = selections;
      return true;
    };
    context.syncProblemSuggestionSelection = () => { syncs += 1; };
    const suggestionEvent = (id) => createEvent({
      '[data-problem-suggestion-id]': buttons[id],
    }, { button: 0 }).event;

    context.handleUtilityBootstrapMouseDown(suggestionEvent('a'));
    assert.equal(Boolean(context.state.utility.proposalSelections.a), !initiallySelected);
    assert.equal(context.state.utility.proposalDrag.lastIndex, 0);

    context.handleUtilityBootstrapMouseOver(suggestionEvent('c'));
    assert.deepEqual(
      Object.keys(context.state.utility.proposalSelections).sort(),
      initiallySelected ? [] : ['a', 'b', 'c'],
    );
    assert.equal(context.state.utility.proposalDrag.lastIndex, 2);
    const syncsAfterCrossing = syncs;

    context.handleUtilityBootstrapMouseOver(suggestionEvent('c'));
    assert.equal(syncs, syncsAfterCrossing, 'remaining over the same label must do no work');
  });
}

test('clicking the Problematic Files album name opens its Album Details above Settings', () => {
  const album = { key: 'album-1', name: 'Ремиксы', tracks: [] };
  const { context } = createContext({ problematicFiles: [album], selectedProblematicKey: 'album-1' });
  const opened = [];
  context.getSelectedProblematicAlbum = () => album;
  context.openTrackModal = (...args) => opened.push(args);
  const { event, wasPrevented } = createEvent({
    '[data-open-problematic-album-details="1"]': createElement(),
  });

  context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(opened.length, 1);
  assert.equal(opened[0][0], album);
  assert.deepEqual(JSON.parse(JSON.stringify(opened[0][1])), { foreground: true });
});

test('clicking a problematic album row clears deferred auto-selection in the live bootstrap handler', async () => {
  const { context } = createContext({
    deferProblematicAutoSelection: true,
    focusedTrackPath: 'C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem.flac',
  });
  const { event } = createEvent({
    '[data-problematic-album-key]': createElement({
      'data-problematic-album-key': 'album-7',
    }),
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(context.state.utility.selectedProblematicKey, 'album-7');
  assert.equal(context.state.utility.deferProblematicAutoSelection, false);
  assert.equal(context.state.utility.focusedTrackPath, '');
});

test('Problematic Files uses the shared missing-album removal confirmation', () => {
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
  };
  const { context, calls } = createContext({
    problematicFiles: [album],
    selectedProblematicKey: album.key,
  });
  context.getSelectedProblematicAlbum = () => album;
  const removalButton = createElement({ 'data-remove-missing-album': '1' });
  const { event, wasPrevented } = createEvent({
    '#utility-modal [data-remove-missing-album="1"]': removalButton,
  });

  context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(calls.missingAlbumRemovalConfirms, [{
    album,
    runtimeOptions: { source: 'problematic-files' },
  }]);
});

test('Problematic Files uses the selected missing album for shared recovery actions', async () => {
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    inventory_status: 'missing',
  };
  const { context, calls } = createContext({
    problematicFiles: [album],
    selectedProblematicKey: album.key,
  });
  context.getSelectedProblematicAlbum = () => album;
  const reloads = [];
  context.loadProblematicFiles = (force) => { reloads.push(force); };
  const keepClick = createEvent({
    '#utility-modal [data-keep-missing-album="1"]': createElement({ 'data-keep-missing-album': '1' }),
  });
  await context.handleUtilityBootstrapClick(keepClick.event);
  assert.equal(keepClick.wasPrevented(), true);
  assert.deepEqual(calls.keptMissingAlbums, [album]);
  await Promise.resolve();
  assert.deepEqual(reloads, [true], 'the kept album leaves the list');

  context.keepMissingAlbum = () => Promise.resolve(false);
  await context.handleUtilityBootstrapClick(keepClick.event);
  await Promise.resolve();
  assert.deepEqual(reloads, [true], 'a refused Keep changes nothing');
});

test('Problematic Files handler leaves Album Details missing-album actions to the gallery handler', async () => {
  const { context, calls } = createContext();
  const { event, wasPrevented } = createEvent({
    '[data-remove-missing-album="1"]': createElement({ 'data-remove-missing-album': '1' }),
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), false);
  assert.deepEqual(calls.missingAlbumRemovalConfirms, []);
});

test('Rules revert preserves the complete current exclusion item for confirmation', async () => {
  const rowKey = 'album::neal-morse-question-2005::undecoded-characters';
  const ruleItem = {
    row_key: rowKey,
    scope: 'album',
    artist: 'Neal Morse',
    album: '?',
    year: '2005',
    problem_reason: 'Undecoded characters',
  };
  const { context } = createContext({
    rules: [{
      key: 'problem-ignores',
      count: 1,
      items: [ruleItem],
      album_items: [ruleItem],
      file_items: [],
    }],
  });
  const queued = [];
  context.queueProblemExclusionRevert = (item) => {
    queued.push(item);
    return Promise.resolve();
  };
  const revertButton = createElement({ 'data-revert-problem-ignore': rowKey });
  const click = createEvent({ '[data-revert-problem-ignore]': revertButton });

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.deepEqual(queued, []);
  assert.equal(context.state.utility.pendingRuleRevert.item, ruleItem);
});

test('pointer activation opens exclusion confirmation from the semantic click only', async () => {
  const exclusionButton = createElement({ 'data-open-exclusion-confirm': '1' });
  const selectors = { '[data-open-exclusion-confirm="1"]': exclusionButton };
  const { context } = createContext({
    selectedProblematicKey: 'album-7',
    repairSelections: { 'opaque-row-key': 'ignore' },
  });
  context.getSelectedProblematicAlbum = () => ({ key: 'album-7' });
  context.getIgnoredRepairRowKeys = () => ['opaque-row-key'];
  let opens = 0;
  context.openRepairConfirmModal = () => { opens += 1; };

  context.handleUtilityBootstrapMouseDown(
    createEvent(selectors, { button: 0, detail: 1 }).event,
  );
  assert.equal(opens, 0, 'pointerdown must not own native button activation');

  const click = createEvent(selectors, { button: 0, detail: 1 });
  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.equal(opens, 1);
  assert.equal(context.state.utility.pendingRepairKey, 'album-7');
  assert.equal(context.state.utility.pendingRepairAction, 'detected');
});

test('keyboard activation opens the same exclusion confirmation through native click semantics', async () => {
  const exclusionButton = createElement({ 'data-open-exclusion-confirm': '1' });
  const { context } = createContext({
    selectedProblematicKey: 'album-7',
    repairSelections: { 'opaque-row-key': 'ignore' },
  });
  context.getSelectedProblematicAlbum = () => ({ key: 'album-7' });
  context.getIgnoredRepairRowKeys = () => ['opaque-row-key'];
  let opens = 0;
  context.openRepairConfirmModal = () => { opens += 1; };
  const click = createEvent(
    { '[data-open-exclusion-confirm="1"]': exclusionButton },
    { detail: 0 },
  );

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.equal(opens, 1);
  assert.equal(context.state.utility.pendingRepairKey, 'album-7');
  assert.equal(context.state.utility.pendingRepairAction, 'detected');
});

test('separate releases has an independent enabled action without a problem exclusion selection', () => {
  const { context } = createContext({
    problemExclusionSelections: {},
    separateReleaseSelections: { 'artist::album': true },
  });

  const html = context.buildDetectedProblemsHtml({
    album_problem_rows: [],
    track_problem_rows: [],
    separate_release_candidate: {
      key: 'artist::album',
      years: [1988, 1992],
    },
    allowed_actions: { 'library.rules.manage': true },
  });

  assert.match(html, /data-open-separate-release-confirm="1"/);
  assert.match(html, />Apply separate releases<\/span>/);
  assert.doesNotMatch(
    html.match(/<button[^>]*data-open-separate-release-confirm="1"[^>]*>/)?.[0] || '',
    /\bdisabled\b/,
  );
});

test('separate releases action opens its own confirmation even with a problem exclusion selected', async () => {
  const separateButton = createElement({ 'data-open-separate-release-confirm': '1' });
  const { context } = createContext({
    selectedProblematicKey: 'album-7',
    problemExclusionSelections: { 'opaque-row-key': true },
    separateReleaseSelections: { 'artist::album': true },
  });
  context.getSelectedProblematicAlbum = () => ({ key: 'album-7' });
  context.getSelectedSeparateReleaseKeys = () => ['artist::album'];
  let opens = 0;
  context.openRepairConfirmModal = () => { opens += 1; };
  const click = createEvent({
    '[data-open-separate-release-confirm="1"]': separateButton,
  });

  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.equal(opens, 1);
  assert.equal(context.state.utility.pendingRepairKey, 'album-7');
  assert.equal(context.state.utility.pendingRepairAction, 'separate-release');
});

test('exclusion confirmation names the affected problem and its reversible effect', () => {
  const dialogAttributes = new Map([
    ['aria-labelledby', 'repair-confirm-title'],
    ['aria-describedby', 'repair-confirm-text'],
  ]);
  const elements = {
    overlay: { hidden: true },
    dialog: {
      getAttribute(name) { return dialogAttributes.get(name) ?? null; },
      setAttribute(name, value) { dialogAttributes.set(name, String(value)); },
      removeAttribute(name) { dialogAttributes.delete(name); },
    },
    title: { hidden: false, textContent: 'Repair local files' },
    text: { textContent: '' },
    cancel: { textContent: 'Cancel' },
    accept: { textContent: 'Yes, repair files' },
  };
  const context = {
    document: {
      body: { classList: { add() {} } },
    },
    state: {
      utility: { pendingRepairAction: 'detected' },
    },
    getIgnoredRepairRowKeys() {
      return ['opaque-row-key'];
    },
    getRepairConfirmElements() {
      return elements;
    },
    getSelectedRepairRowKeys() {
      return [];
    },
    getSelectedSeparateReleaseKeys() {
      return ['artist::album'];
    },
  };
  vm.createContext(context);
  vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });
  context.getSelectedProblematicAlbum = () => ({ name: 'Album', album_problem_rows: [{ row_key: 'opaque-row-key', reason: 'Missing year' }] });

  context.openRepairConfirmModal();

  assert.equal(elements.overlay.hidden, false);
  assert.match(elements.text.textContent, /Album.*Missing year.*hidden.*revert/);
  assert.equal(elements.cancel.textContent, 'Cancel');
  assert.equal(elements.accept.textContent, 'Create Exception');
  assert.equal(elements.title.hidden, true);
  assert.equal(elements.title.textContent, '');
  assert.equal(elements.dialog.getAttribute('aria-labelledby'), 'repair-confirm-text');
  assert.equal(elements.dialog.getAttribute('aria-describedby'), null);
});

test('separate releases confirmation has the same independent copy alone and in mixed selection state', () => {
  function confirmationText(ignoredRows) {
    const elements = {
      overlay: { hidden: true },
      dialog: {
        setAttribute() {},
        removeAttribute() {},
      },
      title: { hidden: false, textContent: '' },
      text: { textContent: '' },
      cancel: { textContent: '' },
      accept: { textContent: '' },
    };
    const context = {
      document: {
        activeElement: null,
        body: { classList: { add() {} } },
      },
      state: { utility: { pendingRepairAction: 'separate-release' } },
      getIgnoredRepairRowKeys() { return ignoredRows; },
      getRepairConfirmElements() { return elements; },
      getSelectedRepairRowKeys() { return []; },
      getSelectedSeparateReleaseKeys() { return ['artist::album']; },
    };
    vm.createContext(context);
    vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });

    context.openRepairConfirmModal();
    return {
      text: elements.text.textContent,
      accept: elements.accept.textContent,
    };
  }

  const expected = {
    text: 'This will treat the selected year mismatch as separate releases and rebuild the album list. Are you sure?',
    accept: 'Yes, apply',
  };
  assert.deepEqual(confirmationText([]), expected);
  assert.deepEqual(confirmationText(['opaque-row-key']), expected);
});

test('normal repair confirmation keeps Repair local files as its accessible name', () => {
  const dialogTag = confirmModalsTemplate.match(/<div class="confirm-modal-dialog"[^>]*>/)?.[0] || '';
  assert.match(dialogTag, /aria-labelledby="repair-confirm-title"/);
  assert.match(dialogTag, /aria-describedby="repair-confirm-text"/);

  const dialogAttributes = new Map([
    ['aria-labelledby', 'repair-confirm-title'],
    ['aria-describedby', 'repair-confirm-text'],
  ]);
  const elements = {
    overlay: { hidden: true },
    dialog: {
      getAttribute(name) { return dialogAttributes.get(name) ?? null; },
      setAttribute(name, value) { dialogAttributes.set(name, String(value)); },
      removeAttribute(name) { dialogAttributes.delete(name); },
    },
    title: { hidden: false, textContent: 'Repair local files' },
    text: { textContent: '' },
    cancel: { textContent: 'Cancel' },
    accept: { textContent: 'Yes, repair files' },
  };
  const context = {
    document: {
      activeElement: null,
      body: { classList: { add() {} } },
    },
    state: { utility: { pendingRepairAction: 'repair' } },
    getIgnoredRepairRowKeys() { return []; },
    getRepairConfirmElements() { return elements; },
    getSelectedRepairRowKeys() { return ['C:\\Music\\Track.mp3::title']; },
    getSelectedSeparateReleaseKeys() { return []; },
  };
  vm.createContext(context);
  vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });

  context.openRepairConfirmModal();

  assert.equal(elements.title.hidden, false);
  assert.equal(elements.title.textContent, 'Repair local files');
  assert.equal(elements.dialog.getAttribute('aria-labelledby'), 'repair-confirm-title');
  assert.equal(elements.dialog.getAttribute('aria-describedby'), 'repair-confirm-text');
});

test('canceling exclusion confirmation restores focus to Create Exception', () => {
  let focusCalls = 0;
  const excludeButton = {
    focus() { focusCalls += 1; },
  };
  const elements = {
    overlay: { hidden: true },
    title: { hidden: false, textContent: 'Repair local files' },
    text: { textContent: '' },
    cancel: { textContent: 'Cancel' },
    accept: { textContent: 'Yes, repair files' },
  };
  const context = {
    document: {
      activeElement: excludeButton,
      body: { classList: { add() {}, remove() {} } },
      getElementById(id) {
        return { hidden: id !== 'utility-modal' };
      },
    },
    state: { utility: { pendingRepairAction: 'detected' } },
    getIgnoredRepairRowKeys() { return ['opaque-row-key']; },
    getRepairConfirmElements() { return elements; },
    getSelectedRepairRowKeys() { return []; },
    getSelectedSeparateReleaseKeys() { return []; },
    getSelectedProblematicAlbum() { return { name: 'Album', album_problem_rows: [{ row_key: 'opaque-row-key', reason: 'Missing year' }] }; },
  };
  vm.createContext(context);
  vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });

  context.openRepairConfirmModal();
  context.closeRepairConfirmModal();

  assert.equal(focusCalls, 1);
});

test('clicking a non-library integration still selects it when the library helper is async', async () => {
  const { context, calls } = createContext({
    selectedIntegrationKey: 'lastfm',
  });
  context.handleLibrarySettingsIntegrationSelection = async () => false;
  const { event, wasPrevented } = createEvent({
    '[data-utility-integration-key]': createElement({
      'data-utility-integration-key': 'foobar',
    }),
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(context.state.utility.selectedIntegrationKey, 'foobar');
  assert.equal(calls.renders, 1, 'integration selection renders the content once');
  assert.equal(calls.filterRenders, 1, 'outside dismissal refreshes only the filter controls');
});

test('clicking analyze on the local playlist import surface runs the analyze action', async () => {
  const { context } = createContext({
    selectedIntegrationKey: 'local_playlist_import',
  });
  let analyzeCalls = 0;
  context.runLocalPlaylistImportAnalysis = async () => {
    analyzeCalls += 1;
  };
  const { event, wasPrevented } = createEvent({
    '[data-analyze-local-playlist="1"]': createElement({
      'data-analyze-local-playlist': '1',
    }),
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(analyzeCalls, 1);
});

test('applying the base incomplete-order filter preserves a selection after detail hydration', () => {
  const { context } = createContext({
    problematicFiles: [
      {
        key: 'album-1',
        problem_reasons: ['Incomplete track order: Disc 1 missing 3'],
      },
    ],
    selectedProblematicKey: 'album-1',
  });
  const filterContainer = createElement();
  const { event } = createEvent({
    '.utility-problem-filter-button, .utility-problem-filter-menu': filterContainer,
    '[data-problem-filter-value]': createElement({
      'data-problem-filter-value': 'Incomplete track order',
    }),
  });

  context.handleUtilityBootstrapClick(event);

  assert.deepEqual(Array.from(context.state.utility.selectedProblemFilters), [
    'Incomplete track order',
  ]);
  assert.equal(context.state.utility.selectedProblematicKey, 'album-1');
});

test('opening a cover lookup task keeps the drawer open behind the task modal', async () => {
  const { context } = createContext();
  context.document.getElementById = (id) => (
    id === 'cover-lookup-drawer-body' ? { scrollTop: 71 } : null
  );
  const albumPayload = {
    album: 'Kill Em All',
    artist: 'Metallica',
    track_paths: ['C:\\test-music\\Metallica\\Kill Em All\\01 Hit the Lights.flac'],
  };
  context.state.coverLookup = {
    drawerOpen: true,
    tasks: [{
      id: 'cover-task-12',
      album_payload: albumPayload,
    }],
  };
  const transitions = [];
  context.renderCoverLookupDrawer = () => {
    transitions.push(`render:${context.state.coverLookup.drawerOpen}`);
  };
    context.showCoverLookupTaskOpening = () => () => {};
    context.openCoverLookupModal = (album, options) => {
    transitions.push(
        `open:${context.state.coverLookup.drawerOpen}:${album.artist}:${album.album}:${options.taskId}:${options.mobileSheet}`,
    );
  };
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-12',
  });
  const { event, wasPrevented } = createEvent({
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': taskButton,
    '[data-open-cover-lookup-task]': taskButton,
  }, { detail: 1 });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(context.state.coverLookup.drawerScrollTop, 71);
  assert.deepEqual(transitions, [
      'open:true:Metallica:Kill Em All:cover-task-12:true',
  ]);
});

for (const descendant of ['#tag-editor-modal', '#tag-edit-confirm-modal']) {
  test(`${descendant} clicks preserve the notification drawer and its scroll anchor`, async () => {
    const { context } = createContext();
    context.state.coverLookup.drawerOpen = true;
    context.state.coverLookup.drawerScrollTop = 71;
    let renders = 0;
    context.renderCoverLookupDrawer = () => { renders += 1; };
    const tagEditor = createElement();
    const { event } = createEvent();
    event.target.closest = selector => selector.split(',').some(item => item.trim() === descendant)
      ? tagEditor : null;
    await context.handleUtilityBootstrapClick(event);
    assert.equal(context.state.coverLookup.drawerOpen, true);
    assert.equal(context.state.coverLookup.drawerScrollTop, 71);
    assert.equal(renders, 0);
  });
}

test('Album Details interactions do not close Notifications behind it', async () => {
  const { context } = createContext();
  context.state.coverLookup.drawerOpen = true;
  let renders = 0;
  context.renderCoverLookupDrawer = () => { renders += 1; };
  const trackModal = createElement();
  const { event } = createEvent({
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': trackModal,
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(renders, 0);
});

test('the drawer asks for the MusicBrainz lookups once its first page is in, and not when it closed meanwhile', async () => {
  for (const closedMeanwhile of [false, true]) {
    const { context } = createContext();
    const asked = [];
    let showFirstPage;
    context.state.coverLookup = { ...context.state.coverLookup, drawerOpen: false };
    context.toggleCoverLookupDrawer = () => {
      context.state.coverLookup.drawerOpen = !context.state.coverLookup.drawerOpen;
      return context.state.coverLookup.drawerOpen ? new Promise((resolve) => { showFirstPage = resolve; }) : null;
    };
    context.refreshMusicBrainzLookupNotifications = (options) => { asked.push({ ...options }); };
    const button = createElement();
    const click = () => context.handleUtilityBootstrapClick(createEvent({
      '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': button,
      '[data-toggle-cover-lookup-drawer="1"]': button,
    }, { detail: 1 }).event);

    await click();
    assert.deepEqual(asked, [], 'nothing is asked while the drawer opens');
    if (closedMeanwhile) await click();
    showFirstPage();
    await new Promise(setImmediate);
    assert.deepEqual(asked, closedMeanwhile ? [] : [{ drawerOpened: true }]);
  }
});

test('keyboard activation opens a selectable cover lookup task trigger', () => {
  const { context } = createContext();
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-12',
  });
  let clickCount = 0;
  taskButton.click = () => {
    clickCount += 1;
  };
  const selectors = {
    '[data-open-cover-lookup-task]': taskButton,
  };

  assert.equal(typeof context.handleUtilityBootstrapKeyDown, 'function');
  const enter = createEvent(selectors, { key: 'Enter' });
  assert.equal(context.handleUtilityBootstrapKeyDown(enter.event), true);
  assert.equal(enter.wasPrevented(), true);
  const space = createEvent(selectors, { key: ' ' });
  assert.equal(context.handleUtilityBootstrapKeyDown(space.event), true);
  assert.equal(space.wasPrevented(), true);
  assert.equal(clickCount, 2);
});

test('utility keydown routes saved-loop edit shortcuts before other keyboard triggers', () => {
  const { context } = createContext();
  let savedLoopKeydownCalls = 0;
  context.handleSavedLoopEditKeydown = () => {
    savedLoopKeydownCalls += 1;
    return true;
  };
  const { event } = createEvent({}, { key: 'Enter' });

  assert.equal(context.handleUtilityBootstrapKeyDown(event), true);
  assert.equal(savedLoopKeydownCalls, 1);
});

test('drag-selecting cover lookup task text suppresses only its immediate click after selection collapses', async () => {
  const { context } = createContext();
  const albumPayload = {
    album: 'Kill Em All',
    artist: 'Metallica',
    track_paths: ['C:\\test-music\\Metallica\\Kill Em All\\01 Hit the Lights.flac'],
  };
  context.state.coverLookup = {
    drawerOpen: true,
    tasks: [{
      id: 'cover-task-12',
      album_payload: albumPayload,
    }],
  };
  const selectedTextNode = {};
  let selectionCollapsed = true;
  context.window = {
    getSelection() {
      return {
        anchorNode: selectedTextNode,
        focusNode: selectedTextNode,
        get isCollapsed() {
          return selectionCollapsed;
        },
        toString() {
          return selectionCollapsed ? '' : 'Metallica - Kill Em All';
        },
      };
    },
  };
  const scheduledCallbacks = [];
  context.scheduleBrowserTimeout = (callback) => {
    scheduledCallbacks.push(callback);
    return scheduledCallbacks.length;
  };
  let modalOpenCount = 0;
  context.showCoverLookupTaskOpening = () => () => {};
  context.openCoverLookupModal = () => {
    modalOpenCount += 1;
  };
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-12',
  });
  taskButton.contains = (node) => node === selectedTextNode;
  const gestureSelectors = {
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': taskButton,
    '[data-open-cover-lookup-task]': taskButton,
  };

  context.handleUtilityBootstrapMouseDown(
    createEvent(gestureSelectors, { button: 0 }).event,
  );
  selectionCollapsed = false;
  context.handleUtilityBootstrapMouseUp(
    createEvent(gestureSelectors, { button: 0 }).event,
  );
  selectionCollapsed = true;
  const firstClick = createEvent(gestureSelectors, { detail: 1 });
  await context.handleUtilityBootstrapClick(firstClick.event);

  assert.equal(firstClick.wasPrevented(), false);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(modalOpenCount, 0);

  const secondClick = createEvent(gestureSelectors, { detail: 1 });
  await context.handleUtilityBootstrapClick(secondClick.event);

  assert.equal(secondClick.wasPrevented(), true);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(modalOpenCount, 1);
});

test('an ordinary click opens a cover lookup task when its preexisting text selection is unchanged', async () => {
  const { context } = createContext();
  const albumPayload = {
    album: 'Kill Em All',
    artist: 'Metallica',
    track_paths: ['C:\\test-music\\Metallica\\Kill Em All\\01 Hit the Lights.flac'],
  };
  context.state.coverLookup = {
    drawerOpen: true,
    tasks: [{
      id: 'cover-task-12',
      album_payload: albumPayload,
    }],
  };
  const anchorNode = {};
  const focusNode = {};
  context.window = {
    getSelection() {
      return {
        anchorNode,
        anchorOffset: 2,
        focusNode,
        focusOffset: 9,
        isCollapsed: false,
        toString() {
          return 'Metallica';
        },
      };
    },
  };
  context.scheduleBrowserTimeout = () => 1;
  let modalOpenCount = 0;
  context.showCoverLookupTaskOpening = () => () => {};
  context.openCoverLookupModal = () => {
    modalOpenCount += 1;
  };
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-12',
  });
  taskButton.contains = (node) => node === anchorNode || node === focusNode;
  const gestureSelectors = {
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': taskButton,
    '[data-open-cover-lookup-task]': taskButton,
  };

  context.handleUtilityBootstrapMouseDown(
    createEvent(gestureSelectors, { button: 0, clientX: 10, clientY: 20 }).event,
  );
  context.handleUtilityBootstrapMouseUp(
    createEvent(gestureSelectors, { button: 0, clientX: 10, clientY: 20 }).event,
  );
  const click = createEvent(gestureSelectors, { detail: 1 });
  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), true);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(modalOpenCount, 1);
});

test('a moved notification-title drag suppresses its immediate card click when mouseup collapses selection', async () => {
  const { context } = createContext();
  const albumPayload = {
    album: 'Crack The Skye Fixture 03',
    artist: 'Mastodon',
    track_paths: ['C:\\test-music\\Mastodon\\Crack The Skye Fixture 03\\01 Oblivion.mp3'],
  };
  context.state.coverLookup = {
    drawerOpen: true,
    tasks: [{
      id: 'cover-task-drag',
      album_payload: albumPayload,
    }],
  };
  context.window = {
    getSelection() {
      return {
        anchorNode: null,
        focusNode: null,
        isCollapsed: true,
        toString() {
          return '';
        },
      };
    },
  };
  context.scheduleBrowserTimeout = () => 1;
  let modalOpenCount = 0;
  context.showCoverLookupTaskOpening = () => () => {};
  context.openCoverLookupModal = () => {
    modalOpenCount += 1;
  };
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-drag',
  });
  const gestureSelectors = {
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': taskButton,
    '[data-open-cover-lookup-task]': taskButton,
  };

  context.handleUtilityBootstrapMouseDown(
    createEvent(gestureSelectors, { button: 0, clientX: 10, clientY: 20 }).event,
  );
  context.handleUtilityBootstrapMouseUp(
    createEvent(gestureSelectors, { button: 0, clientX: 40, clientY: 20 }).event,
  );
  const click = createEvent(gestureSelectors, { detail: 1 });
  await context.handleUtilityBootstrapClick(click.event);

  assert.equal(click.wasPrevented(), false);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(modalOpenCount, 0);
});

test('keyboard activation opens a cover lookup task while unrelated page text remains selected', async () => {
  const { context } = createContext();
  const albumPayload = {
    album: 'Kill Em All',
    artist: 'Metallica',
    track_paths: ['C:\\test-music\\Metallica\\Kill Em All\\01 Hit the Lights.flac'],
  };
  context.state.coverLookup = {
    drawerOpen: true,
    tasks: [{
      id: 'cover-task-12',
      album_payload: albumPayload,
    }],
  };
  context.window = {
    getSelection() {
      return {
        isCollapsed: false,
        toString() {
          return 'Unrelated page text';
        },
      };
    },
  };
  let modalOpenCount = 0;
  context.showCoverLookupTaskOpening = () => () => {};
  context.openCoverLookupModal = () => {
    modalOpenCount += 1;
  };
  const taskButton = createElement({
    'data-open-cover-lookup-task': 'cover-task-12',
  });
  const { event, wasPrevented } = createEvent({
    '#cover-lookup-drawer, [data-toggle-cover-lookup-drawer="1"], #cover-lookup-modal, #cover-lookup-delete-confirm-modal, #image-lightbox, #track-modal, #tag-editor-modal, #tag-edit-confirm-modal, #app-form-modal': taskButton,
    '[data-open-cover-lookup-task]': taskButton,
  }, { detail: 0 });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(modalOpenCount, 1);
});

test('changing the local playlist import file input stores the selected file through the feature helper', () => {
  const { context } = createContext();
  let receivedFile = null;
  context.handleLocalPlaylistImportFileSelection = (file) => {
    receivedFile = file;
  };
  const playlistFile = { name: '2026.fpl', size: 3 };

  context.handleUtilityBootstrapInput({
    target: {
      closest(selector) {
        if (selector !== '[data-local-playlist-import-file]') {
          return null;
        }
        return {
          files: [playlistFile],
          value: 'C:\\\\temp\\\\2026.fpl',
          getAttribute() {
            return '';
          },
        };
      },
    },
  });

  assert.equal(receivedFile, playlistFile);
});

test('clicking Export displayed logs invokes the scoped snapshot download action', async () => {
  const { context } = createContext({ activeTab: 'log-history' });
  let exportCalls = 0;
  context.handleUtilityLogHistoryAction = async action => {
    assert.equal(action, 'export-current');
    exportCalls += 1;
  };
  const exportButton = createElement({ 'data-log-history-action': 'export-current' });
  const { event, wasPrevented } = createEvent({
    '[data-log-history-action]': exportButton,
  });
  await context.handleUtilityBootstrapClick(event);
  assert.equal(wasPrevented(), true);
  assert.equal(exportCalls, 1);
});

test('tag editor backdrop closes only when the editor has no changed updates', async () => {
  async function clickBackdrop(changedUpdates) {
    const overlay = {
      id: 'tag-editor-modal',
      closest() {
        return null;
      },
    };
    const { context } = createContext();
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/tag-editor-and-optimistic-updates.js'), 'utf8'), context);
    let closeCalls = 0;
    context.document.getElementById = (id) => (id === 'tag-editor-modal' ? overlay : null);
    context.overlayClickStartedOnOverlay = (candidate, event) => (
      candidate === overlay && event.target === overlay
    );
    context.buildChangedTagEditorUpdates = () => changedUpdates;
    context.closeTagEditor = () => {
      closeCalls += 1;
    };
    context.state.tagEditor = {
      album: { key: 'artist::album::2000' },
      tracks: [{ path: 'C:\\Music\\Artist\\Album\\01 Track.flac' }],
      values: {},
      dragSelecting: false,
      dragAnchorPath: '',
    };

    await context.handleUtilityBootstrapClick({
      target: overlay,
      preventDefault() {},
    });
    return closeCalls;
  }

  assert.equal(
    await clickBackdrop({}),
    1,
    'a backdrop click should close an unchanged tag editor',
  );
  assert.equal(
    await clickBackdrop({
      'C:\\Music\\Artist\\Album\\01 Track.flac': { title: 'Dirty title' },
    }),
    0,
    'a backdrop click should leave a dirty tag editor open',
  );
});

test('confirming local cover deletion forwards the retained path exactly once', async () => {
  const { context } = createContext();
  const deleteButton = createElement({ 'data-confirm-cover-lookup-delete': '1' });
  const paths = [];
  context.state.coverLookup.modal = { pendingDeletePath: 'C:\\Music\\Artist\\Album\\Front.jpg' };
  context.deleteLocalCoverFromLookup = async (sourcePath) => {
    paths.push(sourcePath);
  };
  const { event, wasPrevented } = createEvent({
    '[data-confirm-cover-lookup-delete="1"]': deleteButton,
  });

  await context.handleUtilityBootstrapClick(event);

  assert.equal(wasPrevented(), true);
  assert.deepEqual(paths, ['C:\\Music\\Artist\\Album\\Front.jpg']);
});

test('a click inside the shared app-form dialog (split-release chooser) keeps the Cover Look Up drawer open', () => {
  const source = require('node:fs').readFileSync(require('node:path').join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'bootstrap-utility-event-handlers.js'), 'utf8');
  assert.match(source, /closest\('#cover-lookup-drawer, [^']*#app-form-modal'\)[\s\S]{0,80}state\.coverLookup\.drawerOpen/);
});

test('returning to Problematic Files from Rules reuses the loaded list without another summary request', async () => {
  // Owner regression: PF -> Rules -> PF must never pay for the summary again.
  const { context } = createContext({ activeTab: 'problematic-files', loaded: false, rulesLoaded: true });
  require('../helpers/pending-projection-fetch').loadPendingProjectionFetch(context);
  vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });
  context.getUtilityModalElements().overlay = { hidden: false };
  const requests = [];
  // One page holds the whole list here: no page follows it.
  const summary = () => ({
    ok: true, complete: false, has_more: false, items: [{ key: 'artist::album', name: 'Album', problem_reasons: ['Missing year'], detail_loaded: false }],
    initial_detail: { key: 'artist::album', name: 'Album', problem_reasons: ['Missing year'], detail_loaded: true, tracks: [], repair_preview_rows: [], track_problem_rows: [], problematic_track_paths: [] }, operational_items: [],
  });
  context.fetch = async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => summary() };
  };
  context.scheduleBrowserAnimationFrame = callback => { callback(); return 1; };
  context.renderUtilityModalContent = () => {};
  context.showToast = () => {};
  context.loadUtilityRules = () => {};
  context.setUtilityActiveTab = nextTab => { context.state.utility.activeTab = nextTab; return nextTab; };
  context.getTagEditorElements = () => ({});
  context.waitForUtilityTabPaint = async () => {};
  context.document.getElementById = () => null;
  const clickTab = tab => context.handleUtilityBootstrapClick(createEvent({
    '[data-utility-tab]': createElement({ 'data-utility-tab': tab }),
  }).event);

  const errors = [];
  context.console = { ...console, error: (...args) => errors.push(args.map(String).join(' ')) };
  await context.loadProblematicFiles(true, { render: false });
  assert.deepEqual(errors, []);
  const summaryRequests = () => requests.filter(url => url.startsWith('/utilities/problematic-files') && !url.includes('/detail'));
  assert.equal(context.state.utility.loaded, true);
  assert.equal(context.state.utility.problematicFilesComplete, true);
  const loadedCount = summaryRequests().length;

  await clickTab('rules');
  await clickTab('problematic-files');

  assert.equal(context.state.utility.activeTab, 'problematic-files');
  assert.equal(summaryRequests().length, loadedCount, `unexpected reload: ${requests.join(', ')}`);
});

test('bounded interaction: tag editor drag selection and field input update only changed rows among 1,000 tracks', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const { context } = createContext();
    vm.runInContext(fs.readFileSync(path.join(path.dirname(utilityLoadersPath), 'markup-format-helpers.js'), 'utf8'), context);
    vm.runInContext(utilityLoadersSource, context, { filename: utilityLoadersPath });
    const paths = Array.from({ length: cardinality }, (_value, index) => `Music/Album/${String(index).padStart(4, '0')}.flac`);
    const rows = new Map(paths.map(item => [item, new CountedElement('div', { selectors: { '.tag-editor-track-select': new CountedElement('button') } })]));
    rows.forEach((row, item) => row.setAttribute('data-tag-editor-track', item));
    const list = new CountedElement('div');
    list.querySelector = (selector) => {
      counter.count('domQueries');
      return rows.get(selector.slice('[data-tag-editor-track="'.length, -'"]'.length)) || null;
    };
    list.querySelectorAll = () => { counter.count('domQueries'); return [...rows.values()]; };
    const titleInput = new CountedElement('input', { value: '' });
    titleInput.setAttribute('data-tag-field', 'title');
    titleInput.closest = selector => (selector === '#tag-editor-form [data-tag-field]' ? titleInput : null);
    const form = new CountedElement('form', { selectors: { 'all:[data-tag-field]': [titleInput] } });
    context.getTagEditorElements = () => ({ overlay: new CountedElement(), list, form });
    context.renderTagEditorArtwork = () => {};
    context.syncTagEditorCollectionFields = () => {};
    context.syncTagEditorPendingChanges = () => {};
    context.syncTagEditorAutoNumberControls = () => {};
    const tracks = countedCollection(paths.map(item => ({ path: item, title: item })), counter);
    Object.assign(context.state.tagEditor, {
      album: { name: 'Album' }, tracks, values: {}, selectedPaths: [paths[5]], anchorPath: paths[5],
      dragSelecting: true, dragAnchorPath: paths[5], dragHoverPath: paths[5],
    });
    const hover = item => ({ target: { closest: selector => (selector === '[data-tag-editor-track]' ? rows.get(item) : null) } });
    const work = await counter.measure(() => {
      for (let move = 0; move < 10; move += 1) context.handleUtilityBootstrapMouseOver(hover(paths[5]));
      context.handleUtilityBootstrapMouseOver(hover(paths[6]));
      for (let move = 0; move < 10; move += 1) context.handleUtilityBootstrapMouseOver(hover(paths[6]));
      titleInput.value = 'Edited';
      context.handleUtilityBootstrapInput({ target: titleInput });
    });
    assert.deepEqual([...context.state.tagEditor.selectedPaths], [paths[5], paths[6]]);
    assert.equal(rows.get(paths[6]).classList.contains('is-active'), true);
    assert.equal(context.state.tagEditor.values[paths[6]].title, 'Edited');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/bootstrap-event-handlers.js#<top-level>',
    small: 20,
    large: 1000,
    run,
    budgets: { itemsVisited: 3015, domQueries: 3, domMutations: 2, renderCommits: 0 },
    growth: { metric: 'domMutations', largeMinusSmallMax: 0 },
  });
});
