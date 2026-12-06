const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { create: createDismissal } = require('../../../music_app/static/js/surface-dismissal.js');

function element() {
  const classes = new Set();
  return {
    hidden: false, dataset: {}, attributes: {},
    classList: {
      contains: name => classes.has(name), add: name => classes.add(name), remove: name => classes.delete(name),
      toggle(name, force) { if (force ?? !classes.has(name)) classes.add(name); else classes.delete(name); },
    },
    style: { setProperty() {}, removeProperty() {} },
    getBoundingClientRect: () => ({ top: 0, bottom: 30, left: 0, right: 100, width: 100 }),
    setAttribute(name, value) { this.attributes[name] = value; },
    contains: () => false,
  };
}

test('outside dismissal clears the problem-filter owner state so the next toggle opens it', () => {
  const state = { utility: {
    problematicFiles: [{ key: 'year', problem_reasons: ['Missing year'] }],
    selectedProblemFilters: [], problemDropdownOpen: true, problematicFilesComplete: true,
  } };
  const context = vm.createContext({ state, window: {}, escapeHtml: value => value });
  const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
  for (const file of ['trigger-anchor.js', 'utility-list-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context);
  }
  const els = { problemFilterButton: element(), problemFilterMenu: element() };
  for (let opening = 0; opening < 2; opening++) {
    context.renderProblemFilterControls(els);
    assert.equal(els.problemFilterMenu.hidden, false);
    assert.equal(els.problemFilterButton.attributes['aria-expanded'], 'true');
    assert.match(els.problemFilterMenu.innerHTML, /Missing year/);
    context.getDismissibleForegroundSurface().dismiss();
    assert.equal(state.utility.problemDropdownOpen, false);
    assert.equal(els.problemFilterMenu.hidden, true);
    assert.equal(els.problemFilterButton.attributes['aria-expanded'], 'false');
    assert.equal(context.getDismissibleForegroundSurface(), null);
    state.utility.problemDropdownOpen = !state.utility.problemDropdownOpen;
  }
});

test('an actual modal backdrop closes the filter owner and its state without closing the parent', () => {
  const els = { problemFilterButton: element(), problemFilterMenu: element() };
  let parentCloses = 0;
  const modal = { contains: target => target === els.problemFilterMenu || target === els.problemFilterButton };
  const state = { utility: {
    problematicFiles: [{ key: 'year', problem_reasons: ['Missing year'] }],
    selectedProblemFilters: [], problemDropdownOpen: true, problematicFilesComplete: true,
  } };
  const context = vm.createContext({ state, window: {}, escapeHtml: value => value,
    getTopmostOpenModal: () => modal, dismissForegroundModal: () => { parentCloses++; } });
  const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
  for (const file of ['trigger-anchor.js', 'utility-list-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context);
  }
  const dismissal = createDismissal(() => context.getDismissibleForegroundSurface());
  context.renderProblemFilterControls(els);
  for (const type of ['pointerdown', 'pointerup', 'click']) {
    let stopped = false;
    dismissal[type]({ target: modal, pointerId: 1, button: 0, detail: 1, clientX: 5, clientY: 5,
      preventDefault() {}, stopImmediatePropagation() { stopped = true; } });
    assert.equal(stopped, true);
  }
  assert.equal(parentCloses, 0);
  assert.equal(state.utility.problemDropdownOpen, false);
  assert.equal(els.problemFilterMenu.hidden, true);
  state.utility.problemDropdownOpen = !state.utility.problemDropdownOpen;
  context.renderProblemFilterControls(els);
  assert.equal(els.problemFilterMenu.hidden, false);
  assert.equal(els.problemFilterButton.attributes['aria-expanded'], 'true');
});

for (const mobile of [true, false]) {
  test(`${mobile ? 'mobile' : 'desktop'}: an outside tap on a gallery album while a side panel is open ${mobile ? 'only closes the panel' : 'keeps its existing behavior'}`, () => {
    const context = vm.createContext({ window: {}, usesMobilePageLayout: () => mobile });
    vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8'), context);
    const panel = element();
    panel.contains = target => target === panel;
    panel.matches = selector => selector.includes('.shell-navigation-rail');
    let closes = 0;
    context.activateTriggerSurface(panel, () => { closes += 1; panel.hidden = true; });
    const dismissal = createDismissal(() => context.getDismissibleForegroundSurface());
    const albumCard = { className: 'album-card', closest: selector => (selector === '#albums-scroll' ? {} : null) };
    const reachedAlbum = [];
    for (const type of ['pointerdown', 'pointerup', 'click']) {
      let stopped = false;
      dismissal[type]({ target: albumCard, pointerId: 1, isPrimary: true, button: 0, detail: 1, clientX: 5, clientY: 5,
        preventDefault() {}, stopImmediatePropagation() { stopped = true; } });
      if (!stopped) reachedAlbum.push(type);
    }
    if (mobile) {
      assert.deepEqual(reachedAlbum, [], 'no part of the dismissing tap may select or frame the album');
      assert.equal(closes, 1);
    } else {
      assert.deepEqual(reachedAlbum, ['pointerdown', 'pointerup', 'click']);
    }
  });
}

test('mobile: an always-visible surface such as the view switcher never swallows gallery swipes', () => {
  const context = vm.createContext({ window: {}, usesMobilePageLayout: () => true });
  vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8'), context);
  const viewCluster = element();
  viewCluster.contains = target => target === viewCluster;
  viewCluster.matches = () => false;
  context.activateTriggerSurface(viewCluster, () => {});
  const dismissal = createDismissal(() => context.getDismissibleForegroundSurface());
  const albumCard = { closest: selector => (selector === '#albums-scroll' ? {} : null) };
  for (const type of ['pointerdown', 'pointerup', 'click']) {
    let stopped = false;
    dismissal[type]({ target: albumCard, pointerId: 1, isPrimary: true, button: 0, detail: 1, clientX: 5, clientY: 5,
      preventDefault() {}, stopImmediatePropagation() { stopped = true; } });
    assert.equal(stopped, false, type);
  }
});

test('list refreshes keep the open filter menu options, so its scroll position survives', () => {
  const state = { utility: {
    problematicFiles: [{ key: 'year', problem_reasons: ['Missing year'] }, { key: 'mbid', problem_reasons: ['MBID: Not found'] }],
    selectedProblemFilters: [], problemDropdownOpen: true, problematicFilesComplete: true,
  } };
  const context = vm.createContext({ state, window: {}, escapeHtml: value => value });
  const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
  for (const file of ['trigger-anchor.js', 'utility-list-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context);
  }
  const menu = element();
  let writes = 0;
  let html = '';
  Object.defineProperty(menu, 'innerHTML', { get: () => html, set(value) { writes += 1; html = value; } });
  const els = { problemFilterButton: element(), problemFilterMenu: menu };

  context.renderProblemFilterControls(els);
  assert.equal(writes, 1);
  // A progressive list refresh with the same problem types re-renders the controls.
  state.utility.problematicFiles = [...state.utility.problematicFiles, { key: 'year-2', problem_reasons: ['Missing year'] }];
  context.renderProblemFilterControls(els);
  assert.equal(writes, 1, 'unchanged options are not rewritten');

  state.utility.problematicFiles.push({ key: 'art', problem_reasons: ['Poor art quality'] });
  context.renderProblemFilterControls(els);
  assert.equal(writes, 2, 'a new problem type updates the menu');
  assert.match(html, /Poor art quality/);
  state.utility.selectedProblemFilters = ['Missing year'];
  context.renderProblemFilterControls(els);
  assert.equal(writes, 2, 'a pick re-marks the options in place, so the menu keeps its scroll position');
});

test('refreshed one-copy summaries remove only the now-empty duplicate problem filter', () => {
  // Read-state convergence only: no deletion, stale-row retirement or refresh
  // delivery is simulated. The current filter label is "Duplicate files". Each refresh is a complete
  // summary whose server-listed problem types are those of its albums, as the problematic index reports them.
  const state = { utility: { problematicFiles: [], selectedProblemFilters: [], problemDropdownOpen: true } };
  const context = vm.createContext({ state, window: {}, escapeHtml: value => value });
  const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-list-builders.js'), 'utf8'), context);
  const els = { problemFilterButton: element(), problemFilterMenu: element() };
  const secondDuplicate = { key: 'second-release', problem_reasons: ['Duplicate files'] };
  for (const copyCount of [3, 2, 1]) {
    const refreshed = {
      key: 'refreshed-release',
      problem_reasons: copyCount > 1 ? ['Duplicate files', 'Missing cover art'] : ['Missing cover art'],
    };
    for (const otherAlbums of [[], [secondDuplicate]]) {
      state.utility.problematicFiles = [refreshed, ...otherAlbums];
      state.utility.problematicFilesComplete = true;
      state.utility.completeProblemReasonTypes = [...new Set(state.utility.problematicFiles
        .flatMap(album => album.problem_reasons))];
      context.renderProblemFilterControls(els);
      const hasDuplicates = copyCount > 1 || otherAlbums.length > 0;
      assert.equal(context.getProblemReasonTypes().includes('Duplicate files'), hasDuplicates);
      assert.equal(els.problemFilterMenu.innerHTML.includes('data-problem-filter-value="Duplicate files"'), hasDuplicates);
      assert.match(els.problemFilterMenu.innerHTML, /data-problem-filter-value="Missing cover art"/);
      assert.equal(context.albumMatchesProblemFilters(refreshed, ['Duplicate files']), copyCount > 1);
      assert.equal(context.albumMatchesProblemFilters(refreshed, ['Missing cover art']), true);
      assert.equal(els.problemFilterButton.disabled, false);
      if (otherAlbums.length) assert.equal(context.albumMatchesProblemFilters(secondDuplicate, ['Duplicate files']), true);
    }
  }
});
