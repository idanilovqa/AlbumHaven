const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname,
  '../../../music_app/static/js/runtime/cover-lookup-modal-and-drawer.js',
);
const componentsPath = path.join(__dirname, '../../../music_app/static/js/runtime/album-details-components.js');

function loadRuntime() {
  const context = {
    document: { getElementById: () => null },
    window: {},
    state: {
      coverLookup: {
        modal: {
          orderedCoverSelections: [],
          orderedSelectionMode: false,
        },
      },
    },
    console,
    URLSearchParams,
    escapeHtml: (value) => String(value ?? ''),
    buildCoverUrl: (value) => `/cover?path=${encodeURIComponent(value)}`,
    ButtonComponent: {
      renderActionButton: () => '',
      setDisabled: (button, disabled) => { button.disabled = Boolean(disabled); },
    },
    setTimeout,
    clearTimeout,
    AbortController,
    getAlbumPathSignature: (album) => String(album?.album_id || ''),
    markAlbumCoverRefsFresh: () => {},
  };
  vm.createContext(context);
  // Album Details owns the saved-cover slots and their preview size.
  vm.runInContext(fs.readFileSync(componentsPath, 'utf8'), context, { filename: componentsPath });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return context;
}

// The client only ever holds the opaque reference the server published for a local file.
const local = (name) => ({
  key: `local:ref-${name}`,
  reference: { kind: 'local', candidate_cover_ref: `ref-${name}` },
});

require('node:test')('normal selection keeps one checked cover', () => {
  const context = loadRuntime();

  context.applyCoverLookupSelectionIntent(local('front'));
  context.applyCoverLookupSelectionIntent(local('back'));

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, false);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [local('back')],
  );
});

require('node:test')('holding the checked cover enters and exits numbered mode', () => {
  const context = loadRuntime();

  context.applyCoverLookupSelectionIntent(local('front'));
  assert.equal(context.applyCoverLookupSelectionIntent(local('front'), { held: true }), true);
  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);

  assert.equal(context.applyCoverLookupSelectionIntent(local('front'), { held: true }), true);
  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, false);
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 1);
});

require('node:test')('numbered selection caps at three and renumbers after removal', () => {
  const context = loadRuntime();
  const front = local('front');
  const back = local('back');
  const booklet = local('booklet');
  const insert = local('insert');

  context.applyCoverLookupSelectionIntent(front);
  context.applyCoverLookupSelectionIntent(front, { held: true });
  context.applyCoverLookupSelectionIntent(back);
  context.applyCoverLookupSelectionIntent(booklet);

  assert.equal(context.applyCoverLookupSelectionIntent(insert), false);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections.map((item) => item.key))),
    [front.key, back.key, booklet.key],
  );

  assert.equal(context.applyCoverLookupSelectionIntent(back), true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections.map((item) => item.key))),
    [front.key, booklet.key],
  );
  assert.equal(context.applyCoverLookupSelectionIntent(front), true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections.map((item) => item.key))),
    [booklet.key],
  );
  // Owner 2026-11-16: no cover is a valid choice, so the last ticked cover can be unticked too.
  assert.equal(context.applyCoverLookupSelectionIntent(booklet), true);
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 0);
});

require('node:test')('a single ticked cover unticks on click, and the empty choice can be saved once loaded', () => {
  const context = loadRuntime();
  const modal = context.state.coverLookup.modal;
  context.applyCoverLookupSelectionIntent(local('front'));
  assert.equal(context.applyCoverLookupSelectionIntent(local('front')), true);
  assert.equal(modal.orderedCoverSelections.length, 0);
  modal.orderedCoverBaseline = JSON.stringify([{ selection_id: 'one' }]);
  modal.orderedSelectionLoaded = false;
  assert.equal(context.hasChangedOrderedCoverSelection([]), false, 'nothing to clear before the saved selection loads');
  modal.orderedSelectionLoaded = true;
  assert.equal(context.hasChangedOrderedCoverSelection([]), true);
  modal.orderedCoverBaseline = '[]';
  assert.equal(context.hasChangedOrderedCoverSelection([]), false, 'already no cover');
});

require('node:test')('loading saved covers keeps server order and opaque save references', async () => {
  const context = loadRuntime();
  const album = { album_id: 72 };
  context.fetch = async (url) => {
    assert.equal(url, '/albums/72/selected-covers');
    return {
      ok: true,
      json: async () => ({
        ok: true,
        selected_covers_revision: 7,
        current_cover_token: 'a'.repeat(64),
        selected_covers: [
          { selection_id: 'front', kind: 'local', candidate_cover_ref: 'ref-front' },
          {
            selection_id: 'remote',
            kind: 'remote',
            candidate_id: 'candidate-2',
            candidate_generation: '5eb06241-b890-41ac-9df4-2f2f51b91f1c',
            url: 'https://images.example/cover.jpg',
          },
        ],
      }),
    };
  };

  assert.equal(await context.loadOrderedCoverSelectionForAlbum(album), true);
  assert.equal(context.state.coverLookup.modal.orderedCoversRevision, 7);
  assert.equal(context.state.coverLookup.modal.currentCoverToken, 'a'.repeat(64));
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [
      { key: 'local:ref-front', reference: { selection_id: 'front' } },
      { key: 'remote:candidate-2', reference: { selection_id: 'remote' } },
    ],
  );
  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
});

require('node:test')('ordered Save sends revision and reuses its mutation UUID after an uncertain response', async () => {
  const context = loadRuntime();
  const calls = [];
  let attempt = 0;
  context.crypto = { randomUUID: () => '1d7ddf55-2af0-4fea-83a2-18b73398a89a' };
  context.showToast = () => {};
  context.closeCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    album: {
      album_id: 72,
      selected_covers_album_id: 72,
      selected_covers_library_id: 23,
    },
    orderedCoversRevision: 4,
    orderedCoverSelections: [
      local('front'),
      {
        key: 'remote:candidate-2',
        reference: {
          kind: 'remote',
          candidate_id: 'candidate-2',
          candidate_generation: '5eb06241-b890-41ac-9df4-2f2f51b91f1c',
        },
      },
    ],
    saving: false,
  };
  context.fetch = async (url, options) => {
    calls.push({ url, body: JSON.parse(options.body) });
    // Until the server confirms, the album keeps its saved covers (owner 2026-11-18).
    assert.equal(context.state.coverLookup.modal.album.selected_covers, undefined);
    attempt += 1;
    if (attempt === 1) {
      return {
        ok: false,
        json: async () => ({
          ok: false,
          persisted: null,
          error: 'Save confirmation was interrupted. Retry the same request to check its outcome.',
        }),
      };
    }
    return {
      ok: true,
      json: async () => ({
        ok: true,
        selected_covers_revision: 5,
        selected_covers: [
          { selection_id: 'front-id', kind: 'local' },
          { selection_id: 'remote-id', kind: 'remote' },
        ],
      }),
    };
  };

  assert.equal(await context.saveOrderedCoverSelection(), false);
  assert.equal(context.state.coverLookup.modal.album.selected_covers, undefined);
  assert.equal(context.state.coverLookup.modal.orderedCoverMutationId, calls[0].body.mutation_id);
  assert.equal(await context.saveOrderedCoverSelection(), true);

  assert.equal(calls.length, 2);
  assert.equal(calls[0].url, '/albums/72/selected-covers');
  assert.deepEqual(calls[0].body, {
    expected_revision: 4,
    mutation_id: '1d7ddf55-2af0-4fea-83a2-18b73398a89a',
    references: [
      { kind: 'local', candidate_cover_ref: 'ref-front' },
      {
        kind: 'remote',
        candidate_id: 'candidate-2',
        candidate_generation: '5eb06241-b890-41ac-9df4-2f2f51b91f1c',
      },
    ],
  });
  assert.equal(calls[1].body.mutation_id, calls[0].body.mutation_id);
  assert.equal(context.state.coverLookup.modal.orderedCoversRevision, 5);
  assert.equal(context.state.coverLookup.modal.orderedCoverMutationId, '');
  assert.deepEqual(
    context.state.coverLookup.modal.album.selected_covers.map((item) => item.image_url),
    [
      '/cover?library_id=23&album_id=72&selection_id=front-id',
      '/cover?library_id=23&album_id=72&selection_id=remote-id',
    ],
  );
});

require('node:test')('ordered Save from a lookup notification names it and shows Art chosen from the server', async () => {
  const context = loadRuntime();
  const marked = [];
  const rendered = [];
  context.crypto = { randomUUID: () => '0b4c7a7e-4f7d-4b8e-9f43-3c6b5d0e9a11' };
  context.closeCoverLookupModal = () => {};
  context.markCoverLookupTaskActionTaken = (taskId, album, options) => marked.push({ taskId, album, options });
  context.renderCoverLookupDrawer = (options) => rendered.push(options);
  const album = { album_id: 72, selected_covers_album_id: 72 };
  context.state.coverLookup.tasks = [{ id: 'lookup-1', status: 'completed' }];
  context.state.coverLookup.modal = {
    album,
    taskId: 'lookup-1',
    orderedCoversRevision: 0,
    orderedSelectionLoaded: true,
    orderedCoverBaseline: '[]',
    orderedCoverSelections: [{
      key: 'remote:candidate-2',
      reference: { kind: 'remote', candidate_id: 'candidate-2', candidate_generation: 'lookup-1' },
    }],
    saving: false,
  };
  const bodies = [];
  context.fetch = async (_url, options) => {
    bodies.push(JSON.parse(options.body));
    return {
      ok: true,
      json: async () => ({
        ok: true,
        selected_covers_revision: 1,
        selected_covers: [{ selection_id: 'remote-id', kind: 'remote', source: 'spotify', lookup_task_id: 'lookup-1' }],
        lookup_task: { id: 'lookup-1', notification_action_taken: true },
      }),
    };
  };

  assert.equal(await context.saveOrderedCoverSelection(), true);
  assert.equal(bodies[0].lookup_task_id, 'lookup-1', 'the save names the lookup it answers');
  assert.equal(marked.length, 1);
  assert.equal(marked[0].taskId, 'lookup-1');
  assert.equal(marked[0].album, album);
  assert.equal(marked[0].options.persist, false, 'the server already persisted Art chosen');
  assert.deepEqual(JSON.parse(JSON.stringify(rendered)), [{ taskIds: ['lookup-1'] }]);
});

require('node:test')('Cover Lookup cards show saved order and dim only unselected cards at the limit', () => {
  const context = loadRuntime();
  context.state.coverLookup.modal = {
    orderedSelectionMode: true,
    orderedCoverSelections: [local('front'), local('back'), local('booklet')],
    selectedRemoteId: '',
    pendingLocalPath: '',
    pendingPastedImageId: '',
    activeLocalSelectionPath: '',
    localCovers: [],
    otherArt: [],
  };

  const selected = context.buildCoverLookupCard({ candidate_cover_ref: 'ref-front' });
  const limited = context.buildCoverLookupCard({ candidate_cover_ref: 'ref-insert' });

  assert.match(selected, /data-cover-selection-key="local:ref-front"/);
  assert.match(selected, /cover-lookup-art-check[^>]*>1</);
  assert.doesNotMatch(selected, /is-selection-limited/);
  assert.match(limited, /is-selection-limited/);
  assert.match(limited, /aria-disabled="true"/);
  assert.match(limited, /tabindex="-1"/);
  assert.doesNotMatch(limited, /cover-lookup-art-check/);
});

require('node:test')('existing local and remote card actions produce backend reference selectors', () => {
  const context = loadRuntime();
  context.state.coverLookup.modal = {
    orderedCoverSelections: [],
    orderedSelectionMode: false,
    possibleMatches: [{
      id: 'candidate-2',
      display_only: false,
      _coverLookupGeneration: '5eb06241-b890-41ac-9df4-2f2f51b91f1c',
      url: 'https://images.example/cover.jpg',
    }],
    localCovers: [],
    otherArt: [],
  };

  context.selectLocalCoverFromLookup('ref-front');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [local('front')],
  );

  context.selectRemoteCoverFromLookup('candidate-2');
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [{
      key: 'remote:candidate-2',
      reference: {
        kind: 'remote',
        candidate_id: 'candidate-2',
        candidate_generation: '5eb06241-b890-41ac-9df4-2f2f51b91f1c',
      },
    }],
  );
});

// Owner 2026-12-05: one cover saves exactly as on main (single-cover save, optimistic close); only a stack of
// two or three covers, a change to a saved stack, or "no cover" uses the ordered selection.
function routedSave(modal) {
  const context = loadRuntime();
  const calls = [];
  context.state.coverLookup.modal = {
    orderedSelectionLoaded: true,
    orderedCoverBaseline: '[]',
    pendingPastedImageId: '',
    selectedRemoteId: '',
    ...modal,
  };
  context.saveOrderedCoverSelection = async () => { calls.push('ordered'); };
  context.saveLocalCoverFromLookup = async (ref) => { calls.push(`local:${ref}`); };
  context.saveRemoteCoverFromLookup = async () => { calls.push('remote'); };
  return { context, calls };
}

const remote = (id) => ({
  key: `remote:${id}`,
  reference: { kind: 'remote', candidate_id: id, candidate_generation: '5eb06241-b890-41ac-9df4-2f2f51b91f1c' },
});

require('node:test')('footer Save of one local cover uses the single-cover save, not the ordered selection', async () => {
  const { context, calls } = routedSave({ orderedCoverSelections: [local('front')], pendingLocalRef: 'ref-front' });
  await context.saveCoverFromLookup();
  assert.deepEqual(calls, ['local:ref-front']);
});

require('node:test')('footer Save of one online cover uses the single-cover save', async () => {
  const { context, calls } = routedSave({ orderedCoverSelections: [remote('candidate-2')], selectedRemoteId: 'candidate-2' });
  await context.saveCoverFromLookup();
  assert.deepEqual(calls, ['remote']);
});

require('node:test')('footer Save of a two-cover stack, a change to a saved stack, or no cover uses the ordered selection', async () => {
  for (const modal of [
    { orderedCoverSelections: [local('front'), local('back')], orderedSelectionMode: true },
    { orderedCoverSelections: [local('front')], savedCoverStackSize: 2, orderedCoverBaseline: '[{"selection_id":"a"},{"selection_id":"b"}]' },
    { orderedCoverSelections: [], orderedCoverBaseline: '[{"selection_id":"a"}]' },
  ]) {
    const { context, calls } = routedSave(modal);
    await context.saveCoverFromLookup();
    assert.deepEqual(calls, ['ordered'], JSON.stringify(modal));
  }
});

require('node:test')('a reopened album with one saved cover is ticked by the gallery card, a saved stack by its order', async () => {
  for (const [saved, shown] of [
    [[{ selection_id: 'front', kind: 'local', candidate_cover_ref: 'ref-cover-jpg' }], []],
    [[
      { selection_id: 'front', kind: 'local', candidate_cover_ref: 'ref-front' },
      { selection_id: 'back', kind: 'local', candidate_cover_ref: 'ref-back' },
    ], ['local:ref-front', 'local:ref-back']],
  ]) {
    const context = loadRuntime();
    context.fetch = async () => ({ ok: true, json: async () => ({ ok: true, selected_covers_revision: 3, selected_covers: saved }) });
    const album = { album_id: 72 };
    context.state.coverLookup.modal = { album, orderedCoverSelections: [], orderedCoverBaseline: '[]' };
    assert.equal(await context.loadOrderedCoverSelectionForAlbum(album), true);
    const modal = context.state.coverLookup.modal;
    assert.deepEqual(JSON.parse(JSON.stringify(modal.orderedCoverSelections.map((item) => item.key))), shown);
    assert.equal(modal.savedCoverStackSize, saved.length);
    assert.equal(modal.orderedCoversRevision, 3);
  }
});

// Owner report 2026-12-09: the lookup renders before the saved selection names its files, so it renders again once
// they are known, and says until then that they are not.
require('node:test')('reading the saved selection marks its cards pending, then renders them again', async () => {
  const context = loadRuntime();
  let rendered = 0;
  let pendingWhileReading = null;
  context.renderCoverLookupModal = () => { rendered += 1; };
  const album = { album_id: 72 };
  context.state.coverLookup.modal = { album, orderedCoverSelections: [], orderedCoverBaseline: '[]' };
  context.fetch = async () => {
    pendingWhileReading = context.state.coverLookup.modal.savedCoverCardsPending;
    return { ok: true, json: async () => ({ ok: true, selected_covers_revision: 1, selected_covers: [] }) };
  };
  assert.equal(await context.loadOrderedCoverSelectionForAlbum(album), true);
  assert.equal(pendingWhileReading, true);
  assert.equal(context.state.coverLookup.modal.savedCoverCardsPending, false);
  assert.equal(rendered, 1);
});

require('node:test')('a choice made while the saved selection loads is kept', async () => {
  const context = loadRuntime();
  const album = { album_id: 72 };
  context.fetch = async () => ({ ok: true, json: async () => ({ ok: true, selected_covers_revision: 1, selected_covers: [] }) });
  context.state.coverLookup.modal = { album, orderedCoverSelections: [local('other-art')], orderedCoverBaseline: '[]' };
  await context.loadOrderedCoverSelectionForAlbum(album);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections.map((item) => item.key))),
    ['local:ref-other-art'],
  );
  assert.equal(context.hasChangedOrderedCoverSelection(context.state.coverLookup.modal.orderedCoverSelections), true);
});

require('node:test')('an unchanged selection saves nothing, whatever other card state remains', async () => {
  const context = loadRuntime();
  const requests = [];
  context.fetch = async (url) => { requests.push(url); return { ok: true, json: async () => ({ ok: true }) }; };
  context.isCoverLookupLocalMutationPending = () => false;
  const front = local('front');
  context.state.coverLookup.modal = {
    orderedSelectionLoaded: true,
    orderedCoverSelections: [front],
    orderedCoverBaseline: context.orderedCoverSelectionSignature([front]),
    pendingPastedImageId: '',
    pendingLocalPath: front.reference.path,
    selectedRemoteId: 'stale-candidate',
  };

  await context.saveCoverFromLookup();

  assert.deepEqual(requests, []);
});

require('node:test')('a pick made before the album cover selection loads cannot be saved', async () => {
  const context = loadRuntime();
  const saveButton = {};
  const requests = [];
  context.document = { getElementById: (id) => (id === 'cover-lookup-save-remote-button' ? saveButton : null) };
  context.getCoverLookupModalElements = () => ({ overlay: { querySelectorAll: () => [] } });
  context.isCoverLookupLocalMutationPending = () => false;
  context.fetch = async (url) => { requests.push(url); return { ok: true, json: async () => ({ ok: true }) }; };
  Object.assign(context.state.coverLookup.modal, {
    orderedSelectionLoaded: false, orderedCoverSelections: [], orderedCoverBaseline: '[]',
    selectedRemoteId: 'candidate-2', pendingLocalRef: 'ref-front', pendingPastedImageId: '', saving: false,
  });

  context.syncCoverLookupSaveButton();
  await context.saveCoverFromLookup();

  assert.equal(saveButton.disabled, true);
  assert.deepEqual(requests, [], 'no other save exists to fall back to');
});

require('node:test')('a cover selection that cannot load explains why Save is unavailable', async () => {
  const context = loadRuntime();
  let rendered = 0;
  const album = { album_id: 72 };
  context.renderCoverLookupModal = () => { rendered += 1; };
  context.state.coverLookup.modal = { album };
  context.fetch = async () => ({ ok: false, json: async () => ({ ok: false, error: 'unavailable' }) });

  assert.equal(await context.loadOrderedCoverSelectionForAlbum(album), false);
  assert.match(context.state.coverLookup.modal.statusText, /could not be loaded/);
  assert.equal(context.state.coverLookup.modal.statusTone, 'error');
  assert.equal(rendered, 1);
});

require('node:test')('selection sync numbers selected cards and marks only remaining cards limited', () => {
  const createCard = (key) => {
    const classes = new Set();
    let check = null;
    const preview = { appendChild(value) { check = value; } };
    const label = { textContent: '' };
    return {
      classes,
      getAttribute(name) { return name === 'data-cover-selection-key' ? key : ''; },
      attributes: {},
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
      classList: { toggle(name, value) { value ? classes.add(name) : classes.delete(name); } },
      querySelector(selector) {
        if (selector === '.cover-lookup-art-check') return check;
        if (selector === '.cover-lookup-art-preview') return preview;
        if (selector === '.cover-lookup-art-action-label') return label;
        return null;
      },
      label,
      get check() { return check; },
    };
  };
  const selected = createCard(local('front').key);
  const limited = createCard(local('insert').key);
  const modal = {
    hidden: false,
    querySelectorAll(selector) {
      return selector === '[data-cover-selection-key]' ? [selected, limited] : [];
    },
  };
  const context = loadRuntime();
  context.document = {
    getElementById: (id) => id === 'cover-lookup-modal' ? modal : null,
    createElement: () => ({ className: '', innerHTML: '', remove() {} }),
  };
  context.state.coverLookup.modal = {
    orderedSelectionMode: true,
    orderedCoverSelections: [local('front'), local('back'), local('booklet')],
  };

  context.syncCoverLookupSelectionUi();

  assert.equal(selected.check.innerHTML, '1');
  assert.equal(selected.classes.has('is-active'), true);
  assert.equal(selected.classes.has('is-selection-limited'), false);
  assert.equal(selected.label.textContent, 'Selected 1');
  assert.equal(limited.check, null);
  assert.equal(limited.classes.has('is-selection-limited'), true);
  assert.equal(limited.attributes['aria-disabled'], 'true');
  assert.equal(limited.attributes.tabindex, '-1');
});

// Main's single-cover marking: a picked local card carries data-cover-lookup-local-active, a staged pasted image
// is then the only choice, and clicking the only ticked cover again ticks nothing.
function singleSelectionCards() {
  const createCard = (attributes) => {
    const classes = new Set();
    let check = null;
    const label = { textContent: '' };
    const card = {
      attributes: { ...attributes },
      classes,
      label,
      getAttribute(name) { return this.attributes[name] ?? null; },
      hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name); },
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
      classList: {
        toggle(name, value) { value ? classes.add(name) : classes.delete(name); },
        contains(name) { return classes.has(name); },
      },
      querySelector(selector) {
        if (selector === '.cover-lookup-art-check') return check;
        if (selector === '.cover-lookup-art-preview') return { appendChild(value) { check = value; value.remove = () => { check = null; }; } };
        if (selector === '.cover-lookup-art-action-label') return label;
        return null;
      },
    };
    return card;
  };
  const saved = createCard({
    'data-select-local-cover': 'ref-cover', 'data-cover-selection-key': 'local:ref-cover', 'data-cover-lookup-local-active': '1',
  });
  const front = createCard({ 'data-select-local-cover': 'ref-front', 'data-cover-selection-key': 'local:ref-front' });
  const pasted = createCard({ 'data-select-pasted-cover': 'paste-1', 'data-cover-selection-key': 'pasted:paste-1' });
  const groups = {
    '[data-select-local-cover]': [saved, front],
    '[data-select-pasted-cover]': [pasted],
  };
  const context = loadRuntime();
  context.document = {
    getElementById: (id) => id === 'cover-lookup-modal'
      ? { hidden: false, querySelectorAll: (selector) => groups[selector] || [] }
      : null,
    createElement: () => ({ className: '', innerHTML: '', remove() {} }),
  };
  context.getCoverLookupActiveLocalRef = () => 'ref-cover';
  context.isSuggestedCoverLookupCard = () => false;
  return { context, saved, front, pasted };
}

require('node:test')('one picked cover is marked exactly as on main, and a staged pasted image replaces it', () => {
  const { context, saved, front, pasted } = singleSelectionCards();

  context.selectLocalCoverFromLookup('ref-front');
  assert.equal(front.attributes['data-cover-lookup-local-active'], '1');
  assert.equal(front.classes.has('is-active'), true);
  assert.equal(front.label.textContent, 'Selected');
  assert.equal(saved.classes.has('is-active'), false);
  assert.equal(saved.hasAttribute('data-cover-lookup-local-active'), false);

  context.selectPastedCoverFromLookup('paste-1');
  assert.equal(pasted.classes.has('is-active'), true);
  assert.equal(front.classes.has('is-active'), false);
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 0);
});

require('node:test')('clicking the only ticked cover again leaves no card selected', () => {
  const { context, saved, front } = singleSelectionCards();

  context.selectLocalCoverFromLookup('ref-front');
  context.selectLocalCoverFromLookup('ref-front');

  assert.equal(front.classes.has('is-active'), false);
  assert.equal(saved.classes.has('is-active'), false);
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, '');
});

// Owner 2026-11-16 ("clicking the only ticked cover unticks it"), reported again 2026-12-09: the album's current
// cover opens ticked before it is a recorded choice, and its first click must untick it, not record it.
require('node:test')('the first click on the cover ticked when Cover Look Up opens unticks it', () => {
  const { context, saved, front } = singleSelectionCards();
  context.syncCoverLookupSelectionUi();
  assert.equal(saved.classes.has('is-active'), true);

  context.selectLocalCoverFromLookup('ref-cover');

  assert.equal(saved.classes.has('is-active'), false);
  assert.equal(front.classes.has('is-active'), false);
  assert.equal(context.state.coverLookup.modal.noCoverChosen, true);
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, '');
  assert.deepEqual(selectionKeys(context), []);

  context.selectLocalCoverFromLookup('ref-cover');
  assert.equal(saved.classes.has('is-active'), true);
  assert.equal(context.state.coverLookup.modal.noCoverChosen, false);
});

// Owner 2026-12-09: the rule follows what is shown. A cover the app chose automatically that opens ticked (blue)
// unticks on its first click; a cover shown only as the suggestion (green outline) is ticked by its first click.
require('node:test')('a cover the app chose automatically that opens ticked unticks on its first click', () => {
  const { context, saved } = singleSelectionCards();
  context.state.coverLookup.modal.album = { cover_selection_origin: 'automatic' };
  context.syncCoverLookupSelectionUi();
  assert.equal(saved.classes.has('is-active'), true);

  context.selectLocalCoverFromLookup('ref-cover');

  assert.equal(saved.classes.has('is-active'), false);
  assert.equal(context.state.coverLookup.modal.noCoverChosen, true);
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, '');
});

require('node:test')('a cover shown only as the suggestion is ticked by its first click', () => {
  const context = loadRuntime();
  Object.assign(context.state.coverLookup.modal, {
    album: { cover_selection_origin: 'automatic' },
    activeLocalSelectionRef: 'ref-cover',
    suggestedRemoteId: 'best',
    selectedRemoteId: '',
    candidateGeneration: 'search-1',
    possibleMatches: [{ id: 'best', url: 'https://covers.test/best.jpg', _coverLookupGeneration: 'search-1' }],
  });
  context.isSelectableRemoteCoverCandidate = () => true;
  context.buildTrackPathSignature = () => '';

  context.selectRemoteCoverFromLookup('best');

  assert.equal(context.state.coverLookup.modal.noCoverChosen, false);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'best');
  assert.deepEqual(selectionKeys(context), ['remote:best']);
});

require('node:test')('a long press ending numbered mode on the opening cover checkmarks it instead of unticking it', () => {
  const { context, saved } = singleSelectionCards();
  const entry = { key: 'local:ref-cover', reference: { kind: 'local', candidate_cover_ref: 'ref-cover' } };
  const holdSaved = () => context.applyCoverLookupSelectionIntent(entry, {
    held: true, chooseSingle: () => context.chooseCoverLookupCard(saved),
  });

  assert.equal(holdSaved(), true);
  context.applyCoverLookupSelectionIntent(entry);
  assert.deepEqual(selectionKeys(context), []);
  assert.equal(holdSaved(), true);

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, false);
  assert.equal(context.state.coverLookup.modal.noCoverChosen, false);
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, 'ref-cover');
  assert.equal(saved.classes.has('is-active'), true);
});

require('node:test')('the first click on an online cover already ticked when Cover Look Up opens unticks it', () => {
  const context = loadRuntime();
  Object.assign(context.state.coverLookup.modal, {
    selectedRemoteId: 'best',
    candidateGeneration: 'search-1',
    possibleMatches: [{ id: 'best', url: 'https://covers.test/best.jpg', _coverLookupGeneration: 'search-1' }],
  });
  context.isSelectableRemoteCoverCandidate = () => true;
  context.buildTrackPathSignature = () => '';

  context.selectRemoteCoverFromLookup('best');

  assert.equal(context.state.coverLookup.modal.noCoverChosen, true);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  assert.deepEqual(selectionKeys(context), []);
});

require('node:test')('footer Save after a deletion applied its replacement uses the single-cover save, as on main', async () => {
  const { context, calls } = routedSave({
    orderedCoverSelections: [], pendingLocalRef: 'ref-next', fallbackLocalSelectionPending: true,
  });
  context.isCoverLookupMutationBlockingControls = () => false;
  context.getCoverLookupActiveLocalRef = () => 'ref-next';
  await context.saveCoverFromLookup();
  assert.deepEqual(calls, ['local:ref-next']);
});

require('node:test')('selection limit uses the card-local disabled treatment', () => {
  const css = fs.readFileSync(path.join(
    __dirname,
    '../../../music_app/static/css/runtime/cover-lookup-modal.css',
  ), 'utf8');
  assert.match(
    css,
    /\.cover-lookup-art-card\.is-selection-limited\s*\{[^}]*opacity:\s*0\.38;[^}]*filter:\s*grayscale\(0\.85\)[^}]*cursor:\s*not-allowed;[^}]*\}/s,
  );
});

require('node:test')('saved ordered covers seed synchronously before the refresh request', () => {
  const context = loadRuntime();
  const album = {
    selected_covers_loaded: true,
    selected_covers_revision: 9,
    selected_covers: [
      { selection_id: 'front', kind: 'local', path: 'C:/Music/Album/front.jpg', image_url: '/cover/front' },
      { selection_id: 'back', kind: 'local', path: 'C:/Music/Album/back.jpg', image_url: '/cover/back' },
    ],
  };

  assert.equal(context.seedOrderedCoverSelectionFromAlbum(album), true);
  assert.equal(context.state.coverLookup.modal.orderedSelectionLoaded, true);
  assert.equal(context.state.coverLookup.modal.orderedCoversRevision, 9);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections.map(item => item.reference))),
    [{ selection_id: 'front' }, { selection_id: 'back' }],
  );
});

require('node:test')('Save enables only when ordered references change', () => {
  const context = loadRuntime();
  const saveButton = {};
  const front = local('front');
  const back = local('back');
  context.document = {
    getElementById: (id) => (id === 'cover-lookup-save-remote-button' ? saveButton : null),
  };
  context.getCoverLookupModalElements = () => ({ overlay: { querySelectorAll: () => [] } });
  context.isCoverLookupLocalMutationPending = () => false;
  context.state.coverLookup.tasks = [];
  Object.assign(context.state.coverLookup.modal, {
    orderedCoverSelections: [front],
    orderedCoverBaseline: context.orderedCoverSelectionSignature([front]),
    orderedSelectionMode: false,
    selectedRemoteId: '',
    pendingPastedImageId: '',
    saving: false,
  });

  context.syncCoverLookupSaveButton();
  assert.equal(saveButton.disabled, true);
  context.state.coverLookup.modal.orderedSelectionMode = true;
  context.syncCoverLookupSaveButton();
  assert.equal(saveButton.disabled, true);
  context.state.coverLookup.modal.orderedCoverSelections = [front, back];
  context.syncCoverLookupSaveButton();
  assert.equal(saveButton.disabled, false);
});

require('node:test')('loaded ordered selection ignores other card state', () => {
  const context = loadRuntime();
  const saveButton = {};
  const front = local('front');
  context.document = {
    getElementById: (id) => (id === 'cover-lookup-save-remote-button' ? saveButton : null),
  };
  context.getCoverLookupModalElements = () => ({ overlay: { querySelectorAll: () => [] } });
  context.isCoverLookupLocalMutationPending = () => false;
  context.state.coverLookup.tasks = [];
  Object.assign(context.state.coverLookup.modal, {
    orderedSelectionLoaded: true,
    orderedCoverSelections: [front],
    orderedCoverBaseline: context.orderedCoverSelectionSignature([front]),
    selectedRemoteId: 'stale-candidate',
    pendingPastedImageId: '',
    saving: false,
  });

  context.syncCoverLookupSaveButton();

  assert.equal(saveButton.disabled, true);
});

require('node:test')('holding a nested preview control does not change ordered selection', () => {
  const listeners = {};
  const card = {
    classList: { contains: () => true },
    getAttribute: () => local('front').key,
  };
  const previewButton = {
    closest(selector) {
      return selector === '[data-cover-selection-key]' ? card : previewButton;
    },
  };
  const overlay = {
    dataset: {},
    addEventListener(type, listener) { listeners[type] = listener; },
  };
  const context = loadRuntime();
  let timerStarted = false;
  context.window.setTimeout = () => { timerStarted = true; };
  context.window.clearTimeout = () => {};

  context.bindCoverLookupOrderedSelectionHold(overlay);
  listeners.pointerdown({
    button: 0,
    isPrimary: true,
    pointerId: 2,
    clientX: 10,
    clientY: 10,
    target: previewButton,
  });

  assert.equal(timerStarted, false);
  assert.deepEqual(context.state.coverLookup.modal.orderedCoverSelections, []);
});

require('node:test')('holding an active legacy cover seeds numbered mode with retain-current authority', () => {
  const listeners = {};
  const card = {
    classList: { contains: (name) => name === 'is-active' },
    getAttribute(name) {
      return ({
        'data-cover-selection-key': 'local:C:/Music/Album/front.jpg',
        'data-select-local-cover': 'C:/Music/Album/front.jpg',
      })[name] || '';
    },
  };
  const overlay = {
    dataset: {},
    addEventListener(type, listener) { listeners[type] = listener; },
  };
  const context = loadRuntime();
  context.window.setTimeout = (callback) => { callback(); return 1; };
  context.window.clearTimeout = () => {};
  context.state.coverLookup.modal = {
    currentCoverToken: 'a'.repeat(64),
    orderedCoverSelections: [],
    orderedSelectionMode: false,
  };

  context.bindCoverLookupOrderedSelectionHold(overlay);
  listeners.pointerdown({
    button: 0,
    isPrimary: true,
    pointerId: 4,
    clientX: 10,
    clientY: 10,
    target: {
      closest: (selector) => (selector === '[data-cover-selection-key]' ? card : null),
    },
  });

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [{
      key: 'local:C:/Music/Album/front.jpg',
      reference: { retain_current: true, expected_primary: 'a'.repeat(64) },
    }],
  );
  assert.equal(context.consumeCoverLookupHeldSelectionClick(card), true);
  assert.equal(context.consumeCoverLookupHeldSelectionClick(card), false);
});

require('node:test')('keyboard hold does not swallow the next intentional card activation', () => {
  const listeners = {};
  const card = {
    classList: { contains: (name) => name === 'is-active' },
    getAttribute: () => local('front').key,
    click() {},
  };
  const overlay = {
    dataset: {},
    addEventListener(type, listener) { listeners[type] = listener; },
  };
  const context = loadRuntime();
  context.window.setTimeout = (callback) => { callback(); return 1; };
  context.window.clearTimeout = () => {};
  context.state.coverLookup.modal = {
    orderedCoverSelections: [local('front')],
    orderedSelectionMode: false,
    suppressOrderedSelectionClickKey: '',
  };
  const event = {
    key: ' ',
    repeat: false,
    preventDefault() {},
    target: { closest: (selector) => (selector === '[data-cover-selection-key]' ? card : null) },
  };

  context.bindCoverLookupOrderedSelectionHold(overlay);
  listeners.keydown(event);
  listeners.keyup(event);

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
  assert.equal(context.state.coverLookup.modal.suppressOrderedSelectionClickKey, '');
});

const plain = (value) => JSON.parse(JSON.stringify(value));
const selectionKeys = (context) => plain(context.state.coverLookup.modal.orderedCoverSelections.map((item) => item.key));

// A LOCAL card as the gallery renders it: its selection key and the file its click selects.
function localCard(name, active = false) {
  const attributes = {
    'data-cover-selection-key': local(name).key,
    'data-select-local-cover': local(name).reference.candidate_cover_ref,
  };
  return {
    classList: { contains: (className) => className === 'is-active' && active },
    getAttribute: (attribute) => attributes[attribute] || '',
    click() {},
  };
}

// Binds the long-press gesture to a fake overlay whose hold timer runs only when the test says so.
function bindHoldGesture(context) {
  const listeners = {};
  const timers = [];
  context.window.setTimeout = (callback) => timers.push(callback);
  context.window.clearTimeout = () => {};
  context.bindCoverLookupOrderedSelectionHold({
    dataset: {},
    addEventListener(type, listener) { listeners[type] = listener; },
  });
  const pointer = (card, timeStamp) => ({
    button: 0,
    isPrimary: true,
    pointerId: 1,
    clientX: 10,
    clientY: 10,
    timeStamp,
    target: { closest: (selector) => (selector === '[data-cover-selection-key]' ? card : null) },
  });
  return {
    down: (card, timeStamp) => listeners.pointerdown(pointer(card, timeStamp)),
    up: (card, timeStamp) => listeners.pointerup(pointer(card, timeStamp)),
    runHoldTimer: () => timers.splice(0).forEach((callback) => callback()),
  };
}

require('node:test')('a long press numbers the pressed cover from no checkmark, its own checkmark, or another one', () => {
  for (const [label, before] of [
    ['no cover selected', []],
    ['the pressed cover checkmarked', [local('front')]],
    ['another cover checkmarked', [local('back')]],
  ]) {
    const context = loadRuntime();
    context.state.coverLookup.modal.orderedCoverSelections = before;
    context.state.coverLookup.modal.noCoverChosen = !before.length;

    assert.equal(context.applyCoverLookupSelectionIntent(local('front'), { held: true }), true, label);

    assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true, label);
    assert.deepEqual(selectionKeys(context), [local('front').key], label);
    assert.equal(context.state.coverLookup.modal.noCoverChosen, false, label);
  }
});

// Owner report 2026-12-09: with 1 and 2 numbered, deselecting 2 and long-pressing 1 unticked 1 and checkmarked the
// first cover on the page, because the single-cover marks still followed the last click (the deselected 2).
require('node:test')('a long press on the only number left, or on any cover with none left, checkmarks exactly that cover', () => {
  for (const [label, numbered] of [
    ['only the pressed cover numbered', ['front']],
    ['no cover numbered', []],
  ]) {
    const context = loadRuntime();
    const modal = context.state.coverLookup.modal;
    context.applyCoverLookupSelectionIntent(local('back'));
    context.applyCoverLookupSelectionIntent(local('back'), { held: true });
    for (const name of numbered) context.selectLocalCoverFromLookup(local(name).reference.candidate_cover_ref);
    // Deselecting #2 by clicking it leaves the clicked file as the last local pick.
    context.selectLocalCoverFromLookup(local('back').reference.candidate_cover_ref);
    assert.deepEqual(selectionKeys(context), numbered.map((name) => local(name).key), label);
    assert.equal(modal.pendingLocalRef, 'ref-back', label);

    assert.equal(context.applyCoverLookupSelectionIntent(local('front'), {
      held: true,
      chooseSingle: () => context.chooseCoverLookupCard(localCard('front')),
    }), true, label);

    assert.equal(modal.orderedSelectionMode, false, label);
    assert.deepEqual(selectionKeys(context), [local('front').key], label);
    assert.equal(modal.pendingLocalRef, 'ref-front', `${label}: the single-cover mark and Save follow the pressed cover`);
    assert.equal(modal.noCoverChosen, false, label);
  }
});

require('node:test')('a long press with several numbers, or on another cover beside the last number, changes nothing', () => {
  const context = loadRuntime();
  context.applyCoverLookupSelectionIntent(local('front'));
  context.applyCoverLookupSelectionIntent(local('front'), { held: true });
  context.applyCoverLookupSelectionIntent(local('back'));
  assert.equal(context.applyCoverLookupSelectionIntent(local('front'), { held: true }), false);
  assert.equal(context.applyCoverLookupSelectionIntent(local('booklet'), { held: true }), false);
  context.applyCoverLookupSelectionIntent(local('back'));
  assert.equal(context.applyCoverLookupSelectionIntent(local('booklet'), { held: true }), false);
  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
  assert.deepEqual(selectionKeys(context), [local('front').key]);
});

require('node:test')('a long press on an unselected card numbers it through the gesture', () => {
  const context = loadRuntime();
  const gesture = bindHoldGesture(context);
  context.applyCoverLookupSelectionIntent(local('back'));

  gesture.down(localCard('front'), 1000);
  gesture.runHoldTimer();
  gesture.up(localCard('front'), 1700);

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
  assert.deepEqual(selectionKeys(context), [local('front').key]);
  assert.equal(context.consumeCoverLookupHeldSelectionClick(localCard('front')), true, 'its own click is swallowed');
});

// Owner report 2026-12-09: under CPU load a click sometimes took several tries. The hold timer ran before the quick
// release was handled, so the click became a long press and its click was swallowed.
require('node:test')('a quick release handled after the hold timer is still a click', () => {
  const context = loadRuntime();
  const gesture = bindHoldGesture(context);
  context.applyCoverLookupSelectionIntent(local('back'));
  const before = plain(context.state.coverLookup.modal);

  gesture.down(localCard('front'), 1000);
  gesture.runHoldTimer();
  gesture.up(localCard('front'), 1120);

  assert.deepEqual(plain(context.state.coverLookup.modal), { ...before, suppressOrderedSelectionClickKey: '' });
  assert.equal(context.consumeCoverLookupHeldSelectionClick(localCard('front')), false, 'the click goes through');
});

require('node:test')('a long press whose hold timer was starved applies on release', () => {
  const context = loadRuntime();
  const gesture = bindHoldGesture(context);
  context.applyCoverLookupSelectionIntent(local('front'));

  gesture.down(localCard('front', true), 1000);
  gesture.up(localCard('front', true), 1600);

  assert.equal(context.state.coverLookup.modal.orderedSelectionMode, true);
  assert.deepEqual(selectionKeys(context), [local('front').key]);
  assert.equal(context.consumeCoverLookupHeldSelectionClick(localCard('front')), true);
});

require('node:test')('a long press whose click never reached its card does not swallow the next click', () => {
  const context = loadRuntime();
  const gesture = bindHoldGesture(context);
  context.applyCoverLookupSelectionIntent(local('front'));

  gesture.down(localCard('front', true), 1000);
  gesture.runHoldTimer();
  gesture.up(localCard('front', true), 1700);
  // The release's click landed elsewhere; the next press on the same card is an ordinary click.
  gesture.down(localCard('front', true), 5000);
  gesture.up(localCard('front', true), 5100);

  assert.equal(context.consumeCoverLookupHeldSelectionClick(localCard('front')), false);
});

require('node:test')('a saved selection stays on the exact file even when another file has the same bytes', () => {
  // Owner 2026-11-15/16 (Dragonland, Holy War): 3 covers selected but #1 (cover.jpg, a byte copy of
  // Covers/Front.jpg) had no card. Selected files are never hidden or replaced by an identical file.
  const context = loadRuntime();
  const modal = context.state.coverLookup.modal;
  context.seedOrderedCoverSelectionFromAlbum({ selected_covers_loaded: true, selected_covers: [
    { selection_id: 'one', kind: 'local', candidate_cover_ref: 'ref-cover' },
    { selection_id: 'two', kind: 'local', candidate_cover_ref: 'ref-cover-existing-1' },
  ] });
  context.applyCoverLookupGalleryPayload({
    active_cover_ref: 'ref-cover',
    selected_source_cover_ref: 'ref-covers-front',
    local_covers: [
      { candidate_cover_ref: 'ref-cover', is_active: true, cover_revision: 'r' },
      { candidate_cover_ref: 'ref-covers-front', cover_revision: 'r' },
      { candidate_cover_ref: 'ref-cover-existing-1' },
    ],
    other_art: [],
  });

  // Every file keeps its own card, in the listing's sorted order (no sizes, so by path).
  assert.deepEqual(modal.localCovers.map((cover) => cover.candidate_cover_ref), [
    'ref-cover', 'ref-cover-existing-1', 'ref-covers-front',
  ]);
  assert.deepEqual(modal.orderedCoverSelections.map((item) => item.key),
    ['local:ref-cover', 'local:ref-cover-existing-1']);
  context.applyCoverLookupSelectionIntent({ key: 'local:ref-cover', reference: {} });
  assert.deepEqual(modal.orderedCoverSelections.map((item) => item.key),
    ['local:ref-cover-existing-1']);
});

// Owner 2026-11-18: a Save that hung, then a closed and reopened Cover Look Up, showed an empty
// cover as selected, and the gallery card and Album Details never changed after a real save.
function savingRuntime() {
  const context = loadRuntime();
  const views = { patched: [], cards: [], details: [], toasts: [], closed: 0, timers: [] };
  context.crypto = { randomUUID: () => '7c1d2a8e-1d0b-4c43-9b8e-2f6a3c5d4e10' };
  context.showToast = (message) => views.toasts.push(message);
  context.closeCoverLookupModal = () => { views.closed += 1; };
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.getAlbumTrackPaths = (album) => new Set((album?.tracks || []).map((track) => track.path));
  context.getUpdatedAlbumForTrackPaths = (albums) => albums[0];
  context.patchVisibleAlbumsByTrackPath = (albums) => views.patched.push(albums[0]);
  context.refreshRenderedAlbumCoverOnly = (album) => views.cards.push(album);
  context.updateTrackModalIfStillShowingAlbum = (_original, albums) => views.details.push(albums[0]);
  context.setTimeout = (callback, ms) => { views.timers.push({ callback, ms }); return views.timers.length; };
  context.clearTimeout = () => {};
  const saved = [{ selection_id: 'old-front', kind: 'local', image_url: '/cover?library_id=23&album_id=72&selection_id=old-front' }];
  const album = {
    album_id: 72, selected_covers_album_id: 72, selected_covers_library_id: 23,
    selected_covers_loaded: true, selected_covers_revision: 4,
    selected_covers: saved.map((slot) => ({ ...slot })),
    tracks: [{ path: 'synthetic/track-1.flac' }],
  };
  context.state.coverLookup.modal = {
    album,
    orderedCoversRevision: 4,
    orderedSelectionLoaded: true,
    orderedCoverBaseline: JSON.stringify([{ selection_id: 'old-front' }]),
    orderedCoverSelections: [{
      key: 'remote:candidate-2',
      reference: { kind: 'remote', candidate_id: 'candidate-2', candidate_generation: 'lookup-1' },
    }],
    saving: false,
  };
  const reopen = () => vm.runInContext('coverLookupModalSession += 1', context);
  return { context, views, album, saved, reopen };
}

require('node:test')('an unconfirmed save never becomes the selected cover, even after Cover Look Up reopens', async () => {
  const { context, views, album, saved, reopen } = savingRuntime();
  let answer;
  context.fetch = () => new Promise((resolve) => { answer = resolve; });

  const saving = context.saveOrderedCoverSelection();
  assert.equal(context.state.coverLookup.modal.saving, true);
  assert.deepEqual(JSON.parse(JSON.stringify(album.selected_covers)), saved, 'still the saved cover while saving');

  // The owner closes and reopens Cover Look Up while the save is still running.
  reopen();
  context.state.coverLookup.modal.saving = false;
  assert.equal(context.seedOrderedCoverSelectionFromAlbum(album), true);
  // One saved cover is marked by the gallery's own card (owner, 2026-12-05), never by the unfinished choice.
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.modal.orderedCoverSelections)),
    [],
    'the reopened dialog does not select the unfinished cover',
  );
  assert.equal(context.state.coverLookup.modal.savedCoverStackSize, 1);

  answer({ ok: false, json: async () => ({ ok: false, error: 'Cover selection is temporarily unavailable. Retry the same request.' }) });
  assert.equal(await saving, false);
  assert.deepEqual(JSON.parse(JSON.stringify(album.selected_covers)), saved);
  assert.deepEqual(views.cards, [], 'no view shows a cover that was not saved');
  assert.equal(views.closed, 0, 'the reopened dialog stays open');
  assert.deepEqual(views.toasts, ['Cover selection is temporarily unavailable. Retry the same request.']);
});

require('node:test')('a save that never answers stops at its deadline with a readable failure', async () => {
  const { context, views, album, saved } = savingRuntime();
  let signal;
  context.fetch = (_url, options) => new Promise((_resolve, reject) => {
    signal = options.signal;
    signal.addEventListener('abort', () => reject(new Error('The operation was aborted.')));
  });

  const saving = context.saveOrderedCoverSelection();
  assert.equal(views.timers.length, 1);
  assert.ok(views.timers[0].ms >= 30000, 'slow but working saves still finish');
  views.timers[0].callback();
  assert.equal(await saving, false);

  const modal = context.state.coverLookup.modal;
  assert.equal(signal.aborted, true);
  assert.equal(modal.saving, false, 'the dialog no longer says Saving');
  assert.match(modal.statusText, /took too long.*Reopen Cover Look Up to see whether it was saved/);
  assert.equal(modal.statusTone, 'error');
  assert.deepEqual(views.toasts, [modal.statusText]);
  assert.ok(modal.orderedCoverMutationId, 'a retry can replay the same request');
  assert.deepEqual(JSON.parse(JSON.stringify(album.selected_covers)), saved);
});

require('node:test')('a confirmed save shows the saved cover on the gallery card, Album Details and every view at once', async () => {
  const { context, views, album } = savingRuntime();
  context.fetch = async () => ({
    ok: true,
    json: async () => ({
      ok: true, selected_cover_ref: 'cover-jpg', selected_covers_revision: 5,
      selected_covers: [{ selection_id: 'new-front', kind: 'local' }],
    }),
  });
  const dropped = [];
  context.window.AlbumHavenAppCopy = { forgetCovers: (references) => dropped.push([...references]) };

  assert.equal(await context.saveOrderedCoverSelection(), true);
  assert.deepEqual(dropped, [['cover-jpg']], 'the offline copy drops its older pictures of the saved file');
  const saved = '/cover?library_id=23&album_id=72&selection_id=new-front';
  assert.equal(album.selected_covers[0].image_url, saved, 'the lightbox opens the full image');
  // Owner 2026-12-07: the artbox loaded the full original (a large scan) for a long time after a save.
  assert.equal(context.state.coverLookup.optimisticAlbumCovers['72'].src, `${saved}&size=480`,
    'every cover view draws the saved file at the size the stack and the gallery show');
  // Owner 2026-12-07: a copy of the album read before the save (a gallery view) never shows the older covers again.
  const staleCopy = { album_id: 72, selected_covers_loaded: true, selected_covers_revision: 4, selected_covers: [
    { selection_id: 'old-front', image_url: '/cover?library_id=23&album_id=72&selection_id=old-front' }] };
  assert.deepEqual(context.resolveAlbumDetailsCoverSlots(staleCopy).map((slot) => slot.selectionId), ['new-front']);
  assert.equal(views.cards.length, 1, 'gallery card');
  assert.equal(views.details.length, 1, 'Album Details');
  assert.equal(views.patched.length, 1, 'gallery groups and other views of the album');
  assert.equal(views.closed, 1);
});

require('node:test')('a save confirmed after Cover Look Up reopened updates the album and leaves the new dialog alone', async () => {
  const { context, views, album, reopen } = savingRuntime();
  let answer;
  context.fetch = () => new Promise((resolve) => { answer = resolve; });
  const saving = context.saveOrderedCoverSelection();
  reopen();
  const reopened = { ...context.state.coverLookup.modal, saving: false, orderedCoversRevision: 4 };
  context.state.coverLookup.modal = reopened;
  answer({
    ok: true,
    json: async () => ({ ok: true, selected_covers_revision: 5, selected_covers: [{ selection_id: 'new-front', kind: 'local' }] }),
  });

  assert.equal(await saving, true);
  assert.equal(album.selected_covers_revision, 5);
  assert.equal(views.cards.length, 1, 'the gallery card still updates');
  assert.equal(views.closed, 0, 'the reopened dialog is not closed by the earlier save');
  assert.equal(reopened.orderedCoversRevision, 4);
});

for (const confirmed of [true, false]) {
  // Owner 2026-11-22: "Saving a cover from the service still freezes on Saving".
  require('node:test')(`a ${confirmed ? 'confirmed' : 'failed'} save ends when a refresh replaced the album object meanwhile`, async () => {
    const { context, views, album } = savingRuntime();
    let answer;
    context.fetch = () => new Promise((resolve) => { answer = resolve; });
    const saving = context.saveOrderedCoverSelection();
    const refreshed = { ...album, selected_covers: album.selected_covers.map((slot) => ({ ...slot })) };
    context.state.coverLookup.modal.album = refreshed;
    answer({
      ok: confirmed,
      json: async () => (confirmed
        ? { ok: true, selected_covers_revision: 5, selected_covers: [{ selection_id: 'new-front', kind: 'local' }] }
        : { ok: false, error: 'The cover was saved, but its display could not refresh.' }),
    });

    assert.equal(await saving, confirmed);
    const { modal } = context.state.coverLookup;
    assert.equal(modal.saving, false, 'the button leaves "Saving"');
    if (confirmed) {
      assert.equal(views.closed, 1);
      assert.equal(refreshed.selected_covers_revision, 5, 'the album now on screen gets the saved cover');
    } else {
      assert.equal(modal.statusText, 'The cover was saved, but its display could not refresh.');
    }
  });
}

// Watcher FTC-COVERS-063 (CI 47606264367): after a three-cover save the album kept its old cover_ref, so the second
// artbox's Cover Look Up still greyed the replaced front-scan.jpg as "In the first artbox". Like the single-cover
// save, the ordered save takes the album's saved cover from the server's updated album.
require('node:test')('a three-cover save updates the album cover that Cover Look Up treats as in use', async () => {
  const context = loadRuntime();
  context.crypto = { randomUUID: () => '7f0e3a52-8d61-4c1f-a4c9-0d8e2b9f6a31' };
  context.closeCoverLookupModal = () => {};
  context.buildTrackPathSignature = () => '';
  context.refreshCoverLookupAlbumArtwork = () => {};
  const album = { album_id: 72, selected_covers_album_id: 72, cover_ref: 'ref-front-scan', cover_revision: 'old' };
  const release = { ...album };
  context.state.modalReleases = [release];
  context.state.modalReleaseIndex = 0;
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = {
    album,
    taskId: '',
    orderedCoversRevision: 0,
    orderedSelectionLoaded: true,
    orderedCoverBaseline: '[]',
    orderedCoverSelections: [local('first-a'), local('first-b'), local('first-c')],
    saving: false,
  };
  context.fetch = async () => ({
    ok: true,
    json: async () => ({
      ok: true,
      selected_covers_revision: 1,
      selected_covers: ['a', 'b', 'c'].map((id) => ({ selection_id: `first-${id}`, kind: 'local' })),
      updated_album: { album_id: 72, cover_ref: 'ref-first-a', cover_revision: 'new' },
    }),
  });

  assert.equal(await context.saveOrderedCoverSelection(), true);
  for (const saved of [album, release]) {
    assert.equal(saved.cover_ref, 'ref-first-a', 'the replaced cover is no longer the album cover');
    assert.equal(saved.cover_revision, 'new');
    assert.equal(saved.selected_covers.length, 3);
  }
});

// FTC-COVERS-019P, run 50936223650: each opening of Cover Look Up redrew all of Album Details with the same covers.
require('node:test')('reading saved covers Album Details already shows redraws nothing; another selection draws once', async () => {
  const context = loadRuntime();
  const cover = {};
  let redraws = 0;
  context.document.getElementById = (id) => (id === 'track-modal-cover' ? cover : null);
  context.renderTrackModalRelease = (album) => {
    redraws += 1;
    context.rememberDrawnAlbumDetailsCovers?.(cover, album);
  };
  const album = { album_id: 72, cover_ref: 'ref-front', selected_covers_library_id: 23 };
  context.state.modalReleases = [album];
  context.state.modalReleaseIndex = 0;
  let answer = { ok: true, selected_covers_revision: 7, selected_covers: [{ selection_id: 'front', kind: 'local' }] };
  context.fetch = async () => ({ ok: true, json: async () => JSON.parse(JSON.stringify(answer)) });
  context.state.coverLookup.modal = { album, orderedCoverSelections: [], orderedCoverBaseline: '[]' };

  await context.loadOrderedCoverSelectionForAlbum(album);
  assert.equal(redraws, 1, 'the first read brings the covers');
  for (let opening = 0; opening < 5; opening += 1) await context.loadOrderedCoverSelectionForAlbum(album);
  assert.equal(redraws, 1, 'five more openings read the same covers');

  answer = { ...answer, selected_covers_revision: 8, selected_covers: [{ selection_id: 'back', kind: 'local' }] };
  await context.loadOrderedCoverSelectionForAlbum(album);
  assert.equal(redraws, 2, 'a selection saved elsewhere is drawn');

  // The album's own cover changed with nothing drawn since: the next read draws it.
  album.cover_ref = 'ref-back';
  await context.loadOrderedCoverSelectionForAlbum(album);
  assert.equal(redraws, 3);
  // The page keeps its last redraws, so a press that met one can name it.
  assert.deepEqual([...context.window.__ALBUM_HAVEN_ALBUM_DETAILS_REDRAWS__].map(({ changed }) => changed), [true, true, true]);
});
