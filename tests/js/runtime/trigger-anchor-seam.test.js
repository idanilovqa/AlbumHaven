const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const css = fs.readFileSync(
  path.join(__dirname, '../../../music_app/static/css/runtime/trigger-anchor.css'),
  'utf8',
);
const runtimeSource = fs.readFileSync(
  path.join(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'),
  'utf8',
);

test('connected panel masks the trigger interior seam', () => {
  assert.match(
    css,
    /\.trigger-anchor-surface::after\s*\{[^}]*linear-gradient\(var\(--trigger-anchor-background\),\s*var\(--trigger-anchor-background\)\)\s*var\(--trigger-anchor-left\) top \/ var\(--trigger-anchor-width\)/s,
  );
  assert.match(
    css,
    // The continuous outline replaces the separately rasterized bridge stroke.
    /\.trigger-anchor-open::after\s*\{[^}]*left:\s*var\(--trigger-anchor-inset-left, 0px\); right:\s*var\(--trigger-anchor-inset-right, 0px\);\s*top:\s*var\(--trigger-anchor-inset-top, 0px\);[^}]*bottom:\s*calc\(-1 \* var\(--trigger-anchor-gap, 0px\) - var\(--trigger-anchor-line, 2px\)\);[^}]*background:\s*var\(--trigger-anchor-border-fill\);/s,
  );
  assert.match(
    css,
    /\.trigger-anchor-open::before\s*\{[^}]*bottom:\s*calc\(-1 \* var\(--trigger-anchor-gap, 0px\) - 2 \* var\(--trigger-anchor-line, 2px\)\);[^}]*background:\s*var\(--trigger-anchor-background\);/s,
  );
});

test('connected dropdown surfaces do not animate their shadow-bearing outer panel', () => {
  assert.doesNotMatch(
    css,
    /\.trigger-anchor-surface:not\(\.artist-family-panel\)\s*\{[^}]*animation\s*:/s,
  );
  assert.doesNotMatch(
    css,
    /\.trigger-anchor-surface\[data-trigger-anchor-edge="bottom"\]\s*\{[^}]*animation-name\s*:/s,
  );
});

test('open trigger shares the panel color after its owning theme context is applied', () => {
  const context = vm.createContext({
    getComputedStyle: surface => ({
      getPropertyValue: property => property === '--trigger-anchor-background' ? '#fff7e5' : '',
      backgroundColor: surface.classList.contains('trigger-anchor-surface')
        ? 'rgb(255, 247, 229)' : 'rgb(237, 242, 247)',
    }),
  });
  vm.runInContext(runtimeSource, context);
  const triggerProperties = new Map();
  const surfaceProperties = new Map();
  const classes = () => {
    const values = new Set();
    return {
      add: name => values.add(name),
      remove: name => values.delete(name),
      contains: name => values.has(name),
    };
  };
  const surface = {
    hidden: false,
    dataset: {},
    classList: classes(),
    style: {
      setProperty: (name, value) => surfaceProperties.set(name, value),
      removeProperty: name => surfaceProperties.delete(name),
    },
    getBoundingClientRect: () => ({ left: 0, right: 220, top: 54, bottom: 220 }),
  };
  const anchor = {
    dataset: {},
    classList: classes(),
    style: {
      setProperty: (name, value) => triggerProperties.set(name, value),
      removeProperty: name => triggerProperties.delete(name),
    },
    closest: () => ({}),
    getBoundingClientRect: () => ({ left: 170, right: 204, top: 14, bottom: 48, width: 34 }),
  };

  context.syncTriggerAnchor(surface, anchor);
  assert.equal(triggerProperties.get('--trigger-anchor-background'), 'rgb(255, 247, 229)');
  assert.equal(surfaceProperties.get('--trigger-anchor-background'), 'rgb(255, 247, 229)');
  context.clearTriggerAnchor(surface);
  assert.equal(triggerProperties.has('--trigger-anchor-background'), false);
  assert.equal(surfaceProperties.has('--trigger-anchor-background'), false);
  assert.equal(surface.classList.contains('trigger-anchor-surface'), false);
});


test('capability theme observation samples the bridge interior rather than its gradient outline', () => {
  const pageSource = fs.readFileSync(path.join(__dirname, '../../e2e/phase7/poms/capabilityPresentationPage.js'), 'utf8');
  assert.match(pageSource, /bridgeBackground: getComputedStyle\(element, '::before'\)\.backgroundColor/);
  assert.match(css, /\.trigger-anchor-open::before\s*\{[^}]*background:\s*var\(--trigger-anchor-background\);/s);
  assert.match(css, /\.trigger-anchor-open::after\s*\{[^}]*background:\s*var\(--trigger-anchor-border-fill\);/s);
});
