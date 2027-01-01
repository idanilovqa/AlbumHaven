const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/admin-members.js'), 'utf8');
function input(value, checked = false, dataset = {}) {
  const handlers = new Map();
  return { value, checked, disabled: false, dataset, title: '',
    addEventListener(type, fn) { handlers.set(type, fn); },
    change(checked) { if (this.disabled) return; this.checked = checked; handlers.get('change')?.(); },
    click() { if (!this.disabled) handlers.get('click')?.(); } };
}
function fixture({ mode = 'edit', direct = ['library.browse.read', 'library.media.read'], selected = [], hidden = [],
  move = { unavailableReason: 'Not implemented. Moving music is unavailable.' } } = {}) {
  const definitions = { viewer: ['capability.view'], listener: ['capability.view', 'capability.play'],
    owner: ['capability.view', 'capability.play', 'capability.edit', 'capability.move'], admin: ['capability.view', 'capability.admin'] };
  const roles = Object.entries(definitions).map(([key, grants]) => input(key, selected.includes(key), {
    roleLabel: key, roleGrants: JSON.stringify(grants),
  }));
  const keys = ['library.browse.read', 'library.media.read', 'capability.view', 'capability.play',
    'capability.admin', 'capability.edit', 'capability.practice', 'capability.move'];
  const capabilities = keys.map((key) => input(key, direct.includes(key), { explicitGrant: String(direct.includes(key)), ...(key === 'capability.move' ? move : {}) }));
  const summary = { textContent: '' }, legacy = { hidden: false }, only = input('only');
  const editor = {
    dataset: { prerequisites: JSON.stringify({
      'capability.play': ['capability.view'], 'capability.edit': ['capability.view', 'capability.play'],
      'capability.practice': ['capability.view'],
    }) },
    querySelectorAll(selector) {
      return selector === '[name="role_keys"]' ? roles : hidden.map((value) => input(value));
    },
    querySelector(selector) { return selector === '[data-role-summary]' ? summary : only; },
  };
  const form = { dataset: { mode },
    querySelector(selector) { return selector === '[data-capability-assignment]' ? editor : legacy; },
    querySelectorAll() { return capabilities; },
  };
  const context = { window: {}, document: { querySelector: () => ({}) } };
  vm.runInNewContext(source, context);
  const controller = context.window.AlbumHavenBindCapabilityAssignment(form);
  return { controller, legacy, summary, only,
    role: (key) => roles.find((item) => item.value === key),
    capability: (key) => capabilities.find((item) => item.value === key),
    direct: () => Array.from(controller.capabilityKeys()),
    selected: () => Array.from(controller.roleKeys()),
  };
}

test('existing explicit grants are unchanged when the form first mounts', () => {
  const f = fixture();
  assert.deepEqual(f.direct(), ['library.browse.read', 'library.media.read']);
  assert.deepEqual(f.selected(), []);
  assert.equal(f.only.disabled, true);
  assert.equal(f.legacy.hidden, false);
});

test('selecting the first role for a new user replaces untouched legacy defaults', () => {
  const f = fixture({ mode: 'create' });
  f.role('viewer').change(true);
  assert.deepEqual(f.direct(), []);
  assert.deepEqual(f.selected(), ['viewer']);
  assert.equal(f.capability('capability.view').checked, true);
  assert.equal(f.capability('capability.view').disabled, true);
  assert.equal(f.capability('library.media.read').checked, false);
});

test('Admin and Owner are independent and may be selected together', () => {
  const f = fixture({ direct: [] });
  f.role('admin').change(true);
  assert.equal(f.role('owner').checked, false);
  assert.equal(f.capability('capability.admin').checked, true);
  assert.equal(f.capability('capability.play').checked, false);
  f.role('owner').change(true);
  assert.equal(f.capability('capability.play').checked, true);
  f.role('admin').change(false);
  assert.equal(f.role('owner').checked, true);
  assert.equal(f.capability('capability.admin').checked, false);
  assert.equal(f.capability('capability.admin').disabled, false);
});

test('switching roles on an existing member preserves explicit additions', () => {
  const f = fixture();
  f.role('admin').change(true);
  f.capability('capability.practice').change(true);
  f.role('admin').change(false);
  assert.deepEqual(f.direct(), ['capability.practice', 'library.browse.read', 'library.media.read']);
  assert.equal(f.capability('capability.practice').checked, true);
});

test('Use selected roles only clears explicit grants without changing roles', () => {
  const f = fixture({ hidden: ['library.notes.manage'] });
  f.role('listener').change(true);
  f.only.click();
  assert.deepEqual(f.direct(), []);
  assert.deepEqual(f.selected(), ['listener']);
  assert.equal(f.capability('library.media.read').checked, false);
  assert.equal(f.capability('capability.play').checked, true);
  assert.equal(f.capability('capability.play').disabled, true);
});

test('an explicit capability overlapping a role remains explicit when that role is removed', () => {
  const f = fixture({ direct: ['capability.play'], selected: ['listener'] });
  assert.deepEqual(f.direct(), ['capability.play']);
  assert.equal(f.capability('capability.play').disabled, true);
  f.role('listener').change(false);
  assert.equal(f.capability('capability.play').checked, true);
  assert.equal(f.capability('capability.play').disabled, false);
  assert.deepEqual(f.direct(), ['capability.play']);
});

test('new-user role selection does not erase a manually customized grant', () => {
  const f = fixture({ mode: 'create' });
  f.capability('capability.practice').change(true);
  f.role('viewer').change(true);
  assert.equal(f.direct().includes('capability.practice'), true);
});

test('bootstrap or legacy forms without the assignment section are left alone', () => {
  const context = { window: {}, document: { querySelector: () => ({}) } };
  vm.runInNewContext(source, context);
  assert.equal(context.window.AlbumHavenBindCapabilityAssignment({ querySelector: () => null }), null);
});


test('Edit infers disabled View and Play without adding explicit grants', () => {
  const f = fixture({ direct: [] });
  f.capability('capability.edit').change(true);
  for (const key of ['capability.view', 'capability.play']) {
    assert.equal(f.capability(key).checked, true);
    assert.equal(f.capability(key).disabled, true);
    assert.match(f.capability(key).title, /Required by/);
    f.capability(key).change(false);
    assert.equal(f.capability(key).checked, true);
  }
  assert.deepEqual(f.direct(), ['capability.edit']);
  f.capability('capability.edit').change(false);
  for (const key of ['capability.view', 'capability.play']) {
    assert.equal(f.capability(key).checked, false);
    assert.equal(f.capability(key).disabled, false);
  }
  assert.deepEqual(f.direct(), []);
});

test('removing Edit retains explicitly chosen View across remount', () => {
  const before = fixture({ direct: ['capability.view', 'capability.edit'] });
  const f = fixture({ direct: before.direct() });
  f.capability('capability.edit').change(false);
  assert.deepEqual(f.direct(), ['capability.view']);
  assert.equal(f.capability('capability.view').checked, true);
  assert.equal(f.capability('capability.view').disabled, false);
  assert.equal(f.capability('capability.play').checked, false);
});

test('Admin alone does not infer View, while Practice implies only View', () => {
  const f = fixture({ direct: ['capability.admin'] });
  assert.equal(f.capability('capability.view').checked, false);
  f.capability('capability.practice').change(true);
  assert.equal(f.capability('capability.view').checked, true);
  assert.equal(f.capability('capability.view').disabled, true);
  assert.equal(f.capability('capability.play').checked, false);
  assert.deepEqual(f.direct(), ['capability.admin', 'capability.practice']);
});


test('roles-only cannot clear individual grants without a role and disables again when the last role is removed', () => {
  const f = fixture({ direct: ['capability.admin', 'capability.view'] });
  f.only.click();
  assert.deepEqual(f.direct(), ['capability.admin', 'capability.view']);
  f.role('viewer').change(true);
  assert.equal(f.only.disabled, false);
  f.role('viewer').change(false);
  assert.equal(f.only.disabled, true);
  f.only.click();
  assert.deepEqual(f.direct(), ['capability.admin', 'capability.view']);
});


test('a capability that comes only with a role is off and locked without it, on and locked with it, and never sent as a choice', () => {
  const reason = 'Comes with the Owner role only.';
  // A direct grant stored before the rule is dropped from the choices at once.
  const f = fixture({ direct: ['capability.move', 'capability.practice'], move: { presetOnlyReason: reason } });
  const move = f.capability('capability.move');
  const expectLockedOff = () => {
    assert.equal(move.disabled, true);
    assert.equal(move.checked, false);
    assert.equal(move.title, reason);
    assert.deepEqual(f.direct(), ['capability.practice']);
  };
  expectLockedOff();
  move.change(true);
  expectLockedOff();
  f.role('admin').change(true);
  expectLockedOff();
  f.role('owner').change(true);
  assert.equal(move.checked, true);
  assert.equal(move.disabled, true);
  assert.equal(move.title, 'Included by a selected role');
  assert.deepEqual(f.direct(), ['capability.practice']);
  f.role('owner').change(false);
  expectLockedOff();
});

test('unimplemented Move stays disabled and unchecked through role sync and preserves ordinary saved grants', () => {
  const f = fixture({ direct: ['capability.move'] });
  const move = f.capability('capability.move');
  const expectUnavailable = () => {
    assert.equal(move.disabled, true);
    assert.equal(move.checked, false);
    assert.equal(move.title, 'Not implemented. Moving music is unavailable.');
  };
  expectUnavailable();
  assert.deepEqual(f.direct(), ['capability.move']);
  move.change(true);
  expectUnavailable();
  f.role('owner').change(true);
  expectUnavailable();
  assert.deepEqual(f.direct(), ['capability.move']);
  f.role('owner').change(false);
  expectUnavailable();
  assert.deepEqual(f.direct(), ['capability.move']);
  f.role('viewer').change(true);
  f.only.click();
  expectUnavailable();
  assert.deepEqual(f.direct(), []);
});
