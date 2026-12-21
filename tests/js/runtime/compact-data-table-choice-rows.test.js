// Owner (Combine selection): a single-selection row's hover and chosen look lift from the theme's surface in its
// own ink, never the accent colour (Solid Black's accent is green), so every theme gets a neutral look.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/compact-data-table.css'), 'utf8');
const rules = [...css.matchAll(/([^{}]*\[data-cdt-selection="single"\][^{}]*\.compact-data-table-row[^{}]*)\{([^{}]*)\}/g)]
  .map(([, selector, body]) => ({ selector: selector.trim(), body }));

test('the choice row hover and chosen backgrounds come from the theme ink, never the accent', () => {
  const looks = rules.filter(rule => /:hover|aria-selected="true"/.test(rule.selector));
  assert.ok(looks.some(rule => /:hover/.test(rule.selector)), 'a hover look exists');
  assert.ok(looks.some(rule => /aria-selected="true"/.test(rule.selector)), 'a chosen look exists');
  for (const { selector, body } of looks) {
    assert.match(body, /background: color-mix\(in srgb, var\(--cdt-choice-ink\) \d+%, transparent\)/, selector);
    assert.doesNotMatch(body, /accent|#1db954|green|rgba?\(\s*(?:34|47|52)\b/i, selector);
  }
  const ink = rules.find(rule => /--cdt-choice-ink:/.test(rule.body));
  assert.match(ink.body, /--cdt-choice-ink: var\(--appearance-ink, var\(--text, #f9fafb\)\);/);
});
