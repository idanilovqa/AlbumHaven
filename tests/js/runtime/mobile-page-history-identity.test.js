const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'mobile-navigation.js',
), 'utf8');

function load() {
  const context = {
    window: { addEventListener() {}, history: { state: null }, location: { href: 'http://localhost/' } },
    document: { addEventListener() {}, getElementById: () => null, querySelector: () => null },
    state: { ui: {}, view: {} },
    URL,
    console,
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return context;
}

test('Back between two collections is a page change, not the same page', () => {
  // Audit 2026-11-18: Loose Tracks pages have no album key, so Back from collection B to A kept B on screen.
  const { isSameMobilePage } = load();
  const page = (collectionName, libraryWide = true) => ({ kind: 'non-album', albumKey: '', libraryWide, collectionName });
  assert.equal(isSameMobilePage(page('Mix'), page('Mix')), true);
  assert.equal(isSameMobilePage(page('A'), page('B')), false);
  assert.equal(isSameMobilePage(page(''), page('B')), false, 'All Loose Tracks and a collection differ');
  assert.equal(isSameMobilePage(page('', false), page('', true)), false, 'an artist page and the library page differ');
  assert.equal(isSameMobilePage({ kind: 'album', albumKey: 'k' }, { kind: 'album', albumKey: 'k' }), true);
  assert.equal(isSameMobilePage({ kind: 'utilities', albumKey: '', tab: 'rules' }, { kind: 'utilities', albumKey: '', tab: 'loops' }), false);
});

test('a step between the MusicBrainz editor\u2019s list and a review changes the tab in place', () => {
  const context = load();
  const list = { kind: 'utilities', albumKey: '', tab: 'contributions' };
  const detail = { ...list, utilityDetail: '4', utilityListPosition: 7 };
  assert.equal(context.isSameMobilePage(list, detail), true);
  assert.equal(context.isSameMobilePage({ ...list, tab: 'log-history' }, { ...detail, tab: 'log-history' }), false);
  const shown = [];
  Object.assign(context, { showContributionReview: (id) => shown.push(id), syncMobilePageShell() {}, restoreMobilePage: () => shown.push('reopened') });
  context.window.history.state = { mobilePages: [list] };
  vm.runInContext(`mobilePageState.pages.push(${JSON.stringify(detail)})`, context);
  assert.equal(context.handleMobilePagePopState(), true);
  context.window.history.state = { mobilePages: [detail] };
  assert.equal(context.handleMobilePagePopState(), true);
  assert.deepEqual(shown, ['', '4']);
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 1);
});

test('the one Back leaves a review by its history entry, and in place where it has none', () => {
  const context = load();
  const moved = [];
  let open = true;
  Object.assign(context, { contributionReviewHeader: () => (open ? { title: 'Tide', summary: '' } : null),
    closeContributionReview: () => { open = false; }, closeUtilityModal: () => moved.push('Settings') });
  context.window.history = { state: { albumHavenNavigationPosition: 8 }, go: (delta) => moved.push(delta) };
  vm.runInContext("mobilePageState.pages.push({ kind: 'utilities', tab: 'contributions', utilityDetail: '4', utilityListPosition: 7 })", context);
  context.navigateMobileBack();
  assert.deepEqual([moved, open], [[-1], true]);
  vm.runInContext("Object.assign(mobilePageState.pages[0], { utilityDetail: '', utilityListPosition: null })", context);
  context.navigateMobileBack();
  assert.deepEqual([moved, open], [[-1], false]);
  context.navigateMobileBack();
  assert.deepEqual(moved, [-1, 'Settings']);
});
