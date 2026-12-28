const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ButtonComponent = require('../../../music_app/static/js/button-component.js');
const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
function load(file, globals = {}) {
  const context = vm.createContext({ console, ButtonComponent, ...globals });
  vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context);
  return context;
}

test('saved-loop renderer keeps one audio owner, desktop steps and a phone pitch picker', () => {
  const context = load('utility-list-builders.js', {
    window: { ButtonComponent }, state: { utility: { allowedActions: {} } },
    escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    canReorderUtilityLoop: () => false, buildUtilityLoopGroupKey: () => 'track:1',
    renderPlaybackControlCluster: () => '<div data-playback-control-variant="saved-loop"></div>',
  });
  const html = context.buildUtilityLoopEntry({ id: 'test-1', name: 'A < B', duration_seconds: 12 });
  assert.equal((html.match(/<audio\b/g) || []).length, 1);
  assert.match(html, /A &lt; B/);
  assert.match(html, /data-loop-duration="12"/);
  assert.match(html, /data-loop-pitch-value-button="test-1"/);
  assert.equal((html.match(/data-loop-pitch-option=/g) || []).length, 25);
  assert.match(html, /data-loop-pitch-step="-1"/);
  assert.match(html, /data-loop-speed-option="2.00"/);
});

test('rate controls reflect the same audio and preserve pitch while supporting 2x', () => {
  const audio = { dataset: { speed: '2', pitch: '-3' }, preservesPitch: false };
  const pitchText = {}, speedText = {}, buttonText = {}, attributes = {};
  const pitchButton = { querySelector: () => buttonText, setAttribute: (key, value) => { attributes[key] = value; } };
  const context = load('utility-loop-playback.js', { cssEscape: String,
    document: { querySelector(selector) {
      if (selector.includes('data-loop-audio')) return audio;
      if (selector.includes('data-loop-pitch-value-button')) return pitchButton;
      if (selector.includes('data-loop-pitch-control')) return pitchText;
      if (selector.includes('data-loop-speed-value-button')) return speedText;
    }, querySelectorAll: () => [] },
  });
  context.updateUtilityLoopAudioRate('test-1');
  assert.equal(audio.playbackRate, 2);
  assert.equal(audio.preservesPitch, true);
  assert.equal(speedText.textContent, '2x');
  assert.equal(pitchText.textContent, '-3 pst');
  assert.equal(buttonText.textContent, 'Pitch -3');
  assert.equal(attributes['aria-busy'], 'false');
});

test('a failed pitch preview restores the last applied pitch, not a pending choice', async () => {
  const audio = { dataset: { pitch: '2', appliedPitch: '0' }, paused: true };
  const context = load('utility-loop-playback.js', { cssEscape: String,
    document: { querySelector: selector => selector.includes('data-loop-audio') ? audio : null },
    fetch: async () => ({ ok: false, json: async () => ({ error: 'Preview failed' }) }),
    console: { error() {} }, showToast() {},
  });
  context.updateUtilityLoopAudioRate = () => {};
  await context.renderUtilityLoopPitchPreview('test-1', 4);
  assert.equal(audio.dataset.pitch, '0');
  assert.equal(audio.dataset.pitchPending, undefined);
});


test('mobile loop detail requires an explicit, current song ID and resolves the whole group', () => {
  const loops = [{ id: 'one', song_key: 'track:1' }, { id: 'two', song_key: 'track:1' }];
  const context = load('mobile-navigation.js', {
    state: { utility: { activeTab: 'loops' } }, window: { innerWidth: 390 },
    buildUtilityLoopGroupKey: loop => loop.song_key,
    groupUtilityLoops: items => [{ key: 'track:1', loops: items }],
  });
  assert.equal(context.resolveMobileLoopSongGroup({ tab: 'loops' }, loops), null);
  assert.equal(context.resolveMobileLoopSongGroup({ tab: 'loops', loopSongId: 'removed' }, loops), null);
  assert.equal(context.resolveMobileLoopSongGroup({ tab: 'appearance', loopSongId: 'one' }, loops), null);
  assert.equal(context.resolveMobileLoopSongGroup({ tab: 'loops', loopSongId: 'two' }, loops).loops.length, 2);
  vm.runInContext("mobilePageState.pages.push({kind:'utilities',tab:'loops'})", context);
  assert.equal(context.getMobileLoopPage().tab, 'loops');
  context.window.innerWidth = 901;
  assert.equal(context.getMobileLoopPage(), null);
});

test('song activation snapshots the filtered index before pushing detail; Back follows that parent', () => {
  const loops = [{ id: 'first', song_key: 'track:1' }, { id: 'second', song_key: 'track:1' }];
  const writes = [], traversals = [];
  const outlet = { scrollTop: 123 };
  const context = load('mobile-navigation.js', {
    state: { utility: { activeTab: 'loops', loops, loopsSearchQuery: 'Bridge' } },
    window: { innerWidth: 390, history: { state: { albumHavenNavigationPosition: 5 }, go: delta => traversals.push(delta) } },
    document: { getElementById: id => id === 'mobile-page-outlet' ? outlet : { focus() {} } },
    buildUtilityLoopGroupKey: loop => loop.song_key,
    groupUtilityLoops: items => [{ key: 'track:1', loops: items }],
    closeGalleryMainSurface() {}, renderUtilityModalContent() {},
  });
  vm.runInContext("mobilePageState.pages.push({kind:'utilities',tab:'loops'})", context);
  context.writeMobilePageHistory = mode => writes.push({ mode: mode || 'push', ...context.getMobileLoopPage() });
  assert.equal(context.openMobileLoopSong('missing'), false);
  assert.equal(writes.length, 0);
  assert.equal(context.openMobileLoopSong('track:1'), true);
  assert.equal(writes.length, 2);
  assert.equal(writes[0].mode, 'replace');
  assert.equal(writes[0].loopSongId, undefined);
  assert.equal(writes[0].loopListScroll, 123);
  assert.equal(writes[0].loopFilter, 'Bridge');
  assert.equal(writes[1].mode, 'push');
  assert.equal(writes[1].loopSongId, 'first');
  assert.equal(outlet.scrollTop, 0);
  context.window.history.state.albumHavenNavigationPosition = 6;
  assert.equal(context.returnMobileLoopList(), true);
  assert.deepEqual(traversals, [-1]);
});

for (const [count, song, line] of [
  [3, { artist: 'Gypsum Quay', album: 'Gypsum Evenings', year: 2004 }, 'Gypsum Quay · Gypsum Evenings · 2004 · 3 saved loops'],
  [1, { artist: 'Gypsum Quay' }, 'Gypsum Quay · 1 saved loop'],
]) {
  test(`a loop song's header line separates its loop count from what stands before it: ${line}`, () => {
    const page = { kind: 'utilities', tab: 'loops', loopSongId: '1' };
    const loops = Array.from({ length: count }, (_value, index) => ({ id: String(index + 1), title: 'Quartz Song', ...song }));
    const context = load('mobile-navigation.js', { state: { utility: { activeTab: 'loops', loops } } });
    vm.runInContext('mobilePageState', context).pages = [page];
    context.resolveMobileLoopSongGroup = () => ({ representativeLoop: loops[0], loops });
    for (const name of ['syncMobilePageShell', 'syncMobileUtilityNavigation', 'syncMobileUtilityDetail', 'writeMobilePageHistory']) context[name] = () => {};
    context.syncMobileUtilityContext();
    assert.equal(page.title, 'Quartz Song');
    assert.equal(page.subtitle, line);
  });
}

test('the mobile index mounts no loop players, and a song detail ignores the index filter', () => {
  const loops = [1, 2, 3, 4].map(id => ({ id: String(id), song_key: 'track:1' }));
  const page = { tab: 'loops' }, group = { key: 'track:1', loops };
  const detail = { classList: { add() {} }, innerHTML: 'old' };
  const els = { overlay: { hidden: false, dataset: {} }, list: {}, detail, count: {}, search: {} };
  const initialized = [], lists = [];
  const context = load('utility-renderers-and-actions.js', {
    state: { utility: { activeTab: 'loops', loops, loopsLoaded: true, loopsSearchQuery: 'one clip' } },
    getUtilityModalElements: () => els, getMobileLoopPage: () => page,
    resolveMobileLoopSongGroup: () => page.loopSongId ? group : null,
    getFilteredUtilityLoops: () => [loops[0]], groupUtilityLoops: () => [group],
    getSelectedUtilityLoopGroup: () => group,
    pauseOtherUtilityLoopPlayback() {}, clearUtilityLoopSpaceOwner() {}, restoreMobileLoopListScroll() {},
    buildUtilityLoopDetail: value => { assert.equal(value.loops.length, 4); return 'four players'; },
    initializeUtilityLoopPlayer: loop => initialized.push(loop.id), updateUtilityLoopRepeatButton() {},
  });
  context.renderUtilityLoopList = (_els, items) => lists.push(items.length);
  context.bindUtilityLoopDragAndDrop = () => {};
  context.syncUtilityLoopPanelVisibility = () => {};
  context.renderUtilityLoops();
  assert.equal(els.overlay.dataset.mobileLoopView, 'list');
  assert.equal(detail.innerHTML, '');
  assert.equal(initialized.length, 0);
  assert.deepEqual(lists, [1]);
  page.loopSongId = '1';
  context.renderUtilityLoops();
  assert.equal(els.overlay.dataset.mobileLoopView, 'song');
  assert.equal(detail.innerHTML, 'four players');
  assert.deepEqual(initialized, ['1', '2', '3', '4']);
});


test('phone loop picker joins its button above the player and scrolls the active option inside', () => {
  const option = { offsetTop: 432, getBoundingClientRect: () => ({ height: 36 }) };
  const list = { clientHeight: 234, scrollTop: 0 };
  const menu = { hidden: false, style: {}, classList: { contains: () => true },
    querySelector: selector => selector === '.utility-loop-menu-options' ? list : option,
    getBoundingClientRect: () => ({ width: 168, height: 248 }) };
  const trigger = { getBoundingClientRect: () => ({ top: 710, bottom: 746, height: 36, left: 298, right: 366 }) };
  let joined = false;
  const context = load('utility-loop-playback.js', { cssEscape: String, window: { innerWidth: 390, innerHeight: 844 },
    syncTriggerAnchor: (surface, anchor, { place }) => { place(); assert.equal(surface, menu); assert.equal(anchor, trigger); joined = true; },
    document: { querySelector(selector) {
      if (selector === '.global-player') return { getBoundingClientRect: () => ({ top: 769 }) };
      if (selector === '.app-bar') return { getBoundingClientRect: () => ({ bottom: 56 }) };
      return selector.includes('value-button') ? trigger : menu;
    } } });
  context.positionUtilityLoopSpeedMenu('test', 'pitch');
  const top = parseFloat(menu.style.top), height = parseFloat(menu.style.maxHeight);
  assert.equal(top + height, 710);
  assert.equal(parseFloat(menu.style.left) + 168, 366);
  assert.ok(option.offsetTop - list.scrollTop >= 0);
  assert.ok(option.offsetTop + 36 - list.scrollTop <= list.clientHeight);
  assert.equal(joined, true);
});

test('loop menu placement flips at screen edges while keeping a zero-gap join', () => {
  const { resolveUtilityLoopMenuPlacement: place } = load('utility-loop-playback.js');
  const bounds = { left: 8, right: 382, top: 64, bottom: 761 };
  const menu = { width: 168, height: 248 };
  for (const [top, expectedEdge] of [[100, 'top'], [360, 'top'], [700, 'bottom']]) {
    const anchor = { left: 298, right: 366, top, bottom: top + 36 };
    const result = place(anchor, menu, bounds);
    assert.equal(result.edge, expectedEdge);
    assert.equal(expectedEdge === 'top' ? result.top : result.top + result.height,
      expectedEdge === 'top' ? anchor.bottom : anchor.top);
    assert.ok(result.top >= bounds.top);
    assert.ok(result.top + result.height <= bounds.bottom);
  }
  const short = place({ left: 4, right: 72, top: 200, bottom: 236 }, menu,
    { left: 8, right: 312, top: 64, bottom: 390 });
  assert.equal(short.edge, 'top');
  assert.equal(short.left, 8);
  assert.equal(short.height, 154);
  assert.equal(short.top, 236);
});

test('desktop speed menu retains selected-row positioning', () => {
  const option = { offsetTop: 114, getBoundingClientRect: () => ({ height: 36 }) };
  const menu = { hidden: false, style: {}, classList: { contains: () => false }, querySelector: () => option, getBoundingClientRect: () => ({ width: 78, height: 168 }) };
  const trigger = { getBoundingClientRect: () => ({ top: 710, height: 36, right: 366 }) };
  const context = load('utility-loop-playback.js', { cssEscape: String, window: { innerWidth: 1440, innerHeight: 844 },
    document: { querySelector: selector => selector === '.global-player' ? { getBoundingClientRect: () => ({ top: 769 }) } : selector.includes('value-button') ? trigger : menu } });
  context.positionUtilityLoopSpeedMenu('test');
  const top = parseFloat(menu.style.top), height = parseFloat(menu.style.maxHeight);
  assert.equal(top + option.offsetTop + 18 - menu.scrollTop, 728);
  assert.ok(top + height <= 761);
});
