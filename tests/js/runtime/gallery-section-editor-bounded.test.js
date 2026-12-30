const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const load = (context, ...files) => files.forEach((file) => (
  vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: file })));
const MOVES = 50;
// The most subsections one artist may have (artist_sections_asgi.MAX_SECTIONS).
const SUBSECTIONS = 100;

function eventRoot(extra = {}) {
  const listeners = {};
  return {
    listeners,
    addEventListener(type, listener) { (listeners[type] ??= []).push(listener); },
    fire(type, event = {}) { (listeners[type] || []).forEach((listener) => listener({ preventDefault() {}, stopPropagation() {}, ...event })); },
    ...extra,
  };
}

// A mouse drag over `laneCount` lanes, through the real listeners.
async function dragAcross(laneCount) {
  const counter = createInteractionCounter();
  const element = () => ({
    style: {}, classList: { add() {} }, setPointerCapture() {}, remove() {},
    setAttribute() { counter.count('domMutations'); }, removeAttribute() { counter.count('domMutations'); },
    getBoundingClientRect: () => ({ left: 0, top: 0, bottom: 600, width: 90 }),
  });
  const lanes = Array.from({ length: laneCount }, element);
  const card = { ...element(), cloneNode: element };
  card.closest = () => card;
  let over = null;
  let dropped = null;
  let nextFrame = null;
  const runFrame = () => { const frame = nextFrame; nextFrame = null; frame(); };
  const context = vm.createContext({
    setTimeout: () => { counter.count('timers'); }, clearTimeout() {},
    requestAnimationFrame: (frame) => { counter.count('animationFrames'); nextFrame = frame; }, cancelAnimationFrame() { nextFrame = null; },
    document: { elementFromPoint: () => { counter.count('domQueries'); return { closest: () => over }; } },
  });
  load(context, 'gallery-lane-drag.js');
  const root = eventRoot({ append() { counter.count('nodesCreated'); }, scrollTop: 0, getBoundingClientRect: () => ({ top: 0, bottom: 600 }) });
  context.bindGalleryLaneDrag(root, { targets: () => lanes, drop: (_card, lane) => { dropped = lane; }, signal: { addEventListener() {} } });
  const pointer = { pointerId: 1, pointerType: 'mouse', isPrimary: true, button: 0, buttons: 1, target: card, clientY: 300 };
  let moves;
  let frame;
  let idleFrame;
  const result = await counter.measure(async () => {
    root.fire('pointerdown', { ...pointer, clientX: 0 });
    root.fire('pointermove', { ...pointer, clientX: 20 });
    over = lanes[1];
    moves = await counter.measure(() => {
      for (let step = 0; step < MOVES; step += 1) root.fire('pointermove', { ...pointer, clientX: 21 + step });
    });
    frame = await counter.measure(runFrame);
    idleFrame = await counter.measure(runFrame);
    root.fire('pointerup', pointer);
  });
  assert.equal(dropped, lanes[1]);
  assert.equal(nextFrame, null, 'the drop ends the frames');
  assert.deepEqual([moves.domQueries, moves.domMutations, moves.animationFrames], [0, 0, 0], 'a move only notes where the pointer is');
  assert.deepEqual([frame.domQueries, frame.domMutations], [1, 1], 'a frame reads one point and marks only the lane entered');
  assert.deepEqual([idleFrame.domQueries, idleFrame.domMutations], [0, 0], 'a frame without a move reads and marks nothing');
  return result;
}

test('bounded interaction: a lane drag marks each lane once at its start and end, and a frame reads one point however many moves it had', async () => {
  await measureScalePair({
    id: 'js:runtime/gallery-lane-drag.js#bindGalleryLaneDrag',
    small: 5, large: 116,
    budgets: { domMutations: 237, domQueries: 2, nodesCreated: 1, animationFrames: 3, timers: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
    run: dragAcross,
  });
});

// Typing a name, scrolling and moving through the Move menu in the open editor of an artist with `albumCount` albums.
async function useEditor(albumCount) {
  const counter = createInteractionCounter();
  const albums = Array.from({ length: albumCount }, (_, index) => ({
    key: `Record ${index}`, name: `Record ${index}`, release_key: `mb:${index}`,
    get type_key() { counter.count('itemsVisited'); return 'studio'; },
  }));
  const node = () => eventRoot({
    children: [], dataset: {}, contains: () => false, focus() {}, scrollTop: 0,
    set innerHTML(_html) { counter.count('renderCommits'); },
    querySelector() { counter.count('domQueries'); return node(); },
  });
  const parts = { '[data-gallery-lanes]': node(), '[data-gallery-lane-menu]': node(), '[data-gallery-lanes-status]': node() };
  const content = { ...node(), querySelector: (selector) => parts[selector] };
  const html = () => '';
  const page = eventRoot({ activeElement: null });
  const context = vm.createContext({
    AbortController, console, document: page, escapeHtml: String, bindGalleryLaneDrag() {},
    ButtonComponent: { renderButton: html, renderActionButton: html, renderSwitch: html },
    galleryMainPlural: html, buildGalleryDividerHtml: html, buildGalleryPickCardHtml: html, buildUtilityAlbumArtbox: html, albumShownYear: html,
    isGallerySplitAlbum: () => false, getAlbumRequestKey: (album) => album.key, cssEscape: String,
    state: { gallery: {}, view: {
      selected_artist: 'Lantern Choir', primary_artist_groups: [{ albums }],
      artist_sections: [{ artist: 'Lantern Choir', artist_id: 7, revision: 1, albums: {},
        sections: Array.from({ length: SUBSECTIONS }, (_, index) => ({ id: index + 1, parent: 'studio_ep', name: `Part ${index}` })) }],
    } },
  });
  load(context, 'gallery-album-types.js', 'gallery-section-draft.js', 'gallery-section-editor.js');
  const editor = new (vm.runInContext('GallerySectionEditor', context))('sections');
  let enabled = null;
  editor.mount(content, { setSubmitEnabled: (value) => { counter.count('outputEmissions'); enabled = value; } });
  editor.draft.sections = countedCollection(editor.draft.sections, counter);
  // The lane and the delete button beside its name are named anew as the name is typed: two writes, no search.
  const named = (extra = {}) => ({ setAttribute() { counter.count('domMutations'); }, ...extra });
  const field = { value: 'Harbour years', matches: () => true, nextElementSibling: named(),
    closest: () => named({ dataset: { galleryLane: 'studio_ep/100' } }) };
  const result = await counter.measure(() => {
    content.fire('input', { target: field });
    content.fire('scroll');
    page.fire('pointerdown', { target: {} });
    parts['[data-gallery-lane-menu]'].fire('keydown', { key: 'a' });
  });
  assert.equal(editor.draft.section(100).name, 'Harbour years');
  assert.equal(enabled, true);
  return result;
}

test('bounded interaction: typing a subsection name reads the subsections, never the albums, and renders nothing', async () => {
  await measureScalePair({
    id: 'js:runtime/gallery-section-editor.js#GallerySectionEditor.mount',
    small: 20, large: 2000,
    budgets: { itemsVisited: 200, renderCommits: 0, domQueries: 0, domMutations: 2, outputEmissions: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
    run: useEditor,
  });
});
