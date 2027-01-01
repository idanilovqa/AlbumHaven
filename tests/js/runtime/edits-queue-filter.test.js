const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../../..');
const read = (file) => fs.readFileSync(path.join(root, 'music_app/static/js', file), 'utf8');
const plain = (value) => JSON.parse(JSON.stringify(value));

const CHOICES = [
  { key: 'pending', states: ['state_pending', 'state_held'], left: [] },
  { key: 'to_write', states: ['state_approved', 'state_failed_approved', 'state_applied'], left: ['state_approved', 'state_applied'] },
  { key: 'applied', states: ['state_applied'], left: [] },
  { key: 'written', states: ['state_written'], left: [] },
  { key: 'undone', states: ['state_undone'], left: [] },
  { key: 'failed', states: ['state_failed_approved'], left: [] },
];
const COUNTS = [
  { state: 'state_pending', kind: 'track_title', rows: 4, left_rows: 0 },
  { state: 'state_approved', kind: 'track_title', rows: 2, left_rows: 0 },
  { state: 'state_failed_approved', kind: 'track_title', rows: 1, left_rows: 0 },
  { state: 'state_applied', kind: 'case', rows: 9, left_rows: 3 },
];

function page({ unsaved = [], selected = [] } = {}) {
  const context = { console, window: {}, Boolean, JSON, state: { utility: { activeTab: 'edits-queue' } },
    escapeHtml: (value) => String(value), ButtonComponent: require(path.join(root, 'music_app/static/js/button-component.js')) };
  vm.createContext(context);
  vm.runInContext(read('runtime/alert-components.js'), context);
  vm.runInContext(`
    const editsQueue = { query: '', filter: { states: [], kinds: [] }, onlySelected: false, statesReady: true, kinds: [],
      choices: ${JSON.stringify(CHOICES)}, filterCounts: ${JSON.stringify(COUNTS)}, selected: new Set(${JSON.stringify(selected)}) };
    const MUSICBRAINZ_CORRECTION_KINDS = { track_title: 'Track title', case: 'Case only', other_tags: 'Other tags' };
    const editsQueueUnsavedSaves = () => ${JSON.stringify(unsaved)};
    const editsQueueUnsavedRows = (rows) => rows;
    const editsQueueDeviceRows = () => editsQueueUnsavedSaves().filter((row) => editsQueueFilterTakesUnsaved(row));
    const editsQueueChangeCount = (count) => count + ' changes';
    let reads = 0;
    const readEditsQueueNarrowed = () => { reads += 1; };
  `, context);
  vm.runInContext(read('runtime/edits-queue-filter.js'), context);
  return { run: (code) => vm.runInContext(code, context), value: (code) => plain(vm.runInContext(code, context)) };
}

test('a choice is sent as its stored states, once each, with those that left the queue only where it still writes them', () => {
  const { run, value } = page();
  assert.equal(value('editsQueueFilterParam()'), '');
  assert.equal(value('editsQueueFilterBody()'), null);

  run("editsQueue.filter = { states: ['to_write', 'applied'], kinds: ['case'] }");
  assert.deepEqual(value('editsQueueFilterBody()'), { states: ['state_approved', 'state_failed_approved', 'state_applied'],
    left: ['state_approved', 'state_applied'], kinds: ['case'] });
  assert.equal(value('decodeURIComponent(editsQueueFilterParam())'),
    '&states=state_approved,state_failed_approved,state_applied&left=state_approved,state_applied&kinds=case');
});

test('each number is what its choice shows with what is chosen in the other part, and a save of this device is one of them', () => {
  const { run, value } = page({ unsaved: [{ kind: 'other_tags', save_id: 'one' }] });
  const numbers = () => value('editsQueueFilterCounts()');
  assert.deepEqual(Object.fromEntries(numbers().states.map(([key, , count]) => [key, count])),
    { pending: 4, to_write: 16, applied: 10, written: 0, undone: 0, failed: 1 });
  assert.deepEqual(numbers().kinds.map(([kind, , count]) => [kind, count]), [['case', 9], ['other_tags', 1], ['track_title', 7]]);

  run("editsQueue.filter = { states: ['to_write'], kinds: ['case'] }");
  assert.deepEqual(numbers().kinds.map(([kind, , count]) => [kind, count]), [['case', 12], ['other_tags', 1], ['track_title', 3]]);
  assert.equal(numbers().states.find(([key]) => key === 'to_write')[2], 12);
});

test('a change undone while it waited counts under Undone and, as every listed change, under its kind', () => {
  const { run, value } = page();
  run("editsQueue.choices.find(({ key }) => key === 'undone').states.push('state_undone_waited')");
  run("editsQueue.filterCounts.push({ state: 'state_undone_waited', kind: 'case', rows: 2, left_rows: 0 })");
  const count = (part, name) => value('editsQueueFilterCounts()')[part].find(([key]) => key === name)[2];
  assert.deepEqual([count('states', 'undone'), count('kinds', 'case')], [2, 11]);
  run("editsQueue.filter = { states: ['undone'], kinds: [] }");
  assert.equal(count('kinds', 'case'), 2);
});

test('a kind whose changes all left the queue is offered only while a chosen state still lists those', () => {
  const { run, value } = page();
  run("editsQueue.filterCounts.push({ state: 'state_approved', kind: 'other_tags', rows: 0, left_rows: 5 })");
  const kinds = () => value('editsQueueFilterCounts()').kinds.map(([kind, , count]) => [kind, count]);
  assert.deepEqual(kinds(), [['case', 9], ['track_title', 7]]);
  run("editsQueue.filter = { states: ['to_write'], kinds: [] }");
  assert.deepEqual(kinds(), [['case', 12], ['other_tags', 5], ['track_title', 3]]);
  run("editsQueue.filter = { states: ['pending'], kinds: [] }");
  assert.deepEqual(kinds().map(([kind]) => kind), ['case', 'track_title']);
});

test('a decided change leaves a filter that is not for its new state, and stays without one', () => {
  const { run, value } = page();
  const kept = () => value("['pending', 'approved', 'undone', 'applied'].filter(editsQueueFilterKeeps)");
  assert.deepEqual(kept(), ['pending', 'approved', 'undone', 'applied']);
  run("editsQueue.filter = { states: ['pending'], kinds: [] }");
  assert.deepEqual(kept(), ['pending']);
  run("editsQueue.filter = { states: ['to_write'], kinds: [] }");
  assert.deepEqual(kept(), ['approved', 'applied'], 'where automatic changes are written too');
});

test('the menu lists its sections by name in alphabetical order, and no section reads as its key', () => {
  const { run, value } = page();
  run("editsQueue.filterCounts.push({ state: 'state_pending', kind: 'a_new_kind', rows: 1, left_rows: 0 })");
  const names = value('editsQueueFilterCounts()').kinds.map(([, name]) => name);
  assert.deepEqual(names, ['A new kind', 'Case only', 'Track title']);
  assert.ok(names.every((name) => !name.includes('_')));
});

test('every kind the server stores a change under has a name of its own', () => {
  const kinds = fs.readFileSync(path.join(root, 'music_app/services/musicbrainz_correction_kinds.py'), 'utf8');
  const listed = kinds.match(/^KINDS = \(([^)]*)\)/m)[1].match(/[a-z_]+/g);
  const named = [...kinds.matchAll(/^[A-Z_]+_(?:KIND|GROUP)(?:, [A-Z_]+)? = "([a-z_]+)"/gm)].map(([, kind]) => kind);
  const names = read('runtime/musicbrainz-corrections.js').match(/const MUSICBRAINZ_CORRECTION_KINDS = Object\.freeze\(\{[\s\S]*?\n\}\);/)[0];
  assert.ok(listed.length > 20 && named.includes('bonus_disc_of_album'));
  for (const kind of [...listed, ...named]) assert.match(names, new RegExp(`\\b${kind}: `), kind);
});

test('no line over the list says what the filter shows or ends it: the menu alone does', () => {
  const { value } = page({ unsaved: [{ kind: 'other_tags', save_id: 'one' }] });
  assert.equal(value("typeof buildEditsQueueFilteredHtml + typeof clearEditsQueueFilter"), 'undefinedundefined');
  assert.ok(!value("EDITS_QUEUE_FILTER_ACTIONS.some(([selector]) => /clear/.test(selector))"));
});

test('a pick adds or takes away its choice and reads the queue once', () => {
  const { run, value } = page();
  run("renderEditsQueueFilter = () => {}; pickEditsQueueFilter('states', 'pending'); pickEditsQueueFilter('kinds', 'case')");
  assert.deepEqual(value('editsQueue.filter'), { states: ['pending'], kinds: ['case'] });
  run("pickEditsQueueFilter('states', 'pending')");
  assert.deepEqual(value('editsQueue.filter'), { states: [], kinds: ['case'] });
  assert.equal(value('reads'), 3);
});
