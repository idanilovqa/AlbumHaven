const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'library-settings.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

function loadHelpers(overrides = {}) {
  const calls = {
    fetches: [],
    toasts: [],
    statusUpdates: [],
    renders: 0,
    libraryLoaderRenders: 0,
    scheduledPolls: [],
    viewRefreshes: [],
  };
  const context = {
    console,
    cloneRuntimeJson(value, fallback = null) {
      return value === undefined ? fallback : JSON.parse(JSON.stringify(value));
    },
    // Owned by utility-list-builders.js; only the title and id matter here.
    buildUtilitySectionHeading: (title, id = '') => `<h4${id ? ` id="${id}"` : ''}>${title}</h4>`,
    buildUtilitySubsectionLabel: (title, id = '') => `<h5${id ? ` id="${id}"` : ''}>${title}</h5>`,
    escapeHtml(value) {
      return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
    },
    state: {
      wasPollingBusy: false,
      wasCoverPollingBusy: false,
      status: {},
      utility: {
        activeTab: 'integrations',
        selectedIntegrationKey: 'library',
        loaded: true,
        problematicFiles: [{ key: 'old-problem' }],
        integrations: [{
          key: 'lastfm',
          title: 'Last.fm',
          description: 'Scrobbling',
          connected: true,
          api_configured: true,
        }],
        librarySettings: {
          settings: null,
          draft: null,
          loaded: false,
          loading: false,
          loadPromise: null,
          saveBusy: false,
          albumRatingImportBusy: false,
          albumRatingImportResult: null,
          error: '',
          allowedActions: {'library.settings.manage':true,'library.filesystem.browse':true,'library.paths.read':true},
        },
      },
      view: {
        query: 'Rating Import Candidate',
      },
    },
    buildApiUrl(view) {
      return `/api?query=${encodeURIComponent(String(view?.query || ''))}`;
    },
    async fetchAndRender(url, force, options) {
      calls.viewRefreshes.push([url, force, options]);
    },
    showToast(message, tone, duration) {
      calls.toasts.push([message, tone, duration]);
    },
    getUtilityModalElements: () => ({ overlay: { hidden: false } }),
    renderUtilityModalContent() {
      calls.renders += 1;
    },
    updateStatusIndicator(status) {
      calls.statusUpdates.push(status);
      context.state.status = status;
    },
    renderLibraryLoader(status) {
      calls.libraryLoaderRenders += 1;
      context.state.status = status;
    },
    scheduleBrowserTimeout(callback, delay) {
      calls.scheduledPolls.push(delay);
      if (callback === context.pollStatus) {
        calls.scheduledPolls.push('pollStatus');
      }
    },
    pollStatus() {},
    claimLibraryStatusAction: () => ({}),
    settleLibraryStatusAction: () => true,
    scheduleStatusPoll(delay) { context.scheduleBrowserTimeout(context.pollStatus, delay); },
    async fetch(url, options = {}) {
      calls.fetches.push([url, options]);
      if (url === '/library-settings' && (!options.method || options.method === 'GET')) {
        return {
          ok: true,
          async json() {
            return {
              ok: true,
              settings: {
                version: 1,
                main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
                hoarding_library_roots: [],
                new_arrivals_roots: [],
                move_policy: {},
              },
            };
          },
        };
      }
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            settings: {
              version: 1,
              main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
              hoarding_library_roots: [{ id: 'hoard-1', path: 'D:\\Hoard' }],
              new_arrivals_roots: [],
              move_policy: { preferred_main_write_root: 'main-1', move_new_arrivals_to: 'hoard-1' },
            },
            status: {
              scan_in_progress: true,
              relations_in_progress: false,
              covers_in_progress: false,
              scan_mode: 'library_settings_update',
            },
            refresh_started: true,
          };
        },
      };
    },
  };
  Object.assign(context, overrides);
  context.window = context;
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), '../button-component.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), '../path-input.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'alert-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-main-components.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, calls };
}

test('empty library sections retain one draft path and Add appends a second', () => {
  const { context } = loadHelpers();
  const settings = context.normalizeLibrarySettingsPayload({});
  context.state.utility.librarySettings.settings = settings;
  for (const category of ['main_library_roots', 'hoarding_library_roots', 'new_arrivals_roots']) {
    const draft = context.getLibrarySettingsDraft();
    assert.equal(draft[category].length, 1);
    assert.equal(draft[category][0].path, '');
    context.addLibraryRootDraftEntry(category);
    assert.equal(draft[category].length, 2);
    assert.notEqual(draft[category][0].id, draft[category][1].id);
    context.removeLibraryRootDraftEntry(category, 1);
    context.removeLibraryRootDraftEntry(category, 0);
    assert.equal(draft[category].length, 1);
    assert.equal(draft[category][0].path, '');
    const html = context.buildLibrarySettingsRootSection(category, 'Library', 'Paths');
    assert.equal((html.match(/data-library-root-field="path"/g) || []).length, 1);
    assert.doesNotMatch(html, /Folder layout|data-library-layout-trigger|No roots added yet/);
  }
  assert.equal(JSON.stringify(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft())), JSON.stringify(settings));
});

test('blank rows do not save or become policy targets and layout metadata survives', async () => {
  const { context, calls } = loadHelpers();
  const draft = context.getLibrarySettingsDraft();
  draft.main_library_roots = [{ id: 'shared', path: '/music', layout_mode: 'genre/artist' }, { id: 'blank', path: '   ', layout_mode: 'artist' }];
  draft.hoarding_library_roots = [{ id: 'shared', path: '' }];
  draft.move_policy = { preferred_main_write_root: 'shared', move_new_arrivals_to: 'shared' };
  const payload = context.serializeLibrarySettingsDraft(draft);
  assert.equal(payload.main_library_roots.length, 1);
  assert.equal(payload.main_library_roots[0].layout_mode, 'genre/artist');
  assert.equal(payload.hoarding_library_roots.length, 0);
  assert.equal(payload.move_policy.preferred_main_write_root, 'shared');
  assert.equal(payload.move_policy.move_new_arrivals_to, '');
  assert.equal(context.buildLibrarySettingsRootOptions(draft.hoarding_library_roots, 'Default').length, 1);
  context.removeLibraryRootDraftEntry('hoarding_library_roots', 0);
  assert.equal(draft.move_policy.preferred_main_write_root, 'shared');
  assert.equal(draft.move_policy.move_new_arrivals_to, '');
  draft.move_policy.preferred_main_write_root = 'blank';
  assert.equal(context.serializeLibrarySettingsDraft(draft).move_policy.preferred_main_write_root, '');
  draft.move_policy.preferred_main_write_root = 'unknown';
  assert.equal(context.serializeLibrarySettingsDraft(draft).move_policy.preferred_main_write_root, 'unknown');
  await context.saveUtilityLibrarySettings();
  const posted = JSON.parse(calls.fetches[0][1].body).settings;
  assert.equal(posted.main_library_roots.length, 1);
  assert.equal(posted.main_library_roots[0].layout_mode, 'genre/artist');
  assert.equal(posted.hoarding_library_roots.length, 0);
  assert.equal(posted.new_arrivals_roots.length, 0);
});

test('folder browse fills the materialized empty row', async () => {
  const { context } = loadHelpers();
  context.fetch = async () => ({ ok: true, json: async () => ({ ok: true, entries: [] }) });
  context.showAppFormDialog = async () => '/chosen';
  assert.equal(await context.browseLibraryRootDraft('hoarding_library_roots', 0), true);
  assert.equal(context.getLibrarySettingsDraft().hoarding_library_roots.length, 1);
  assert.equal(context.getLibrarySettingsDraft().hoarding_library_roots[0].path, '/chosen');
});

test('move policy choices retain IDs, reset defaults, and honor manage permission', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  const draft = context.getLibrarySettingsDraft();
  draft.main_library_roots = [{ id: 'first', path: '/same' }, { id: 'second', path: '/same' }, { id: 'blank', path: '' }];
  draft.move_policy.preferred_main_write_root = 'second';
  let menu;
  context.openUtilityChoiceDropdown = (trigger, options) => { menu = options; };
  const trigger = { getAttribute: () => 'preferred_main_write_root' };
  const event = { preventDefault() {}, target: { closest: selector => selector === '[data-library-policy-trigger]' ? trigger : null } };
  assert.equal(context.handleLibrarySettingsClick(event), true);
  assert.equal(menu.label, 'Library destination'); assert.equal(menu.selected, 'second');
  assert.equal(JSON.stringify(menu.formats), JSON.stringify([{ value: 'first', label: '/same' }, { value: 'second', label: '/same' }]));
  menu.onSelect('first'); assert.equal(draft.move_policy.preferred_main_write_root, 'first');
  menu.onSelect(''); assert.equal(draft.move_policy.preferred_main_write_root, '');
  context.state.utility.librarySettings.moveAutomationDraft = { preferred_main_write_root: true, move_new_arrivals_to: true };
  const html = context.buildUtilityLibrarySettingsDetail();
  assert.doesNotMatch(html, /<select/);
  assert.match(html, /aria-label="Library destination"/); assert.match(html, /Move New Arrivals to Hoard/);
  assert.doesNotMatch(html, /<label class="lastfm-inline-field library-settings-inline-field">/);
  assert.equal((html.match(/class="library-settings-move-policy-row"/g) || []).length, 2);
  context.state.utility.librarySettings.allowedActions['library.settings.manage'] = false;
  assert.equal(menu.onSelect('second'), false);
  assert.equal(draft.move_policy.preferred_main_write_root, '');
  menu = null; context.handleLibrarySettingsClick(event); assert.equal(menu, null);
  assert.doesNotMatch(context.buildLibrarySettingsPolicyButton('preferred_main_write_root', [], '', 'Library destination', ''), /<button/);
});

test('choice dropdown opens above the persistent player when the lower space is covered', () => {
  const { context } = loadHelpers();
  const above = context.resolveUtilityChoiceDropdownVerticalPlacement(
    { top: 620, bottom: 660 }, 96, 680,
  );
  assert.equal(above.top, 520);
  assert.equal(above.maxHeight, 608);
  const below = context.resolveUtilityChoiceDropdownVerticalPlacement(
    { top: 120, bottom: 160 }, 96, 680,
  );
  assert.equal(below.top, 164);
  assert.equal(below.maxHeight, 508);
});

test('shared choice dropdown toggles, switches triggers, preserves IDs and Foobar strings', () => {
  const { context } = loadHelpers();
  const menus = [], selected = [];
  const makeNode = () => ({
    style: {}, listeners: {}, attributes: {}, isConnected: true,
    setAttribute(key, value) { this.attributes[key] = value; },
    addEventListener(type, callback) { this.listeners[type] = callback; },
    remove() { this.removed = true; }, contains: () => false,
    focus() { this.focused = true; },
    getBoundingClientRect: () => ({ left: 10, bottom: 50 }),
  });
  const firstButton = makeNode();
  context.document = { body: { append: menu => menus.push(menu) }, addEventListener() {}, removeEventListener() {},
    createElement: () => ({ ...makeNode(), querySelector: () => firstButton, querySelectorAll: () => [firstButton] }) };
  context.addEventListener = () => {}; context.removeEventListener = () => {};
  context.innerWidth = 1000; context.innerHeight = 800;
  context.syncTriggerAnchor = () => {}; context.clearTriggerAnchor = () => {};
  const first = makeNode(), second = makeNode();
  const firstLabel = {}, secondLabel = {};
  first.querySelector = () => firstLabel; second.querySelector = () => secondLabel;
  const options = { formats: [{ value: '', label: 'Default' }, { value: 'id-one', label: '/same' }, { value: 'id-two', label: '/same' }], selected: 'id-two', label: 'Library writes', onSelect: value => selected.push(value) };
  context.openUtilityChoiceDropdown(first, options);
  assert.match(menus[0].innerHTML, /aria-checked="true" data-foobar-format="id-two"/);
  assert.match(menus[0].className, /gallery-anchored-menu/);
  assert.match(menus[0].innerHTML, /gallery-menu-action/);
  context.openUtilityChoiceDropdown(second, options);
  assert.equal(menus[0].removed, true); assert.equal(menus.length, 2); assert.equal(second.attributes['aria-expanded'], 'true');
  menus[1].listeners.click({ target: { closest: () => ({ getAttribute: () => 'id-one' }) } });
  assert.equal(selected.at(-1), 'id-one'); assert.equal(secondLabel.textContent, '/same'); assert.equal(second.focused, true);
  context.openUtilityChoiceDropdown(first, options);
  menus[2].listeners.click({ target: { closest: () => ({ getAttribute: () => '' }) } });
  assert.equal(selected.at(-1), ''); assert.equal(firstLabel.textContent, 'Default');
  context.openUtilityFoobarFormats(first);
  menus[3].listeners.click({ target: { closest: () => ({ getAttribute: () => 'Text Tools — standard' }) } });
  assert.equal(context.state.utility.foobarFormat, 'Text Tools — standard'); assert.equal(firstLabel.textContent, 'Text Tools — standard');
  context.openUtilityChoiceDropdown(first, options);
  context.openUtilityChoiceDropdown(first, options);
  assert.equal(menus.length, 5); assert.equal(menus[4].removed, true); assert.equal(first.attributes['aria-expanded'], 'false');
});

test('a trigger-width choice list grows to its longest choice within the viewport', () => {
  const { context } = loadHelpers();
  const menus = [];
  const makeNode = (rect) => ({
    style: {}, listeners: {}, attributes: {}, isConnected: true,
    setAttribute(key, value) { this.attributes[key] = value; },
    addEventListener(type, callback) { this.listeners[type] = callback; },
    remove() {}, contains: () => false, focus() {}, querySelector: () => null, querySelectorAll: () => [],
    getBoundingClientRect: () => rect,
  });
  let contentWidth = 0;
  context.document = { body: { append: menu => menus.push(menu) }, addEventListener() {}, removeEventListener() {},
    createElement: () => makeNode(null), querySelector: () => null };
  context.addEventListener = () => {}; context.removeEventListener = () => {};
  context.innerHeight = 800;
  context.syncTriggerAnchor = (_menu, _trigger, { place }) => place(); context.clearTriggerAnchor = () => {};
  const open = (triggerWidth, viewportWidth, naturalWidth) => {
    context.innerWidth = viewportWidth; contentWidth = naturalWidth;
    const trigger = makeNode({ left: 20, top: 100, bottom: 140, width: triggerWidth });
    context.document.createElement = () => makeNode(null);
    context.measureUtilityChoiceListWidth = () => contentWidth;
    context.openUtilityChoiceDropdown(trigger, { formats: ['sandbox1', 'sandbox10'], selected: 'sandbox1', label: 'Sandbox server', onSelect: () => false, matchTriggerWidth: true });
    const menu = menus.at(-1);
    context.openUtilityChoiceDropdown(trigger, { formats: [], selected: '', label: '', onSelect: () => false });
    return menu.style.width;
  };
  assert.equal(open(80, 400, 120), '120px', 'a choice wider than the button widens the list');
  assert.equal(open(200, 400, 120), '200px', 'the button width stays the minimum');
  assert.equal(open(80, 100, 120), '84px', 'the list never exceeds the viewport');
});

test('library failures use shared escaped alerts and retain the retry action', async () => {
  const { context } = loadHelpers();
  const settings = context.ensureLibrarySettingsState();
  settings.error = '<img src=x onerror=bad>';
  let html = context.buildUtilityLibrarySettingsDetail();
  assert.match(html, /data-on-page-alert="error"/);
  assert.match(html, /&lt;img src=x onerror=bad&gt;/);
  assert.match(html, /data-reload-library-settings="1"/);
  assert.match(html, /ui-button__content/);
  await context.loadUtilityLibrarySettings(true);
  context.ensureLibrarySettingsState().error = '<failed>';
  html = context.buildUtilityLibrarySettingsDetail();
  assert.match(html, /data-on-page-alert="error"/);
  assert.match(html, /&lt;failed&gt;/);
});

test('loadUtilityLibrarySettings stores normalized settings and drafts', async () => {
  const { context, calls } = loadHelpers();

  const settings = await context.loadUtilityLibrarySettings(true);

  assert.equal(calls.fetches[0][0], '/library-settings');
  assert.equal(settings.main_library_roots[0].path, 'C:\\Music');
  assert.equal(context.state.utility.librarySettings.loaded, true);
  assert.equal(context.state.utility.librarySettings.draft.main_library_roots[0].layout_mode, 'artist');
});

test('saveUtilityLibrarySettings posts draft, clears stale problematic state, and starts polling', async () => {
  const { context, calls } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  context.state.utility.librarySettings.draft = {
    version: 1,
    main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
    hoarding_library_roots: [{ id: 'hoard-1', path: 'D:\\Hoard' }],
    new_arrivals_roots: [],
    move_policy: { preferred_main_write_root: 'main-1', move_new_arrivals_to: 'hoard-1' },
  };

  const result = await context.saveUtilityLibrarySettings();

  assert.equal(result, true);
  assert.equal(calls.fetches[0][0], '/library-settings');
  assert.equal(calls.fetches[0][1].method, 'POST');
  assert.equal(
    JSON.stringify(JSON.parse(calls.fetches[0][1].body)),
    JSON.stringify({ settings: context.serializeLibrarySettingsDraft(context.state.utility.librarySettings.draft) }),
  );
  assert.equal(context.state.utility.loaded, false);
  assert.equal(JSON.stringify(context.state.utility.problematicFiles), '[]');
  assert.equal(context.state.wasPollingBusy, true);
  assert.deepEqual(calls.statusUpdates[0], {
    scan_in_progress: true,
    relations_in_progress: false,
    covers_in_progress: false,
    scan_mode: 'library_settings_update',
  });
  assert.deepEqual(calls.toasts.at(-1), ['Library settings saved. Scan started.', 'success', 3200]);
  assert.ok(calls.scheduledPolls.includes('pollStatus'));
});

for (const refreshQueued of [true, false]) {
  test(`a save during a scan never says a scan started (queued: ${refreshQueued})`, async () => {
    const settings = {
      version: 1,
      main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
      hoarding_library_roots: [],
      new_arrivals_roots: [],
      move_policy: {},
    };
    const { context, calls } = loadHelpers({
      fetch: async () => ({
        ok: true,
        async json() {
          return {
            ok: true,
            settings,
            status: { scan_in_progress: true, relations_in_progress: false, covers_in_progress: false },
            refresh_started: false,
            refresh_queued: refreshQueued,
          };
        },
      }),
    });
    context.state.utility.librarySettings.loaded = true;
    context.state.utility.librarySettings.draft = settings;

    assert.equal(await context.saveUtilityLibrarySettings(), true);

    assert.deepEqual(calls.toasts.at(-1), ['Library settings saved.', 'success', 3200]);
  });
}

test('handleLibrarySettingsIntegrationSelection loads the library settings detail when the library integration is selected', async () => {
  const { context, calls } = loadHelpers();

  const handled = await context.handleLibrarySettingsIntegrationSelection('library');

  assert.equal(handled, true);
  assert.equal(context.state.utility.selectedIntegrationKey, 'library');
  assert.equal(calls.fetches[0][0], '/library-settings');
  assert.equal(context.state.utility.librarySettings.loaded, true);
  assert.ok(calls.renders >= 2);
});

test('handleLibrarySettingsClick routes library settings actions through the feature seam', async () => {
  const { context } = loadHelpers();
  const routedCalls = [];
  context.addLibraryRootDraftEntry = (category) => routedCalls.push(['add', category]);
  context.removeLibraryRootDraftEntry = (category, index) => routedCalls.push(['remove', category, index]);
  context.loadUtilityLibrarySettings = (force) => routedCalls.push(['reload', force]);
  context.saveUtilityLibrarySettings = () => routedCalls.push(['save']);

  const addEvent = {
    target: {
      closest(selector) {
        if (selector === '[data-add-library-root]') {
          return {
            getAttribute(name) {
              return name === 'data-add-library-root' ? 'main_library_roots' : '';
            },
          };
        }
        return null;
      },
    },
    preventDefault() {
      routedCalls.push(['prevented', 'add']);
    },
  };
  assert.equal(context.handleLibrarySettingsClick(addEvent), true);

  const removeEvent = {
    target: {
      closest(selector) {
        if (selector === '[data-remove-library-root]') {
          return {
            getAttribute(name) {
              if (name === 'data-remove-library-root') return 'hoarding_library_roots';
              if (name === 'data-library-root-index') return '2';
              return '';
            },
          };
        }
        return null;
      },
    },
    preventDefault() {
      routedCalls.push(['prevented', 'remove']);
    },
  };
  assert.equal(context.handleLibrarySettingsClick(removeEvent), true);

  const reloadEvent = {
    target: {
      closest(selector) {
        return selector === '[data-reload-library-settings="1"]' ? {} : null;
      },
    },
    preventDefault() {
      routedCalls.push(['prevented', 'reload']);
    },
  };
  assert.equal(context.handleLibrarySettingsClick(reloadEvent), true);

  const saveEvent = {
    target: {
      closest(selector) {
        return selector === '[data-save-library-settings="1"]' ? {} : null;
      },
    },
    preventDefault() {
      routedCalls.push(['prevented', 'save']);
    },
  };
  assert.equal(context.handleLibrarySettingsClick(saveEvent), true);

  assert.deepEqual(routedCalls, [
    ['prevented', 'add'],
    ['add', 'main_library_roots'],
    ['prevented', 'remove'],
    ['remove', 'hoarding_library_roots', 2],
    ['prevented', 'reload'],
    ['reload', true],
    ['prevented', 'save'],
    ['save'],
  ]);
});

test('handleLibrarySettingsInput updates draft fields for text inputs', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  context.state.utility.librarySettings.draft = {
    version: 1,
    main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
    hoarding_library_roots: [],
    new_arrivals_roots: [],
    move_policy: { preferred_main_write_root: '', move_new_arrivals_to: '' },
  };

  const rootInputEvent = {
    target: {
      value: 'E:\\Library',
      closest(selector) {
        if (selector === '[data-library-root-field]') {
          return {
            value: 'E:\\Library',
            getAttribute(name) {
              if (name === 'data-library-root-list') return 'main_library_roots';
              if (name === 'data-library-root-index') return '0';
              if (name === 'data-library-root-field') return 'path';
              return '';
            },
          };
        }
        return null;
      },
    },
  };
  assert.equal(context.handleLibrarySettingsInput(rootInputEvent), true);
  assert.equal(context.state.utility.librarySettings.draft.main_library_roots[0].path, 'E:\\Library');

  const policyInputEvent = {
    target: {
      value: 'main-1',
      closest(selector) {
        if (selector === '[data-library-settings-field]') {
          return {
            value: 'main-1',
            getAttribute(name) {
              return name === 'data-library-settings-field' ? 'preferred_main_write_root' : '';
            },
          };
        }
        return null;
      },
    },
  };
  assert.equal(context.handleLibrarySettingsInput(policyInputEvent), true);
  assert.equal(context.state.utility.librarySettings.draft.move_policy.preferred_main_write_root, 'main-1');
});

test('handleLibrarySettingsChange updates draft fields for select inputs', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  context.state.utility.librarySettings.draft = {
    version: 1,
    main_library_roots: [{ id: 'main-1', path: 'C:\\Music', layout_mode: 'artist' }],
    hoarding_library_roots: [{ id: 'hoard-1', path: 'D:\\Hoard' }],
    new_arrivals_roots: [],
    move_policy: { preferred_main_write_root: '', move_new_arrivals_to: '' },
  };

  const layoutSelectEvent = {
    target: {
      closest(selector) {
        if (selector === 'select[data-library-root-field]') {
          return {
            value: 'genre/artist',
            getAttribute(name) {
              if (name === 'data-library-root-list') return 'main_library_roots';
              if (name === 'data-library-root-index') return '0';
              if (name === 'data-library-root-field') return 'layout_mode';
              return '';
            },
          };
        }
        return null;
      },
    },
  };
  assert.equal(context.handleLibrarySettingsChange(layoutSelectEvent), true);
  assert.equal(context.state.utility.librarySettings.draft.main_library_roots[0].layout_mode, 'genre/artist');

  const movePolicySelectEvent = {
    target: {
      closest(selector) {
        if (selector === 'select[data-library-settings-field]') {
          return {
            value: 'hoard-1',
            getAttribute(name) {
              return name === 'data-library-settings-field' ? 'move_new_arrivals_to' : '';
            },
          };
        }
        return null;
      },
    },
  };
  assert.equal(context.handleLibrarySettingsChange(movePolicySelectEvent), true);
  assert.equal(context.state.utility.librarySettings.draft.move_policy.move_new_arrivals_to, 'hoard-1');
});

test('Library Settings no longer offers an album-rating import: scans and the watcher copy tag ratings', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;

  const markup = context.buildUtilityLibrarySettingsDetail();

  assert.doesNotMatch(markup, /Album ratings|Import ratings|data-import-album-ratings/);
  assert.equal(typeof context.importAlbumRatingsFromFileTags, 'undefined');
});

test('main library destination is automatic for one path and lists only actual paths for multiple', () => {
  const { context } = loadHelpers();
  const single = [{ id: 'main', path: '/music' }, { id: 'draft', path: '' }];
  const render = roots => context.buildLibrarySettingsPolicyButton('preferred_main_write_root', roots, '', 'Library destination', '');
  assert.match(render(single), /\/music/);
  assert.doesNotMatch(render(single), /<button|aria-haspopup/);
  const multiple = [...single, { id: 'other', path: '/other' }];
  assert.match(render(multiple), /aria-haspopup="menu"/);
  assert.match(render(multiple), /\/music/);
  assert.equal(JSON.stringify(context.buildLibrarySettingsRootOptions(multiple)), JSON.stringify([{value: 'main', label: '/music'}, {value: 'other', label: '/other'}]));
  context.state.utility.librarySettings.allowedActions['library.settings.manage'] = false;
  assert.match(render(multiple), /disabled/);
});

test('automatic move switches are UI-only and reveal destinations only while enabled', () => {
  const { context } = loadHelpers();
  const owner = context.state.utility.librarySettings;
  const roots = [{ id: 'one', path: '/one' }, { id: 'two', path: '/two' }];
  const render = () => context.buildLibraryMovePolicyRow('preferred_main_write_root', roots, '', 'Auto Move rated albums to Main library', 'Library destination', 'main');
  assert.match(render(), /role="switch" aria-checked="false"/);
  assert.doesNotMatch(render(), /data-library-policy-trigger/);
  owner.moveAutomationDraft = { preferred_main_write_root: true };
  assert.match(render(), /role="switch" aria-checked="true"/);
  assert.match(render(), /data-library-policy-trigger/);
  assert.equal(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft()).move_policy.auto_move_rated_to_main, undefined);
  owner.allowedActions['library.settings.manage'] = false;
  assert.match(render(), /disabled/);
});

test('mobile Library path actions remain read-only despite server manage permission', () => {
  const { context, calls } = loadHelpers({ isMobileClient: () => true });
  const event = { target: { closest: () => ({}) }, preventDefault() {} };
  assert.equal(context.handleLibrarySettingsClick(event), true);
  assert.equal(calls.fetches.length, 0);
  assert.equal(context.librarySettingsReadOnlyClient(), true);
  context.isMobileClient = () => false;
  assert.equal(context.librarySettingsReadOnlyClient(), false);
});

test('Library Data Corrections is the next-to-last section, defaults to Display only, and saves the chosen mode', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  context.state.utility.librarySettings.allowedActions['library.files.edit_tags'] = true;
  const markup = context.buildUtilityLibrarySettingsDetail();
  const corrections = markup.indexOf('Library data corrections');
  const sections = [...markup.matchAll(/<section/g)].map((match) => match.index);
  assert.ok(corrections > sections.at(-2) && corrections < sections.at(-1), 'only Convert rare lossless formats to follows it');
  assert.doesNotMatch(markup, /data-save-library-settings|data-reload-library-settings|Save library settings/, 'the page actions live in the Settings footer');
  assert.doesNotMatch(markup, /Album ratings/);
  assert.match(markup, /<p[^>]*>Corrects text metadata across your whole library\.<\/p>/);
  assert.match(markup, /value="display_only" data-library-metadata-corrections="display_only"\s+checked[^>]*><span>Display only<\/span>/);
  assert.match(markup, /value="write_tags" data-library-metadata-corrections="write_tags"\s+ ><span>Write in tags<\/span>/);
  // The shared radio component owns the hand cursor; radios themselves show no hover outline.
  assert.equal((markup.match(/<label class="appearance-option ui-radio-option">/g) || []).length, 4);
  const radio = { disabled: false, getAttribute: () => 'write_tags', closest: selector => (selector.includes('data-library-metadata-corrections') ? radio : null) };
  assert.equal(context.handleLibrarySettingsClick({ target: radio, preventDefault() {} }), true);
  assert.equal(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft()).metadata_corrections, 'write_tags');
});

test('Fix certain cover problems automatically is a switch of Library data corrections, on by default, and saves off', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  assert.equal(context.getLibrarySettingsDraft().cover_fixes, 'automatic');
  const section = context.buildLibraryDataCorrectionsSection(context.getLibrarySettingsDraft());
  assert.equal((section.match(/id="library-cover-fixes"/g) || []).length, 1);
  assert.match(section, /Fix certain cover problems automatically/);
  assert.ok(section.includes("<p class=\"library-settings-section-description\">When an album shows another recording's cover and its own cover is in its folder, the app uses that one. No file is written; Undo is in Cover Look Up.</p>"));
  context.document = { getElementById: () => null };
  const toggle = { id: 'library-cover-fixes', disabled: false, closest: selector => (selector.includes('#library-cover-fixes') ? toggle : null) };
  assert.equal(context.handleLibrarySettingsClick({ target: toggle, preventDefault() {} }), true);
  assert.equal(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft()).cover_fixes, 'off');
  assert.equal(context.handleLibrarySettingsClick({ target: toggle, preventDefault() {} }), true);
  assert.equal(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft()).cover_fixes, 'automatic');
  // Without the manage permission a click changes nothing.
  context.state.utility.librarySettings.allowedActions = {};
  assert.equal(context.handleLibrarySettingsClick({ target: toggle, preventDefault() {} }), true);
  assert.equal(context.getLibrarySettingsDraft().cover_fixes, 'automatic');
});

test('Convert rare lossless formats to is the last section, defaults to FLAC, says which files it affects, and saves MP3', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  const markup = context.buildUtilityLibrarySettingsDetail();
  const section = markup.slice(markup.lastIndexOf('<section'));
  assert.match(section, /Convert rare lossless formats to/);
  assert.match(section, /<p[^>]*>Used when you approve converting or splitting \.wv, \.iso\.wv, \.ape, \.tta, \.dsf or \.mdf files\. FLAC, WAV, MP3, M4A, OGG and Opus files are never converted\.<\/p>/);
  assert.match(section, /value="flac" data-library-rare-lossless-format="flac"\s+checked\s+><span>FLAC<\/span>/);
  assert.match(section, /value="mp3" data-library-rare-lossless-format="mp3"\s+ ><span>MP3 \(quality loss\)<\/span>/);
  const radio = { disabled: false, getAttribute: () => 'mp3', closest: selector => (selector.includes('data-library-rare-lossless-format') ? radio : null) };
  assert.equal(context.handleLibrarySettingsClick({ target: radio, preventDefault() {} }), true);
  assert.equal(context.serializeLibrarySettingsDraft(context.getLibrarySettingsDraft()).rare_lossless_format, 'mp3');
  // Without the manage permission both choices are visibly disabled and a click changes nothing.
  context.state.utility.librarySettings.allowedActions = {};
  const locked = context.buildLibraryRareLosslessFormatSection(context.getLibrarySettingsDraft());
  assert.equal((locked.match(/type="radio"[^>]*\sdisabled>/g) || []).length, 2);
  const flac = { disabled: true, getAttribute: () => 'flac', closest: selector => (selector.includes('data-library-rare-lossless-format') ? flac : null) };
  assert.equal(context.handleLibrarySettingsClick({ target: flac, preventDefault() {} }), true);
  assert.equal(context.getLibrarySettingsDraft().rare_lossless_format, 'mp3');
});

test('Library Data Corrections is visibly disabled without the manage permission', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  context.state.utility.librarySettings.allowedActions = {};
  const markup = context.buildLibraryDataCorrectionsSection(context.getLibrarySettingsDraft());
  assert.equal((markup.match(/type="radio"[^>]*\sdisabled>/g) || []).length, 2);
});

test('Write in tags is visibly disabled for a manager who cannot edit tags', () => {
  const { context } = loadHelpers();
  context.state.utility.librarySettings.loaded = true;
  const markup = context.buildLibraryDataCorrectionsSection(context.getLibrarySettingsDraft());
  assert.match(markup, /data-library-metadata-corrections="display_only"\s+checked\s+>/);
  assert.match(markup, /data-library-metadata-corrections="write_tags"\s+\s*disabled>/);
});

// Owner (2026-12-09): Library's actions sit in the footer Appearance uses: Refresh, then Save; no Reset, Try again or Cancel.
test('Library mounts Refresh and Save in the shared Settings footer and takes it down when not shown', () => {
  const { context } = loadHelpers();
  const mounts = [];
  let unmounts = 0;
  context.mountUtilityPageFooter = (tab, options) => mounts.push({ tab, options });
  context.unmountUtilityPageFooter = () => { unmounts += 1; };
  const owner = context.state.utility.librarySettings;
  context.state.utility.activeTab = 'integrations';
  context.state.utility.selectedIntegrationKey = 'library';
  owner.loaded = false;
  context.syncLibrarySettingsFooter();
  assert.equal(mounts.length, 0, 'no footer before the settings load');
  assert.equal(unmounts, 1);
  owner.loaded = true;
  owner.allowedActions['library.settings.manage'] = true;
  context.syncLibrarySettingsFooter();
  const { tab, options } = mounts.at(-1);
  assert.equal(tab, 'integrations');
  assert.equal(options.showReset, false);
  assert.equal(options.secondary, false);
  assert.equal(options.onRetry, undefined);
  assert.deepEqual(JSON.parse(JSON.stringify(options.leadingActions)), [{ key: 'refresh', label: 'Refresh', disabled: false, attributes: { 'data-reload-library-settings': '1' } }]);
  assert.equal(options.primary.label, 'Save');
  assert.equal(options.primary.attributes['data-save-library-settings'], '1');
  assert.equal(options.canSave, true);
  owner.saveBusy = true;
  context.syncLibrarySettingsFooter();
  assert.equal(mounts.at(-1).options.primary.label, 'Saving…');
  assert.equal(mounts.at(-1).options.canSave, false);
  assert.equal(mounts.at(-1).options.leadingActions[0].disabled, true);
  context.state.utility.selectedIntegrationKey = 'lastfm';
  context.syncLibrarySettingsFooter();
  assert.equal(unmounts, 2, 'another integration takes the footer down');
});

test('a root held for overlapping another root by folder identity shows a warning naming both folders', async () => {
  const { context } = loadHelpers();
  await context.loadUtilityLibrarySettings(true);
  const owner = context.ensureLibrarySettingsState();
  assert.equal(context.buildUtilityLibrarySettingsDetail().includes('data-on-page-alert="warning"'), false);
  owner.settings.hoarding_library_roots = [{ id: 'hoard-1', path: 'M:\\Music <All>', layout_mode: 'artist' }];
  owner.heldRoots = [{ root_id: 'hoard-1', overlaps_root_id: 'main-1' }];
  const html = context.buildUtilityLibrarySettingsDetail();
  assert.match(html, /data-on-page-alert="warning"/);
  assert.match(html, /Library folder not scanned/);
  assert.ok(html.includes('M:\\Music &lt;All&gt; is the same folder as C:\\Music, or inside it, under another path.'));
});
