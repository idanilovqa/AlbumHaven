const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const sourcePath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'appearance-backgrounds.js');
const defaults = () => ({ main_surface_color: null, panel_background_color: null });
const custom = () => ({ main_surface_color: '#12ABCD', panel_background_color: '#FE019A' });
const runtime = () => require(sourcePath);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function controller(options = {}) {
  const applied = [];
  const requests = [];
  const editor = runtime().createController({
    initial: defaults(),
    request: async (method, payload) => {
      requests.push({ method, payload });
      return payload || defaults();
    },
    apply: (value) => applied.push(value),
    ...options,
  });
  return { editor, applied, requests };
}

test('color validation accepts the full RGB range and rejects malformed or injected CSS', () => {
  const { normalizeColor, colorToRgb } = runtime();
  assert.equal(normalizeColor(null), null);
  assert.equal(normalizeColor('#000000'), '#000000');
  assert.equal(normalizeColor('#FFFFFF'), '#FFFFFF');
  assert.equal(normalizeColor('#fa019b'), '#FA019B');
  assert.equal(colorToRgb('#123456'), '18, 52, 86');
  for (const invalid of ['', '#FFF', '#12345678', '#123456\n', 'red', ' #123456', '#123456;display:none', 123456]) {
    assert.throws(() => normalizeColor(invalid), TypeError);
  }
});

test('editing a valid color only changes the preview draft until save succeeds', async () => {
  const { editor, applied, requests } = controller();
  editor.setColor('main_surface_color', '#12abcd');
  editor.setColor('panel_background_color', '#fe019a');

  assert.deepEqual(editor.getState().draft, custom());
  assert.deepEqual(editor.getState().saved, defaults());
  assert.equal(editor.getState().dirty, true);
  assert.equal(editor.getState().canSave, true);
  assert.deepEqual(applied, []);
  assert.deepEqual(requests, []);

  assert.equal(await editor.save(), true);
  assert.deepEqual(requests, [{ method: 'PUT', payload: custom() }]);
  assert.deepEqual(applied, [custom()]);
  assert.deepEqual(editor.getState().saved, custom());
  assert.equal(editor.getState().dirty, false);
  assert.equal(editor.getState().canSave, false);
});

test('cancel restores saved colors and reset stays in the draft until explicitly saved', async () => {
  const { editor, applied, requests } = controller({ initial: custom() });
  editor.setColor('main_surface_color', '#000000');
  editor.cancel();
  assert.deepEqual(editor.getState().draft, custom());
  assert.equal(editor.getState().dirty, false);

  editor.reset();
  assert.deepEqual(editor.getState().draft, defaults());
  assert.deepEqual(editor.getState().saved, custom());
  assert.equal(editor.getState().canSave, true);
  assert.deepEqual(applied, []);
  assert.deepEqual(requests, []);

  editor.cancel();
  assert.deepEqual(editor.getState().draft, custom());
  editor.reset();
  assert.equal(await editor.save(), true);
  assert.deepEqual(requests, [{ method: 'PUT', payload: defaults() }]);
  assert.deepEqual(applied, [defaults()]);
});

test('invalid HEX preserves the last valid preview and blocks saving until corrected', async () => {
  const { editor, applied, requests } = controller();
  editor.setColor('main_surface_color', '#A1B2C3');
  editor.setColor('main_surface_color', '#GG0000');

  assert.equal(editor.getState().draft.main_surface_color, '#A1B2C3');
  assert.ok(editor.getState().errors.main_surface_color);
  assert.equal(editor.getState().canSave, false);
  assert.equal(await editor.save(), false);
  assert.deepEqual(requests, []);
  assert.deepEqual(applied, []);

  editor.setColor('main_surface_color', '#f109Bc');
  assert.equal(editor.getState().draft.main_surface_color, '#F109BC');
  assert.ok(!editor.getState().errors.main_surface_color);
  assert.equal(editor.getState().canSave, true);
});

test('black and white contrast extremes are calculated and a warning never blocks saving', async () => {
  assert.equal(runtime().contrastRatio('#FFFFFF', '#FFFFFF'), 1);
  assert.equal(runtime().contrastRatio('#000000', '#FFFFFF'), 21);
  const { editor, requests } = controller();
  editor.setColor('main_surface_color', '#FFFFFF');
  editor.setColor('panel_background_color', '#FFFFFF');

  assert.ok(editor.getState().warnings.length > 0);
  assert.equal(editor.getState().canSave, true);
  assert.equal(await editor.save(), true);
  assert.deepEqual(requests[0].payload, {
    main_surface_color: '#FFFFFF', panel_background_color: '#FFFFFF',
  });
});

test('failed save retains the draft and saved theme, and a retry can persist it', async () => {
  const applied = [];
  let fail = true;
  const { editor } = controller({
    request: async (_method, payload) => {
      if (fail) throw new Error('Appearance temporarily unavailable.');
      return payload;
    },
    apply: (value) => applied.push(value),
  });
  editor.setColor('main_surface_color', '#123456');

  assert.equal(await editor.save(), false);
  assert.ok(editor.getState().error);
  assert.equal(editor.getState().saving, false);
  assert.equal(editor.getState().draft.main_surface_color, '#123456');
  assert.deepEqual(editor.getState().saved, defaults());
  assert.deepEqual(applied, []);

  fail = false;
  assert.equal(await editor.save(), true);
  assert.ok(!editor.getState().error);
  assert.equal(applied.length, 1);
});

test('loading and saving expose busy states and prevent duplicate mutation', async () => {
  const pending = deferred();
  const requests = [];
  const { editor } = controller({ request: (method, payload) => {
    requests.push({ method, payload });
    return pending.promise;
  } });
  editor.setColor('main_surface_color', '#123456');
  const first = editor.save();

  assert.equal(editor.getState().saving, true);
  assert.equal(editor.getState().canSave, false);
  assert.equal(await editor.save(), false);
  assert.equal(requests.length, 1);
  pending.resolve({ main_surface_color: '#123456', panel_background_color: null });
  await first;
  assert.equal(editor.getState().saving, false);

  const loading = deferred();
  const other = controller({ request: () => loading.promise }).editor;
  const load = other.load();
  assert.equal(other.getState().loading, true);
  assert.equal(other.getState().canSave, false);
  loading.resolve(custom());
  assert.equal(await load, true);
  assert.equal(other.getState().loading, false);
  assert.deepEqual(other.getState().saved, custom());
});

test('read failure exposes retry state and successful reload restores the server preference', async () => {
  let fail = true;
  const { editor, applied } = controller({ request: async () => {
    if (fail) throw new Error('Could not load appearance.');
    return { ...custom(), csrf_token: 'session-bound-token' };
  } });

  assert.equal(await editor.load(), false);
  assert.ok(editor.getState().error);
  assert.equal(editor.getState().loading, false);
  assert.deepEqual(applied, []);

  fail = false;
  assert.equal(await editor.load(), true);
  assert.deepEqual(editor.getState().saved, custom());
  assert.deepEqual(editor.getState().draft, custom());
  assert.deepEqual(applied, [custom()]);
  assert.ok(!editor.getState().error);
});

test('theme application and sign-out cleanup only change the dedicated surface overrides', () => {
  const values = new Map([['--panel', 'existing-card-color'], ['--accent', 'existing-accent']]);
  const root = { style: {
    setProperty: (name, value) => values.set(name, value),
    removeProperty: (name) => values.delete(name),
  } };

  runtime().applyTheme(custom(), root);
  assert.equal(values.get('--appearance-main-surface'), '#12ABCD');
  assert.equal(values.get('--appearance-panel-background'), '#FE019A');
  assert.equal(values.get('--appearance-panel-background-rgb'), '254, 1, 154');
  runtime().applyTheme({ ...custom(), panel_background_color: null }, root);
  assert.equal(values.has('--appearance-panel-background'), false);
  assert.equal(values.has('--appearance-panel-background-rgb'), false);
  runtime().clearTheme(root);
  assert.deepEqual([...values], [['--panel', 'existing-card-color'], ['--accent', 'existing-accent']]);
});

function browser(fetch, initial = custom(), allowedActions = null) {
  const styles = new Map();
  const listeners = new Map();
  const document = {
    documentElement: { style: {
      setProperty: (name, value) => styles.set(name, value),
      removeProperty: (name) => styles.delete(name),
    } },
    getElementById: (id) => {
      if (id === 'appearance-bootstrap') return { textContent: JSON.stringify({ ...initial, load_error: false }) };
      if (id === 'capability-bootstrap') return { textContent: JSON.stringify({ allowed_actions: allowedActions || {} }) };
      return null;
    },
    addEventListener: (name, listener) => listeners.set(`document:${name}`, listener),
  };
  const window = {
    fetch,
    location: { href: 'https://music.test/', origin: 'https://music.test' },
    confirm: () => true,
    addEventListener: (name, listener) => listeners.set(`window:${name}`, listener),
  };
  const instance = runtime().installBrowser(window, document);
  return { instance, window, styles, listeners };
}

function response(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, redirected: false, json: async () => data };
}

test('appearance save uses its captured fetch and loaded CSRF token after a later session wrapper is installed', async () => {
  const requests = [];
  const { instance, window } = browser(async (url, options) => {
    requests.push({ url, ...options });
    return response(options.method === 'GET'
      ? { ...custom(), csrf_token: 'token-A' } : JSON.parse(options.body));
  });
  assert.equal(await instance.load(), true);

  let wrapperCalls = 0;
  const previousFetch = window.fetch;
  window.fetch = (url, options) => {
    wrapperCalls += 1;
    return previousFetch(url, {
      ...options, headers: { ...options.headers, 'X-Album-Haven-CSRF': 'token-B' },
    });
  };
  instance.controller.setColor('main_surface_color', '#123456');

  assert.equal(await instance.controller.save(), true);
  assert.equal(wrapperCalls, 0);
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, '/account/appearance');
  assert.equal(requests[1].method, 'PUT');
  assert.equal(requests[1].headers['X-Album-Haven-CSRF'], 'token-A');
  assert.equal(requests[1].credentials, 'same-origin');
  assert.deepEqual(JSON.parse(requests[1].body), { ...custom(), main_surface_color: '#123456' });
});

test('an appearance 403 clears the old theme and blocks its draft from saving under a later session', async () => {
  const requests = [];
  const { instance, styles } = browser(async (_url, options) => {
    requests.push(options);
    return options.method === 'GET'
      ? response({ ...custom(), csrf_token: 'token-A' })
      : response({ detail: 'CSRF validation failed.' }, 403);
  });
  assert.equal(await instance.load(), true);
  assert.equal(styles.get('--appearance-main-surface'), custom().main_surface_color);
  instance.controller.setColor('main_surface_color', '#123456');

  assert.equal(await instance.controller.save(), false);
  assert.deepEqual(instance.controller.getState().saved, defaults());
  assert.deepEqual(instance.controller.getState().draft, defaults());
  assert.equal(instance.controller.getState().canSave, false);
  assert.equal(instance.controller.getState().loadFailed, true);
  assert.match(instance.controller.getState().error, /session|sign|load|again/i);
  assert.equal(styles.size, 0);

  instance.controller.setColor('main_surface_color', '#ABCDEF');
  assert.equal(await instance.controller.save(), false);
  assert.deepEqual(instance.controller.getState().draft, defaults());
  assert.equal(requests.length, 2);
});

test('a background request that finds the session ended shows the session message and blocks the draft (appearanceRecovery)', async () => {
  let signedOut = false;
  const { instance, window } = browser(async (url, options = {}) => {
    if (url === '/account/appearance') return response({ ...custom(), csrf_token: 'token-A' });
    return signedOut ? response({ detail: 'Sign in required.' }, 401) : response({ ok: true });
  });
  assert.equal(await instance.load(), true);
  instance.controller.setColor('main_surface_color', '#123456');
  assert.equal(instance.controller.getState().canSave, true);

  signedOut = true;
  // A status poll, not the Save, is the first request to see the ended session.
  await window.fetch('/status', { credentials: 'same-origin' });
  assert.match(instance.controller.getState().error, /session changed or expired/);
  assert.deepEqual(instance.controller.getState().draft, defaults());
  assert.equal(instance.controller.getState().canSave, false);
  // With no editor on screen, a page that finds the session ended goes on to sign-in.
  assert.equal(instance.sessionExpired(), false);
  assert.match(instance.controller.getState().error, /session changed or expired/);
});

test('loop style permission denial preserves the session, saved theme and retryable appearance draft', async () => {
  let denied=true;const requests=[];
  const {instance,styles}=browser(async(_url,options)=>{
    requests.push(options);
    if(options.method==='GET')return response({...custom(),csrf_token:'token-A'});
    return denied?response({error:'loop_style_forbidden'},403):response(JSON.parse(options.body));
  });
  await instance.load();instance.controller.setColor('main_surface_color','#123456');
  assert.equal(await instance.controller.save(),false);
  assert.equal(instance.controller.getState().draft.main_surface_color,'#123456');
  assert.equal(instance.controller.getState().saved.main_surface_color,custom().main_surface_color);
  assert.equal(instance.controller.getState().loadFailed,false);
  assert.equal(styles.get('--appearance-main-surface'),custom().main_surface_color);
  denied=false;assert.equal(await instance.controller.save(),true);
  assert.equal(requests.at(-1).headers['X-Album-Haven-CSRF'],'token-A');
});

test('browser editor consumes live loop capability and exposes only the saved style to playback',async()=>{
  const initial={...custom(),palette_id:null,panel_index:0,player_override:null,loop_control_style:'capsule'};
  const {instance}=browser(async(_url,options)=>response(options.method==='GET'?{...initial,csrf_token:'own'}:JSON.parse(options.body)),initial);
  await instance.load();
  assert.equal(typeof instance.setLoopCreateAllowed,'function');
  let updates=0;const unsubscribe=instance.controller.subscribe(()=>{updates++;});
  instance.setLoopCreateAllowed(true);instance.setLoopCreateAllowed(true);
  assert.equal(updates,1,'unchanged status projections must not rerender the Appearance editor');
  unsubscribe();instance.controller.setLoopControlStyle('companion');
  assert.equal(instance.getSavedLoopControlStyle(),'capsule');
  assert.equal(instance.controller.getState().canChangeLoopStyle,true);
  assert.equal(await instance.controller.save(),true);
  assert.equal(instance.getSavedLoopControlStyle(),'companion');
  instance.setLoopCreateAllowed(false);instance.controller.setLoopControlStyle('capsule');
  assert.equal(instance.controller.getState().canChangeLoopStyle,false);
  assert.equal(instance.controller.getState().draft.loop_control_style,'companion');
});

test('browser editor uses the server-rendered loop capability before status polling', () => {
  const { instance } = browser(
    async () => response(custom()),
    custom(),
    { 'library.loops.create': true },
  );

  assert.equal(instance.controller.getState().canChangeLoopStyle, true);
});

test('a stale failing appearance response cannot clear a newly loaded session while its body resolves',async()=>{
  const started=deferred(),body=deferred();
  const {instance,styles}=browser(async(_url,options)=>options.method==='GET'
    ? response({...custom(),csrf_token:'current'})
    : {ok:false,status:403,redirected:false,json:()=>{started.resolve();return body.promise;}});
  await instance.load();instance.controller.setColor('main_surface_color','#123456');
  const pending=instance.controller.save();await started.promise;
  instance.clearSession();await instance.load();
  body.resolve({detail:'CSRF validation failed.'});await pending;
  assert.equal(instance.controller.getState().loadFailed,false);
  assert.equal(styles.get('--appearance-main-surface'),custom().main_surface_color);
});

for (const stage of ['response', 'body']) {
  test(`a saved response arriving after session cleanup cannot restore the prior theme (${stage})`, async () => {
    const pending = deferred();
    const entered = deferred();
    const { instance, styles } = browser(async (_url, options) => {
      if (options.method === 'GET') return response({ ...custom(), csrf_token: 'token-A' });
      if (stage === 'response') {
        entered.resolve();
        return pending.promise;
      }
      return { ...response(null), json: () => { entered.resolve(); return pending.promise; } };
    });
    assert.equal(await instance.load(), true);
    instance.controller.setColor('main_surface_color', '#123456');
    const saving = instance.controller.save();
    await entered.promise;

    instance.clearSession();
    const saved = { ...custom(), main_surface_color: '#123456' };
    pending.resolve(stage === 'response' ? response(saved) : saved);

    assert.equal(await saving, false);
    assert.deepEqual(instance.controller.getState().saved, defaults());
    assert.deepEqual(instance.controller.getState().draft, defaults());
    assert.equal(instance.controller.getState().canSave, false);
    assert.equal(styles.size, 0);
  });
}


test('automatic application outlines use the theme accent while player and custom choices remain authoritative', () => {
  const appearance = runtime();
  const effective = { tokens: { play: '#24B86B', 'waveform-fill': '#387F68', 'player-control-border': '#86EFAC', accent: '#AAAAAA' } };
  const preference = source => ({ interaction_overrides: { item_outline: { source, color: '#123456' } } });
  assert.equal(appearance.resolveInteractionOutline(preference('automatic'), effective), '#AAAAAA');
  assert.equal(appearance.resolveInteractionOutline(preference('player'), effective), '#86EFAC');
  assert.equal(appearance.resolveInteractionOutline(preference('custom'), effective), '#123456');
  assert.equal(appearance.resolveInteractionOutline(preference('theme'), effective), '#AAAAAA');
});

test('explicit selected fill overrides neutral default and reset removes the override', () => {
  const values = new Map();
  const root = { style: { setProperty: (key, value) => values.set(key, value), removeProperty: key => values.delete(key) } };
  const interaction_overrides = { item_hover: null, item_selected: '#823C68', button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null } };
  const preference = { ...defaults(), palette_id: null, panel_index: 0, player_override: null, selection_accent: { enabled: true, color: '#24B86B' }, interaction_overrides };
  runtime().applyTheme(preference, root);
  assert.equal(values.get('--selection-body-background'), '#823C68');
  runtime().applyTheme({ ...preference, interaction_overrides: { ...interaction_overrides, item_selected: null } }, root);
  assert.equal(values.has('--selection-body-background'), false);
  runtime().applyTheme(preference, root);
  runtime().clearTheme(root);
  assert.equal(values.has('--selection-body-background'), false);
});

 test('panel outline leaves theme defaults to CSS unless explicitly overridden', () => {
  const values = new Map();
  const root = { style: { setProperty: (k,v) => values.set(k,v), removeProperty: k => values.delete(k) } };
  const appearance = runtime();
  const preference = { ...defaults(), palette_id: null, panel_index: 0, player_override: null, selection_accent: { enabled: true, color: '#24B86B' }, interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null, item_outline: { source: 'automatic', color: null }, panel_outline: null } };
  for (const palette of appearance.palettes) {
    const themed = { ...preference, palette_id: palette.id };
    appearance.applyTheme(themed, root);
    assert.equal(values.has('--appearance-selected-accent'), false, 'use the shared theme-aware CSS default');
    appearance.applyTheme({ ...themed, interaction_overrides: { ...preference.interaction_overrides, panel_outline: '#AABBCC' } }, root);
    assert.equal(values.get('--appearance-selected-accent'), '#AABBCC');
  }
  appearance.applyTheme(preference, root);
  assert.equal(values.has('--appearance-selected-accent'), false);
  assert.throws(() => appearance.normalizeInteractionOverrides({ ...preference.interaction_overrides, panel_outline: 'invalid' }), TypeError);
});

test('Artist Family panel and artist states retain Appearance palette and interaction tokens', () => {
  const css = require('node:fs').readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'appearance-backgrounds.css'), 'utf8');
  const rules = Array.from(css.matchAll(/([^{}]+)\{([^{}]+)\}/g), ([, selector, declarations]) => ({ selector, declarations }));
  function hasMapping(selector, declaration) {
    assert.ok(rules.some(rule => rule.selector.includes(selector) && rule.declarations.includes(declaration)), `${selector} must map ${declaration}`);
  }
  hasMapping('.artist-family-panel)', 'background: var(--appearance-card)');
  hasMapping('.artist-family-panel)', 'border-color: var(--appearance-line)');
  hasMapping('.artist-family-panel__artist', 'background: var(--appearance-card)');
  hasMapping('.artist-family-panel__artist:hover', 'background: var(--appearance-card)');
  hasMapping('.artist-family-panel__artist.is-active', 'background: var(--appearance-card)');
  hasMapping('.artist-family-panel__artist.is-active)', 'color: var(--appearance-ink)');
  hasMapping('.artist-family-panel__artist.is-active', 'border-color: var(--appearance-play)');
  hasMapping('.artist-family-panel__artist.is-active', 'box-shadow: 0 0 0 1px color-mix(in srgb, var(--appearance-play) 30%, transparent)');
  hasMapping(":root[data-appearance-mode='light'] .artist-family-panel__artist:hover", 'inset 0 0 18px color-mix(in srgb, var(--appearance-play) 18%, transparent)');
  hasMapping(":root[data-appearance-mode='light'] .artist-family-panel__artist.is-active", 'inset 0 0 18px color-mix(in srgb, var(--appearance-play) 18%, transparent)');
  const lightActiveRules = rules.filter(rule => rule.selector.includes("[data-appearance-mode='light']") && rule.selector.includes('.artist-family-panel__artist.is-active'));
  assert.ok(lightActiveRules.some(rule => rule.declarations.includes('background: color-mix(in srgb, #4bc173 20%, transparent)')));
  assert.ok(lightActiveRules.every(rule => !/(^|[;\s])color:/.test(rule.declarations)), 'the selected name and count keep the ink of the other rows');
  const lightCountRule = lightActiveRules.find(rule => rule.selector.includes('.artist-family-panel__count'));
  assert.ok(lightCountRule?.declarations.includes('background: color-mix(in srgb, var(--appearance-card, #fff) 82%, var(--appearance-play, #4bc173))'));
  for (const token of ['--appearance-item-action-hover-background', '--appearance-item-action-pressed']) {
    const actionRules = rules.filter(rule => rule.selector.includes(":is(button, .button, [role='button'], [data-actionable])") && rule.declarations.includes(`background: var(${token}`));
    assert.ok(actionRules.length > 0);
    assert.ok(actionRules.every(rule => rule.selector.includes(':not(.artist-family-panel__artist)')), 'Artist Family navigation rows must not inherit generic action fills');
  }
});

test('the selected Artist Family name and count are readable on every light palette', () => {
  const { palettes } = require('../../../music_app/static/js/appearance-palettes.js');
  const rgb = hex => hex.slice(1).match(/../g).map(part => parseInt(part, 16));
  const mix = (over, under, share) => over.map((value, index) => value * share + under[index] * (1 - share));
  const luminance = color => color.map(value => value / 255)
    .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
    .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
  const contrast = (first, second) => {
    const [light, dark] = [luminance(first), luminance(second)].sort((a, b) => b - a);
    return (light + 0.05) / (dark + 0.05);
  };
  const light = palettes.filter(palette => palette.mode === 'light');
  assert.ok(light.length > 0);
  for (const { id, tokens } of light) {
    const [ink, card, play] = [tokens.ink, tokens.card, tokens.play].map(rgb);
    // The two fills of the light selected-row rules in appearance-backgrounds.css.
    assert.ok(contrast(ink, mix(rgb('#4bc173'), card, 0.2)) >= 7, `${id}: name on the selected fill`);
    assert.ok(contrast(ink, mix(card, play, 0.82)) >= 7, `${id}: count on its badge`);
  }
});

test('main and panel automatic hover fill uses the approved player tint and preserves explicit overrides', () => {
  const appearance = runtime();
  const effective = player => ({ tokens: { control: '#112233', 'panel-control': '#445566', 'player-surface-start': player } });
  for (const control of ['#112233', '#445566']) {
    const first = appearance.resolveActionInteractionTokens({}, effective('#FF0000'), control);
    const second = appearance.resolveActionInteractionTokens({}, effective('#0000FF'), control);
    assert.equal(first.hoverBackground, `color-mix(in srgb, #FF0000 14%, color-mix(in srgb, ${control} 85%, #EEEEEE))`);
    assert.equal(second.hoverBackground, `color-mix(in srgb, #0000FF 14%, color-mix(in srgb, ${control} 85%, #EEEEEE))`);
    assert.notEqual(second.hoverBackground, first.hoverBackground);
    assert.equal(first.pressedBackground, `color-mix(in srgb, ${control} 75%, #000000)`);
    assert.equal(appearance.resolveActionInteractionTokens({ interaction_overrides: { button_hover_background: '#123456' } }, effective('#FF0000'), control).hoverBackground, '#123456');
  }
});
