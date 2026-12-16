const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const utilitiesCss = fs.readFileSync(
  path.join(
    __dirname,
    '..',
    '..',
    '..',
    'music_app',
    'static',
    'css',
    'runtime',
    'utilities.css',
  ),
  'utf8',
);

test('tag editor autofill keeps the same field colors as ordinary inputs', () => {
  const autofillRule = utilitiesCss.match(
    /\.tag-editor-form input:autofill,\s*\.tag-editor-form input:-webkit-autofill\s*\{([^}]*)\}/,
  );

  assert.ok(autofillRule, 'Expected a tag-editor-scoped autofill rule.');
  assert.match(autofillRule[1], /-webkit-text-fill-color:\s*var\(--text\)/);
  assert.match(autofillRule[1], /caret-color:\s*var\(--text\)/);
  assert.match(
    autofillRule[1],
    /background-color\s+9999s\s+ease-out\s+0s/,
  );
});

test('tag editor text fields have no vertical padding, so a click above or below the text keeps the caret where it points (Chrome on macOS)', () => {
  const rule = utilitiesCss.match(/\n\.tag-editor-form input\s*\{([^}]*)\}/);
  assert.ok(rule, 'Expected the tag editor input line rule.');
  assert.match(rule[1], /padding-block:\s*0;/);
  assert.match(rule[1], /line-height:\s*calc\(1\.2em \+ 18px\);/);
});
