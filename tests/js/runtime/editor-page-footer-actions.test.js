const test = require('node:test');
const assert = require('node:assert/strict');

const EditorPage = require('../../../music_app/static/js/editor-page.js');

function mount(options) {
  let click = null;
  const container = { innerHTML: '', querySelector: () => ({ prepend() {} }), addEventListener: (_name, handler) => { click = handler; }, removeEventListener() {} };
  EditorPage.mountFooter(container, options);
  const buttons = Array.from(container.innerHTML.matchAll(/<button[^>]*data-editor-footer-action="([^"]+)"[^>]*>\s*<span class="ui-button__content">([^<]*)<\/span>/g))
    .map(([, action, label]) => ({ action, label }));
  const press = (action, disabled = false) => click({ target: { closest: () => ({ getAttribute: () => action, disabled }) } });
  return { html: container.innerHTML, buttons, press };
}

test('an action a page does not offer is not rendered, not hidden in place', () => {
  const { html, buttons } = mount({ showReset: false, secondary: false, primary: { label: 'Save' } });
  assert.deepEqual(buttons.map(button => button.label), ['Save']);
  assert.doesNotMatch(html, /data-background-reset|data-background-retry|data-background-cancel|\shidden[\s>]/);
});

test('Appearance keeps Reset, Try again, Cancel and Save in their order', () => {
  const { buttons } = mount({ resetLabel: 'Reset Main elements', onRetry() {}, secondary: { label: 'Cancel' }, primary: { label: 'Save' } });
  assert.deepEqual(buttons.map(button => button.label), ['Reset Main elements', 'Try again', 'Cancel', 'Save']);
});

test('page actions render in the left slot and before Cancel and Save, and dispatch by key', () => {
  const calls = [];
  const { buttons, press } = mount({
    showReset: false, secondary: false,
    leadingActions: [{ key: 'refresh', label: 'Refresh', action: () => calls.push('refresh') }],
    actions: [{ key: 'more', label: 'Load more', action: () => calls.push('more') }, { key: 'export', label: 'Export displayed logs', disabled: true, action: () => calls.push('export') }],
    primary: false,
  });
  assert.deepEqual(buttons, [{ action: 'refresh', label: 'Refresh' }, { action: 'more', label: 'Load more' }, { action: 'export', label: 'Export displayed logs' }]);
  press('refresh'); press('more'); press('export', true);
  assert.deepEqual(calls, ['refresh', 'more']);
});
