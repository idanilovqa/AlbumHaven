const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.join(__dirname, '..', '..', 'music_app', 'static');
const buttons = { renderActionButton: ({ attributes }) => `<button${Object.keys(attributes).map((name) => ` ${name}`).join('')}></button>` };
global.ButtonComponent = buttons;
const PathInput = require(path.join(root, 'js', 'path-input.js'));

test('PathInput without a suffix keeps its markup: the input and the browse action', () => {
  const html = PathInput.render({ value: 'X:/Music', canBrowse: true });
  assert.match(html, /^<div class="ui-path-input ui-input-action"><input /);
  assert.doesNotMatch(html, /ui-path-input__suffix/);
});

test('PathInput with a suffix renders it, dim and inline, after the typed text in one ghost line', () => {
  const html = PathInput.render({ value: 'X:/Library', placeholder: 'Folder', canBrowse: true,
    suffix: { text: '/2021 - Harbor Lights - Harbor Field', editable: true } });
  assert.match(html, /class="ui-path-input ui-input-action ui-path-input--suffixed"/);
  assert.match(html, /^<div [^>]*><input [^>]*><span class="ui-path-input__ghost" aria-hidden="true"><span class="ui-path-input__line"><bdi class="ui-path-input__typed" dir="ltr">X:\/Library<\/bdi><\/span><span class="ui-path-input__suffix" data-path-input-suffix data-path-input-suffix-editable>\/2021 - Harbor Lights - Harbor Field<\/span><\/span>/);
  // Empty: the suffix follows the placeholder.
  assert.match(PathInput.render({ value: '', placeholder: 'Folder', suffix: { text: '/x' } }),
    /<bdi class="ui-path-input__typed" dir="ltr">Folder<\/bdi><\/span><span class="ui-path-input__suffix" data-path-input-suffix>\/x<\/span>/);
  assert.match(PathInput.render({ value: '<b>', suffix: { text: '<i>' } }), /__typed" dir="ltr">&lt;b&gt;<\/bdi><\/span><span[^>]*>&lt;i&gt;<\/span>/);
});

test('PathInput can show the end of a long path without a suffix; the input keeps the whole value and name', () => {
  const html = PathInput.render({ value: 'X:/Library/Fixture Avenue', ariaLabel: 'Folder', showEnd: true });
  assert.match(html, /^<div class="ui-path-input ui-input-action ui-path-input--suffixed"><input [^>]*value="X:\/Library\/Fixture Avenue" aria-label="Folder"/);
  assert.match(html, /__typed" dir="ltr">X:\/Library\/Fixture Avenue<\/bdi><\/span><\/span>/);
  assert.doesNotMatch(html, /data-path-input-suffix/);
});

function fakeField(value, placeholder = 'Folder') {
  const listeners = {};
  const on = (target) => Object.assign(target, {
    addEventListener: (type, handler) => { (listeners[`${target.name}:${type}`] ||= []).push(handler); },
    removeEventListener: (type, handler) => { listeners[`${target.name}:${type}`] = (listeners[`${target.name}:${type}`] || []).filter((item) => item !== handler); },
  });
  const typed = { textContent: value };
  const ghost = { style: {} };
  const suffix = on({ name: 'suffix', textContent: '/2021 - Harbor Lights - Harbor Field', hasAttribute: (name) => name === 'data-path-input-suffix-editable', remove() { this.removed = true; } });
  const input = on({ name: 'input', value, placeholder, scrollLeft: 0, focus() { this.focused = true; }, setSelectionRange(start) { this.caret = start; },
    dispatchEvent(event) { (listeners[`input:${event.type}`] || []).forEach((handler) => handler(event)); } });
  const container = { querySelector: (selector) => ({ input: input, '.ui-path-input__typed': typed, '.ui-path-input__ghost': ghost,
    '[data-path-input-suffix]': suffix.removed ? null : suffix })[selector] };
  return { container, input, typed, ghost, suffix, listeners };
}

test('the suffix follows the typed text as it changes, and the placeholder when empty', () => {
  global.getComputedStyle = () => ({ font: '400 13.3333px Arial', letterSpacing: 'normal' });
  global.Event = class { constructor(type) { this.type = type; } };
  const field = fakeField('X:/Lib');
  const dispose = PathInput.bindSuffix(field.container);
  assert.equal(field.ghost.style.font, '400 13.3333px Arial', 'the ghost takes the input\'s own font');
  field.input.value = 'X:/Library/Soundtracks';
  field.listeners['input:input'].forEach((handler) => handler());
  assert.equal(field.typed.textContent, 'X:/Library/Soundtracks');
  field.input.value = '';
  field.listeners['input:input'].forEach((handler) => handler());
  assert.equal(field.typed.textContent, 'Folder');
  dispose();
  assert.equal((field.listeners['input:input'] || []).length, 0);
});

test('a click on an editable suffix makes it the user\'s own text, caret at its end', () => {
  const field = fakeField('X:/Library');
  const adopted = [];
  PathInput.bindSuffix(field.container, { onAdopt: (value) => adopted.push(value) });
  field.listeners['suffix:click'].forEach((handler) => handler({ preventDefault() {} }));
  assert.equal(field.input.value, 'X:/Library/2021 - Harbor Lights - Harbor Field');
  assert.equal(field.suffix.removed, true);
  assert.equal(field.input.focused, true);
  assert.equal(field.input.caret, field.input.value.length);
  assert.deepEqual(adopted, ['X:/Library/2021 - Harbor Lights - Harbor Field']);
});
