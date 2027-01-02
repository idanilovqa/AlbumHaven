const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
function setup() {
  const nodes = new Map();
  for (const id of ['app-form-modal', 'app-form-title', 'app-form-content', 'app-form-error', 'app-form-cancel', 'app-form-submit']) nodes.set(id, { hidden: true, disabled: false, style: {}, listeners: new Map(), addEventListener(name, fn) { this.listeners.set(name, fn); }, removeEventListener(name) { this.listeners.delete(name); }, focus() {}, querySelectorAll() { return []; } });
  const focus = [];
  const document = { addEventListener() {}, removeEventListener() {}, getElementById: id => nodes.get(id), activeElement: { focus: options => focus.push(options) } };
  const context = vm.createContext({ document, window: {}, Promise });
  vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/browser-dialog-helpers.js'), 'utf8'), context);
  const fire = (id, name) => nodes.get(id).listeners.get(name)?.({ preventDefault() {}, stopPropagation() {} });
  return { context, nodes, focus, fire };
}

test('shared form keeps unavailable submission disabled through navigation and ignores closed-owner controls', async () => {
  const h = setup(); let controls, calls = 0;
  const pending = h.context.showAppFormDialog({ submitEnabled: false,
    onMount(_content, value) { controls = value; }, onSubmit() { calls++; return 'chosen'; } });
  assert.equal(h.nodes.get('app-form-submit').disabled, true);
  await h.fire('app-form-submit', 'click'); assert.equal(calls, 0);
  controls.setSubmitEnabled(true);
  assert.equal(h.nodes.get('app-form-submit').disabled, false);
  await h.fire('app-form-submit', 'click'); assert.equal(await pending, 'chosen');
  const next = h.context.showAppFormDialog({ submitEnabled: false });
  controls.setSubmitEnabled(true);
  assert.equal(h.nodes.get('app-form-submit').disabled, true);
  h.fire('app-form-cancel', 'click'); await next;
});

test('late form submission cannot enable a replacement dialog', async () => {
  const h = setup(); let finish;
  const pending = h.context.showAppFormDialog({ onSubmit: () => new Promise(resolve => { finish = resolve; }) });
  const applying = h.fire('app-form-submit', 'click');
  h.fire('app-form-cancel', 'click'); await pending;
  const replacement = h.context.showAppFormDialog({ submitEnabled: false });
  finish('late'); await applying;
  assert.equal(h.nodes.get('app-form-submit').disabled, true);
  h.fire('app-form-cancel', 'click'); await replacement;
});
test('shared form cancel restores focus without applying the draft', async () => {
  const h = setup(); let submitted = 0;
  assert.equal(typeof h.context.showAppFormDialog, 'function');
  const pending = h.context.showAppFormDialog({ title: 'Export', contentHtml: '<input>', onSubmit: async () => { submitted++; } });
  h.fire('app-form-cancel', 'click'); assert.equal(await pending, null);
  assert.equal(submitted, 0); assert.equal(h.nodes.get('app-form-modal').hidden, true);
  assert.equal(h.focus[0].preventScroll, true);
});
test('shared form validation failure retains draft and permits a corrected submission', async () => {
  const h = setup(); let calls = 0;
  assert.equal(typeof h.context.showAppFormDialog, 'function');
  const pending = h.context.showAppFormDialog({ title: 'Export', contentHtml: '<input>', onSubmit: async () => { if (++calls === 1) throw new Error('Invalid date'); return 'saved'; } });
  await h.fire('app-form-submit', 'click');
  assert.equal(h.nodes.get('app-form-modal').hidden, false); assert.match(h.nodes.get('app-form-error').textContent, /Invalid/);
  await h.fire('app-form-submit', 'click'); assert.equal(await pending, 'saved'); assert.equal(calls, 2);
});

test('anchored form fits the containing Settings panel and available height with a stationary footer', async () => {
  const h=setup();
  const panel={style:{},setAttribute(){},removeAttribute(){}};
  const modal=h.nodes.get('app-form-modal');
  modal.querySelector=()=>panel;modal.classList={add(){},remove(){}};
  h.context.window.innerWidth=1920;h.context.window.innerHeight=927;
  h.context.syncTriggerAnchor=(_surface,_anchor,{place})=>place();h.context.clearTriggerAnchor=()=>{};
  const anchor={getBoundingClientRect:()=>({left:649,right:717,bottom:128}),closest:selector=>selector==='.utility-modal-dialog'?{getBoundingClientRect:()=>({left:410,right:1510,bottom:825})}:null};
  const pending=h.context.showAppFormDialog({anchor});
  assert.ok(parseFloat(panel.style.left)>=418,'the popup must not extend under the Settings clipping boundary');
  assert.ok(parseFloat(panel.style.top)+parseFloat(panel.style.maxHeight)<=817,'footer must fit above the Settings bottom');
  const css=fs.readFileSync(path.resolve(__dirname,'../../../music_app/static/css/dialog-component.css'),'utf8');
  assert.match(css,/#app-form-content\s*\{[^}]*overflow-y:\s*auto/s);
  assert.match(css,/#app-form-modal \.confirm-modal-dialog\s*\{[^}]*display:\s*flex[^}]*overflow:\s*visible/s);
  h.fire('app-form-cancel','click');await pending;
});

test('query controls shrink to the form body without a horizontal scrollbar', () => {
  const css=fs.readFileSync(path.resolve(__dirname,'../../../music_app/static/css/runtime/non-album-and-player.css'),'utf8');
  assert.match(css,/\.utility-log-query-form\s*\{[^}]*width:\s*100%/s);
  assert.match(css,/\.utility-log-query-form > label > input[^}]*box-sizing:\s*border-box/s);
  assert.match(css,/\.utility-log-query-form h4[^}]*margin:\s*0/s);
});


test('a wide form keeps its actions at the reading form\'s width, and the next form is ordinary again', async () => {
  const h = setup(); const modes = new Set();
  h.nodes.get('app-form-modal').classList = { add: value => modes.add(value), remove: (...values) => values.forEach(value => modes.delete(value)), toggle: () => {} };
  const wide = h.context.showAppFormDialog({ title: 'Wide', width: 'wide' });
  assert.ok(modes.has('app-form-wide'));
  assert.equal(h.nodes.get('app-form-submit').hidden, false); assert.equal(h.nodes.get('app-form-cancel').hidden, false);
  h.fire('app-form-cancel', 'click'); await wide;
  assert.ok(!modes.has('app-form-wide'));
  const ordinary = h.context.showAppFormDialog({ title: 'Normal' });
  assert.ok(!modes.has('app-form-wide')); h.fire('app-form-cancel', 'click'); await ordinary;
  const css = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/css/dialog-component.css'), 'utf8');
  assert.match(css, /#app-form-modal:is\(\.app-form-reading, \.app-form-wide\) \.confirm-modal-dialog \{ width: min\(1000px, calc\(100vw - 32px\)\); \}/);
  assert.match(css, /\.confirm-modal-dialog \{\s*width: min\(440px, calc\(100vw - 32px\)\)/);
});

test('reading form has one Close action and restores normal form controls afterward', async () => {
 const h=setup();const modes=new Set();h.nodes.get('app-form-modal').classList={add:value=>modes.add(value),remove:value=>modes.delete(value)};
 const pending=h.context.showAppFormDialog({mode:'reading',title:'Guide',contentHtml:'<article>Instructions</article>'});
 assert.equal(h.nodes.get('app-form-submit').hidden,true);assert.equal(h.nodes.get('app-form-cancel').hidden,true);
 assert.ok(modes.has('app-form-reading'));h.fire('app-form-cancel','click');await pending;
 assert.ok(!modes.has('app-form-reading'));
 const ordinary=h.context.showAppFormDialog({title:'Normal'});assert.equal(h.nodes.get('app-form-submit').hidden,false);
 assert.equal(h.nodes.get('app-form-cancel').hidden,false);assert.equal(h.nodes.get('app-form-cancel').textContent,'Cancel');h.fire('app-form-cancel','click');await ordinary;
});


test('the anchored form is placed again inside the narrowed viewport and Settings, by the function it hands over',async()=>{
 const h=setup();const events=new Map();let observer;
 Object.assign(h.context.window,{innerWidth:1920,innerHeight:927,addEventListener:(name,fn)=>events.set(name,fn),removeEventListener:name=>events.delete(name)});
 h.context.ResizeObserver=class {constructor(callback){this.callback=callback;this.observed=[];observer=this;}observe(node){this.observed.push(node);}disconnect(){this.disconnected=true;}};
 const panel={style:{},setAttribute(){},removeAttribute(name){if(name==='style')this.style={};}};
 const modal=h.nodes.get('app-form-modal');modal.querySelector=()=>panel;modal.classList={add(){},remove(){}};
 let bounds={left:410,right:1510,bottom:825};let trigger={left:649,right:717,bottom:128};
 const boundary={getBoundingClientRect:()=>bounds};const anchor={getBoundingClientRect:()=>trigger,closest:selector=>selector==='.utility-modal-dialog'?boundary:null};
 let place;h.context.syncTriggerAnchor=(_surface,_anchor,options)=>{place=options.place;place();};h.context.clearTriggerAnchor=()=>{};
 const pending=h.context.showAppFormDialog({anchor});assert.equal(parseFloat(panel.style.left),418);
 h.context.window.innerWidth=390;h.context.window.innerHeight=640;bounds={left:8,right:382,bottom:632};trigger={left:298,right:366,bottom:112};
 place();
 assert.ok(parseFloat(panel.style.left)+parseFloat(panel.style.width)<=374,'open form follows the narrowed viewport');
 bounds={left:40,right:340,bottom:500};place();
 assert.ok(parseFloat(panel.style.left)>=48);assert.ok(parseFloat(panel.style.left)+parseFloat(panel.style.width)<=332);
 assert.ok(parseFloat(panel.style.top)+parseFloat(panel.style.maxHeight)<=492);
 h.fire('app-form-cancel','click');await pending;
 assert.equal(events.size,0);assert.equal(observer,undefined,'the shared follower owns the observers');
 assert.deepEqual(panel.style,{},'a closed form keeps no place');
});

for (const searchLeft of [390, 1480]) {
  test(`search-attached form clamps both edges inside Settings from x=${searchLeft}`, async () => {
    const h = setup();
    const panel = { style: {}, setAttribute() {}, removeAttribute() {} };
    const modal = h.nodes.get('app-form-modal');
    modal.querySelector = () => panel;
    modal.classList = { add() {}, remove() {} };
    Object.assign(h.context.window, { innerWidth: 1920, innerHeight: 927 });
    h.context.syncTriggerAnchor = (_surface, _anchor, { place }) => place();
    h.context.clearTriggerAnchor = () => {};
    const boundary = { getBoundingClientRect: () => ({ left: 410, right: 1510, bottom: 825 }) };
    const search = { getBoundingClientRect: () => ({ left: searchLeft, bottom: 180 }) };
    const anchor = {
      getBoundingClientRect: () => ({ left: 649, right: 717, bottom: 178 }),
      closest: selector => selector === '.utility-modal-dialog' ? boundary
        : selector === '.search-field-control' ? search : null,
    };
    const pending = h.context.showAppFormDialog({ anchor });
    assert.ok(parseFloat(panel.style.left) >= 418);
    assert.ok(parseFloat(panel.style.left) + parseFloat(panel.style.width) <= 1502);
    assert.equal(parseFloat(panel.style.top), 179, 'the form stays joined to the search input');
    h.fire('app-form-cancel', 'click');
    await pending;
  });
}


test('a phone search-attached form reaches its trigger right edge past the Settings inset', async () => {
  const h = setup();
  const panel = { style: {}, setAttribute() {}, removeAttribute() {} };
  const modal = h.nodes.get('app-form-modal');
  modal.querySelector = () => panel;
  modal.classList = { add() {}, remove() {} };
  Object.assign(h.context.window, { innerWidth: 390, innerHeight: 844 });
  h.context.syncTriggerAnchor = (_surface, _anchor, { place }) => place();
  h.context.clearTriggerAnchor = () => {};
  // The phone Log History search field and its filter button, inside a Settings page 12px from each side.
  const boundary = { getBoundingClientRect: () => ({ left: 12, right: 378, bottom: 760 }) };
  const search = { getBoundingClientRect: () => ({ left: 12, right: 378, bottom: 146 }) };
  const anchor = {
    getBoundingClientRect: () => ({ left: 345, right: 375, bottom: 143 }),
    closest: selector => selector === '.utility-modal-dialog' ? boundary
      : selector === '.search-field-control' ? search : null,
  };
  const pending = h.context.showAppFormDialog({ anchor });
  assert.equal(parseFloat(panel.style.left) + parseFloat(panel.style.width), 375, 'the form ends on the trigger right edge');
  assert.equal(parseFloat(panel.style.left), 20);
  h.fire('app-form-cancel', 'click');
  await pending;
});

test('anchored form owns cleanup before positioning and same-trigger dismissal settles its promise', async () => {
  const h = setup(), events = new Map(); let close;
  Object.assign(h.context.document, { addEventListener: (name, handler) => events.set(name, handler), removeEventListener: name => events.delete(name) });
  const panel = { style: {}, setAttribute() {}, removeAttribute() {}, contains: () => false };
  const modal = h.nodes.get('app-form-modal');
  modal.querySelector = () => panel; modal.classList = { add() {}, remove() {} };
  Object.assign(h.context.window, { innerWidth: 390, innerHeight: 844 });
  const anchor = { getBoundingClientRect: () => ({ left: 320, right: 350, bottom: 175 }), contains: () => false };
  h.context.activateTriggerSurface = (_surface, callback) => { close ||= callback; };
  h.context.syncTriggerAnchor = () => h.context.activateTriggerSurface(panel, () => { modal.hidden = true; });
  h.context.clearTriggerAnchor = () => { close = null; };
  let pending = h.context.showAppFormDialog({ anchor });
  close(); assert.equal(await pending, null); assert.equal(events.size, 0);
  pending = h.context.showAppFormDialog({ anchor });
  await h.context.showAppFormDialog({ anchor }); assert.equal(await pending, null);
  pending = h.context.showAppFormDialog({ anchor });
  events.get('pointerdown')({ target: {} }); assert.equal(await pending, null);
});

test('a form that holds work already done closes by its buttons alone', async () => {
  const h = setup();
  h.context.overlayClickStartedOnOverlay = () => true;
  const press = () => h.nodes.get('app-form-modal').listeners.get('keydown')({ key: 'Escape', preventDefault() {}, stopPropagation() {} });
  for (const close of [press, () => h.fire('app-form-modal', 'click')]) {
    const kept = h.context.showAppFormDialog({ closesByButtonOnly: true });
    close();
    assert.equal(h.nodes.get('app-form-modal').hidden, false);
    h.fire('app-form-cancel', 'click');
    assert.equal(await kept, null);
    const usual = h.context.showAppFormDialog({});
    close();
    assert.equal(await usual, null);
  }
});

function classes() {
  const set = new Set();
  return { set, add: (...names) => names.forEach((name) => set.add(name)), remove: (...names) => names.forEach((name) => set.delete(name)),
    contains: (name) => set.has(name), toggle: (name, on) => (on ? set.add(name) : set.delete(name)) };
}

test('a phone sheet form opens as the shared bottom sheet only at phone widths', async () => {
  for (const [width, sheet] of [[390, true], [1440, false]]) {
    const h = setup();
    const modal = h.nodes.get('app-form-modal'); modal.classList = classes();
    h.context.window.innerWidth = width;
    const pending = h.context.showAppFormDialog({ title: 'MusicBrainz Info', phoneSheet: true });
    assert.equal(modal.classList.contains('app-form-sheet'), sheet, `${width}px`);
    h.fire('app-form-cancel', 'click'); await pending;
    assert.equal(modal.classList.contains('app-form-sheet'), false, 'a closed form keeps no sheet class for the next one');
  }
});

test('a phone sheet slides back down through the shared sheet exit before it settles', async () => {
  const h = setup();
  const modal = h.nodes.get('app-form-modal'); modal.classList = classes();
  h.context.window.innerWidth = 390;
  const exits = [];
  h.context.runBottomSheetExit = (sheet, done) => { exits.push({ sheet, done }); return true; };
  let settled = false;
  const pending = h.context.showAppFormDialog({ phoneSheet: true }).then((value) => { settled = true; return value; });
  h.fire('app-form-cancel', 'click');
  await Promise.resolve();
  assert.equal(exits.length, 1); assert.equal(exits[0].sheet, modal);
  assert.equal(settled, false); assert.equal(modal.hidden, false, 'the sheet stays up while it slides down');
  exits[0].done();
  assert.equal(await pending, null); assert.equal(modal.hidden, true);
});

test('the sheet look belongs to the shared dialog stylesheet and reuses the bottom-sheet motion', () => {
  const css = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/css/dialog-component.css'), 'utf8');
  const sheet = css.match(/#app-form-modal\.app-form-sheet \.confirm-modal-dialog\s*\{([^}]*)\}/s)?.[1] || '';
  assert.match(sheet, /bottom:\s*0/); assert.match(sheet, /width:\s*100%/); assert.match(sheet, /border-radius:\s*18px 18px 0 0/);
  assert.match(css, /#app-form-modal\.app-form-sheet \.confirm-modal-dialog\s*\{[^}]*animation:\s*bottom-sheet-enter/s);
  assert.match(css, /#app-form-modal\.app-form-sheet\.is-sheet-closing \.confirm-modal-dialog\s*\{[^}]*animation:\s*bottom-sheet-exit/s);
  assert.doesNotMatch(css, /@keyframes bottom-sheet-(?:enter|exit)/, 'the motion stays defined once, beside the other sheets');
});

test('a tonal submit (an undoing choice such as Unapprove) is drawn tonal, and the next dialog is primary again', async () => {
  const h = setup();
  const classes = new Set(['button', 'ui-button', 'ui-button--primary', 'ui-button--medium']);
  h.nodes.get('app-form-submit').classList = { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
    remove: (...names) => names.forEach((name) => classes.delete(name)), add: (name) => classes.add(name) };
  const tonal = h.context.showAppFormDialog({ submitLabel: 'Unapprove', submitVariant: 'tonal' });
  assert.ok(classes.has('ui-button--tonal') && !classes.has('ui-button--primary'));
  h.fire('app-form-cancel', 'click'); await tonal;
  assert.ok(classes.has('ui-button--primary') && !classes.has('ui-button--tonal'), 'closing restores the primary');
  const plain = h.context.showAppFormDialog({ submitLabel: 'Approve' });
  assert.ok(classes.has('ui-button--primary') && !classes.has('ui-button--tonal'));
  h.fire('app-form-cancel', 'click'); await plain;
});

test('small actions (beside a surface whose own buttons are small) are drawn small, and the next dialog is medium again', async () => {
  const h = setup();
  const sets = ['app-form-cancel', 'app-form-submit'].map((id) => {
    const classes = new Set(['button', 'ui-button', 'ui-button--medium']);
    h.nodes.get(id).classList = { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)), add: (name) => classes.add(name) };
    return classes;
  });
  const small = h.context.showAppFormDialog({ submitLabel: 'Approve', buttonSize: 'small' });
  for (const classes of sets) assert.ok(classes.has('ui-button--small') && !classes.has('ui-button--medium'));
  h.fire('app-form-cancel', 'click'); await small;
  for (const classes of sets) assert.ok(classes.has('ui-button--medium') && !classes.has('ui-button--small'), 'closing restores medium');
  const plain = h.context.showAppFormDialog({ submitLabel: 'Apply' });
  for (const classes of sets) assert.ok(classes.has('ui-button--medium') && !classes.has('ui-button--small'));
  h.fire('app-form-cancel', 'click'); await plain;
});

test('every form dialog header takes the gallery header\'s type and distance, and Album Details\' underline', () => {
  const read = (name) => require('node:fs').readFileSync(require('node:path').join(__dirname, '../../../music_app', name), 'utf8');
  const dialog = read('static/css/dialog-component.css');
  const gallery = read('static/css/gallery-main.css');
  const rule = (css, selector) => css.match(new RegExp(`${selector.replace(/[.#>]/g, '\\$&')}\\s*\\{([^}]*)\\}`))?.[1] || '';
  const value = (body, property) => body.match(new RegExp(`(?:^|[;\\s])${property}:\\s*([^;]+)`))?.[1].trim();
  const [title, summary] = [rule(gallery, '.gallery-bar__title'), rule(gallery, '.gallery-bar__summary')];
  const [heading, line] = [rule(dialog, '#app-form-modal .app-form-heading > .confirm-modal-title'), rule(dialog, '#app-form-modal .app-form-heading > .confirm-modal-text')];
  for (const property of ['font-size', 'font-weight', 'margin']) assert.equal(value(heading, property), value(title, property), `title ${property}`);
  for (const property of ['font-size', 'line-height', 'margin']) assert.equal(value(line, property), value(summary, property), `sub-line ${property}`);
  assert.match(rule(dialog, '#app-form-modal .app-form-header'), /border-bottom:\s*1px solid var\(--border/);
  // The sub-line belongs to the header, so the body scrolls under both.
  assert.match(read('templates/partials/app-form-modal.html'), /class="app-form-heading"><h3[^>]*id="app-form-title"><\/h3><div[^>]*id="app-form-description" hidden><\/div><\/div>/);
  // No other stylesheet spaces this header.
  const fs = require('node:fs'); const path = require('node:path');
  const sheets = (folder) => fs.readdirSync(folder, { withFileTypes: true }).flatMap((entry) => (entry.isDirectory() ? sheets(path.join(folder, entry.name))
    : entry.name.endsWith('.css') && entry.name !== 'dialog-component.css' ? [path.join(folder, entry.name)] : []));
  for (const sheet of sheets(path.join(__dirname, '../../../music_app/static/css'))) {
    assert.doesNotMatch(fs.readFileSync(sheet, 'utf8'), /app-form-(?:header|heading|title|description)/, sheet);
  }
});

test('the solid action is the last button of the form dialog\'s footer, with and without a second action', () => {
  const partial = fs.readFileSync(path.resolve(__dirname, '../../../music_app/templates/partials/app-form-modal.html'), 'utf8');
  const footer = partial.slice(partial.indexOf('class="confirm-modal-actions"'));
  const buttons = [...footer.matchAll(/<button class="([^"]*)"[^>]*id="app-form-([a-z]+)"( hidden)?/g)].map(([, classes, id, hidden]) => ({ id, hidden: Boolean(hidden), solid: classes.includes('ui-button--primary') }));
  assert.deepEqual(buttons.map(({ id }) => id), ['cancel', 'alternate', 'submit']);
  assert.deepEqual(buttons.filter(({ solid }) => solid).map(({ id }) => id), ['submit']);
  // Without a second action its button is hidden, and the solid one is still last.
  assert.equal(buttons[1].hidden, true);
  assert.equal(buttons.filter(({ hidden }) => !hidden).at(-1).id, 'submit');
  // The row never wraps or reverses, so the order on a phone is the order in the markup.
  const css = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/css/dialog-component.css'), 'utf8');
  assert.match(css, /\.confirm-modal-actions\s*\{[^}]*justify-content:\s*flex-end/s);
  assert.doesNotMatch(css.match(/\.confirm-modal-actions\s*\{[^}]*\}/s)[0], /flex-wrap|flex-direction|row-reverse/);
});
