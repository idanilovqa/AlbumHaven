// Owner, 2026-12-06 (sandbox1): after a Year-only save, the next save of the same four Ремиксы2 tracks changed
// Album Name and Year together, and the server journaled {"album": "Ремиксы", "title": "2000"}: the year as
// the track title. This drives the real runtime (every bundle script, the real Edit Tags handlers, render and
// save) through the owner's sequence in both typing orders and checks each save's payload field by field.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const staticRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static');
const FIELDS = ['artist', 'album_artist', 'album', 'title', 'genre', 'year', 'track_number', 'disc_number',
  'total_discs', 'disc_subtitle', 'edition', 'album_type', 'album_rating', 'exception_type', 'custom_collection_name'];

function element(tag, attributes = {}) {
  return {
    tagName: tag.toUpperCase(), attributes: { ...attributes }, value: '', hidden: false, disabled: false, dataset: {},
    style: { removeProperty() {}, setProperty() {}, getPropertyValue() { return ''; } },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    getAttribute(name) { return this.attributes[name] ?? null; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    hasAttribute(name) { return name in this.attributes; },
    addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; }, contains() { return false; },
    appendChild(child) { return child; }, insertAdjacentHTML() {},
    getBoundingClientRect() { return { top: 0, left: 0, width: 100, height: 20, bottom: 20, right: 100 }; },
    innerHTML: '', textContent: '',
  };
}

function loadRuntime() {
  const inputs = Object.fromEntries(FIELDS.map((field) => [field, element('input', { 'data-tag-field': field })]));
  const form = element('form', { id: 'tag-editor-form' });
  form.querySelectorAll = (selector) => (selector === '[data-tag-field]' ? Object.values(inputs) : []);
  form.querySelector = (selector) => {
    const field = selector.match(/data-tag-field="([^"]+)"/)?.[1];
    if (field) return inputs[field] || null;
    return selector.includes('data-custom-collection-name-field') ? element('label') : null;
  };
  for (const [field, input] of Object.entries(inputs)) {
    input.closest = (selector) => {
      if ([
        '#tag-editor-form [data-tag-field]',
        `#tag-editor-form input[data-tag-field="${field}"]`,
        `#tag-editor-form [data-tag-field="${field}"]`,
      ].includes(selector)) return input;
      return selector === 'label, .tag-editor-exception-field' ? element('label') : null;
    };
  }
  // A page's menus start closed.
  const typesMenu = Object.assign(element('div'), { hidden: true });
  const byId = { 'tag-editor-form': form, 'tag-editor-album': inputs.album, 'gallery-album-types-menu': typesMenu };
  const observer = class { observe() {} unobserve() {} disconnect() {} takeRecords() { return []; } };
  const context = vm.createContext({
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    document: {
      body: element('body'), documentElement: element('html'), head: element('head'), activeElement: null,
      getElementById: (id) => byId[id] || (byId[id] = element('div')),
      querySelector: () => null, querySelectorAll: () => [], createElement: (tag) => element(tag), addEventListener() {},
    },
    navigator: {},
    // The page's own timers (notifications, retries) never keep the test process alive.
    setTimeout: (callback, ms, ...args) => { const timer = setTimeout(callback, ms, ...args); timer.unref(); return timer; },
    clearTimeout, setInterval() { return 0; }, clearInterval() {}, queueMicrotask,
    appBootstrap: { getInitialView: () => ({}) },
    DOMParser: class { parseFromString() { return { body: { textContent: '' } }; } },
    TextEncoder, URL, URLSearchParams, AbortController, performance,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { href: 'http://localhost/', search: '', pathname: '/', origin: 'http://localhost' },
    history: { replaceState() {}, pushState() {}, state: null },
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (callback) => setTimeout(callback, 0).unref(), cancelAnimationFrame() {},
    addEventListener() {}, removeEventListener() {},
    Node: { TEXT_NODE: 3 }, MutationObserver: observer, ResizeObserver: observer, IntersectionObserver: observer,
    Event: class { constructor(type, options) { this.type = type; Object.assign(this, options); } },
  });
  context.window = context;
  context.sessionStorage = context.localStorage;
  for (const name of ['HTMLElement', 'HTMLFormElement', 'HTMLInputElement', 'HTMLButtonElement', 'HTMLSelectElement', 'HTMLTextAreaElement', 'Element']) {
    context[name] = class {};
  }
  // The bundle's module list lives in the component manifest, the one build-runtime-bundle.cjs reads.
  const manifest = JSON.parse(fs.readFileSync(path.join(staticRoot, 'js', 'component-manifest.json'), 'utf8'));
  const scripts = ['js/button-component.js', ...manifest.bundle.modules];
  for (const script of scripts) {
    // A script whose start-up needs the real page still declares its functions, which is all this needs.
    try { vm.runInContext(fs.readFileSync(path.join(staticRoot, script), 'utf8'), context, { filename: script }); } catch {}
  }
  // The gallery and Album Details are drawn elsewhere; the editor, its handlers and the save are real.
  vm.runInContext('renderView = function () {}; renderTrackModalRelease = function () {};', context);
  return { context, inputs };
}

const TITLES = ['Конвейер', 'Храм', 'Российское танго', 'В последнюю осень'];
const tracksOf = (year) => TITLES.map((title, index) => ({
  path: `N:/Music/Rock/ДДТ/2001 - Ремиксы на песни ДДТ/0${index + 3}. ${title}.mp3`,
  title, year, album: 'Ремиксы2', artist: 'ДДТ', album_artist: 'ДДТ', track_number: String(index + 3), file_format: 'MP3',
}));

for (const order of [['album', 'year'], ['year', 'album']]) {
  test(`a Year save, then Album Name and Year typed ${order.join(' then ')} in one save, sends each value under its own field`, async () => {
    const { context, inputs } = loadRuntime();
    const album = { key: 'ддт::ремиксы2::2000', name: 'Ремиксы2', album_artist: 'ДДТ', year: 2000, tracks: tracksOf(2000) };
    const paths = album.tracks.map((track) => track.path);
    const sent = [];
    context.fetch = async (url, options = {}) => {
      if (String(url) !== '/utilities/edit-tags') return { ok: true, status: 200, json: async () => ({ ok: true }) };
      const { updates } = JSON.parse(options.body);
      sent.push(updates);
      const year = Number(Object.values(updates)[0].year || 2005);
      return {
        ok: true, status: 200,
        json: async () => ({
          ok: true, save_task_id: `task-${sent.length}`, save_task_status: 'completed', committed_values: updates,
          updated_albums: [{ ...album, key: `ддт::ремиксы2::${year}`, year, tracks: tracksOf(year) }],
        }),
      };
    };
    const open = () => {
      context.openTagEditor(album, { tracksMode: 'all' });
      context.setTagEditorSelectedPaths(paths, paths[0]);
      context.renderTagEditor();
    };
    const type = async (field, value) => {
      inputs[field].value = value;
      context.handleUtilityBootstrapInput({ target: inputs[field] });
      await context.handleUtilityBootstrapChange({ target: inputs[field] });
    };
    const values = { album: 'Ремиксы', year: '2000' };

    open();
    await type('year', '2005');
    await context.confirmManualTagEdit();
    open();
    assert.equal(inputs.year.value, '2005', 'the reopened editor shows the saved year');
    assert.equal(inputs.title.value, '', 'four different titles show as mixed, never as a value');
    for (const field of order) await type(field, values[field]);
    await context.confirmManualTagEdit();

    assert.equal(sent.length, 2);
    for (const trackPath of paths) {
      assert.deepEqual({ ...sent[0][trackPath] }, { year: '2005' });
      assert.deepEqual({ ...sent[1][trackPath] }, { album: 'Ремиксы', year: '2000' });
    }
  });
}

// The editor opens over Album Details, which hides the notification drawer: the message is what tells the user.
// A save still at work leaves the message to its watch (utility-list-builders.test.js).
for (const [choice, saveStatus, announced, leftToWatch] of [
  ['unlink', 'completed', ['album'], []], ['unlink', 'running', [], [true]], ['continue', 'completed', [], []],
  ['continue', 'running', [], [false]],
]) {
  test(`a ${saveStatus} save answered "${choice}" announces ${announced.length ? 'the look up it starts' : 'no look up yet'}`, async () => {
    const { context } = loadRuntime();
    const album = { key: 'k1', name: 'Harbour Lights', album_artist: 'Harbourline', year: 2000, tracks: tracksOf(2000) };
    const paths = album.tracks.map((track) => track.path);
    const announcements = [];
    context.announceMusicBrainzLookup = (subject) => announcements.push(subject);
    const watches = [];
    context.scheduleTagEditSaveTaskWatch = (_taskId, options) => watches.push(options.musicBrainzUnlinked);
    context.fetch = async (url, options = {}) => {
      if (String(url) !== '/utilities/edit-tags') return { ok: true, status: 200, json: async () => ({ ok: true }) };
      const { updates } = JSON.parse(options.body);
      return { ok: true, status: 200, json: async () => ({ ok: true, save_task_id: 'task-1', save_task_status: saveStatus,
        committed_values: updates, updated_albums: [album] }) };
    };
    context.openTagEditor(album, { tracksMode: 'all' });
    context.setTagEditorSelectedPaths(paths, paths[0]);
    context.renderTagEditor();
    const input = context.document.getElementById('tag-editor-form').querySelector('[data-tag-field="year"]');
    input.value = '2005';
    context.handleUtilityBootstrapInput({ target: input });
    await context.handleUtilityBootstrapChange({ target: input });
    await context.confirmManualTagEdit(choice);
    assert.deepEqual(announcements, announced);
    assert.deepEqual(watches, leftToWatch);
  });
}
