const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

function harness(documentOverrides = {}) {
  const source = path.join(__dirname, '../../../music_app/static/js/navigation-tree.js');
  assert.ok(fs.existsSync(source), 'NavigationTree shared component must exist');
  const templatePath = path.join(__dirname, '../../../music_app/templates/components/navigation-tree-item.html');
  assert.ok(fs.existsSync(templatePath), 'server and client must share the canonical row template');
  const document = { getElementById: () => ({textContent: fs.readFileSync(templatePath, 'utf8')}) };
  Object.assign(document, documentOverrides);
  const window = {document};
  vm.runInNewContext(fs.readFileSync(source, 'utf8'), {window, document, console});
  return window.NavigationTree;
}

function observedElement(attributes = {}, classNames = [], children = {}) {
  const attrs = new Map(Object.entries(attributes));
  const classes = new Set(classNames);
  const writes = [];
  return {
    writes,
    classList: {
      contains: name => classes.has(name),
      toggle(name, selected) { selected ? classes.add(name) : classes.delete(name); },
    },
    getAttribute: name => attrs.get(name) ?? null,
    setAttribute(name, value) { writes.push(['set', name, String(value)]); attrs.set(name, String(value)); },
    removeAttribute(name) { writes.push(['remove', name]); attrs.delete(name); },
    querySelector: selector => children[selector] || null,
  };
}

test('repeated selected and unselected navigation rows perform no attribute writes', () => {
  const tree = harness();
  for (const variant of ['settings', 'wide', 'artists']) {
    for (const selected of [false, true]) {
      const current = variant === 'settings' ? 'page' : 'true';
      const row = observedElement({ 'data-navigation-tree-item': variant, ...(selected ? { 'aria-current': current } : {}) });
      tree.setItemSelected(row, selected);
      tree.setItemSelected(row, selected);
      assert.deepEqual(row.writes, [], `${variant} selected=${selected}`);
    }
  }
});

test('navigation selection repairs missing or changed aria semantics and preserves unrelated attributes', () => {
  const tree = harness();
  for (const variant of ['settings', 'wide', 'artists']) {
    const row = observedElement({ 'data-navigation-tree-item': variant, href: '/album', 'data-navigation-tree-key': 'album' });
    const expected = variant === 'settings' ? 'page' : 'true';
    tree.setItemSelected(row, true);
    assert.equal(row.getAttribute('aria-current'), expected);
    assert.equal(row.classList.contains('is-selected'), true);
    row.setAttribute('aria-current', 'incorrect');
    row.writes.length = 0;
    tree.setItemSelected(row, true);
    assert.deepEqual(row.writes, [['set', 'aria-current', expected]]);
    row.writes.length = 0;
    tree.setItemSelected(row, false);
    assert.deepEqual(row.writes, [['remove', 'aria-current']]);
    assert.equal(row.getAttribute('aria-current'), null);
    assert.equal(row.classList.contains('is-selected'), false);
    assert.equal(row.getAttribute('href'), '/album');
    assert.equal(row.getAttribute('data-navigation-tree-key'), 'album');
  }
});

test('artwork labels write only changed or missing values and retain explicit empty labels', () => {
  const tree = harness();
  const image = observedElement({ alt: 'Original', src: '/cover' });
  const artbox = observedElement({ 'aria-label': 'Original' });
  const artwork = observedElement({}, [], { img: image, '.album-artbox': artbox });
  const row = observedElement({}, [], { '.navigation-tree-artwork': artwork });
  for (const value of ['Original', 'Changed', '', 0]) {
    image.writes.length = 0;
    artbox.writes.length = 0;
    const previous = image.getAttribute('alt');
    tree.updateItem(row, { artworkLabel: value });
    const expected = String(value);
    assert.equal(image.getAttribute('alt'), expected);
    assert.equal(artbox.getAttribute('aria-label'), expected);
    assert.deepEqual(image.writes, previous === expected ? [] : [['set', 'alt', expected]]);
    assert.deepEqual(artbox.writes, previous === expected ? [] : [['set', 'aria-label', expected]]);
    image.writes.length = 0;
    artbox.writes.length = 0;
    tree.updateItem(row, { artworkLabel: value });
    assert.deepEqual(image.writes, []);
    assert.deepEqual(artbox.writes, []);
  }
  image.removeAttribute('alt');
  artbox.removeAttribute('aria-label');
  tree.updateItem(row, { artworkLabel: '' });
  assert.equal(image.getAttribute('alt'), '');
  assert.equal(artbox.getAttribute('aria-label'), '');
  image.writes.length = 0;
  artbox.writes.length = 0;
  tree.updateItem(row, {});
  assert.deepEqual(image.writes, []);
  assert.deepEqual(artbox.writes, []);
  assert.equal(image.getAttribute('src'), '/cover');
});

test('shared row escapes labels and preserves selected links and counts', () => {
  const tree = harness();
  const markup = tree.renderItem({label: '<Artist & friends>', href: '/?artist=a&b=c', key: 'artist-one', selected: true, count: 0});
  assert.match(markup, /&lt;Artist &amp; friends&gt;/);
  assert.doesNotMatch(markup, /<Artist/);
  assert.match(markup, /href="[^"]*artist=a&amp;b=c"/);
  assert.match(markup, /aria-current="true"/);
  assert.match(markup, />0</);
  assert.doesNotMatch(markup, /role="treeitem"/);
});

test('shared separator renders accessible palette-owned navigation markup', () => {
  const markup = harness().renderSeparator({ label: 'Loose <Tracks>' });
  assert.equal(markup, '<div class="navigation-tree-separator" role="separator" aria-label="Loose &lt;Tracks&gt;"></div>');
});

test('panel rows retain descriptive metadata without an artwork column',()=>{
  const html=harness().renderItem({variant:'panel',action:true,label:'Loop created',subtitle:'Album Haven',year:'Sep 9, 10:42'});
  assert.match(html,/utility-list-item-meta[^>]*>[\s\S]*utility-list-item-subtitle[^>]*>Album Haven<\/span>[\s\S]*utility-list-item-year[^>]*>Sep 9, 10:42<\/span>/);
  assert.doesNotMatch(html,/navigation-tree-artwork/);
});

test('flat settings row keeps feature-owned actions and unselected semantics', () => {
  const tree = harness();
  const markup = tree.renderItem({label: 'My account', href: '/account', key: 'account', variant: 'settings', attributes: {'data-settings-section': 'account'}});
  assert.match(markup, /href="\/account"/);
  assert.match(markup, /data-settings-section="account"/);
  assert.doesNotMatch(markup, /aria-current=/);
  assert.doesNotMatch(markup, /aria-expanded|role="treeitem"/);
});

test('selection changes remove the previous row state while preserving other row attributes', () => {
  const tree = harness();
  function row(key, selected) {
    const attrs = new Map([['data-navigation-tree-key',key], ['href','/'+key]]);
    const classes = new Set(selected ? ['is-selected'] : []);
    if (selected) attrs.set('aria-current','page');
    return {dataset:{navigationTreeKey:key}, classList:{contains(name){return classes.has(name);},toggle(name,on){on ? classes.add(name) : classes.delete(name);},add(name){classes.add(name);},remove(name){classes.delete(name);}},
      getAttribute(name){return attrs.get(name) ?? null;}, setAttribute(name,value){attrs.set(name,String(value));}, removeAttribute(name){attrs.delete(name);}};
  }
  const first = row('first',true), second = row('second',false);
  tree.setSelection({querySelectorAll(){return [first,second];}}, 'second');
  assert.equal(first.getAttribute('aria-current'), null);
  assert.equal(second.getAttribute('aria-current'), 'true');
  assert.equal(first.getAttribute('href'), '/first');
});

test('panel variant renders a compact one-line NavigationTree button', () => {
  const tree = harness();
  const markup = tree.renderItem({
    label: 'Player & Seekbar',
    key: 'seekbar',
    variant: 'panel',
    action: true,
    selected: true,
    attributes: {'data-utility-appearance-key':'seekbar'},
  });
  assert.match(markup, /^<button /);
  assert.match(markup, /type="button"/);
  assert.match(markup, /data-navigation-tree-item="panel"/);
  assert.match(markup, /data-utility-appearance-key="seekbar"/);
  assert.match(markup, /<span class="navigation-tree-label artist-name-label">Player &amp; Seekbar<\/span>/);
  assert.doesNotMatch(markup, /utility-list-item-meta|Default or waveform appearance/);
});

test('panel NavigationTree buttons preserve the regular left-aligned row presentation', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/navigation-tree.css'), 'utf8');
  assert.match(css, /button\.navigation-tree-item\[data-navigation-tree-item="panel"\]\s*\{[^}]*width:\s*100%[^}]*text-align:\s*left[^}]*font:\s*inherit/s);
});

test('Settings navigation keeps NavigationTree hover and selection-accent presentation', () => {
  const settingsCss = fs.readFileSync(
    path.join(__dirname, '../../../music_app/static/css/settings-navigation.css'),
    'utf8',
  );
  const adminCss = fs.readFileSync(
    path.join(__dirname, '../../../music_app/static/css/admin-members.css'),
    'utf8',
  );

  assert.doesNotMatch(
    settingsCss,
    /\.settings-nav-item:(?:hover|focus-visible)\s*\{[^}]*text-decoration:\s*underline/s,
  );
  assert.doesNotMatch(
    adminCss,
    /\.settings-nav-item\.is-active\s*\{[^}]*box-shadow:/s,
  );
});

test('Appearance navigation uses the compact shared rows in approved order and defaults to Main elements', () => {
  const builderSource = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/utility-list-builders.js'), 'utf8');
  const rendererSource = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/utility-renderers-and-actions.js'), 'utf8');
  const rendered = [];
  const NavigationTree = {renderItem(options){rendered.push(options);return `<button>${options.label}</button>`;}};
  const elements = {
    overlay:{}, search:{}, problemFilterButton:{}, problemFilterMenu:{}, problemFilterChips:{},
    list:{innerHTML:'',scrollTop:0,querySelectorAll:()=>[],querySelector:()=>null}, detail:{innerHTML:''}, count:{textContent:''},
  };
  const context = vm.createContext({
    console,
    window:{NavigationTree,AlbumHavenSelectionAccent:{unmount(){}}},
    state:{utility:{appearanceKey:'backgrounds'},player:{appearance:{seekbarMode:'waveform'}}},
    getUtilityModalElements:()=>elements,
    escapeHtml:value=>String(value),
    mountBackgroundAppearanceEditor(){},
    getBackgroundAppearanceEditor:()=>({unmount(){}}),
    unmountAppearanceEditors(){},
  });
  vm.runInContext(builderSource,context);
  vm.runInContext(rendererSource,context);
  context.renderUtilityAppearance();

  assert.deepEqual(rendered.map(item=>[item.key,item.label]),[
    ['backgrounds','Main elements'],
    ['seekbar','Player & Seekbar'],
    ['selection-accent','Selection & Hover'],
    ['alerts','Alerts'],
    ['album-page','Album page'],
  ]);
  assert.ok(rendered.every(item=>item.variant==='panel' && item.action===true));
  assert.equal(elements.list.innerHTML.includes('utility-list-item-meta'),false);
  const coreState = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/core-state-and-helpers.js'), 'utf8');
  assert.match(coreState, /appearanceKey:\s*'backgrounds'/);
});

test('retained navigation metadata keeps subtitle and year structure through updates', () => {
  const createElement = () => {
    let text = '';
    const node = {
      className: '', children: [], parentNode: null,
      get firstChild() { return this.children[0] || null; },
      insertBefore(child, reference) {
        child.parentNode = this;
        const index = this.children.indexOf(reference);
        this.children.splice(index < 0 ? this.children.length : index, 0, child);
        return child;
      },
      get textContent() { return text + this.children.map(child => child.textContent).join(''); },
      set textContent(value) { text = String(value); this.children = []; },
      querySelector(selector) { return this.children.find(child => `.${child.className}` === selector) || null; },
      appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
      remove() { this.parentNode.children = this.parentNode.children.filter(child => child !== this); },
    };
    return node;
  };
  const tree = harness({ createElement });
  const meta = createElement();
  const subtitle = createElement();
  subtitle.className = 'utility-list-item-subtitle';
  subtitle.textContent = 'E2E Rarity Artist';
  const year = createElement();
  year.className = 'utility-list-item-year';
  year.textContent = '2026';
  meta.appendChild(subtitle);
  meta.appendChild(year);
  const row = observedElement({}, [], { '.utility-list-item-meta': meta });

  tree.updateItem(row, { subtitle: 'E2E Rarity Artist', year: '2026' });
  assert.equal(meta.children.length, 2);
  assert.equal(meta.children[0], subtitle, 'An unchanged update must preserve the artist span');
  assert.equal(meta.children[1], year, 'An unchanged update must preserve the year span');
  assert.equal(meta.textContent, 'E2E Rarity Artist2026');
  tree.updateItem(row, { subtitle: 'Changed Artist', year: '2027' });
  assert.equal(subtitle.textContent, 'Changed Artist');
  assert.equal(year.textContent, '2027');
  assert.deepEqual(meta.children, [subtitle, year]);
  tree.updateItem(row, { subtitle: 'Changed Artist' });
  assert.deepEqual(meta.children, [subtitle], 'Absent year must remove its span');
  tree.updateItem(row, { subtitle: 'Changed Artist', year: '2028' });
  assert.equal(meta.children[0], subtitle);
  assert.equal(meta.children[1].className, 'utility-list-item-year');
  assert.equal(meta.children[1].textContent, '2028');
  tree.updateItem(row, { year: '2028' });
  assert.equal(meta.children.length, 1);
  const retainedYear = meta.children[0];
  tree.updateItem(row, { subtitle: 'Restored Artist', year: '2028' });
  assert.equal(meta.children[0].className, 'utility-list-item-subtitle');
  assert.equal(meta.children[1], retainedYear, 'Restoring the artist must keep year last');
  tree.updateItem(row, {});
  assert.equal(meta.children.length, 0);
});

test('an artist row shows its secondary label dimmed after the escaped label (approved J3)', () => {
  const tree = harness();
  const html = tree.renderItem({ label: '星門', secondaryLabel: '(Seimon <b>)', key: 'artist:星門', count: 5 });
  assert.match(html, /<span class="navigation-tree-label artist-name-label">星門 <span class="navigation-tree-label-secondary">\(Seimon &lt;b&gt;\)<\/span><\/span>/);
  assert.doesNotMatch(tree.renderItem({ label: 'Avlen', key: 'artist:Avlen' }), /navigation-tree-label-secondary/);
});

test('1D-1: a row with a romanized name stays one line at its normal height, cut with an ellipsis', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/navigation-tree.css'), 'utf8');
  assert.match(css, /\.artist-link \.navigation-tree-label:has\(> \.navigation-tree-label-secondary\) \{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; \}/);
  // The plain artist label keeps the shared rule (base.css), untouched here: under the shared rule every
  // tree row keeps one line and truncates.
  const base = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/base.css'), 'utf8');
  assert.match(base, /\.artist-link \.artist-name-label \{[^}]*white-space: nowrap;/);
  assert.doesNotMatch(css, /\.artist-name-label \{[^}]*nowrap/);
});

test('a windowed list answers by position: held rows, unknown rows as null, the whole length', () => {
  const tree = harness();
  const rows = ['C', 'D', 'E'].map(artist => ({ artist }));
  const list = tree.windowedList(rows, 2, 9);

  assert.equal(list.length, 9);
  assert.equal(list.windowed, true);
  assert.deepEqual(JSON.parse(JSON.stringify(list.slice(1, 6))), [null, { artist: 'C' }, { artist: 'D' }, { artist: 'E' }, null]);
  assert.equal(list.findIndex(item => item.artist === 'D'), 3);
  assert.equal(list.findIndex(item => item.artist === 'Z'), -1);
  assert.equal(list.holds(2, 5), true);
  assert.equal(list.holds(1, 5), false);
  assert.equal(list.holds(4, 6), false);
  assert.equal(tree.windowedList(rows).windowed, false, 'a plain list is the window of itself');
});

test('a window request centres the wanted positions inside the list', () => {
  const tree = harness();

  assert.deepEqual({ ...tree.windowRequest(500, 660, 20000, 200) }, { start: 480, size: 200 });
  assert.deepEqual({ ...tree.windowRequest(0, 160, 20000, 200) }, { start: 0, size: 200 });
  assert.deepEqual({ ...tree.windowRequest(19840, 20000, 20000, 200) }, { start: 19800, size: 200 });
  assert.deepEqual({ ...tree.windowRequest(0, 50, 50, 200) }, { start: 0, size: 200 });
});

test('a disabled row cannot be opened and the empty answer is a compact status (owner 2026-11-21)', () => {
  const tree = harness();
  const button = tree.renderItem({ label: 'All Loose Tracks', key: 'all', action: true, variant: 'panel', count: 0, disabled: true });
  assert.match(button, /<button [^>]*disabled="disabled"/);
  const link = tree.renderItem({ label: 'All artists', key: 'all-artists', href: '/?surface=albums', disabled: true });
  assert.match(link, /aria-disabled="true"/);
  assert.match(link, /tabindex="-1"/);
  assert.doesNotMatch(link, /href=/);
  assert.doesNotMatch(tree.renderItem({ label: 'All artists', key: 'a', href: '/' }), /disabled/);
  assert.equal(tree.renderEmpty({ text: 'No <match>' }), '<p class="navigation-tree-empty" role="status">No &lt;match&gt;</p>');
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/navigation-tree.css'), 'utf8');
  assert.match(css, /\.navigation-tree-item:disabled, \.navigation-tree-item\[aria-disabled="true"\] \{[^}]*pointer-events: none/);
  assert.match(css, /\.navigation-tree-empty \{ margin: 0; padding: 8px 13px;/);
  // Owner 2026-11-22: 'In the tree "no match found" should be center-aligned'.
  assert.match(css, /\.navigation-tree-empty \{[^}]*text-align: center;/);
});

test('a wide item carries a path cut at its start after an uncut lead, a prominent rating and a full tooltip', () => {
  const tree = harness();
  const html = tree.renderItem({ variant: 'wide', action: true, key: 'a', label: 'Amber Coast', subtitle: 'Lena Sample',
    detail: 'Main Library\\Amber Coast (Disc 2)', detailLead: '7 tracks', rating: 7, artworkHtml: '<span class="album-artbox"></span>' });
  assert.match(html, /navigation-tree-item--detailed/);
  assert.match(html, /<span class="navigation-tree-detail__lead">7 tracks<\/span>/);
  assert.match(html, /<span class="navigation-tree-detail__path" dir="ltr" data-navigation-tree-path="Main Library\\Amber Coast \(Disc 2\)">Main Library\\Amber Coast \(Disc 2\)<\/span>/);
  assert.match(html, /aria-label="Rated 7 out of 10"[^>]*><span class="navigation-tree-rating__star" aria-hidden="true">&#9733;<\/span>7\/10<\/span>/);
  assert.match(html, /title="Amber Coast\nLena Sample\n7 tracks · Main Library\\Amber Coast \(Disc 2\)"/);
  assert.match(html, /<span class="navigation-tree-artwork"><span class="album-artbox"><\/span><\/span>/);
});

test('a wide item without a path or rating renders as before', () => {
  const tree = harness();
  const html = tree.renderItem({ variant: 'wide', action: true, key: 'a', label: 'Amber Coast', subtitle: 'Lena Sample', rating: 11 });
  assert.doesNotMatch(html, /navigation-tree-item--detailed|navigation-tree-detail|navigation-tree-rating|title=/);
});

test('a path cut at its start keeps its own order, its brackets and whole characters, led by an ellipsis', () => {
  const tree = harness();
  // A line that holds `width` characters.
  const within = width => candidate => Array.from(candidate).length <= width;
  const cases = [
    ['Main Library\\Robin Example\\1993 - Quiet Harbor (Remaster) [FLAC]', 20, '\u2026r (Remaster) [FLAC]'],
    ['Архив\\Тихая гавань (копия 2)', 12, '\u2026ь (копия 2)'],
    ['ライブラリ\\静かな港 「初回盤」 (2枚組)', 10, '\u2026回盤」 (2枚組)'],
    ['Library\\נמל שקט (עותק) [2]', 12, '\u2026 (עותק) [2]'],
    ['Library\\ميناء هادئ (نسخة)', 9, '\u2026ئ (نسخة)'],
  ];
  for (const [path, width, expected] of cases) {
    const cut = tree.cutPathStart(path, within(width));
    assert.equal(cut, expected);
    assert.ok(path.endsWith(cut.slice(1)), 'the cut keeps the end of the path in its own order');
  }
  assert.equal(tree.cutPathStart('Short (1)', within(20)), 'Short (1)', 'a path that fits is not cut');
  // A letter with a combining accent is one character: never split from its mark.
  // Cut by code points, seven would leave the mark alone at the start ("\u2026\u0301 Noir").
  assert.equal(tree.cutPathStart('Cafe\u0301 Noir', within(7)), '\u2026 Noir', 'the accent stays with its letter');
});

test('a path line is rendered left to right as one isolated run, so its ellipsis stays at its left edge', () => {
  const tree = harness();
  const html = tree.renderItem({ variant: 'wide', action: true, key: 'a', label: 'A', subtitle: 'B', detail: 'Library\\נמל שקט (עותק)' });
  assert.match(html, /class="navigation-tree-detail__path" dir="ltr"/);
});

test("bounded interaction: a resize burst re-cuts a choice list's paths in one frame, a few writes per path at any path length", async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const resize = async (length) => {
    const counter = createInteractionCounter();
    let onResize = null;
    let frame = null;
    const context = {
      window: {}, console,
      document: { getElementById: () => ({ textContent: fs.readFileSync(path.join(__dirname, '../../../music_app/templates/components/navigation-tree-item.html'), 'utf8') }) },
      ResizeObserver: class { constructor(callback) { counter.count('observers'); onResize = callback; } observe() {} disconnect() {} },
      requestAnimationFrame: callback => { counter.count('animationFrames'); frame = callback; return 1; },
    };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/navigation-tree.js'), 'utf8'), context);
    // Two choices whose paths are `length` characters; a line holds 40 of them.
    const paths = [0, 1].map(index => {
      let text = '';
      return {
        getAttribute: () => String(index).repeat(length),
        get textContent() { return text; },
        set textContent(value) { counter.count('domMutations'); text = value; },
        get scrollWidth() { return Array.from(text).length * 7; },
        clientWidth: 40 * 7,
      };
    });
    const root = { isConnected: true, querySelectorAll: () => paths };
    context.window.NavigationTree.fitPaths(root);
    assert.equal(paths[0].textContent.length <= 40, true, 'the first cut fits the line');
    return counter.measure(() => {
      for (let entry = 0; entry < 5; entry += 1) onResize([]);
      frame?.();
    });
  };
  await measureScalePair({
    id: 'js:navigation-tree.js#fitPaths',
    small: 40,
    large: 4000,
    run: resize,
    budgets: { domMutations: 32, animationFrames: 1, observers: 0 },
    // A binary search: 2 + log2(length) writes per path, so 4,000 characters cost 12 more each than 40.
    growth: { metric: 'domMutations', largeMinusSmallMax: 24 },
  });
});

test('after its list leaves the page, the next resize callback releases the observer and cuts nothing again', () => {
  let onResize = null;
  let disconnected = 0;
  let frames = 0;
  const context = {
    window: {}, console,
    document: { getElementById: () => ({ textContent: '' }) },
    ResizeObserver: class { constructor(callback) { onResize = callback; } observe() {} disconnect() { disconnected += 1; } },
    requestAnimationFrame: () => { frames += 1; return 1; },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/navigation-tree.js'), 'utf8'), context);
  let writes = 0;
  const node = {
    getAttribute: () => 'Main Library\\Amber Coast (Disc 2)',
    get textContent() { return ''; },
    set textContent(_value) { writes += 1; },
    scrollWidth: 0, clientWidth: 100,
  };
  const root = { isConnected: true, querySelectorAll: () => [node] };
  context.window.NavigationTree.fitPaths(root);
  const writesWhileShown = writes;
  root.isConnected = false;
  onResize([]);
  onResize([]);
  assert.ok(disconnected >= 1, 'the observer is released');
  assert.equal(frames, 0, 'no frame is asked for after the list left');
  assert.equal(writes, writesWhileShown, 'nothing is cut again');
});

test('the script makes its text segmenter for the first path that is cut, not while the page loads', () => {
  let made = 0;
  class Segmenter extends Intl.Segmenter {
    constructor(...options) { super(...options); made += 1; }
  }
  const context = { window: {}, Intl: { Segmenter } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/navigation-tree.js'), 'utf8'), context);
  const tree = context.window.NavigationTree;
  assert.equal(made, 0, 'loading makes none');
  tree.cutPathStart('Short', () => true);
  assert.equal(made, 0, 'a path that fits needs none');
  assert.equal(tree.cutPathStart('Cafe\u0301 Noir', text => Array.from(text).length <= 6), '\u2026 Noir');
  tree.cutPathStart('Harbor Lights', text => text.length <= 6);
  assert.equal(made, 1, 'one serves every path');
});
