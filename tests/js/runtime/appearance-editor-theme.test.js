const test = require('node:test');
const assert = require('node:assert/strict');
const api = require('../../../music_app/static/js/appearance-backgrounds.js');

const preference = (changes = {}) => ({
  main_surface_color: null, panel_background_color: null,
  palette_id: 'steelblue', panel_index: 0, player_override: null, ...changes,
});

function element() {
  const styles = new Map(), attributes = new Map(), children = new Map(), listeners = new Map();
  return {
    styles, attributes, listeners, dataset: {}, children: [], innerHTML: '', value: '',
    appendChild(child) { this.children.push(child); return child; },
    insertAdjacentHTML(_position, markup) { this.innerHTML += markup; },
    style: {
      setProperty: (key, value) => styles.set(key, value),
      removeProperty: key => styles.delete(key),
    },
    setAttribute: (key, value) => attributes.set(key, value),
    getAttribute: key => attributes.get(key) ?? null,
    hasAttribute: key => attributes.has(key),
    removeAttribute: key => attributes.delete(key),
    addEventListener: (name, listener) => listeners.set(name, listener),
    querySelector(selector) {
      if (!children.has(selector)) children.set(selector, element());
      return children.get(selector);
    },
    querySelectorAll: () => [],
    closest() { return this; },
    remove() {},
  };
}

async function mounted(method, initial = preference(), saveResponse, client = {}) {
  const root = element(), host = element();
  const document = {
    documentElement: root, addEventListener() {}, createElement: () => element(),
    getElementById: id => id === 'appearance-bootstrap' ? { textContent: JSON.stringify(initial) }
      : (id === 'utility-modal-footer' ? client.dialogFooter ?? null : null),
  };
  const window = {
    // The runtime gallery owns these components; the Album page previews receive them from the window.
    buildGalleryCardHtml: config => `<section class="album-card" data-library-sources="${config.sourceCategories.join(' ')}">${config.artboxHtml}</section>`,
    buildAlbumArtboxHtml: config => `<span class="album-artbox">${config.coverHtml}</span>`,
    buildTrackModalCoverSourceBadge: source => `<span class="cover-source-badge is-${source}"></span>`,
    ...client,
    location: { href: 'https://music.test/', origin: 'https://music.test' },
    addEventListener() {}, confirm: () => true,
    fetch: async (_url, options) => {
      const data = options.method === 'GET'
        ? { ...initial, csrf_token: 'owned-test-session' }
        : await (saveResponse ? saveResponse(JSON.parse(options.body)) : JSON.parse(options.body));
      return { ok: true, status: 200, redirected: false, json: async () => data };
    },
  };
  const instance = api.installBrowser(window, document);
  assert.equal(await instance.load(), true);
  instance[method](host);
  assert.match(host.innerHTML, /class="appearance-background-editor /);
  const editorSelector = { mountAlerts: '.appearance-alerts', mountAlbumPage: '.appearance-album-page' }[method] || '.appearance-background-editor';
  return {
    instance, root, host, editor: host.querySelector(editorSelector),
    preview: host.querySelector('.appearance-background-editor').querySelector(method === 'mount' ? '[data-background-preview]' : '[data-player-live-preview]'),
  };
}

test('responsive appearance retains Main elements live preview across sections until Cancel', async () => {
  let breakpointChanged;
  const { instance, root } = await mounted('mount', preference(), undefined, {
    AlbumHavenDevicePreferences: { profile: () => 'mobile' },
    matchMedia: () => ({ addEventListener: (_event, listener) => { breakpointChanged = listener; } }),
  });
  instance.controller.setDeviceSectionMode('custom');
  instance.controller.setPalette('paper');
  instance.controller.setActiveSection('album-page');
  assert.equal(instance.controller.getState().dirty, true);
  breakpointChanged();
  assert.equal(root.getAttribute('data-appearance-palette'), 'paper');
  instance.controller.cancel();
  assert.equal(root.getAttribute('data-appearance-palette'), 'steelblue');
});

test('an open appearance editor follows the client profile across the breakpoint', async () => {
  let profile = 'web_desktop', breakpointChanged;
  const { instance } = await mounted('mount', preference(), undefined, {
    AlbumHavenDevicePreferences: { profile: () => profile },
    matchMedia: () => ({ addEventListener: (_event, listener) => { breakpointChanged = listener; } }),
  });
  profile = 'mobile';
  breakpointChanged();
  assert.equal(instance.controller.getState().activeDeviceProfile, 'mobile');
  instance.controller.setDeviceSectionMode('custom');
  instance.controller.setPalette('paper');
  profile = 'web_desktop';
  breakpointChanged();
  assert.equal(instance.controller.getState().activeDeviceProfile, 'web_desktop');
  assert.equal(instance.controller.getState().draft.palette_id, 'steelblue');
  profile = 'mobile';
  breakpointChanged();
  assert.equal(instance.controller.getState().draft.palette_id, 'paper', 'resizing retains the mobile draft');
});

function assertEditorTheme(preview, draft) {
  const effective = api.resolveAppearance(draft);
  assert.equal(preview.styles.get('--appearance-main-surface'), effective.main, 'Preview main must follow its draft');
  assert.equal(preview.styles.get('--appearance-panel-background'), effective.panel, 'Preview panels must follow its draft');
  for (const [token, color] of Object.entries(effective.tokens)) {
    assert.equal(preview.styles.get('--appearance-' + token), color, `Preview ${token} must use the draft palette`);
  }
  assert.equal(preview.getAttribute('data-appearance-mode'), effective.mode);
  assert.equal(preview.getAttribute('data-appearance-palette'), draft.palette_id);
}

function assertSavedEditor(editor) {
  assert.deepEqual([...editor.styles], [], 'The editor inherits the saved app theme without local draft overrides');
  assert.equal(editor.getAttribute('data-appearance-palette'), null);
  assert.equal(editor.getAttribute('data-appearance-mode'), null);
}

for (const method of ['mount', 'mountSeekbar']) {
  const name = method === 'mount' ? 'Backgrounds' : 'Seekbar';

  test(`${name} preview follows draft palettes; only Main elements recolors the app`, async () => {
    const { instance, root, editor, preview } = await mounted(method);
    const savedRoot = [...root.styles];
    assertEditorTheme(preview, preference());
    assertSavedEditor(editor);
    for (const palette_id of ['black', 'paper']) {
      instance.controller.setPalette(palette_id);
      for (const panel_index of [0, 1, 2]) {
        instance.controller.setPanelIndex(panel_index);
        const draft = preference({ palette_id, panel_index });
        assertEditorTheme(preview, draft);
        assertSavedEditor(editor);
        assert.ok(api.contrastRatio(preview.styles.get('--appearance-ink'), preview.styles.get('--appearance-main-surface')) >= 4.5);
        if (method === 'mount') {
          assert.equal(root.getAttribute('data-appearance-palette'), palette_id);
          assert.equal(root.styles.get('--appearance-main-surface'), api.resolveAppearance(draft).main);
        } else {
          assert.deepEqual([...root.styles], savedRoot, 'Player drafts stay in their preview');
          assert.equal(root.getAttribute('data-appearance-palette'), 'steelblue');
        }
        assert.equal(instance.controller.getState().saved.palette_id, 'steelblue');
      }
    }
  });

  test(`${name} Cancel restores saved preview colors and mode without changing the app`, async () => {
    const saved = preference({ palette_id: 'black', panel_index: 2 });
    const { instance, root, editor, preview } = await mounted(method, saved);
    const savedRoot = [...root.styles];
    instance.controller.setPalette('paper');
    assert.equal(preview.getAttribute('data-appearance-mode'), 'light');
    instance.controller.cancel();
    assertEditorTheme(preview, saved);
    assertSavedEditor(editor);
    assert.equal(preview.getAttribute('data-appearance-mode'), 'dark');
    assert.deepEqual([...root.styles], savedRoot);
  });

  test(`${name} Reset previews defaults and only successful Save persists the draft`, async () => {
    let finishSave;
    const pending = new Promise(resolve => { finishSave = resolve; });
    const saved = preference({ palette_id: 'paper', panel_index: 1 });
    const { instance, root, editor, preview } = await mounted(method, saved, () => pending);
    const savedRoot = [...root.styles];
    instance.controller.reset();
    assertEditorTheme(preview, preference({ palette_id: null }));
    assertSavedEditor(editor);
    if (method === 'mount') assert.equal(root.getAttribute('data-appearance-palette'), null);
    else assert.deepEqual([...root.styles], savedRoot);
    assert.equal(instance.controller.getState().saved.palette_id, 'paper');
    instance.controller.setPalette('black');
    instance.controller.setPanelIndex(2);
    const draft = preference({ palette_id: 'black', panel_index: 2 });
    const saving = instance.controller.save();
    assertEditorTheme(preview, draft);
    assertSavedEditor(editor);
    if (method === 'mount') assert.equal(root.getAttribute('data-appearance-palette'), 'black');
    else assert.deepEqual([...root.styles], savedRoot);
    assert.equal(instance.controller.getState().saved.palette_id, 'paper');
    finishSave(draft);
    assert.equal(await saving, true);
    assertEditorTheme(preview, draft);
    assertSavedEditor(editor);
    assert.equal(root.styles.get('--appearance-main-surface'), api.resolveAppearance(draft).main);
    assert.equal(root.styles.get('--appearance-panel-background'), api.resolveAppearance(draft).panel);
    assert.equal(root.getAttribute('data-appearance-palette'), 'black');
  });
}


for (const stylePath of ['surface.start', 'controls.fill', 'handles.color']) {
  test(`mounted structured HEX ${stylePath} retains invalid text and prevents saving until corrected`, async () => {
    let saves = 0;
    const { instance, editor } = await mounted('mountSeekbar', preference(), () => { saves += 1; return preference(); });
    const input = element();
    input.setAttribute('data-player-style-hex', stylePath);
    input.value = '#BADHEX';
    editor.listeners.get('input')({ target: input });
    assert.equal(instance.controller.getState().dirty, true);
    assert.equal(instance.controller.getState().canSave, false);
    assert.ok(Object.values(instance.controller.getState().inputValues).includes('#BADHEX'));
    assert.ok(Object.keys(instance.controller.getState().errors).length > 0);
    assert.equal(instance.allowLeave(() => false), false);
    instance.controller.setPalette('paper');
    editor.listeners.get('input')({ target: { value: '45', getAttribute: () => null, hasAttribute: name => name === 'data-player-style-angle' } });
    assert.ok(Object.keys(instance.controller.getState().errors).length > 0, 'valid angle changes must retain invalid color input');
    assert.equal(await instance.controller.save(), false);
    assert.equal(saves, 0);
    input.value = '#345678';
    editor.listeners.get('input')({ target: input });
    assert.deepEqual(instance.controller.getState().errors, {});
    assert.equal(instance.controller.getState().canSave, true);
    instance.controller.cancel();
    assert.equal(instance.controller.getState().dirty, false);
    assert.equal(Object.values(instance.controller.getState().inputValues).includes('#BADHEX'), false);
  });
}

for (const otherInvalid of [null, 'surface.start', 'controls.fill']) {
  test(`Solid replaces invalid gradient End while retaining ${otherInvalid || 'no other'} errors`, async () => {
    const { instance, editor } = await mounted('mountSeekbar');
    for (const stylePath of ['surface.end', ...(otherInvalid ? [otherInvalid] : [])]) {
      const input = element();
      input.setAttribute('data-player-style-hex', stylePath);
      input.value = '#BADHEX';
      editor.listeners.get('input')({ target: input });
    }
    assert.equal(instance.controller.getState().canSave, false);
    const modeButton = {
      hasAttribute: name => name === 'data-player-surface-mode',
      getAttribute: name => name === 'data-player-surface-mode' ? 'solid' : null,
    };
    editor.listeners.get('click')({ target: { closest: () => modeButton } });
    const state = instance.controller.getState();
    assert.equal(state.draft.player_style_override.surface.mode, 'solid');
    assert.equal(state.draft.player_style_override.surface.end, state.draft.player_style_override.surface.start);
    assert.equal(state.errors['player_style_surface.end'], undefined);
    assert.equal(state.inputValues['player_style_surface.end'], state.draft.player_style_override.surface.start);
    assert.deepEqual(Object.keys(state.errors), otherInvalid ? ['player_style_' + otherInvalid] : []);
    assert.equal(state.canSave, otherInvalid === null);
    if (otherInvalid) assert.equal(state.inputValues['player_style_' + otherInvalid], '#BADHEX');
  });
}
for (const replacement of ['theme', 'history']) for (const otherError of [null, 'main_surface_color']) {
  test(`complete player ${replacement} replaces invalid background and retains ${otherError || 'no unrelated error'}`, async () => {
    const style = api.playerThemes[1].style;
    const { instance, host, editor } = await mounted('mount', preference({
      revision: 7, player_style_override: api.playerThemes[0].style, player_recent_sets: [style],
      interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null } },
      selection_accent: { enabled: true, color: '#34CA78' },
    }));
    editor.listeners.get('input')({ target: {
      value: '#BADHEX', getAttribute: key => key === 'data-player-hex' ? 'background' : null,
      hasAttribute: () => false,
    } });
    if (otherError) instance.controller.setColor(otherError, '#ALSONO');
    assert.ok(instance.controller.getState().errors.player_background);
    instance.mountSeekbar(host);
    const attribute = replacement === 'theme' ? 'data-player-theme' : 'data-player-set-index';
    const button = { hasAttribute: key => key === attribute, getAttribute: key => key === attribute ? (replacement === 'theme' ? api.playerThemes[1].id : '0') : null };
    editor.listeners.get('click')({ target: { closest: () => button } });
    const state = instance.controller.getState();
    assert.deepEqual(state.draft.player_style_override, style);
    assert.equal(state.errors.player_background, undefined);
    assert.equal(state.inputValues.player_background, state.effective.player.background);
    assert.deepEqual(Object.keys(state.errors), otherError ? [otherError] : []);
    assert.equal(state.canSave, !otherError);
    if (otherError) assert.equal(state.inputValues[otherError], '#ALSONO');
  });
}

for (const field of ['fill', 'edge']) for (const replacement of ['theme', 'history']) {
  test(`complete player ${replacement} replaces invalid waveform ${field}`, async () => {
    const style = api.playerThemes[0].style;
    const { instance, editor } = await mounted('mountSeekbar', preference({ revision: 7, interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null } }, selection_accent: { enabled: true, color: '#34CA78' }, player_recent_sets: [style] }));
    instance.controller.setWaveformColor(field, '#BADHEX');
    assert.equal(instance.controller.getState().canSave, false);
    const attribute = replacement === 'theme' ? 'data-player-theme' : 'data-player-set-index';
    const value = replacement === 'theme' ? api.playerThemes[0].id : '0';
    const button = { hasAttribute: name => name === attribute, getAttribute: name => name === attribute ? value : null };
    editor.listeners.get('click')({ target: { closest: () => button } });
    const state = instance.controller.getState();
    assert.deepEqual(state.draft.player_style_override.waveform, style.waveform);
    assert.equal(state.errors['player_' + field], undefined);
    assert.equal(state.inputValues['player_' + field], style.waveform[field]);
    assert.equal(state.canSave, true);
  });
}

for (const method of ['mount', 'mountSeekbar', 'mountSelectionAccent', 'mountAlerts', 'mountAlbumPage']) {
  test(`${method} keeps Cancel enabled for clean and changed drafts (SETTINGS-NETZERO-01)`, async () => {
    const { instance, editor } = await mounted(method);
    const cancel = editor.querySelector('.background-actions').querySelector('[data-background-cancel]');
    assert.equal(instance.controller.getState().dirty, false);
    assert.notEqual(cancel.disabled, true, 'Cancel closes Settings even with nothing to discard');
    instance.controller.setPalette('paper');
    assert.notEqual(cancel.disabled, true);
    instance.controller.cancel();
    assert.equal(instance.controller.getState().dirty, false);
    assert.notEqual(cancel.disabled, true);
  });
}

test('SETTINGS-NETZERO-01: the Settings dialog Cancel takes the close button\'s path, asking only for a real change', async () => {
  const footers = [], prompts = [];
  let closes = 0, answer = false, owner = null;
  // The close button's path: closeUtilityModal asks through the editor's leave guard and closes unless kept.
  const closeUtilityModal = () => {
    if (owner.allowLeave(message => { prompts.push(message); return answer; })) closes += 1;
  };
  // The account appearance as the server returns it today: the aggregate shape with a revision.
  const saved = preference({ revision: 2, player_style_override: null, player_recent_sets: [],
    interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null,
      button_pressed: null, item_outline: { source: 'automatic', color: null } },
    selection_accent: { enabled: true, color: '#34CA78' } });
  const { instance } = await mounted('mountAlbumPage', saved, undefined, {
    dialogFooter: element(),
    EditorPage: { mountFooter: (_host, options) => { footers.push(options); return () => {}; } },
    closeUtilityModal,
  });
  owner = instance;
  const cancel = footers.at(-1).secondary;
  assert.equal(cancel.label, 'Cancel');
  cancel.action();
  assert.deepEqual([closes, prompts.length], [1, 0], 'a clean draft closes without asking');

  instance.controller.setAlbumArtQualityAlert('disabled');
  instance.controller.setPalette('paper');
  instance.controller.setAlbumArtQualityAlert('enabled');
  instance.controller.setPalette('steelblue');
  assert.equal(instance.controller.getState().dirty, false);
  cancel.action();
  closeUtilityModal();
  assert.deepEqual([closes, prompts.length], [3, 0], 'edits that add up to the saved state close Cancel and X without asking');

  instance.controller.setAlbumArtQualityAlert('disabled');
  cancel.action();
  assert.deepEqual([closes, prompts.length], [3, 1], 'a real change asks, and Keep editing keeps Settings open');
  assert.equal(instance.controller.getState().draft.album_art_quality_alert, 'disabled', 'Keep editing keeps the draft');
  answer = true;
  cancel.action();
  assert.deepEqual([closes, prompts.length], [4, 2], 'Discard changes closes Settings');
  assert.equal(instance.controller.getState().dirty, false);
  assert.equal(instance.controller.getState().draft.album_art_quality_alert, 'enabled', 'reopening shows the saved value');
});

for (const method of ['mount', 'mountSeekbar', 'mountSelectionAccent', 'mountAlerts', 'mountAlbumPage']) {
  test(`${method} on the phone Settings page: Cancel discards in place and is disabled for a clean draft, as on main`, async () => {
    let closes = 0;
    const footers = [], dialogFooter = element();
    const { instance } = await mounted(method, preference(), undefined, {
      AlbumHavenDevicePreferences: { profile: () => 'mobile' },
      dialogFooter,
      EditorPage: { mountFooter: (_host, options) => { footers.push(options); return () => {}; } },
      closeUtilityModal: () => { closes += 1; },
    });
    const cancel = dialogFooter.querySelector('[data-background-cancel]');
    assert.equal(cancel.disabled, true, 'a clean phone draft has nothing to cancel');
    instance.controller.setDeviceSectionMode('custom');
    instance.controller.setPalette('paper');
    assert.equal(cancel.disabled, false);
    footers.at(-1).secondary.action();
    assert.equal(instance.controller.getState().dirty, false, 'the draft is discarded');
    assert.equal(closes, 0, 'the phone Settings page stays open');
    assert.equal(cancel.disabled, true);
  });
}

test('Album page preview follows the draft animation and art-quality alert switches live', async () => {
  const { instance, editor } = await mounted('mountAlbumPage');
  const preview = editor.querySelector('[data-album-page-live-preview]');
  assert.equal(preview.getAttribute('data-album-playing-row-animation'), 'enabled');
  assert.equal(preview.getAttribute('data-album-art-quality-alert'), 'enabled');
  instance.controller.setAlbumPlayingRowAnimation('disabled');
  instance.controller.setAlbumArtQualityAlert('disabled');
  assert.equal(preview.getAttribute('data-album-playing-row-animation'), 'disabled');
  assert.equal(preview.getAttribute('data-album-art-quality-alert'), 'disabled');
  instance.controller.setAlbumArtQualityAlert('enabled');
  assert.equal(preview.getAttribute('data-album-art-quality-alert'), 'enabled');
});

test('Album page preview follows the draft track table outline live', async () => {
  const { instance, editor } = await mounted('mountAlbumPage');
  const preview = editor.querySelector('[data-album-page-live-preview]');
  assert.equal(preview.getAttribute('data-album-track-table-edge'), 'enabled');
  instance.controller.setAlbumTrackTableEdge('disabled');
  assert.equal(preview.getAttribute('data-album-track-table-edge'), 'disabled');
});

test('restoring the saved recent player set leaves a clean draft with Cancel still enabled', async () => {
  const style = api.playerThemes[1].style;
  const initial = preference({ revision: 2, player_style_override: style,
    player_recent_sets: [style], waveform_recent_colors: ['#123456'],
    interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null,
      button_pressed: null, item_outline: { source: 'automatic', color: null } },
    selection_accent: { enabled: true, color: '#34CA78' } });
  const { instance, editor } = await mounted('mountSeekbar', initial);
  instance.controller.setWaveformColor('fill', '#123456');
  instance.controller.cancel();
  instance.controller.setPlayerStyle(api.playerThemes[0].style);
  instance.controller.restorePlayerSet(instance.controller.getState().playerRecentSets[0]);
  assert.equal(instance.controller.getState().dirty, false);
  assert.notEqual(editor.querySelector('.background-actions').querySelector('[data-background-cancel]').disabled, true);
});


for (const method of ['mount', 'mountSeekbar', 'mountSelectionAccent', 'mountAlerts', 'mountAlbumPage']) {
  test(method + ' renders request failures through the shared alert and clears recovery state', async () => {
    const { instance, editor } = await mounted(method);
    const notice = editor.querySelector('[data-background-request-error]');
    instance.controller.clear('Unable to save <unsafe> & retry');
    assert.equal(notice.hidden, false);
    assert.match(notice.innerHTML, /data-on-page-alert="error"/);
    assert.match(notice.innerHTML, /Unable to save &lt;unsafe&gt; &amp; retry/);
    assert.doesNotMatch(notice.innerHTML, /<unsafe>/);
    instance.controller.clear();
    assert.equal(notice.hidden, true);
    assert.equal(notice.innerHTML, '');
  });
}

test('seekbar drafts stay with their device profile and save through retained callbacks after resize', async () => {
  let profile = 'mobile', breakpointChanged;
  const { instance, host } = await mounted('mount', preference(), undefined, {
    AlbumHavenDevicePreferences: { profile: () => profile },
    matchMedia: () => ({ addEventListener: (_event, listener) => { breakpointChanged = listener; } }),
  });
  const applied = [];
  instance.mountSeekbar(host, {
    getSeekbarMode: selected => selected === 'mobile' ? 'thin' : 'default',
    applySeekbarMode: (mode, selected) => applied.push([selected, mode]),
  });
  instance.controller.setDeviceSectionMode('custom');
  instance.controller.setSeekbarMode('waveform');
  profile = 'web_desktop';
  breakpointChanged();
  assert.equal(instance.controller.getState().seekbarMode, 'default');
  assert.equal(instance.controller.getState().dirty, true);
  assert.equal(await instance.controller.save(), true);
  assert.deepEqual(applied, [['mobile', 'waveform']]);
  assert.equal(instance.controller.getState().dirty, false);
  profile = 'mobile';
  breakpointChanged();
  assert.equal(instance.controller.getState().seekbarMode, 'waveform');
  instance.controller.setSeekbarMode('thin');
  profile = 'web_desktop';
  breakpointChanged();
  instance.controller.cancel();
  profile = 'mobile';
  breakpointChanged();
  assert.equal(instance.controller.getState().seekbarMode, 'waveform');
});


test('leaving Main elements restores saved colors without persisting its live preview', async () => {
  const { instance, root } = await mounted('mount');
  instance.controller.setPalette('paper');
  assert.equal(root.getAttribute('data-appearance-palette'), 'paper');
  instance.unmount();
  assert.equal(root.getAttribute('data-appearance-palette'), 'steelblue');
  assert.equal(instance.controller.getState().saved.palette_id, 'steelblue');
});

test('bounded interaction: seekbar editor input stays bounded at the five-set player history limit', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const countedElement = () => {
      const node = element();
      let markup = '';
      Object.defineProperty(node, 'innerHTML', {
        get: () => markup,
        set(value) {
          counter.count('renderCommits');
          counter.count('markupBytes', String(value).length);
          markup = String(value);
        },
      });
      const children = new Map();
      node.querySelector = (selector) => {
        counter.count('domQueries');
        if (!children.has(selector)) children.set(selector, countedElement());
        return children.get(selector);
      };
      const { setAttribute } = node;
      node.setAttribute = (key, value) => { counter.count('domMutations'); setAttribute(key, value); };
      node.querySelectorAll = () => { counter.count('domQueries'); return []; };
      const { setProperty } = node.style;
      node.style.setProperty = (key, value) => { counter.count('domMutations'); setProperty(key, value); };
      return node;
    };
    const initial = preference({
      revision: 7,
      interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null } },
      selection_accent: { enabled: true, color: '#34CA78' },
      player_style_override: api.playerThemes[0].style,
      player_recent_sets: api.playerThemes.slice(0, cardinality).map(theme => theme.style),
    });
    const root = element(), host = element();
    const document = {
      documentElement: root, addEventListener() {}, createElement: () => countedElement(),
      getElementById: id => id === 'appearance-bootstrap' ? { textContent: JSON.stringify(initial) } : null,
    };
    const window = {
      location: { href: 'https://music.test/', origin: 'https://music.test' },
      addEventListener() {}, confirm: () => true,
      fetch: async () => {
        counter.count('requests');
        return { ok: true, status: 200, redirected: false, json: async () => ({ ...initial, csrf_token: 'owned-test-session' }) };
      },
    };
    const instance = api.installBrowser(window, document);
    assert.equal(await instance.load(), true);
    host.querySelector = (selector) => {
      if (selector !== '.appearance-background-editor') return element();
      host.editor ||= countedElement();
      return host.editor;
    };
    instance.mountSeekbar(host);
    const editor = host.editor;
    const angle = { value: '0', getAttribute: () => null, hasAttribute: name => name === 'data-player-style-angle' };
    const work = await counter.measure(() => {
      for (let step = 1; step <= 10; step += 1) {
        angle.value = String(step * 9);
        editor.listeners.get('input')({ target: angle });
      }
    });
    assert.equal(instance.controller.getState().draft.player_style_override.surface.angle, 90);
    assert.equal(instance.controller.getState().playerRecentSets.length, cardinality);
    return work;
  };
  await measureScalePair({
    id: 'js:appearance-backgrounds.js#mountSeekbar',
    small: 1,
    large: 5,
    run,
    budgets: { requests: 0, domQueries: 410, domMutations: 650, renderCommits: 30, markupBytes: 24620 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});

// Counted editor nodes: a query finds (and keeps) a child, as the editor's own markup provides, and
// replacing a node's markup drops its children, so each mount renders a new editor.
function countedEditorElement(counter) {
  const { CountedElement } = require('../helpers/counted-dom.js').createCountedDom(counter);
  return class EditorElement extends CountedElement {
    get innerHTML() { return super.innerHTML; }
    set innerHTML(value) { super.innerHTML = value; this.selectors.clear(); }
    querySelector(selector) {
      const found = super.querySelector(selector);
      if (found) return found;
      const child = new EditorElement();
      child.parentElement = this;
      this.selectors.set(selector, child);
      return child;
    }
    hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
    removeAttribute(name) { counter.count('domMutations'); delete this.attributes[name]; }
    insertAdjacentHTML(_position, markup) { counter.count('domMutations'); counter.count('markupBytes', markup.length); }
    closest(selector) { return super.closest(selector) || this; }
  };
}

// Ten color inputs into an editor mounted [mounts] times, with the account's player and waveform
// histories at their five-entry limits.
async function measureEditorColorInput(method, mounts, inputTarget) {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const counter = createInteractionCounter();
  const EditorElement = countedEditorElement(counter);
  const initial = preference({
    revision: 7,
    interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null } },
    selection_accent: { enabled: true, color: '#34CA78' },
    player_style_override: api.playerThemes[0].style,
    player_recent_sets: api.playerThemes.slice(0, 5).map(theme => theme.style),
    waveform_recent_colors: ['#112233', '#223344', '#334455', '#445566', '#556677'],
  });
  const host = new EditorElement();
  const document = {
    documentElement: new EditorElement('html'), addEventListener() {}, createElement: tag => new EditorElement(tag),
    getElementById: id => id === 'appearance-bootstrap' ? { textContent: JSON.stringify(initial) } : null,
  };
  const window = {
    location: { href: 'https://music.test/', origin: 'https://music.test' },
    addEventListener() {}, confirm: () => true,
    fetch: async () => {
      counter.count('requests');
      return { ok: true, status: 200, redirected: false, json: async () => ({ ...initial, csrf_token: 'owned-test-session' }) };
    },
  };
  const instance = api.installBrowser(window, document);
  assert.equal(await instance.load(), true);
  for (let mount = 0; mount < mounts; mount += 1) instance[method](host);
  const editor = host.querySelector('.appearance-background-editor');
  const target = new EditorElement('input', { attributes: inputTarget });
  const colors = Array.from({ length: 10 }, (_value, step) => `#${String(step).repeat(2)}A0B0`);
  const work = await counter.measure(() => {
    for (const color of colors) {
      target.value = color;
      editor.dispatch('input', { target });
    }
  });
  return { work, state: instance.controller.getState(), lastColor: colors.at(-1) };
}

test('bounded interaction: Main elements color input stays bounded after 500 editor mounts', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  await measureScalePair({
    id: 'js:appearance-backgrounds.js#mount',
    small: 1,
    large: 500,
    budgets: { requests: 0, listeners: 0, domQueries: 220, domMutations: 1690, renderCommits: 30, markupBytes: 2040 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
    async run(mounts) {
      const { work, state, lastColor } = await measureEditorColorInput('mount', mounts, { 'data-player-hex': 'fill' });
      assert.equal(state.draft.player_override.fill, lastColor);
      assert.equal(state.waveformColorUpdates.length, 5);
      assert.equal(state.playerRecentSets.length, 5);
      return work;
    },
  });
});

test('bounded interaction: Selection & Hover accent input stays bounded after 500 editor mounts', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  await measureScalePair({
    id: 'js:appearance-backgrounds.js#mountSelectionAccent',
    small: 1,
    large: 500,
    budgets: { requests: 0, listeners: 0, domQueries: 220, domMutations: 1340, renderCommits: 10, markupBytes: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
    async run(mounts) {
      const { work, state, lastColor } = await measureEditorColorInput('mountSelectionAccent', mounts, { 'data-aggregate-accent-custom': '' });
      assert.deepEqual(state.draft.selection_accent, { enabled: true, color: lastColor });
      return work;
    },
  });
});
